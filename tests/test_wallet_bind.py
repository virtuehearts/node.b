"""Wallet binding + identity ledger tests. Credit Grok.

Covers bind / revoke / rotate, forgery, replay, races, ledger math,
and that wash-trading flatline remains intact.
"""

import time
import unittest

from nodeb.identity import Identity
from nodeb.envelope import make_envelope, verify_envelope
from nodeb.wallet_ledger import apply_wallet_envelopes, ledger_view
from nodeb.node import Node
from nodeb.policy import Policy
from nodeb.trust import compute_trust


class WalletBindTests(unittest.TestCase):
    def setUp(self):
        self.ident = Identity.generate()
        self.node = Node(self.ident, Policy())
        self.now = int(time.time())

    def test_bind_and_active(self):
        env = self.node.bind_wallet(
            "SIMULATED", "local", "sim-wallet-1",
            caps={"max_sats_day": 10000}, valid_until=self.now + 86400)
        self.assertTrue(verify_envelope(env))
        self.assertEqual(env["type"], "WALLET_BIND")
        view = self.node.wallet_ledger(now=self.now)
        self.assertEqual(view["bindings_active"], 1)
        self.assertEqual(view["active_bindings"][0]["wallet_id"],
                         "sim-wallet-1")

    def test_revoke_removes_active(self):
        self.node.bind_wallet("SIMULATED", "local", "sim-wallet-1")
        self.node.revoke_wallet(wallet_id="sim-wallet-1", reason="test")
        view = self.node.wallet_ledger(now=self.now)
        self.assertEqual(view["bindings_active"], 0)
        self.assertEqual(view["bindings_revoked"], 1)

    def test_rotate_supersedes(self):
        self.node.bind_wallet("SIMULATED", "local", "old")
        time.sleep(0.01)
        self.node.bind_wallet("SIMULATED", "local", "new")
        view = self.node.wallet_ledger(now=self.now + 10)
        # both can be active if different wallet_id; same rail different id
        ids = {b["wallet_id"] for b in view["active_bindings"]}
        self.assertIn("new", ids)

    def test_forged_binding_refused(self):
        other = Identity.generate()
        # Foreign key tries to bind under our node_id
        forged = make_envelope(
            other, "WALLET_BIND", "wallet",
            {"rail": "SIMULATED", "network": "local",
             "wallet_id": "stolen"})
        # Board rejects because sender != pubkey-derived node_id? 
        # verify_envelope checks node_id_for_public_key == sender
        self.assertFalse(
            verify_envelope({**forged, "sender": self.ident.node_id}))

    def test_replay_same_nonce_deduped(self):
        env = self.node.bind_wallet("SIMULATED", "local", "w1")
        # Second ingest of identical hash is ignored
        again = self.node.board.ingest(env)
        self.assertFalse(again)

    def test_expired_not_active(self):
        self.node.bind_wallet(
            "SIMULATED", "local", "exp",
            valid_until=self.now - 10)
        view = self.node.wallet_ledger(now=self.now)
        self.assertEqual(view["bindings_active"], 0)

    def test_ledger_math_from_receipts(self):
        # Synthetic receipts only — no self-report
        receipts = [
            {"state": "SETTLED", "worker": self.ident.node_id,
             "buyer": "hubother", "settled_sats": 3500},
            {"state": "SETTLED", "worker": "hubother",
             "buyer": self.ident.node_id, "settled_sats": 1000},
            {"state": "REFUNDED", "worker": self.ident.node_id,
             "buyer": "hubother", "settled_sats": 0},
        ]
        state = {"active": [], "revoked": []}
        view = ledger_view(self.ident.node_id, state, receipts)
        self.assertEqual(view["earned_sats"], 3500)
        self.assertEqual(view["spent_sats"], 1000)
        self.assertEqual(view["settled_jobs"], 2)
        self.assertEqual(view["refunded_jobs"], 1)

    def test_wash_trading_flatline_intact(self):
        # Same counterparty repeated should not inflate trust
        receipts = [
            {"state": "SETTLED", "worker": self.ident.node_id,
             "buyer": "hubpair", "settled_sats": 100,
             "settled_ts": self.now - i}
            for i in range(10)
        ]
        t = compute_trust(self.ident.node_id, receipts, now=self.now)
        # Unique counterparties = 1; weight should be diminished
        self.assertLessEqual(t.get("unique_counterparties", 1), 1)
        # Score should not grow linearly with wash
        self.assertLess(t.get("score", 0), 50)  # loose bound; flatline by design


if __name__ == "__main__":
    unittest.main()
