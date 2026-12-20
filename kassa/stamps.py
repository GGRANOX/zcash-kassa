"""Unlinkable loyalty stamps: RSA blind signatures carried in shielded Zcash memos.

"Buy N drinks, get one free", without a customer account and without the café
learning which purchases belong to the same person:

1. When paying, the customer's wallet picks a random token, blinds it with the
   café's public key and puts the blinded value in the encrypted payment memo.
2. When the order is paid, the till signs the blinded value and sends the
   signature back in an encrypted 0-value memo to the customer's refund address.
3. The wallet unblinds it: now it holds (token, signature). The café has never
   seen this token, so it cannot tell which order produced it.
4. To redeem, the wallet sends one shielded 0-value memo to a new order's
   one-time address with N unused tokens and ONE aggregate signature (the
   product of the N signatures). The till checks it, marks the tokens spent and
   takes the reward off the order.

Scheme: RSA-FDH blind signatures (Chaum), 2048-bit key, full-domain hash built
from SHA-256. Aggregation multiplies same-key RSA-FDH signatures; the verifier
rejects duplicate tokens. Demo-grade code, not audited.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import secrets
from dataclasses import dataclass
from pathlib import Path

TOKEN_BYTES = 16


def b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _i2b(x: int, k: int) -> bytes:
    return x.to_bytes(k, "big")


def _b2i(b: bytes) -> int:
    return int.from_bytes(b, "big")


# ------------------------------------------------------------------ primes

_SMALL = [p for p in range(3, 2000, 2) if all(p % q for q in range(3, int(p ** 0.5) + 1, 2))]


def _probable_prime(n: int, rounds: int = 40) -> bool:
    if n < 2:
        return False
    for p in _SMALL:
        if n % p == 0:
            return n == p
    d, s = n - 1, 0
    while d % 2 == 0:
        d //= 2
        s += 1
    for _ in range(rounds):
        a = secrets.randbelow(n - 3) + 2
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _prime(bits: int, e: int) -> int:
    while True:
        c = secrets.randbits(bits) | (1 << (bits - 1)) | (1 << (bits - 2)) | 1
        if math.gcd(c - 1, e) == 1 and _probable_prime(c):
            return c


# ------------------------------------------------------------------ keys

@dataclass(frozen=True)
class PublicKey:
    n: int
    e: int

    @property
    def k(self) -> int:
        return (self.n.bit_length() + 7) // 8

    def to_json(self) -> dict:
        return {"n": hex(self.n), "e": self.e}

    @classmethod
    def from_json(cls, d: dict) -> "PublicKey":
        return cls(int(d["n"], 16), int(d["e"]))


@dataclass(frozen=True)
class PrivateKey:
    pub: PublicKey
    d: int

    @classmethod
    def generate(cls, bits: int = 2048, e: int = 65537) -> "PrivateKey":
        while True:
            p, q = _prime(bits // 2, e), _prime(bits // 2, e)
            n = p * q
            if p != q and n.bit_length() == bits:
                return cls(PublicKey(n, e), pow(e, -1, math.lcm(p - 1, q - 1)))

    def save(self, path: Path) -> None:
        path.write_text(json.dumps({"n": hex(self.pub.n), "e": self.pub.e, "d": hex(self.d)}))
        path.chmod(0o600)

    @classmethod
    def load(cls, path: Path) -> "PrivateKey":
        d = json.loads(path.read_text())
        return cls(PublicKey(int(d["n"], 16), int(d["e"])), int(d["d"], 16))

    @classmethod
    def load_or_create(cls, path: Path) -> "PrivateKey":
        if path.exists():
            return cls.load(path)
        key = cls.generate()
        key.save(path)
        return key


def fdh(token: bytes, pub: PublicKey) -> int:
    """Full-domain hash of a token into Z_n."""
    out, ctr = b"", 0
    while len(out) < pub.k + 32:
        out += hashlib.sha256(b"KASSA-STAMP-FDH" + ctr.to_bytes(4, "big") + token).digest()
        ctr += 1
    return _b2i(out) % pub.n


# ------------------------------------------------------------------ customer side

def new_token() -> bytes:
    return secrets.token_bytes(TOKEN_BYTES)


def blind(token: bytes, pub: PublicKey) -> tuple[str, int]:
    """Returns (blinded value for the memo, blinding factor to keep secret)."""
    while True:
        r = secrets.randbelow(pub.n - 2) + 2
        if math.gcd(r, pub.n) == 1:
            break
    b = fdh(token, pub) * pow(r, pub.e, pub.n) % pub.n
    return b64e(_i2b(b, pub.k)), r


def unblind(blind_sig: str, r: int, pub: PublicKey) -> int:
    return _b2i(b64d(blind_sig)) * pow(r, -1, pub.n) % pub.n


def aggregate(sigs: list[int], pub: PublicKey) -> str:
    acc = 1
    for s in sigs:
        acc = acc * s % pub.n
    return b64e(_i2b(acc, pub.k))


# ------------------------------------------------------------------ café side

def sign_blinded(key: PrivateKey, blinded: str) -> str:
    b = _b2i(b64d(blinded))
    if not 1 < b < key.pub.n:
        raise ValueError("blinded value out of range")
    return b64e(_i2b(pow(b, key.d, key.pub.n), key.pub.k))


def verify(pub: PublicKey, token: bytes, sig: int) -> bool:
    return pow(sig, pub.e, pub.n) == fdh(token, pub)


def verify_aggregate(pub: PublicKey, tokens: list[bytes], agg_sig: str) -> bool:
    if len(set(tokens)) != len(tokens) or not tokens:
        return False
    try:
        s = _b2i(b64d(agg_sig))
    except ValueError:
        return False
    if not 0 < s < pub.n:
        return False
    expected = 1
    for t in tokens:
        expected = expected * fdh(t, pub) % pub.n
    return pow(s, pub.e, pub.n) == expected
