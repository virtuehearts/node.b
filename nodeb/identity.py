"""CETI identity for node.b — stdlib only.

Matches the canonical CETI Python format (ceti-node-dev/hub/identity.py
and desktop-agent node/identity.py, read 2026-12-28):
  identity.dat = raw 32-byte big-endian secp256k1 private key, mode 0600
  node_id      = "hub" + sha256(compressed_pubkey).hexdigest()[:12]
  fingerprint  = "HUB-XXXX-XXXX-XXXX-XXXX" from the same hash
Signatures: ECDSA secp256k1, RFC 6979 deterministic nonce, low-s,
raw r||s hex over sha256(message).

Note: some browser chambers derive a "jn1..." id via RIPEMD160; the
Python node substrate uses the hub form above, and node.b follows the
Python substrate so the same identity.dat works across CETI nodes.

The identity key SIGNS ONLY. It is never a Bitcoin/Lightning wallet.
"""
import hashlib
import hmac
import os
from pathlib import Path

_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_G = (
    0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
    0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8,
)


def _add(a, b):
    if a is None:
        return b
    if b is None:
        return a
    x1, y1 = a
    x2, y2 = b
    if x1 == x2 and (y1 + y2) % _P == 0:
        return None
    if a == b:
        lam = (3 * x1 * x1) * pow(2 * y1, _P - 2, _P) % _P
    else:
        lam = (y2 - y1) * pow((x2 - x1) % _P, _P - 2, _P) % _P
    x3 = (lam * lam - x1 - x2) % _P
    return x3, (lam * (x1 - x3) - y1) % _P


def _jac_double(pt):
    if pt is None:
        return None
    x, y, z = pt
    if y == 0:
        return None
    yy = y * y % _P
    s = 4 * x * yy % _P
    m = 3 * x * x % _P
    nx = (m * m - 2 * s) % _P
    ny = (m * (s - nx) - 8 * yy * yy) % _P
    return nx, ny, 2 * y * z % _P


def _jac_add(a, b):
    if a is None:
        return b
    if b is None:
        return a
    x1, y1, z1 = a
    x2, y2, z2 = b
    z1z1, z2z2 = z1 * z1 % _P, z2 * z2 % _P
    u1, u2 = x1 * z2z2 % _P, x2 * z1z1 % _P
    s1 = y1 * z2 % _P * z2z2 % _P
    s2 = y2 * z1 % _P * z1z1 % _P
    if u1 == u2:
        return _jac_double(a) if s1 == s2 else None
    h = (u2 - u1) % _P
    r = (s2 - s1) % _P
    hh, hhh = h * h % _P, h * h % _P * h % _P
    nx = (r * r - hhh - 2 * u1 * hh) % _P
    ny = (r * (u1 * hh - nx) - s1 * hhh) % _P
    return nx, ny, h * z1 % _P * z2 % _P


def _mul(k, point=_G):
    # Jacobian coordinates: one inversion total, not one per add.
    result, addend = None, (point[0], point[1], 1)
    while k:
        if k & 1:
            result = _jac_add(result, addend)
        addend = _jac_double(addend)
        k >>= 1
    if result is None:
        return None
    x, y, z = result
    zi = pow(z, _P - 2, _P)
    return x * zi * zi % _P, y * zi * zi % _P * zi % _P


def compressed_public_key(private_value):
    if not 1 <= private_value < _N:
        raise ValueError("private key out of range")
    x, y = _mul(private_value)
    return bytes([0x02 | (y & 1)]) + x.to_bytes(32, "big")


def decompress_public_key(pub):
    if len(pub) != 33 or pub[0] not in (2, 3):
        raise ValueError("expected 33-byte compressed public key")
    x = int.from_bytes(pub[1:], "big")
    if x >= _P:
        raise ValueError("public key x out of range")
    y_sq = (pow(x, 3, _P) + 7) % _P
    y = pow(y_sq, (_P + 1) // 4, _P)
    if pow(y, 2, _P) != y_sq:
        raise ValueError("public key not on curve")
    if (y & 1) != (pub[0] & 1):
        y = _P - y
    return x, y


def node_id_for_public_key(pub):
    return "hub" + hashlib.sha256(pub).hexdigest()[:12]


def fingerprint_for_public_key(pub):
    h = hashlib.sha256(pub).hexdigest()
    return "HUB-" + "-".join(h[i:i + 4].upper() for i in range(0, 16, 4))


def _rfc6979_nonce(private_value, digest):
    x = private_value.to_bytes(32, "big")
    h1 = (int.from_bytes(digest, "big") % _N).to_bytes(32, "big")
    v, k = b"\x01" * 32, b"\x00" * 32
    k = hmac.new(k, v + b"\x00" + x + h1, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + h1, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        cand = int.from_bytes(v, "big")
        if 1 <= cand < _N:
            return cand
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


class Identity:
    def __init__(self, private_value):
        if not 1 <= private_value < _N:
            raise ValueError("private key out of range")
        self._priv = private_value
        self.public_key = compressed_public_key(private_value)
        self.node_id = node_id_for_public_key(self.public_key)
        self.fingerprint = fingerprint_for_public_key(self.public_key)

    @classmethod
    def generate(cls):
        while True:
            v = int.from_bytes(os.urandom(32), "big")
            if 1 <= v < _N:
                return cls(v)

    @classmethod
    def load(cls, path):
        raw = Path(path).read_bytes()
        if len(raw) != 32:
            raise ValueError("Invalid identity.dat (expected raw 32 bytes).")
        return cls(int.from_bytes(raw, "big"))

    @classmethod
    def load_or_create(cls, path):
        path = Path(path)
        if not path.exists():
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            ident = cls.generate()
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(ident._priv.to_bytes(32, "big"))
            return ident
        return cls.load(path)

    def public_dict(self):
        return {"node_id": self.node_id, "fingerprint": self.fingerprint,
                "public_key": self.public_key.hex()}

    def sign(self, message: bytes) -> str:
        digest = hashlib.sha256(message).digest()
        z = int.from_bytes(digest, "big")
        k = _rfc6979_nonce(self._priv, digest)
        r = _mul(k)[0] % _N
        s = (pow(k, _N - 2, _N) * (z + r * self._priv)) % _N
        if s > _N // 2:
            s = _N - s
        return (r.to_bytes(32, "big") + s.to_bytes(32, "big")).hex()


def verify(public_key_hex, message: bytes, signature_hex) -> bool:
    try:
        pub = bytes.fromhex(public_key_hex)
        sig = bytes.fromhex(signature_hex)
        if len(sig) != 64:
            return False
        point = decompress_public_key(pub)
    except (ValueError, TypeError):
        return False
    r = int.from_bytes(sig[:32], "big")
    s = int.from_bytes(sig[32:], "big")
    if not (1 <= r < _N and 1 <= s < _N):
        return False
    z = int.from_bytes(hashlib.sha256(message).digest(), "big")
    w = pow(s, _N - 2, _N)
    total = _add(_mul((z * w) % _N), _mul((r * w) % _N, point))
    return total is not None and total[0] % _N == r
