"""Local block producer for the regtest demo (not needed on testnet or mainnet).

Mines one block every N seconds on the dedicated miner node. zcashd v6.20 can
abort when a block arrives while its wallet is building an Orchard transaction
(wallet anchor race), so before each block the miner waits until no wallet
node has a z_sendmany operation running.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from kassa.rpc import ZcashRPC  # noqa: E402

interval = float(sys.argv[1]) if len(sys.argv) > 1 else 5
miner = ZcashRPC("http://127.0.0.1:18262", "kassa", "regtest-only")
wallets = [ZcashRPC(f"http://127.0.0.1:{p}", "kassa", "regtest-only") for p in (18232, 18242, 18252)]


def busy():
    for w in wallets:
        try:
            if any(op["status"] in ("queued", "executing") for op in w.call("z_getoperationstatus")):
                return True
        except Exception:
            return True  # node restarting: wait for it
    return False


while True:
    time.sleep(interval)
    quiet = 0
    while quiet < 3:  # three quiet checks in a row
        quiet = 0 if busy() else quiet + 1
        time.sleep(0.15)
    miner.call("generate", 1)
    print(f"[miner {time.strftime('%H:%M:%S')}] block {miner.call('getblockcount')}", flush=True)
