"""Identity ledger for node.b — computed from signed envelopes only.

The identity key signs WALLET_BIND / WALLET_REVOKE. It never spends.
Balances, escrow, earnings come from verified receipts and the local
ledger (SIMULATED / regtest / signet labelled). No self-reported
numbers. Wash-trading flatline is unchanged (trust.py).

Credit: Grok
"""

from .envelope import verify_envelope


class WalletLedgerError(ValueError):
    pass


def _binding_key(payload):
    """Stable key for a binding: rail + wallet_id (never private material)."""
    rail = payload.get("rail") or ""
    wid = payload.get("wallet_id") or ""
    return f"{rail}:{wid}"


def apply_wallet_envelopes(envelopes, node_id, now):
    """Return active and revoked bindings for one node_id.

    envelopes: iterable of verified envelopes (board or local).
    Only WALLET_BIND / WALLET_REVOKE from this node_id are considered.
    Forged / foreign / bad-sig envelopes are ignored (caller must
    have verified). Replay is handled by unique nonce/hash.
    Latest BIND for a key supersedes earlier ones. REVOKE disables.
    """
    binds = {}   # key -> env
    revokes = {}  # key or binding_hash -> env
    for env in envelopes:
        if not isinstance(env, dict):
            continue
        if env.get("sender") != node_id:
            continue
        if env.get("type") not in ("WALLET_BIND", "WALLET_REVOKE"):
            continue
        # Defence in depth: re-verify if caller did not
        if not verify_envelope(env):
            continue
        payload = env.get("payload") or {}
        if env["type"] == "WALLET_BIND":
            key = _binding_key(payload)
            prev = binds.get(key)
            if prev is None or env["ts"] >= prev["ts"]:
                binds[key] = env
        else:
            # revoke by wallet_key, by binding_hash, or by wallet_id
            # (matched against active binds of same wallet_id)
            if payload.get("wallet_key"):
                revokes[payload["wallet_key"]] = env
            if payload.get("binding_hash"):
                revokes[payload["binding_hash"]] = env
            if payload.get("wallet_id"):
                revokes["id:" + payload["wallet_id"]] = env

    active = []
    revoked = []
    for key, env in binds.items():
        payload = env["payload"]
        valid_until = payload.get("valid_until")
        expired = valid_until is not None and int(valid_until) < now
        revoked_env = (revokes.get(key)
                       or revokes.get(env["hash"])
                       or revokes.get("id:" + str(payload.get("wallet_id", ""))))
        if revoked_env or expired:
            revoked.append({
                "key": key,
                "bind": env,
                "revoke": revoked_env,
                "expired": expired,
            })
        else:
            active.append({
                "key": key,
                "bind": env,
                "rail": payload.get("rail"),
                "network": payload.get("network"),
                "wallet_id": payload.get("wallet_id"),
                "caps": payload.get("caps") or {},
                "valid_until": valid_until,
            })
    return {"active": active, "revoked": revoked, "node_id": node_id}


def ledger_view(node_id, wallet_state, receipts, sim_ledger=None,
                rail_label="SIMULATED"):
    """Python-computed view. No self-reported numbers.

    wallet_state: result of apply_wallet_envelopes
    receipts: list of settled/refunded receipt dicts for this node
    """
    settled = [r for r in receipts if r.get("state") == "SETTLED"]
    refunded = [r for r in receipts if r.get("state") == "REFUNDED"]
    earned = sum(r.get("settled_sats", 0) for r in settled
                 if r.get("worker") == node_id)
    spent = sum(r.get("settled_sats", 0) for r in settled
                if r.get("buyer") == node_id)
    escrow_held = 0
    if sim_ledger is not None:
        # SIM only — real rails report via their own adapters
        escrow_held = sum(
            h.get("amount_sats", 0)
            for h in getattr(sim_ledger, "holds", {}).values()
            if h.get("buyer") == node_id or h.get("worker") == node_id
        )
    balance = None
    if sim_ledger is not None and hasattr(sim_ledger, "balance"):
        balance = sim_ledger.balance(node_id)
    return {
        "node_id": node_id,
        "rail_label": rail_label,
        "bindings_active": len(wallet_state.get("active", [])),
        "bindings_revoked": len(wallet_state.get("revoked", [])),
        "balance_sats": balance,
        "escrow_held_sats": escrow_held,
        "earned_sats": earned,
        "spent_sats": spent,
        "settled_jobs": len(settled),
        "refunded_jobs": len(refunded),
        "active_bindings": [
            {
                "rail": b["rail"],
                "network": b["network"],
                "wallet_id": b["wallet_id"],
                "caps": b["caps"],
                "binding_hash": b["bind"]["hash"],
            }
            for b in wallet_state.get("active", [])
        ],
    }
