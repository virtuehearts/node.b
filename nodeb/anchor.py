"""Offline check: python anchor.py BUNDLE.json INDEPENDENT_SIGNET_TXID.

Copy this file alone to verify inclusion. The caller independently checks
the txid and confirmations on public signet. No RPC or board access here.
"""
import argparse
import hashlib
import io
import json
import re
from pathlib import Path

TAGS = {"signet": b"node.b/signet/1:", "regtest": b"node.b/regtest/1:"}


def digest(value):
    return hashlib.sha256(value).digest()


def hash32(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("expected a lowercase 32-byte hash")
    return bytes.fromhex(value)


def leaf(receipt, *, network="signet"):
    if network not in TAGS:
        raise ValueError("unsupported anchor network")
    proof = receipt["payment_proof"]
    if (receipt["outcome"] != "SETTLED" or proof["network"] != network
            or proof["rail"] != "LIGHTNING" or receipt.get("anchored") is not False
            or type(receipt["amount_sats"]) is not int or receipt["amount_sats"] <= 0):
        raise ValueError("expected a settled receipt on the selected network")
    hash32(receipt["receipt_id"])
    if digest(hash32(proof["preimage"])) != hash32(proof["payment_hash"]):
        raise ValueError("receipt payment hash mismatch")
    data = json.dumps(receipt, ensure_ascii=False, allow_nan=False,
                      sort_keys=True, separators=(",", ":")).encode()
    return digest(TAGS[network] + data).hex()


def batch(receipts, *, network="signet"):
    from .trust import merkle_proof, merkle_root
    ids = [r["receipt_id"] for r in receipts]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("need nonempty batch with distinct receipt IDs")
    leaves = [leaf(r, network=network) for r in receipts]
    return (TAGS[network] + bytes.fromhex(merkle_root(leaves))).hex(), [
        {"receipt": r, "proof": merkle_proof(leaves, i)}
        for i, r in enumerate(receipts)]


def transaction(raw_hex):
    """Return txid and actual output scripts, excluding SegWit witness from txid."""
    if not isinstance(raw_hex, str) or len(raw_hex) > 8_000_000:
        raise ValueError("invalid transaction size")
    raw = bytes.fromhex(raw_hex)
    stream = io.BytesIO(raw)

    def take(n):
        if n > len(raw):
            raise ValueError("invalid size")
        data = stream.read(n)
        if len(data) != n:
            raise ValueError("truncated transaction")
        return data

    def count():
        marker = take(1)[0]
        if marker < 253:
            return marker
        size = {253: 2, 254: 4, 255: 8}[marker]
        value = int.from_bytes(take(size), "little")
        if value < {2: 253, 4: 65536, 8: 2**32}[size] or value > len(raw):
            raise ValueError("invalid compact size")
        return value

    version = take(4)
    witness = raw[4:6] == b"\x00\x01"
    if witness:
        take(2)
    start = stream.tell()
    inputs = count()
    if not inputs:
        raise ValueError("missing input")
    for _ in range(inputs):
        take(36)
        take(count())
        take(4)
    outputs = []
    for _ in range(count()):
        value = int.from_bytes(take(8), "little")
        outputs.append((value, take(count())))
    end = stream.tell()
    if witness:
        for _ in range(inputs):
            for _ in range(count()):
                take(count())
    locktime = take(4)
    if stream.read(1) or not outputs:
        raise ValueError("invalid transaction")
    txid = digest(digest(version + raw[start:end] + locktime))[::-1].hex()
    return txid, outputs


def verify(bundle, expected_txid, *, network="signet"):
    try:
        hash32(expected_txid)
        current = hash32(leaf(bundle["receipt"], network=network))
        path = bundle["proof"]
        if not isinstance(path, list) or len(path) > 64:
            return False
        for item in path:
            sibling = hash32(item["hash"])
            if type(item["left"]) is not bool:
                return False
            current = digest(sibling + current if item["left"] else current + sibling)
        payload = TAGS[network] + current
        script = bytes([0x6a, len(payload)]) + payload
        txid, outputs = transaction(bundle["raw_tx"])
        return txid == expected_txid and (0, script) in outputs
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("txid")
    args = parser.parse_args()
    try:
        ok = verify(json.loads(args.bundle.read_bytes()), args.txid)
    except (OSError, ValueError, RecursionError):
        ok = False
    if not ok:
        parser.exit(1, "Invalid receipt, path or transaction.\n")
    print("Receipt included in supplied txid. Check signet confirmation independently.")
