"""Offline guard tests. Only the separate Actions regtest job moves regtest sats."""
import unittest
from unittest.mock import Mock

from nodeb.identity import Identity
from nodeb.node import Node
from nodeb.policy import PolicyRefusal
from tools.regtest.run import run_job


class RegtestGuards(unittest.TestCase):
    def setUp(self):
        self.buyer = Node(Identity.generate())
        self.worker = Node(Identity.generate())
        self.rail = Mock(network="regtest")
        self.rail.worker.get_info.return_value = {"identity_pubkey": "worker"}

        def hold(amount, digest):
            self.invoice = dict(payment_hash=digest, num_msat=str(amount * 1000),
                                destination="worker")
            return {"payment_request": "mock-invoice"}

        self.rail.create_hold.side_effect = hold

    def attempt(self):
        run_job(self.buyer, self.worker, self.rail, 3500, False)

    def test_refuse_other_network_before_post(self):
        self.rail.network = "mainnet"
        with self.assertRaisesRegex(RuntimeError, "regtest only"):
            self.attempt()
        self.assertFalse(self.buyer.jobs)
        self.rail.create_hold.assert_not_called()

    def test_invoice_terms_bound_before_payment(self):
        for key, value in [("num_msat", "3500001"), ("destination", "other"),
                           ("payment_hash", "wrong")]:
            with self.subTest(key=key):
                self.rail.buyer._call.side_effect = (
                    lambda *_: {**self.invoice, key: value})
                with self.assertRaisesRegex(RuntimeError, "invoice mismatch"):
                    self.attempt()
                self.rail.buyer.pay_invoice.assert_not_called()

    def test_owner_budget_rechecked_after_negotiation(self):
        def decode(*_):
            self.buyer.policy.max_sats_per_day = 3499
            return self.invoice

        self.rail.buyer._call.side_effect = decode
        with self.assertRaises(PolicyRefusal):
            self.attempt()
        self.rail.buyer.pay_invoice.assert_not_called()
        self.assertEqual(self.buyer.spent_today(), 0)
