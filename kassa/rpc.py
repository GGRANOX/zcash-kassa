"""Minimal zcashd-compatible JSON-RPC client and wallet helpers.

Adapted from the author's own Zcash Arena project (same weekend, MIT).
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from decimal import Decimal

ZAT = 100_000_000


class RPCError(RuntimeError):
    pass


def to_zat(value) -> int:
    return int((Decimal(str(value)) * ZAT).to_integral_value())


def zec(zat: int) -> str:
    return f"{Decimal(zat) / ZAT:.8f}"


class ZcashRPC:
    def __init__(self, url: str, user: str, password: str, timeout: float = 60):
        self.url = url
        self.auth = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.timeout = timeout
        # Local RPC must never go through an HTTP proxy.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method: str, *params, retries: int = 30):
        """JSON-RPC call; waits for the node to come back if it is restarting."""
        for attempt in range(retries):
            try:
                return self._call(method, *params)
            except (ConnectionError, urllib.error.URLError) as exc:
                if isinstance(exc, urllib.error.HTTPError) or attempt == retries - 1:
                    raise
                time.sleep(2)

    def _call(self, method: str, *params):
        body = json.dumps({"jsonrpc": "1.0", "id": "kassa", "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(
            self.url, data=body, headers={"Authorization": f"Basic {self.auth}", "Content-Type": "text/plain"}
        )
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read(), parse_float=Decimal)
        except urllib.error.HTTPError as exc:  # zcashd returns 500 with a JSON error body
            raw = exc.read()
            try:
                data = json.loads(raw, parse_float=Decimal)
            except ValueError:
                raise RPCError(f"{method}: HTTP {exc.code}") from exc
        if data.get("error"):
            raise RPCError(f"{method}: {data['error'].get('message')}")
        return data["result"]


def memo_text(hex_memo: str) -> str:
    """Decode a 512-byte memo field to text ('' for empty / non-text memos)."""
    if not hex_memo:
        return ""
    raw = bytes.fromhex(hex_memo)
    if raw[:1] == b"\xf6":  # "no memo" marker
        return ""
    raw = raw.rstrip(b"\x00")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return ""


class Wallet:
    """One account on a zcashd wallet node; Orchard-only unified addresses."""

    def __init__(self, rpc: ZcashRPC, account: int = 0):
        self.rpc = rpc
        self.account = account

    def address(self, diversifier_index: int = 0) -> str:
        res = self.rpc.call("z_getaddressforaccount", self.account, ["orchard"], diversifier_index)
        return res["address"]

    def height(self) -> int:
        return int(self.rpc.call("getblockcount"))

    def received(self, address: str, minconf: int = 1) -> list[dict]:
        """Shielded outputs received by one address (spent ones included), oldest first."""
        out = []
        for r in self.rpc.call("z_listreceivedbyaddress", address, minconf):
            if r.get("change"):
                continue
            out.append(
                {
                    "txid": r["txid"],
                    "outindex": int(r.get("outindex", 0)),
                    "zat": int(r.get("amountZat", to_zat(r["amount"]))),
                    "memo": memo_text(r.get("memo", "")),
                    "height": int(r["blockheight"]),
                }
            )
        out.sort(key=lambda n: (n["height"], n["txid"], n["outindex"]))
        return out

    def balance_zat(self, minconf: int = 1) -> int:
        rows = self.rpc.call("z_getbalanceforaccount", self.account, minconf)
        return to_zat(Decimal(rows.get("pools", {}).get("orchard", {}).get("valueZat", 0)) / ZAT)

    def send(self, outputs: list[tuple[str, int, str]], wait: float = 180) -> str:
        """Send shielded outputs [(address, zatoshis, memo_text)] from this account; returns txid."""
        amounts = []
        for addr, z, memo in outputs:
            o = {"address": addr, "amount": float(Decimal(z) / ZAT)}
            if memo:
                o["memo"] = memo.encode().hex()
            amounts.append(o)
        # FullPrivacy: Orchard -> Orchard only; amounts, memos and parties stay encrypted on chain.
        source = self.address(0)
        opid = self.rpc.call("z_sendmany", source, amounts, 1, None, "FullPrivacy")
        deadline = time.time() + wait
        while time.time() < deadline:
            res = self.rpc.call("z_getoperationresult", [opid])
            if res:
                r = res[0]
                if r["status"] == "success":
                    return r["result"]["txid"]
                raise RPCError(f"z_sendmany failed: {r.get('error', {}).get('message')}")
            time.sleep(0.5)
        raise RPCError("z_sendmany timed out")
