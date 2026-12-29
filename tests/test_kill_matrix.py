"""Abrupt process exits before and after each SIM snapshot replacement."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nodeb.node import NodeStore
from nodeb.escrow import EscrowError

PREFIX = ("post", "bid", "counter", "accept", "countersign", "hold", "deliver")


def advance(home, action, crash=None):
    store = NodeStore(Path(home) / "buyer")
    a = store.load(create=False)
    b = NodeStore(Path(home) / "worker").load(create=False)
    b.board = a.board
    b.sync_board()
    job = next(iter(a.jobs), None)
    actions = {
        "post": lambda: a.post_job("work", "spec", "code", 100, 500, a.clock()+3600),
        "bid": lambda: b.bid(job, 400),
        "counter": lambda: a.counter(job, 300),
        "accept": lambda: a.accept(job, b.node_id, 300),
        "countersign": lambda: b.accept(job),
        "hold": lambda: a.fund_escrow_sim(job),
        "deliver": lambda: b.deliver(job, b"result"),
        "accept_delivery": lambda: a.accept_delivery(job),
        "release": lambda: a.release_sim(job),
        "dispute": lambda: a.dispute(job, "rejected"),
        "refund": lambda: a.refund_sim(job),
        "rate": lambda: a.rate(job, 5),
    }
    actions[action]()
    a.sync_board()
    replace = os.replace

    def interrupt(src, dst):
        if crash == "before":
            os._exit(71)
        replace(src, dst)
        if crash == "after":
            os._exit(72)

    with patch("nodeb.storage.os.replace", interrupt):
        store.save(a)


class KillMatrix(unittest.TestCase):
    def run_path(self, suffix, boundary):
        with tempfile.TemporaryDirectory() as home:
            store = NodeStore(Path(home) / "buyer")
            a = store.load()
            b = NodeStore(Path(home) / "worker").load()
            a.ledger.fund_account(a.node_id, 1000)
            store.save(a)
            for step, action in enumerate(PREFIX + suffix, 1):
                with self.subTest(action=action, boundary=boundary):
                    child = subprocess.run([sys.executable, __file__, home, action,
                                            boundary], timeout=35)
                    self.assertEqual(child.returncode, 71 if boundary == "before" else 72)
                    current = store.load(create=False)
                    self.assertEqual(len(current.board.envelopes),
                                     step - (boundary == "before"))
                    if boundary == "before":
                        advance(home, action)
                    current = store.load(create=False)
                    self.assertEqual(len(current.board.envelopes), step)
                    ledger = current.ledger
                    held = sum(h["amount_sats"] for h in ledger.holds.values()
                               if h["state"] == "HELD")
                    self.assertEqual(sum(ledger.balances.values()) + held, 1000)
                    self.assertEqual(held, 300 if 6 <= step < 9 else 0)
                    self.assertEqual(current.spent_today(), 300 if step >= 6 else 0)
            self.assertEqual(len(ledger.holds), 1)
            self.assertEqual(ledger.balance(b.node_id), 300 if "release" in suffix else 0)
            job = next(iter(current.jobs))
            with self.assertRaises(EscrowError):
                current.release_sim(job)
            with self.assertRaises(EscrowError):
                current.refund_sim(job)
            self.assertEqual(sum(current.ledger.balances.values()), 1000)

    def test_release_before(self):
        self.run_path(("accept_delivery", "release", "rate"), "before")

    def test_release_after(self):
        self.run_path(("accept_delivery", "release", "rate"), "after")

    def test_refund_before(self):
        self.run_path(("dispute", "refund"), "before")

    def test_refund_after(self):
        self.run_path(("dispute", "refund"), "after")


if __name__ == "__main__":
    advance(*sys.argv[1:])
