"""Signed, hash-chained envelopes — the only thing that moves on node.b."""
import hashlib
import json
import secrets
import time

from .identity import node_id_for_public_key, verify

TYPES = {
    "JOB_POST", "BID", "COUNTER", "ACCEPT", "ESCROW_FUNDED", "DELIVER",
    "ACCEPT_DELIVERY", "DISPUTE", "RELEASE", "REFUND", "RATE",
    "CAPABILITY_CARD",
    "WALLET_BIND", "WALLET_REVOKE", "BOARD_POST",
}


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      allow_nan=False, ensure_ascii=False).encode()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class EnvelopeError(ValueError):
    pass


def make_envelope(identity, type_, job_id, payload, prev_hash="",
                  ts=None, nonce=None):
    if type_ not in TYPES:
        raise EnvelopeError(f"unknown envelope type {type_!r}")
    env = {
        "v": 1,
        "type": type_,
        "job_id": job_id,
        "sender": identity.node_id,
        "public_key": identity.public_key.hex(),
        "ts": int(time.time()) if ts is None else int(ts),
        "prev_hash": prev_hash or "",
        "nonce": nonce or secrets.token_hex(16),
        "payload": payload,
    }
    env["hash"] = sha256_hex(canonical(env))
    env["sig"] = identity.sign(bytes.fromhex(env["hash"]))
    return env


def verify_envelope(env) -> bool:
    """Signature, hash, and sender<->pubkey binding. Board-safe check."""
    try:
        fields = {"v", "type", "job_id", "sender", "public_key", "ts",
                  "prev_hash", "nonce", "payload", "hash", "sig"}
        if not isinstance(env, dict) or set(env) != fields:
            return False
        if (type(env["ts"]) is not int or type(env["v"]) is not int or
                not isinstance(env["payload"], dict) or
                any(not isinstance(env[k], str) or len(env[k]) > 256
                    for k in fields - {"v", "ts", "payload"}) or
                not env["nonce"] or not env["job_id"] or
                len(canonical(env)) > 65536):
            return False
        if env["type"] not in TYPES or env["v"] != 1:
            return False
        pub = bytes.fromhex(env["public_key"])
        if node_id_for_public_key(pub) != env["sender"]:
            return False
        body = {k: env[k] for k in
                ("v", "type", "job_id", "sender", "public_key", "ts",
                 "prev_hash", "nonce", "payload")}
        if sha256_hex(canonical(body)) != env["hash"]:
            return False
        return verify(env["public_key"], bytes.fromhex(env["hash"]),
                      env["sig"])
    except (KeyError, TypeError, ValueError, RecursionError, OverflowError):
        return False
