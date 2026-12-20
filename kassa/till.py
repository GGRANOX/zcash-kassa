"""The till daemon: watches the café wallet, runs the engine, sends refunds, serves the cashier screen.

  python3 -m kassa.till --rpc http://127.0.0.1:18232 --rate 250000 --http 127.0.0.1:8090

The HTTP server binds to localhost: it is the cashier's own screen, not a public site.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import threading
import time
import urllib.parse
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import ai, stamps
from .engine import Config, Engine
from .menu import Menu
from .rpc import RPCError, Wallet, ZcashRPC, zec

WEB = Path(__file__).resolve().parent.parent / "web"


def say(text: str) -> None:
    print(f"[till {time.strftime('%H:%M:%S')}] {text}", flush=True)


def payment_uri(address: str, zat: int, no: int) -> str:
    """ZIP-321 payment request."""
    amount = format(Decimal(zat) / 100_000_000, "f").rstrip("0").rstrip(".")
    msg = urllib.parse.quote(f"Order #{no}")
    return f"zcash:{address}?amount={amount}&message={msg}"


class ChainWatcher:
    """Finds shielded notes received on invoice addresses (diversified addresses of one account)."""

    def __init__(self, wallet: Wallet):
        self.wallet = wallet
        self.main = wallet.address(0)
        self.view_cache: dict[str, dict] = {}

    def notes(self, minconf: int) -> list[dict]:
        out = []
        for r in self.wallet.rpc.call("z_listreceivedbyaddress", self.main, minconf):
            if r.get("change") or r.get("pool") != "orchard":
                continue
            txid, idx = r["txid"], int(r.get("outindex", 0))
            view = self.view_cache.get(txid)
            if view is None:
                view = self.wallet.rpc.call("z_viewtransaction", txid)
                self.view_cache[txid] = view
            addr = next((o["address"] for o in view["outputs"]
                         if o.get("pool") == "orchard" and int(o.get("action", -1)) == idx and not o.get("outgoing")), None)
            out.append({"txid": txid, "outindex": idx, "zat": int(r["amountZat"]), "height": int(r["blockheight"]),
                        "memo": r.get("memoStr", "") or "", "address": addr})
        out.sort(key=lambda n: (n["height"], n["txid"], n["outindex"]))
        return out


class Till:
    def __init__(self, wallet: Wallet, engine: Engine, menu: Menu, rate: Decimal, state_path: Path,
                 confirmations: int = 1, overpay: ai.Overpay | None = None, start_height: int | None = None):
        self.wallet = wallet
        self.engine = engine
        self.menu = menu
        self.rate = rate
        self.state_path = state_path
        self.confirmations = confirmations
        self.overpay = overpay
        self.watcher = ChainWatcher(wallet)
        self.lock = threading.Lock()
        self.printed = len(engine.events)
        self.last_send_height = -1
        self.height = wallet.height()
        self.balance = 0
        # Notes mined before the till first started are not sales of this till (and are never replayed).
        self.start_height = start_height or self.height
        self.ai_log: list[dict] = []
        self.stamp_key: stamps.PrivateKey | None = None

    def enable_stamps(self, key: "stamps.PrivateKey") -> None:
        self.stamp_key = key
        self.engine.signer = lambda blinded: stamps.sign_blinded(key, blinded)
        self.engine.verifier = lambda tokens, sig: stamps.verify_aggregate(
            key.pub, [stamps.b64d(t) for t in tokens], sig)

    # ------------------------------------------------------------- cashier actions

    def address_for(self, no: int) -> str:
        return self.wallet.address(no)

    def parse(self, text: str) -> dict:
        try:
            return ai.parse_order(text, self.menu, self.overpay)
        except ai.OverpayError as exc:  # AI down or out of credits: never block the queue
            res = ai.parse_order(text, self.menu, None)
            res["parsed_by"] += f" (Overpay error: {exc})"
            return res

    def new_invoice(self, cart_lines: list[dict], text: str = "", parsed_by: str = "cashier", cost: float = 0.0):
        cart = self.menu.cart(cart_lines)
        with self.lock:
            inv = self.engine.create_invoice(self.address_for, cart, self.rate, self.wallet.height(),
                                             order_text=text, parsed_by=parsed_by, ai_cost_cents=cost)
            self._flush()
        return inv

    def refund(self, no: int, sku: str | None, reason: str):
        with self.lock:
            r = self.engine.refund_items(no, sku, reason, self.wallet.height())
            self._flush()
        return r

    # ------------------------------------------------------------- loop

    def step(self) -> None:
        tip = self.wallet.height()
        confirmed = tip - (self.confirmations - 1)
        by_address = {inv.address: no for no, inv in self.engine.invoices.items()}
        with self.lock:
            for n in self.watcher.notes(self.confirmations):
                if n["height"] > confirmed or n["height"] < self.start_height:
                    continue  # not final yet / mined before this till started
                no = by_address.get(n["address"])
                if no is None:
                    continue  # the café's main address (float, top-ups): not a sale
                self.engine.process_note(no, n["txid"], n["outindex"], n["zat"], n["height"], n["memo"])
            self.engine.tick(confirmed)
            pending = self.engine.pending_refunds()
            # One till transaction per block, so the wallet never races itself for the same notes.
            if pending and tip > self.last_send_height:
                self._send(pending)
            self.height = tip
            self.balance = self.wallet.balance_zat(self.confirmations)
            self._flush()

    def _send(self, pending) -> None:
        batch, used = [], set()
        for r in pending:  # zcashd refuses two outputs to the same address in one tx
            out = self.engine.refund_output(r)
            if out[0] not in used:
                batch.append((r, out))
                used.add(out[0])
        try:
            txid = self.wallet.send([o for _, o in batch])
        except RPCError as exc:
            say(f"refund send failed, will retry next block: {exc}")
            return
        self.last_send_height = self.wallet.height()
        for r, _ in batch:
            self.engine.mark_sent(r.id, txid, self.last_send_height)

    def _flush(self) -> None:
        d = self.engine.to_dict()
        d["start_height"] = self.start_height
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1))
        os.replace(tmp, self.state_path)
        for ev in self.engine.events[self.printed:]:
            say(f"block {ev['height']:>4} {ev['kind']:>8}: {ev['text']}")
        self.printed = len(self.engine.events)

    # ------------------------------------------------------------- views

    def summary(self) -> dict:
        """Aggregate numbers only: safe to show on screen or send to the AI."""
        invs = list(self.engine.invoices.values())
        paid = [i for i in invs if i.status in ("paid", "refunded")]
        items: dict[str, int] = {}
        for i in paid:
            for line in i.cart:
                items[line["name"]] = items.get(line["name"], 0) + line["qty"]
        refunds = [r for r in self.engine.refunds.values() if r.status == "sent" and not r.memo]
        return {
            "orders_paid": len(paid),
            "revenue_kzt": sum(i.total_kzt - i.discount_kzt for i in paid),
            "received_zat": sum(i.paid_zat for i in invs),
            "refunds": len(refunds),
            "refunded_zat": sum(r.zat for r in refunds),
            "items": items,
            "stamps_issued": sum(1 for i in invs if i.stamp == "sent"),
            "rewards_redeemed": sum(1 for i in invs if i.discount_kzt),
            "ai_cost_cents": round(sum(i.ai_cost_cents for i in invs) + sum(a["cost_cents"] for a in self.ai_log), 2),
        }

    def state(self) -> dict:
        invs = []
        for i in sorted(self.engine.invoices.values(), key=lambda x: -x.no):
            invs.append({
                "no": i.no, "status": i.status, "total_kzt": i.total_kzt, "due_zec": zec(i.due_zat),
                "paid_zec": zec(i.paid_zat), "expires_in": max(0, i.expires_height - self.height),
                "cart": i.cart, "parsed_by": i.parsed_by, "order_text": i.order_text,
                "has_refund_address": bool(i.refund_address),
                "stamp": i.stamp, "discount_kzt": i.discount_kzt,
                "refunds": [{"zec": zec(self.engine.refunds[r].zat), "reason": self.engine.refunds[r].reason,
                             "status": self.engine.refunds[r].status} for r in i.refunds],
            })
        return {"cafe": self.menu.cafe, "height": self.height, "rate_kzt_per_zec": str(self.rate),
                "balance_zec": zec(self.balance), "ai": "overpay" if self.overpay else "offline parser",
                "menu": [{"sku": m.sku, "name": m.name, "price_kzt": m.price_kzt} for m in self.menu.items.values()],
                "invoices": invs, "summary": self.summary(),
                "events": self.engine.events[-30:]}


def make_handler(till: Till):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj).encode())

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path in ("/", "/index.html"):
                return self._send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
            if path == "/api/state":
                return self._json(till.state())
            if path == "/api/stamp-key":  # public: the café prints this on its counter
                if not till.stamp_key:
                    return self._json({"error": "loyalty stamps are off"}, 404)
                c = till.engine.config
                return self._json({**till.stamp_key.pub.to_json(), "stamps_per_reward": c.stamps_per_reward,
                                   "reward_kzt": c.reward_kzt})
            if path.startswith("/api/pay/"):
                no = int(path.rsplit("/", 1)[1])
                inv = till.engine.invoices.get(no)
                if not inv:
                    return self._json({"error": "no such invoice"}, 404)
                return self._json({"no": no, "uri": payment_uri(inv.address, inv.due_zat, no), "status": inv.status,
                                   "due_zec": zec(inv.due_zat), "total_kzt": inv.total_kzt})
            if path.startswith("/api/qr/"):
                no = int(path.rsplit("/", 1)[1].split(".")[0])
                inv = till.engine.invoices.get(no)
                try:
                    import qrcode
                    import qrcode.image.svg
                except ImportError:
                    return self._json({"error": "pip install qrcode for QR codes"}, 404)
                if not inv:
                    return self._json({"error": "no such invoice"}, 404)
                img = qrcode.make(payment_uri(inv.address, inv.due_zat, no), image_factory=qrcode.image.svg.SvgPathImage)
                buf = io.BytesIO()
                img.save(buf)
                return self._send(200, buf.getvalue(), "image/svg+xml")
            return self._json({"error": "not found"}, 404)

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if path == "/api/parse":
                    return self._json(till.parse(str(body["text"])[:300]))
                if path == "/api/invoice":
                    if "text" in body and "cart" not in body:
                        parsed = till.parse(str(body["text"])[:300])
                        body.update(cart=parsed["cart"], parsed_by=parsed["parsed_by"], cost_cents=parsed["cost_cents"])
                    inv = till.new_invoice(body["cart"], body.get("text", ""), body.get("parsed_by", "cashier"),
                                           float(body.get("cost_cents", 0)))
                    return self._json({"no": inv.no, "uri": payment_uri(inv.address, inv.due_zat, inv.no),
                                       "due_zec": zec(inv.due_zat), "total_kzt": inv.total_kzt,
                                       "expires_height": inv.expires_height, "parsed_by": inv.parsed_by})
                if path == "/api/refund":
                    r = till.refund(int(body["no"]), body.get("sku"), str(body.get("reason", "requested"))[:80])
                    return self._json({"refund": r.id, "zec": zec(r.zat), "status": r.status})
                if path == "/api/summary":
                    nums = till.summary()
                    try:
                        res = ai.daily_summary(nums, till.overpay)
                    except ai.OverpayError as exc:
                        res = ai.daily_summary(nums, None)
                        res["by"] += f" (Overpay error: {exc})"
                    till.ai_log.append({"what": "summary", "cost_cents": res["cost_cents"]})
                    return self._json(res)
            except (ValueError, KeyError) as exc:
                return self._json({"error": str(exc)}, 400)
            return self._json({"error": "not found"}, 404)

    return H


def main() -> None:
    ap = argparse.ArgumentParser(description="Kassa till daemon")
    ap.add_argument("--rpc", default=os.environ.get("KASSA_RPC_URL", "http://127.0.0.1:18232"))
    ap.add_argument("--rpc-user", default=os.environ.get("KASSA_RPC_USER", "kassa"))
    ap.add_argument("--rpc-password", default=os.environ.get("KASSA_RPC_PASSWORD", ""))
    ap.add_argument("--account", type=int, default=0)
    ap.add_argument("--rate", type=Decimal, required=True, help="KZT per 1 ZEC, set by the owner (no live feed)")
    ap.add_argument("--menu", type=Path, default=None)
    ap.add_argument("--state", type=Path, default=Path("kassa-state.json"))
    ap.add_argument("--http", default="127.0.0.1:8090")
    ap.add_argument("--confirmations", type=int, default=1)
    ap.add_argument("--quote-blocks", type=int, default=20)
    ap.add_argument("--poll", type=float, default=1.0)
    ap.add_argument("--stamp-key", type=Path, default=None,
                    help="loyalty signing key (created if missing; secret, never commit). Omit to turn loyalty off")
    ap.add_argument("--stamps-per-reward", type=int, default=5)
    ap.add_argument("--reward-kzt", type=int, default=1200)
    args = ap.parse_args()

    if not args.rpc_password:
        ap.error("set --rpc-password or KASSA_RPC_PASSWORD")
    wallet = Wallet(ZcashRPC(args.rpc, args.rpc_user, args.rpc_password), args.account)
    start_height = None
    if args.state.exists():
        saved = json.loads(args.state.read_text())
        engine, start_height = Engine.from_dict(saved), saved.get("start_height")
    else:
        engine = Engine(Config(quote_blocks=args.quote_blocks, stamps_per_reward=args.stamps_per_reward,
                               reward_kzt=args.reward_kzt))
    menu = Menu.load(args.menu) if args.menu else Menu.load()
    till = Till(wallet, engine, menu, args.rate, args.state, args.confirmations, ai.client_from_env(), start_height)
    if args.stamp_key:
        till.enable_stamps(stamps.PrivateKey.load_or_create(args.stamp_key))
        say(f"loyalty stamps on: {engine.config.stamps_per_reward} stamps = {engine.config.reward_kzt} KZT off")
    say(f"café wallet ready at block {till.height}; AI: {'Overpay ' + till.overpay.model if till.overpay else 'offline parser (no OVERPAY_TOKEN)'}")
    host, port = args.http.rsplit(":", 1)
    server = ThreadingHTTPServer((host, int(port)), make_handler(till))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    say(f"cashier screen on http://{host}:{port}")
    while True:
        try:
            till.step()
        except RPCError as exc:
            say(f"rpc error: {exc}")
        time.sleep(args.poll)


if __name__ == "__main__":
    main()
