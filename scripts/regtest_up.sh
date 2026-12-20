#!/usr/bin/env bash
# Start a private Zcash regtest network with five separate zcashd nodes/wallets:
#   miner    (produces blocks, acts as faucet)        RPC 127.0.0.1:18262
#   cafe     (the merchant's till wallet)              RPC 127.0.0.1:18232
#   alice    (customer 1)                              RPC 127.0.0.1:18242
#   bob      (customer 2)                              RPC 127.0.0.1:18252
#   ledger   (accountant: viewing key only, no spend)  RPC 127.0.0.1:18272
# All network upgrades up to NU6.1 are active from block 1, so Orchard works.
# Credentials below are for this throwaway local chain only.
set -euo pipefail
IMAGE=${ZCASHD_IMAGE:-electriccoinco/zcashd:v6.20.0}
ROOT=${KASSA_REGTEST_DIR:-$HOME/.kassa-regtest}
NET=kassa-net
NODES="miner cafe alice bob ledger"

docker network inspect $NET >/dev/null 2>&1 || docker network create $NET >/dev/null

start_node() {
  local name=$1 port=$2
  docker rm -f "kassa-$name" >/dev/null 2>&1 || true
  rm -rf "$ROOT/$name" && mkdir -p "$ROOT/$name"
  cat > "$ROOT/$name/zcash.conf" <<CONF
regtest=1
server=1
rpcuser=kassa
rpcpassword=regtest-only
rpcallowip=0.0.0.0/0
rpcbind=0.0.0.0
rpcport=18232
listen=1
experimentalfeatures=1
i-am-aware-zcashd-will-be-replaced-by-zebrad-and-zallet-in-2025=1
nuparams=5ba81b19:1
nuparams=76b809bb:1
nuparams=2bb40e60:1
nuparams=f5b9230b:1
nuparams=e9ff75a6:1
nuparams=c2d6d0b4:1
nuparams=c8e71055:1
nuparams=4dec4df0:1
CONF
  for peer in $NODES; do
    [ "$peer" != "$name" ] && echo "addnode=kassa-$peer:18344" >> "$ROOT/$name/zcash.conf"
  done
  chown -R 2001:2001 "$ROOT/$name" 2>/dev/null || chmod -R a+rwX "$ROOT/$name"
  docker run -d --restart unless-stopped --name "kassa-$name" --network $NET -p "127.0.0.1:$port:18232" \
    -v "$ROOT/$name:/srv/zcashd/.zcash" --entrypoint zcashd "$IMAGE" -printtoconsole >/dev/null
}

start_node cafe 18232
start_node alice 18242
start_node bob 18252
start_node miner 18262
start_node ledger 18272

for n in $NODES; do
  until docker exec "kassa-$n" zcash-cli getblockcount >/dev/null 2>&1; do sleep 1; done
done
echo "nodes up"
python3 "$(dirname "$0")/bootstrap.py"
