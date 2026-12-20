"""Customer wallet CLI for the demo: pay a ZIP-321 payment request from a zcashd wallet.

  python3 -m kassa.customer --rpc http://127.0.0.1:18242 pay "zcash:uregtest1...?amount=0.0123&message=Order%20%231001"

By default the payment memo carries this wallet's own address
("KASSA1 REFUND <address>") so the café can refund an overpayment or a late
payment privately. Any Zcash wallet can pay the same request; without that
memo, refunds wait until the customer sends their address in a memo
(see `refund-address`).

Loyalty stamps (see kassa/stamps.py): with --stamp-key-url the wallet adds a
blinded token to the payment memo, `stamps` collects and unblinds the café's
signatures from incoming memos, and `redeem` spends them on a new order in a
single shielded memo. Secrets (tokens, blinding factors) stay in --wallet-file.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import urllib.parse
import urllib.request
from decimal import Decimal
from pathlib import Path

from . import stamps as S
from .rpc import Wallet, ZcashRPC, to_zat, zec


class StampBook:
    """Customer-side secrets: pending blinded tokens and collected stamps."""

    def __init__(self, path: Path):
        self.path = path
        self.data = json.loads(path.read_text()) if path.exists() else {"key": None, "pending": {}, "stamps": []}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=1))
        self.path.chmod(0o600)

    @property
    def pub(self) -> S.PublicKey:
        return S.PublicKey.from_json(self.data["key"])

    def request(self, key_info: dict, order_no: int) -> str:
        self.data["key"] = key_info
        token = S.new_token()
        blinded, r = S.blind(token, self.pub)
        self.data["pending"][str(order_no)] = {"token": S.b64e(token), "r": hex(r)}
        self.save()
        return blinded

    def collect(self, memos: list[str]) -> int:
        got = 0
        for memo in memos:
            m = re.match(r"KASSA1 STAMP #(\d+) (\S+)", memo)
            if not m or m.group(1) not in self.data["pending"]:
                continue
            p = self.data["pending"].pop(m.group(1))
            sig = S.unblind(m.group(2), int(p["r"], 16), self.pub)
            if S.verify(self.pub, S.b64d(p["token"]), sig):  # the café can't fake or mark a stamp
                self.data["stamps"].append({"token": p["token"], "sig": hex(sig)})
                got += 1
        self.save()
        return got

    def redeem_memo(self, n: int) -> str:
        if len(self.data["stamps"]) < n:
            raise SystemExit(f"need {n} stamps, have {len(self.data['stamps'])}")
        use, self.data["stamps"] = self.data["stamps"][:n], self.data["stamps"][n:]
        agg = S.aggregate([int(x["sig"], 16) for x in use], self.pub)
        self.save()
        return f"KASSA1 REDEEM {'.'.join(x['token'] for x in use)} {agg}"


def parse_uri(uri: str) -> tuple[str, int, str]:
    if not uri.startswith("zcash:"):
        raise ValueError("not a zcash: payment URI")
    addr, _, query = uri[len("zcash:"):].partition("?")
    q = urllib.parse.parse_qs(query)
    amount = to_zat(Decimal(q["amount"][0])) if "amount" in q else 0
    return addr, amount, q.get("message", [""])[0]


def main() -> None:
    ap = argparse.ArgumentParser(description="Kassa demo customer wallet")
    ap.add_argument("--rpc", required=True)
    ap.add_argument("--rpc-user", default=os.environ.get("KASSA_RPC_USER", "kassa"))
    ap.add_argument("--rpc-password", default=os.environ.get("KASSA_RPC_PASSWORD", ""))
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pay")
    p.add_argument("uri")
    p.add_argument("--amount", type=Decimal, help="pay this many ZEC instead of the requested amount")
    p.add_argument("--no-refund-address", action="store_true", help="pay like a plain wallet, with no memo")
    p.add_argument("--stamp-key-url", default=os.environ.get("KASSA_STAMP_KEY_URL"),
                   help="café's public stamp key (e.g. http://127.0.0.1:8090/api/stamp-key) to ask for a loyalty stamp")
    r = sub.add_parser("refund-address", help="send a 0-value memo with this wallet's refund address")
    r.add_argument("uri")
    sub.add_parser("balance")
    sub.add_parser("stamps", help="collect loyalty stamps from incoming memos")
    d = sub.add_parser("redeem", help="pay for an order with loyalty stamps (one shielded memo)")
    d.add_argument("uri")
    ap.add_argument("--wallet-file", type=Path, default=Path.home() / ".kassa" / "wallet.json")
    args = ap.parse_args()
    if not args.rpc_password:
        ap.error("set --rpc-password or KASSA_RPC_PASSWORD")
    w = Wallet(ZcashRPC(args.rpc, args.rpc_user, args.rpc_password))

    book = StampBook(args.wallet_file)
    if args.cmd == "balance":
        print(f"balance {zec(w.balance_zat())} ZEC, loyalty stamps {len(book.data['stamps'])}")
        return
    if args.cmd == "stamps":
        got = book.collect([n["memo"] for n in w.received(w.address(0))])
        print(f"collected {got} new stamp(s); card now holds {len(book.data['stamps'])} unlinkable stamp(s)")
        return
    addr, amount, message = parse_uri(args.uri)
    order_no = int(re.search(r"#(\d+)", message).group(1)) if re.search(r"#(\d+)", message) else 0
    what = "refund address"
    if args.cmd == "redeem":
        n = book.data["key"]["stamps_per_reward"]
        amount, memo, what = 0, book.redeem_memo(n), f"{n} stamps + 1 aggregate signature"
    elif args.cmd == "refund-address":
        amount, memo = 0, f"KASSA1 REFUND {w.address(0)}"
    else:
        memo = "" if args.no_refund_address else f"KASSA1 REFUND {w.address(0)}"
        if args.amount is not None:
            amount = to_zat(args.amount)
        if memo and args.stamp_key_url:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(args.stamp_key_url, timeout=30) as r:
                key_info = json.loads(r.read())
            memo += f" STAMP {book.request(key_info, order_no)}"
            what = "refund address + blinded stamp request"
        elif not memo:
            what = "none"
    if len(memo.encode()) > 512:
        raise SystemExit(f"memo too long ({len(memo.encode())} bytes)")
    txid = w.send([(addr, amount, memo)])
    print(f"sent {zec(amount)} ZEC for '{message}' (shielded, memo: {what}) txid {txid[:16]}…")


if __name__ == "__main__":
    main()
