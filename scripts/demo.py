"""End-to-end demo on the local regtest chain: six orders, every payment case, refunds, books.

  bash scripts/regtest_up.sh          # once
  python3 scripts/demo.py             # writes demo-out/demo-log.jsonl, demo-out/state-*.json

Everything here is real: real zcashd wallets, real shielded transactions.
Only the block interval is short (3 s) because regtest has no real miners.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(os.environ.get("DEMO_OUT", ROOT / "demo-out"))
OUT.mkdir(exist_ok=True)
LOG = open(OUT / "demo-log.jsonl", "w")
T0 = time.time()
ENV = {**os.environ, "KASSA_RPC_PASSWORD": "regtest-only", "PYTHONUNBUFFERED": "1"}
ENV.pop("OVERPAY_TOKEN", None) if os.environ.get("DEMO_OFFLINE") else None
TILL = "http://127.0.0.1:8090"
UI = os.environ.get("DEMO_UI")  # set to drive the real cashier screen through scripts/video/recorder.mjs
RECORDER = "http://127.0.0.1:8099"
http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
lock = threading.Lock()


def record(pane: str, text: str, **extra) -> None:
    with lock:
        LOG.write(json.dumps({"t": round(time.time() - T0, 2), "pane": pane, "text": text, **extra}) + "\n")
        LOG.flush()
        print(f"{time.time() - T0:7.1f} [{pane}] {text}", flush=True)


def pump(proc, pane):
    for line in proc.stdout:
        record(pane, line.rstrip())


def start(args, pane):
    p = subprocess.Popen(args, cwd=ROOT, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    threading.Thread(target=pump, args=(p, pane), daemon=True).start()
    return p


def api(path, body=None):
    req = urllib.request.Request(TILL + path, data=json.dumps(body).encode() if body is not None else None)
    with http.open(req, timeout=120) as r:
        return json.loads(r.read())


def customer(name, *args):
    port = {"alice": 18242, "bob": 18252}[name]
    if name == "alice" and args[0] == "pay":  # Alice collects loyalty stamps, Bob doesn't bother
        args = (*args, "--stamp-key-url", f"{TILL}/api/stamp-key")
    wallet_file = OUT / "players" / f"{name}.json"  # customer-side secrets (blinding factors, stamps)
    cmd = [sys.executable, "-m", "kassa.customer", "--rpc", f"http://127.0.0.1:{port}",
           "--wallet-file", str(wallet_file), *args]
    shown = " ".join(a if not a.startswith("zcash:") else a[:22] + "…" + a[a.index("?"):] for a in args)
    shown = shown.replace(f"{TILL}/api/stamp-key", "<café stamp key>")
    record(name, f"$ kassa.customer {shown}", kind="cmd")
    res = subprocess.run(cmd, cwd=ROOT, env=ENV, capture_output=True, text=True)
    for line in (res.stdout + res.stderr).splitlines():
        record(name, line)
    return res


def wait_for(no, status, timeout=180, check=None):
    t = time.time()
    while time.time() - t < timeout:
        inv = next(i for i in api("/api/state")["invoices"] if i["no"] == no)
        if inv["status"] == status and (check is None or check(inv)):
            return inv
        time.sleep(1)
    raise SystemExit(f"invoice #{no} never reached {status}")


def refunds_sent(n):
    return lambda inv: sum(r["status"] == "sent" for r in inv["refunds"]) >= n


def snapshot(tag):
    s = api("/api/state")
    (OUT / f"state-{tag}.json").write_text(json.dumps(s, indent=1))
    record("scene", tag, kind="snapshot", state=s)


def ui(path, body):
    req = urllib.request.Request(RECORDER + path, data=json.dumps(body).encode())
    with http.open(req, timeout=120) as r:
        return json.loads(r.read())


def order(text):
    record("cashier", f'order typed: "{text}"', kind="cmd")
    if UI:
        st = ui("/order", {"text": text})
        p = api(f"/api/pay/{st['no']}")
        inv = {"no": st["no"], "uri": p["uri"], "total_kzt": st["total_kzt"], "due_zec": st["due_zec"],
               "parsed_by": st["parsed_by"], "expires_height": api("/api/state")["height"] + st["expires_in"]}
    else:
        inv = api("/api/invoice", {"text": text})
    record("cashier", f"invoice #{inv['no']}: {inv['total_kzt']} KZT = {inv['due_zec']} ZEC "
                      f"(read by {inv['parsed_by']}), valid until block {inv['expires_height']}")
    return inv


def scene(title):
    record("scene", title, kind="title")


def main():
    state = OUT / "kassa-state.json"
    state.unlink(missing_ok=True)
    (OUT / "kassa-stamps.key").unlink(missing_ok=True)
    for f in (OUT / "players").glob("*.json") if (OUT / "players").exists() else []:
        f.unlink()
    for who in ("alice", "bob"):
        customer(who, "balance")
    miner = start([sys.executable, "scripts/miner.py", "3"], "miner")
    till = start([sys.executable, "-m", "kassa.till", "--rpc", "http://127.0.0.1:18232", "--rate", "250000",
                  "--quote-blocks", "8", "--state", str(state),
                  "--stamp-key", str(OUT / "kassa-stamps.key"), "--stamps-per-reward", "2"], "till")
    for _ in range(60):
        try:
            api("/api/state")
            break
        except OSError:
            time.sleep(0.5)
    rec = None
    if UI:
        rec = subprocess.Popen(["node", str(ROOT / "scripts/video/recorder.mjs")], cwd=ROOT,
                               env={**ENV, "DEMO_T0": str(T0), "FRAMES": str(OUT / "frames"),
                                    "NODE_PATH": os.environ.get("NODE_PATH", "")},
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        assert "ready" in rec.stdout.readline()
        threading.Thread(target=pump, args=(rec, "recorder"), daemon=True).start()
    try:
        scene("1. Exact payment: Alice orders in Russian")
        inv = order("два латте и круассан")
        customer("alice", "pay", inv["uri"])
        wait_for(inv["no"], "paid")
        snapshot("1-paid")

        scene("2. Partial payment, then the rest")
        inv2 = order("3 americano and a croissant")
        customer("bob", "pay", inv2["uri"], "--amount", "0.006")
        wait_for(inv2["no"], "partial")
        snapshot("2-partial")
        due = float(inv2["due_zec"])
        customer("bob", "pay", inv2["uri"], "--amount", f"{due - 0.006:.8f}")
        wait_for(inv2["no"], "paid")
        snapshot("2-paid")

        scene("3. Overpayment: the change goes back, shielded")
        inv3 = order("екі шай, бір самса")
        customer("alice", "pay", inv3["uri"], "--amount", f"{float(inv3['due_zec']) + 0.005:.8f}")
        wait_for(inv3["no"], "paid", check=refunds_sent(1))
        snapshot("3-refunded-excess")

        scene("4. Paid too late: the quote expired, full refund")
        inv4 = order("латте")
        wait_for(inv4["no"], "expired")
        customer("bob", "pay", inv4["uri"])
        wait_for(inv4["no"], "expired", check=refunds_sent(1))
        snapshot("4-late-refunded")

        scene("5. A plain wallet with no memo overpays: refund waits for an address")
        inv5 = order("капучино")
        customer("bob", "pay", inv5["uri"], "--amount", f"{float(inv5['due_zec']) + 0.003:.8f}", "--no-refund-address")
        wait_for(inv5["no"], "paid", check=lambda i: any(r["status"] == "held" for r in i["refunds"]))
        snapshot("5-held")
        customer("bob", "refund-address", inv5["uri"])
        wait_for(inv5["no"], "paid", check=refunds_sent(1))
        snapshot("5-released")

        scene("6. Staff refund: the croissant in order #1001 was stale")
        record("cashier", "refund croissant on #1001 (reason: stale croissant)", kind="cmd")
        if UI:
            ui("/refund", {"no": inv["no"], "sku": "croissant", "reason": "stale croissant"})
        else:
            r = api("/api/refund", {"no": inv["no"], "sku": "croissant", "reason": "stale croissant"})
            record("cashier", f"refund {r['zec']} ZEC {r['status']}")
        wait_for(inv["no"], "paid", check=refunds_sent(1))
        snapshot("6-staff-refund")

        scene("7. Loyalty: two stamps buy Alice a free latte, and the café can't tell which visits they came from")
        customer("alice", "stamps")
        inv7 = order("латте")
        customer("alice", "redeem", inv7["uri"])
        wait_for(inv7["no"], "paid")
        snapshot("7-free-latte")

        scene("8. End of day")
        if UI:
            record("cashier", "owner summary: " + ui("/summary", {})["text"])
        else:
            s = api("/api/summary", {})
            record("cashier", f"owner summary ({s['by']}): {s['text']}")
        for who in ("alice", "bob"):
            customer(who, "balance")
        time.sleep(4)  # let the last refund get one more block
        snapshot("8-end")

        scene("9. What the public chain shows")
        txid = json.loads(state.read_text())["invoices"][str(inv["no"])]["payments"][0]["txid"]
        record("chain", f"$ python3 scripts/chain_view.py {txid[:16]}…   (node with no keys)", kind="cmd")
        res = subprocess.run([sys.executable, "scripts/chain_view.py", txid], cwd=ROOT, env=ENV,
                             capture_output=True, text=True)
        for line in (res.stdout + res.stderr).splitlines():
            record("chain", line)
        (OUT / "chain-view.txt").write_text(res.stdout)
    finally:
        if rec:
            try:
                ui("/quit", {})
            except OSError:
                pass
        till.terminate()
        miner.terminate()
        time.sleep(1)

    scene("10. The accountant: viewing key only, separate node, no spending power")
    rpc_cafe = ["docker", "exec", "kassa-cafe", "zcash-cli"]
    ua = json.loads(subprocess.check_output(rpc_cafe + ["z_getaddressforaccount", "0", '["orchard"]', "0"]))["address"]
    ufvk = subprocess.check_output(rpc_cafe + ["z_exportviewingkey", ua], text=True).strip()
    key_file = OUT / "cafe.ufvk"  # regtest throwaway key; never commit a real one
    key_file.write_text(ufvk)
    record("books", f"$ zcash-cli z_exportviewingkey <café address>  ->  {ufvk[:18]}… (view only)", kind="cmd")
    start_h = json.loads(state.read_text())["start_height"]
    cmd = [sys.executable, "-m", "kassa.books", "--rpc", "http://127.0.0.1:18272", "--ufvk-file", str(key_file),
           "--from", str(start_h), "--till-state", str(state)]
    record("books", f"$ kassa.books --rpc <ledger node> --ufvk-file cafe.ufvk --from {start_h} --till-state kassa-state.json",
           kind="cmd")
    res = subprocess.run(cmd, cwd=ROOT, env=ENV, capture_output=True, text=True)
    for line in (res.stdout + res.stderr).splitlines():
        record("books", line)
    (OUT / "books.txt").write_text(res.stdout)
    key_file.unlink()
    record("scene", "done", kind="title")


if __name__ == "__main__":
    main()
