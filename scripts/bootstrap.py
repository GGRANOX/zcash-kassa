"""Create one Orchard account per wallet and fund the café float and both customers with regtest coins."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kassa.rpc import Wallet, ZcashRPC, zec  # noqa: E402

NODES = {"miner": 18262, "cafe": 18232, "alice": 18242, "bob": 18252, "ledger": 18272}
rpc = {n: ZcashRPC(f"http://127.0.0.1:{p}", "kassa", "regtest-only") for n, p in NODES.items()}

for n in ("miner", "cafe", "alice", "bob"):
    if not rpc[n].call("z_listaccounts"):
        rpc[n].call("z_getnewaccount")
wallets = {n: Wallet(rpc[n], 0) for n in ("miner", "cafe", "alice", "bob")}

for _ in range(60):  # wait for peers so blocks propagate
    if all(len(r.call("getpeerinfo")) >= 4 for r in rpc.values()):
        break
    time.sleep(1)

miner = rpc["miner"]
miner.call("generate", 110)
op = miner.call("z_shieldcoinbase", "*", wallets["miner"].address(), None, 100, None, "AllowLinkingAccountAddresses")
while True:
    res = miner.call("z_getoperationresult", [op["opid"]])
    if res:
        assert res[0]["status"] == "success", res
        break
    time.sleep(0.5)
miner.call("generate", 1)
time.sleep(2)
# The café gets a small float (for refund fees); each customer gets 2 TAZ. Orchard to Orchard.
wallets["miner"].send([(wallets["cafe"].address(), 10_000_000, "faucet: cafe float"),
                       (wallets["alice"].address(), 200_000_000, "faucet: welcome alice"),
                       (wallets["bob"].address(), 200_000_000, "faucet: welcome bob")])
miner.call("generate", 1)
time.sleep(3)
for n, w in wallets.items():
    print(f"{n:6} {w.address()[:24]}…  balance {zec(w.balance_zat())} TAZ, height {w.height()}")
