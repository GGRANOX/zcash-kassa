"""Accountant's view: income, refunds, fees and balance from a viewing key alone.

  python3 -m kassa.books --rpc http://127.0.0.1:18272 --ufvk-file cafe.ufvk --from 100 [--till-state kassa-state.json]

The node at --rpc only serves public chain data (`getblock`); it holds no keys.
The Unified Full Viewing Key can decrypt the café's Orchard notes but cannot
spend them. Decryption is done by `kassa-ledger` (Rust, using the Zcash
`orchard` crate), because zcashd cannot import Orchard viewing keys.

With --till-state, the report also reconciles the till's own records against
what the chain shows: every paid order must have its money on chain, and every
refund the till says it sent must appear as an outgoing note.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from pathlib import Path

from .rpc import ZcashRPC, zec

ROOT = Path(__file__).resolve().parent.parent
LEDGER_BIN = os.environ.get("KASSA_LEDGER_BIN", str(ROOT / "ledger/target/release/kassa-ledger"))


def chain_lines(rpc: ZcashRPC, start: int, end: int):
    for h in range(start, end + 1):
        block = rpc.call("getblock", str(h), 2)
        for tx in block["tx"]:
            yield json.dumps({"height": h, "txid": tx["txid"], "hex": tx["hex"]})


def scan(rpc: ZcashRPC, ufvk_file: Path, start: int, end: int, network: str = "regtest") -> list[dict]:
    payload = "\n".join(chain_lines(rpc, start, end)) + "\n"
    res = subprocess.run([LEDGER_BIN, "--network", network, "--ufvk-file", str(ufvk_file)],
                         input=payload, capture_output=True, text=True, check=True)
    return [json.loads(line) for line in res.stdout.splitlines() if line.strip()]


def build_report(events: list[dict], first_invoice: int = 1001) -> dict:
    sales: dict[int, dict] = {}
    other_in = 0
    refunds = []
    stamps = []
    spent = change = outs = received = 0
    spend_txs: set[str] = set()
    tx_out: dict[str, int] = {}
    tx_change: dict[str, int] = {}
    tx_spent: dict[str, int] = {}
    for e in events:
        if e["kind"] == "in":
            received += e["zat"]
            di = e.get("diversifier_index") or 0
            if di >= first_invoice:
                s = sales.setdefault(di, {"invoice": di, "received_zat": 0, "payments": 0})
                s["received_zat"] += e["zat"]
                s["payments"] += 1
            else:
                other_in += e["zat"]
        elif e["kind"] == "change":
            change += e["zat"]
            tx_change[e["txid"]] = tx_change.get(e["txid"], 0) + e["zat"]
        elif e["kind"] == "out":
            outs += e["zat"]
            tx_out[e["txid"]] = tx_out.get(e["txid"], 0) + e["zat"]
            m = re.search(r"#(\d+)", e.get("memo", ""))
            if e.get("memo", "").startswith("KASSA1 STAMP"):
                stamps.append(int(m.group(1)) if m else None)  # 0-value loyalty receipt
                continue
            refunds.append({"invoice": int(m.group(1)) if m else None, "zat": e["zat"], "height": e["height"],
                            "memo": e.get("memo", "")})
        elif e["kind"] == "spend":
            spent += e["zat"]
            spend_txs.add(e["txid"])
            tx_spent[e["txid"]] = tx_spent.get(e["txid"], 0) + e["zat"]
    fees = sum(tx_spent[t] - tx_out.get(t, 0) - tx_change.get(t, 0) for t in spend_txs)
    return {
        "sales": [sales[k] for k in sorted(sales)],
        "sales_received_zat": sum(s["received_zat"] for s in sales.values()),
        "other_received_zat": other_in,
        "refunds": refunds,
        "refunds_zat": sum(r["zat"] for r in refunds),
        "stamps_sent": sorted(s for s in stamps if s is not None),
        "fees_zat": fees,
        "balance_zat": received + change - spent,
    }


def reconcile(report: dict, till_state: dict) -> list[str]:
    problems = []
    chain = {s["invoice"]: s["received_zat"] for s in report["sales"]}
    for no, inv in till_state["invoices"].items():
        no = int(no)
        got = chain.get(no, 0)
        if got != inv["paid_zat"] + sum(p["zat"] for p in inv["payments"] if p["kind"] in ("late", "extra")):
            problems.append(f"#{no}: till counted {inv['paid_zat']} zat, chain shows {got} zat")
        if inv["status"] in ("paid", "refunded") and got < inv["due_zat"]:
            problems.append(f"#{no}: marked paid but only {got} of {inv['due_zat']} zat on chain")
    sent = [r for r in till_state["refunds"].values() if r["status"] == "sent" and not r.get("memo")]
    till_stamps = sorted(r["invoice"] for r in till_state["refunds"].values() if r["status"] == "sent" and r.get("memo"))
    if till_stamps != report.get("stamps_sent", []):
        problems.append(f"loyalty stamps differ: till {till_stamps} vs chain {report.get('stamps_sent')}")
    chain_refunds = sorted((r["invoice"], r["zat"]) for r in report["refunds"])
    till_refunds = sorted((r["invoice"], r["zat"]) for r in sent)
    if chain_refunds != till_refunds:
        problems.append(f"refunds differ: till {till_refunds} vs chain {chain_refunds}")
    return problems


def render(report: dict, problems: list[str] | None, start: int, end: int) -> str:
    lines = [f"Café books from viewing key only (blocks {start}..{end})", ""]
    lines.append("Sales by invoice (diversified address = invoice number):")
    for s in report["sales"]:
        lines.append(f"  #{s['invoice']}  {zec(s['received_zat'])} ZEC in {s['payments']} payment(s)")
    lines.append(f"Other income (main address, e.g. float): {zec(report['other_received_zat'])} ZEC")
    lines.append("Refunds sent (recovered with the outgoing viewing key):")
    for r in report["refunds"]:
        lines.append(f"  #{r['invoice']}  {zec(r['zat'])} ZEC  ({r['memo']})")
    if report.get("stamps_sent"):
        lines.append("Loyalty stamps sent (0-value encrypted memos): " + ", ".join(f"#{n}" for n in report["stamps_sent"]))
    lines += [
        f"Total sales received : {zec(report['sales_received_zat'])} ZEC",
        f"Total refunds        : {zec(report['refunds_zat'])} ZEC",
        f"Network fees paid    : {zec(report['fees_zat'])} ZEC",
        f"Balance (unspent)    : {zec(report['balance_zat'])} ZEC",
    ]
    if problems is not None:
        lines.append("")
        lines.append("Reconciliation with the till: " + ("OK, every order and refund matches the chain"
                                                          if not problems else f"{len(problems)} problem(s)"))
        lines += [f"  ! {p}" for p in problems]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Viewing-key books for the café")
    ap.add_argument("--rpc", default=os.environ.get("KASSA_BOOKS_RPC", "http://127.0.0.1:18272"))
    ap.add_argument("--rpc-user", default=os.environ.get("KASSA_RPC_USER", "kassa"))
    ap.add_argument("--rpc-password", default=os.environ.get("KASSA_RPC_PASSWORD", ""))
    ap.add_argument("--ufvk-file", type=Path, required=True)
    ap.add_argument("--network", default="regtest", choices=["regtest", "testnet", "mainnet"])
    ap.add_argument("--from", dest="start", type=int, default=1, help="wallet birthday height")
    ap.add_argument("--to", dest="end", type=int, default=None)
    ap.add_argument("--till-state", type=Path)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    rpc = ZcashRPC(args.rpc, args.rpc_user, args.rpc_password)
    end = args.end or int(rpc.call("getblockcount"))
    report = build_report(scan(rpc, args.ufvk_file, args.start, end, args.network))
    problems = reconcile(report, json.loads(args.till_state.read_text())) if args.till_state else None
    if args.json:
        print(json.dumps({"report": report, "problems": problems}, indent=1))
    else:
        print(render(report, problems, args.start, end))


if __name__ == "__main__":
    main()
