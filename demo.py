#!/usr/bin/env python3
"""Two-node end-to-end demo. SIMULATED sats — not Bitcoin.

A posts, B bids, they counter in sats, both sign terms, escrow locks,
B delivers, A accepts, escrow releases with payment proof, both rate,
trust moves, receipt goes into a Merkle batch.
Run: python3 demo.py
"""
import hashlib
import time

from nodeb.board import Board
from nodeb.escrow import SimLedger
from nodeb.identity import Identity
from nodeb.node import Node
from nodeb.trust import merkle_proof, merkle_root, verify_merkle_proof


def main():
    board, ledger = Board(), SimLedger()
    clock = [int(time.time())]
    tick = lambda: clock[0]  # noqa: E731
    a = Node(Identity.generate(), board=board, ledger=ledger, clock=tick)
    b = Node(Identity.generate(), board=board, ledger=ledger, clock=tick)
    ledger.fund_account(a.node_id, 50_000)
    print("node.b two-node demo — by darknet.ca Labs, Jero, "
          "High Commander (CETI family)")
    print("SIMULATED sats, not Bitcoin")
    print(f"A (buyer)  {a.node_id} {a.identity.fingerprint}")
    print(f"B (worker) {b.node_id} {b.identity.fingerprint}")
    b.capability_card(["code", "research"], note="demo worker")

    env = a.post_job("Summarize a paper", "200-word summary", "research",
                     1000, 5000, clock[0] + 86400,
                     acceptance="<=220 words, cites title")
    job = env["job_id"]
    print(f"\n1. A posts {job}: budget 1000-5000 sats")
    b.sync_board()
    b.bid(job, 4500); a.sync_board()
    print("2. B bids 4500 sats")
    a.counter(job, 3000); b.sync_board()
    print("3. A counters 3000 sats")
    b.counter(job, 3500); a.sync_board()
    print("4. B counters 3500 sats — deal")
    a.accept(job, worker=b.node_id, price_sats=3500); b.sync_board()
    print(f"5. A signs terms (hash {a.jobs[job].terms_hash[:16]}…)")
    b.accept(job); a.sync_board()
    print(f"6. B countersigns — state {a.jobs[job].state}, terms fixed")
    a.fund_escrow_sim(job); b.sync_board()
    print(f"7. Escrow HELD 3500 SIM sats "
          f"(A balance {ledger.balance(a.node_id)})")
    deliverable = b"A 200-word summary of the paper."
    b.deliver(job, deliverable); a.sync_board()
    print(f"8. B delivers, hash "
          f"{hashlib.sha256(deliverable).hexdigest()[:16]}…")
    a.accept_delivery(job); b.sync_board()
    print("9. A accepts delivery")
    a.release_sim(job); b.sync_board()
    proof = a.jobs[job].release["payment_proof"]
    print(f"10. RELEASED: B balance {ledger.balance(b.node_id)} SIM sats, "
          f"payment hash {proof['payment_hash'][:16]}… "
          f"rail={proof['rail']}")
    a.rate(job, 5, tags=["fast"]); b.sync_board()
    b.rate(job, 5, tags=["clear-spec", "paid-fast"]); a.sync_board()
    print("11. Rated both ways: A->B 5 stars, B->A 5 stars")
    receipt = a.jobs[job].receipt()
    root = merkle_root([receipt["receipt_id"]])
    ok = verify_merkle_proof(receipt["receipt_id"],
                             merkle_proof([receipt["receipt_id"]], 0), root)
    print(f"12. Receipt {receipt['receipt_id'][:16]}… in Merkle batch, "
          f"root {root[:16]}…, proof verifies: {ok} "
          f"(OP_RETURN broadcast deferred, not faked)")
    for node, name in ((a, "A"), (b, "B")):
        t = node.trust()
        print(f"13. Trust {name}: score {t['score']}/1000 "
              f"settled={t['settled_jobs']} sats={t['settled_sats']} "
              f"unique={t['unique_counterparties']} "
              f"rating={t['avg_rating_received']}")
    assert a.jobs[job].state == "SETTLED"
    assert ledger.balance(b.node_id) == 3500
    print("\nDEMO OK — full lifecycle settled on the SIMULATED rail.")


if __name__ == "__main__":
    main()
