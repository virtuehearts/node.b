"""Trust factor from signed settled receipts only. Python-computed,
components shown, never an LLM, never self-reported.

Anti-wash: repeat jobs with the same counterparty count 1/sqrt(n),
so a pair trading with itself flatlines while unique counterparties
keep adding full weight. Sats are log-scaled and pair-diminished too.
"""
import hashlib
import math


def merkle_root(hashes):
    """Merkle root over hex hashes; odd level duplicates the last leaf.
    See nodeb.anchor for the signet commitment format."""
    if not hashes:
        return ""
    level = [bytes.fromhex(h) for h in hashes]
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [hashlib.sha256(level[i] + level[i + 1]).digest()
                 for i in range(0, len(level), 2)]
    return level[0].hex()


def merkle_proof(hashes, index):
    proof, level, idx = [], [bytes.fromhex(h) for h in hashes], index
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        sib = idx ^ 1
        proof.append({"hash": level[sib].hex(), "left": sib < idx})
        level = [hashlib.sha256(level[i] + level[i + 1]).digest()
                 for i in range(0, len(level), 2)]
        idx //= 2
    return proof


def verify_merkle_proof(leaf_hex, proof, root_hex):
    cur = bytes.fromhex(leaf_hex)
    for step in proof:
        sib = bytes.fromhex(step["hash"])
        cur = hashlib.sha256(
            (sib + cur) if step["left"] else (cur + sib)).digest()
    return cur.hex() == root_hex


def compute_trust(node_id, receipts, now, identity_created_ts=None,
                  bonded_sats=0, *, anchor_bundles=(), confirmed_signet_txids=()):
    """receipts: dicts from JobChain.receipt(). Only SETTLED receipts
    with this node as a party count; refunds/disputes count against."""
    mine = [r for r in receipts
            if node_id in (r.get("buyer"), r.get("worker"))]
    settled = [r for r in mine if r.get("outcome") == "SETTLED"]
    refunded = [r for r in mine if r.get("outcome") == "REFUNDED"]
    disputed = [r for r in mine if r.get("disputed")]

    pair_counts, eff_jobs, eff_sats = {}, 0.0, 0.0
    rating_num, rating_den = 0.0, 0.0
    for r in settled:
        other = r["worker"] if r["buyer"] == node_id else r["buyer"]
        n = pair_counts.get(other, 0) + 1
        pair_counts[other] = n
        w = 1.0 / math.sqrt(n)
        eff_jobs += w
        eff_sats += w * r["amount_sats"]
        for rater, stars in (r.get("ratings") or {}).items():
            if rater != node_id:  # rating received, value-weighted
                vw = math.log10(1 + r["amount_sats"])
                rating_num += stars * vw
                rating_den += vw
    unique = len(pair_counts)
    avg_rating = rating_num / rating_den if rating_den else None
    age_days = 0.0
    if identity_created_ts:
        age_days = max(0.0, (now - identity_created_ts) / 86400)
    # Only the caller's independent signet view supplies confirmation.
    # A receipt's own "anchored" flag cannot confer points.
    from .anchor import leaf, verify
    confirmed = set(confirmed_signet_txids)
    included = set()
    for txid, bundle in anchor_bundles:
        if txid in confirmed and verify(bundle, txid):
            included.add(leaf(bundle["receipt"]))
    anchored = 0
    for r in settled:
        if included:
            try:
                anchored += int(leaf(r) in included)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
    anchor_frac = anchored / len(settled) if settled else 0.0
    dispute_rate = len(disputed) / len(mine) if mine else 0.0

    points = {
        "settled_jobs": round(300 * (1 - math.exp(-eff_jobs / 10)), 1),
        "settled_sats_log": round(
            200 * min(1.0, math.log10(1 + eff_sats) / 7), 1),
        "unique_counterparties": round(
            150 * (1 - math.exp(-unique / 8)), 1),
        "rating": round(200 * (avg_rating / 5), 1) if avg_rating else 0.0,
        "identity_age": round(50 * min(1.0, age_days / 365), 1),
        "anchor_depth": round(50 * anchor_frac, 1),
        "bonded_balance": round(
            50 * min(1.0, math.log10(1 + bonded_sats) / 6), 1),
        "dispute_penalty": round(-200 * dispute_rate
                                 - 25 * len(refunded), 1),
    }
    score = max(0.0, min(1000.0, sum(points.values())))
    return {
        "node_id": node_id, "score": round(score, 1), "max": 1000,
        "components": points,
        "settled_jobs": len(settled),
        "effective_jobs_pair_diminished": round(eff_jobs, 3),
        "settled_sats": sum(r["amount_sats"] for r in settled),
        "effective_sats_pair_diminished": round(eff_sats, 1),
        "unique_counterparties": unique,
        "avg_rating_received": round(avg_rating, 2) if avg_rating else None,
        "disputes": len(disputed), "refunds": len(refunded),
        "identity_age_days": round(age_days, 1),
        "anchored_receipts": anchored,
        "bonded_sats": bonded_sats,
    }
