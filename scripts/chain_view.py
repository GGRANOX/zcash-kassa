"""Show what anyone watching the public chain learns about one café payment.

  python3 scripts/chain_view.py <txid> [--rpc http://127.0.0.1:18272]

Reads the transaction from a node that holds no keys at all.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from kassa.rpc import ZcashRPC  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("txid")
ap.add_argument("--rpc", default="http://127.0.0.1:18272")
args = ap.parse_args()
rpc = ZcashRPC(args.rpc, "kassa", "regtest-only")
for h in range(int(rpc.call("getblockcount")), 0, -1):
    tx = next((t for t in rpc.call("getblock", str(h), 2)["tx"] if t["txid"] == args.txid), None)
    if tx:
        break
else:
    raise SystemExit("transaction not found")
o = tx.get("orchard") or {}
acts = o.get("actions", [])
print(f"tx {tx['txid'][:16]}… in block {h}, as seen by a node with no keys:")
print(f"  transparent inputs/outputs : {len(tx['vin'])} / {len(tx['vout'])}")
print(f"  Sapling spends/outputs     : {len(tx['vShieldedSpend'])} / {len(tx['vShieldedOutput'])}")
print(f"  Orchard actions            : {len(acts)} (each: nullifier, commitment, encrypted note)")
print(f"  value leaving the pool     : {o.get('valueBalanceZat', 0)} zat (= the network fee only)")
if acts:
    a = acts[0]
    print(f"  action 0 nullifier         : {a['nullifier'][:24]}…")
    print(f"  action 0 encrypted note    : {a['encCiphertext'][:24]}… ({len(a['encCiphertext']) // 2} bytes)")
print("  sender, receiver, amount, memo, order number: not visible")
