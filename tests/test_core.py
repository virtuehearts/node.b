import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nodeb.board import Board
from nodeb.envelope import EnvelopeError, make_envelope, verify_envelope
from nodeb.escrow import SimLedger
from nodeb.identity import Identity, compressed_public_key, verify
from nodeb.node import Node, NodeStore
from nodeb.policy import Policy, PolicyRefusal
from nodeb.protocol import JobChain, ReplayError, TransitionError
from nodeb.trust import (compute_trust, merkle_proof, merkle_root,
                         verify_merkle_proof)

NOW = 1_800_000_000


def pair(policy_a=None, policy_b=None):
    board, ledger = Board(), SimLedger()
    a = Node(Identity.generate(), policy_a, board, ledger,
             clock=lambda: NOW)
    b = Node(Identity.generate(), policy_b, board, ledger,
             clock=lambda: NOW)
    ledger.fund_account(a.node_id, 1_000_000)
    return a, b, board, ledger


def settled_job(a, b, price=3500):
    env = a.post_job("t", "s", "research", 1000, 5000, NOW + 86400)
    job = env["job_id"]
    b.sync_board(); b.bid(job, 4500); a.sync_board()
    a.counter(job, 3000); b.sync_board(); b.counter(job, price)
    a.sync_board(); a.accept(job, b.node_id, price); b.sync_board()
    b.accept(job); a.sync_board(); a.fund_escrow_sim(job); b.sync_board()
    b.deliver(job, b"work"); a.sync_board(); a.accept_delivery(job)
    b.sync_board(); a.release_sim(job); b.sync_board()
    return job


class TestIdentity(unittest.TestCase):
    def test_known_vector_and_sign_verify(self):
        self.assertEqual(
            compressed_public_key(1).hex(),
            "0279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798")
        i = Identity(12345)
        sig = i.sign(b"node.b")
        self.assertTrue(verify(i.public_key.hex(), b"node.b", sig))
        self.assertFalse(verify(i.public_key.hex(), b"node.c", sig))
        self.assertTrue(i.node_id.startswith("hub"))
        self.assertTrue(i.fingerprint.startswith("HUB-"))

    def test_identity_dat_roundtrip_0600(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "identity.dat"
            i1 = Identity.load_or_create(p)
            if os.name == "posix":
                self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)
            self.assertEqual(len(p.read_bytes()), 32)
            self.assertEqual(Identity.load(p).node_id, i1.node_id)


class TestLifecycle(unittest.TestCase):
    def test_full_lifecycle_and_ratings(self):
        a, b, board, ledger = pair()
        job = settled_job(a, b)
        self.assertEqual(a.jobs[job].state, "SETTLED")
        self.assertEqual(ledger.balance(b.node_id), 3500)
        proof = a.jobs[job].release["payment_proof"]
        self.assertEqual(proof["rail"], "SIMULATED")
        a.rate(job, 5); b.sync_board(); b.rate(job, 4); a.sync_board()
        self.assertEqual(a.jobs[job].ratings[b.node_id]["stars"], 4)
        t = a.trust(b.node_id)
        self.assertEqual(t["settled_jobs"], 1)
        self.assertGreater(t["score"], 0)

    def test_tampered_envelope_fails(self):
        a, b, board, ledger = pair()
        env = a.post_job("t", "s", "research", 100, 500, NOW + 100)
        bad = copy.deepcopy(env)
        bad["payload"]["budget_max_sats"] = 999999
        self.assertFalse(verify_envelope(bad))
        with self.assertRaises(EnvelopeError):
            Board().ingest(bad)

    def test_board_forgery_rejected(self):
        a, b, board, ledger = pair()
        env = a.post_job("t", "s", "research", 100, 500, NOW + 100)
        forged = copy.deepcopy(env)
        forged["sender"] = b.node_id  # claim B posted it, A's signature
        self.assertFalse(verify_envelope(forged))
        with self.assertRaises(EnvelopeError):
            Board().ingest(forged)

    def test_replay_refused(self):
        a, b, board, ledger = pair()
        env = a.post_job("t", "s", "research", 100, 500, NOW + 100)
        chain = JobChain(env["job_id"])
        chain.apply(env, now=NOW)
        with self.assertRaises(ReplayError):
            chain.apply(env, now=NOW)

    def test_rating_only_after_settlement(self):
        a, b, board, ledger = pair()
        env = a.post_job("t", "s", "research", 100, 500, NOW + 100)
        with self.assertRaises(TransitionError):
            a.rate(env["job_id"], 5)

    def test_no_delivery_before_escrow(self):
        a, b, board, ledger = pair()
        env = a.post_job("t", "s", "research", 100, 500, NOW + 100)
        job = env["job_id"]
        b.sync_board(); b.bid(job, 400); a.sync_board()
        a.accept(job, b.node_id, 400); b.sync_board(); b.accept(job)
        a.sync_board()
        with self.assertRaises(TransitionError):
            b.deliver(job, b"early")

    def test_terms_hash_fixed_both_sign(self):
        a, b, board, ledger = pair()
        env = a.post_job("t", "s", "research", 100, 5000, NOW + 100)
        job = env["job_id"]
        b.sync_board(); b.bid(job, 400); a.sync_board()
        a.accept(job, b.node_id, 400)
        self.assertEqual(a.jobs[job].state, "ACCEPT_PENDING")
        b.sync_board()
        # worker tries to countersign different (higher) terms
        from nodeb.protocol import terms_hash
        evil = dict(a.jobs[job].terms, price_sats=4999)
        env2 = make_envelope(b.identity, "ACCEPT", job,
                             {"terms_hash": terms_hash(evil)},
                             prev_hash=b.jobs[job].head_hash, ts=NOW)
        with self.assertRaises(TransitionError):
            b.jobs[job].apply(env2, now=NOW)


class TestPolicy(unittest.TestCase):
    def test_per_job_cap_parks_for_human(self):
        a, b, *_ = pair(policy_a=Policy(max_sats_per_job=2000))
        env = a.post_job("t", "s", "research", 100, 5000, NOW + 100)
        job = env["job_id"]
        b.sync_board(); b.bid(job, 3500); a.sync_board()
        with self.assertRaises(PolicyRefusal) as ctx:
            a.accept(job, b.node_id, 3500)
        self.assertTrue(ctx.exception.needs_human)
        a.accept(job, b.node_id, 3500, human_approved=True)
        self.assertEqual(a.jobs[job].state, "ACCEPT_PENDING")

    def test_min_price_and_deny_and_job_type(self):
        pol = Policy(min_accept_price_sats=1000)
        a, b, *_ = pair(policy_b=pol)
        env = a.post_job("t", "s", "research", 100, 5000, NOW + 100)
        b.sync_board()
        with self.assertRaises(PolicyRefusal):
            b.bid(env["job_id"], 500)
        pol2 = Policy(deny=[a.node_id])
        b.policy = pol2
        with self.assertRaises(PolicyRefusal):
            b.bid(env["job_id"], 2000)
        b.policy = Policy(allowed_job_types=["code"])
        with self.assertRaises(PolicyRefusal):
            b.bid(env["job_id"], 2000)


class TestTimeoutsAndEscrow(unittest.TestCase):
    def _funded(self):
        a, b, board, ledger = pair()
        env = a.post_job("t", "s", "research", 100, 5000, NOW + 3600)
        job = env["job_id"]
        b.sync_board(); b.bid(job, 1000); a.sync_board()
        a.accept(job, b.node_id, 1000); b.sync_board(); b.accept(job)
        a.sync_board(); a.fund_escrow_sim(job); b.sync_board()
        return a, b, ledger, job

    def test_no_delivery_refund_after_deadline(self):
        a, b, ledger, job = self._funded()
        self.assertEqual(a.jobs[job].timeout_action(NOW + 3601),
                         "REFUND_NO_DELIVERY")
        before = ledger.balance(a.node_id)
        # refund envelope evaluated with injected clock via chain directly
        env = make_envelope(a.identity, "REFUND", job,
                            {"amount_sats": 1000,
                             "payment_proof": {"rail": "SIMULATED"}},
                            prev_hash=a.jobs[job].head_hash, ts=NOW + 3601)
        a.jobs[job].apply(env, now=NOW + 3601)
        self.assertEqual(a.jobs[job].state, "REFUNDED")

    def test_dispute_then_refund_sim(self):
        a, b, ledger, job = self._funded()
        b.deliver(job, b"bad"); a.sync_board()
        a.dispute(job, "not to spec"); b.sync_board()
        before = ledger.balance(a.node_id)
        a.refund_sim(job, "dispute upheld")
        self.assertEqual(a.jobs[job].state, "REFUNDED")
        self.assertEqual(ledger.balance(a.node_id), before + 1000)

    def test_auto_release_window(self):
        a, b, ledger, job = self._funded()
        b.deliver(job, b"work"); a.sync_board()
        window = a.jobs[job].terms["auto_release_window_sec"]
        self.assertIsNone(a.jobs[job].timeout_action(NOW + window - 1))
        self.assertEqual(a.jobs[job].timeout_action(NOW + window),
                         "AUTO_RELEASE")
        env = make_envelope(b.identity, "RELEASE", job,
                            {"amount_sats": 1000,
                             "payment_proof": {"rail": "SIMULATED"}},
                            prev_hash=b.jobs[job].head_hash,
                            ts=NOW + window)
        b.jobs[job].apply(env, now=NOW + window)
        self.assertEqual(b.jobs[job].state, "SETTLED")

    def test_escrow_wrong_preimage_and_double_settle(self):
        led = SimLedger({"buyer": 5000})
        from nodeb.escrow import EscrowError, new_preimage
        pre, ph = new_preimage()
        led.create_hold("buyer", "worker", 1000, ph)
        with self.assertRaises(EscrowError):
            led.settle(ph, b"\x00" * 32)
        led.settle(ph, pre)
        with self.assertRaises(EscrowError):
            led.settle(ph, pre)
        with self.assertRaises(EscrowError):
            led.cancel(ph)


class TestTrust(unittest.TestCase):
    def _receipt(self, buyer, worker, amount=1000, stars=5):
        return {"buyer": buyer, "worker": worker, "amount_sats": amount,
                "outcome": "SETTLED", "disputed": False,
                "ratings": {buyer: stars, worker: stars},
                "anchored": False, "settled_ts": NOW}

    def test_wash_trading_flatlines(self):
        wash = [self._receipt("hubWASH", "hubSELF") for _ in range(50)]
        # node hubSELF: 50 jobs, one counterparty
        t_wash = compute_trust("hubSELF", wash, now=NOW)
        uniq = [self._receipt(f"hubU{i:04d}", "hubSELF")
                for i in range(50)]
        t_uniq = compute_trust("hubSELF", uniq, now=NOW)
        self.assertLess(t_wash["effective_jobs_pair_diminished"], 14)
        self.assertEqual(t_uniq["effective_jobs_pair_diminished"], 50)
        self.assertLess(t_wash["score"], t_uniq["score"])
        self.assertEqual(t_wash["unique_counterparties"], 1)

    def test_merkle_batch_proof(self):
        hashes = [f"{i:064x}" for i in range(7)]
        root = merkle_root(hashes)
        for i, h in enumerate(hashes):
            self.assertTrue(verify_merkle_proof(
                h, merkle_proof(hashes, i), root))
        self.assertFalse(verify_merkle_proof(
            hashes[0], merkle_proof(hashes, 1), root))

    def test_dispute_penalty_and_components(self):
        r = [self._receipt("hubA", "hubB")]
        r[0]["disputed"] = True
        t = compute_trust("hubB", r, now=NOW)
        self.assertLess(t["components"]["dispute_penalty"], 0)
        self.assertIn("settled_sats_log", t["components"])


class TestStore(unittest.TestCase):
    def test_persistence_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            store = NodeStore(Path(d) / "a")
            node = store.load()
            node.ledger.fund_account(node.node_id, 777)
            env = node.post_job("t", "s", "code", 100, 500, NOW + 100)
            store.save(node)
            node2 = store.load()
            self.assertEqual(node2.node_id, node.node_id)
            self.assertEqual(node2.wallet()["sim_balance_sats"], 777)
            self.assertIn(env["job_id"], node2.jobs)


if __name__ == "__main__":
    unittest.main()
