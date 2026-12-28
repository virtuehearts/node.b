"""Offline fixtures only. No signet broadcast or payment here."""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from nodeb.anchor import batch, digest, verify
from nodeb.escrow import new_preimage
from nodeb.trust import compute_trust


def receipt(i):
    pre, ph = new_preimage()
    return dict(receipt_id=digest(str(i).encode()).hex(), job_id=str(i),
                amount_sats=1000, outcome="SETTLED", buyer="a", worker="b",
                ratings={}, anchored=False, payment_proof=dict(
                    rail="LIGHTNING", network="signet", payment_hash=ph,
                    preimage=pre.hex()))


def fixture_tx(data, witness=True):
    script = bytes([106, len(data)]) + data
    header = bytes.fromhex("02000000")
    body = (b"\x01" + bytes(36) + b"\x00" + bytes(4) + b"\x01" +
            bytes(8) + bytes([len(script)]) + script)
    stripped = header + body + bytes(4)
    raw = header + b"\x00\x01" + body + b"\x01\x01x" + bytes(4)
    return (raw if witness else stripped).hex(), digest(digest(stripped))[::-1].hex()


class Inclusion(unittest.TestCase):
    def setUp(self):
        self.rows = [receipt(i) for i in range(3)]
        self.data, self.proofs = batch(self.rows)
        raw, self.txid = fixture_tx(bytes.fromhex(self.data))
        self.bundle = dict(self.proofs[2], raw_tx=raw)

    def test_odd_tree_and_both_serializations(self):
        for witness in (True, False):
            raw, txid = fixture_tx(bytes.fromhex(self.data), witness)
            for proof in self.proofs:
                self.assertTrue(verify(dict(proof, raw_tx=raw), txid))

    def test_tamper_with_same_receipt_id(self):
        for field, value in (("amount_sats", 5), ("ratings", {"a": 5}),
                             ("buyer", "other"), ("outcome", "REFUNDED")):
            changed = copy.deepcopy(self.bundle)
            changed["receipt"][field] = value
            self.assertFalse(verify(changed, self.txid))

    def test_path_transaction_and_expected_txid(self):
        self.assertFalse(verify(self.bundle, digest(b"wrong").hex()))
        self.assertFalse(verify(dict(self.bundle, proof=[]), self.txid))
        for raw in ("", "zz", self.bundle["raw_tx"][:-2], self.bundle["raw_tx"] + "00"):
            self.assertFalse(verify(dict(self.bundle, raw_tx=raw), self.txid))
        raw, txid = fixture_tx(b"prefix" + bytes.fromhex(self.data))
        self.assertFalse(verify(dict(self.bundle, raw_tx=raw), txid))

    def test_wrong_rail_and_duplicates(self):
        with self.assertRaises(ValueError):
            batch(self.rows * 2)
        for net in ("regtest", "mainnet", "testnet"):
            self.rows[0]["payment_proof"]["network"] = net
            with self.assertRaises(ValueError):
                batch(self.rows)

    def test_trust_requires_independent_confirmation_and_exact_snapshot(self):
        def score(ids):
            return compute_trust("a", self.rows, 1,
                                 anchor_bundles=[(self.txid, self.bundle)],
                                 confirmed_signet_txids=ids)
        self.rows[0]["anchored"] = True
        self.assertEqual(score([])["anchored_receipts"], 0)
        confirmed = score([self.txid])
        self.assertEqual(confirmed["anchored_receipts"], 1)
        self.assertEqual(confirmed["components"]["anchor_depth"], 16.7)
        self.rows[2] = dict(self.rows[2], amount_sats=2000)
        self.assertEqual(score([self.txid])["anchored_receipts"], 0)

    def test_standalone(self):
        with tempfile.TemporaryDirectory() as d:
            script = Path(d) / "verify.py"
            script.write_bytes(Path("nodeb/anchor.py").read_bytes())
            path = Path(d) / "bundle.json"
            for code in (0, 1):
                path.write_text(json.dumps(self.bundle))
                proc = subprocess.run([sys.executable, "-I", script, path, self.txid],
                                      cwd=d, capture_output=True)
                self.assertEqual(proc.returncode, code)
                self.bundle["receipt"]["amount_sats"] += 1


class OperatorGuards(unittest.TestCase):
    def test_public_chain_fails_closed(self):
        from unittest.mock import patch
        from tools.signet import run

        info = dict(chain="signet", initialblockdownload=False, blocks=123, headers=123)
        for patch_info in (dict(chain="main"), dict(chain="regtest"),
                           dict(initialblockdownload=True), dict(headers=124)):
            with patch.object(run, "core", return_value={**info, **patch_info}), \
                    self.assertRaises(RuntimeError):
                run.check_chain()
        with patch.object(run, "core", side_effect=[info, {"signet_challenge": "00"}]), \
                self.assertRaises(RuntimeError):
            run.check_chain()

    def test_fee_refused_before_signing(self):
        from unittest.mock import Mock
        from tools.signet.wallet import fund_data

        rpc = Mock(side_effect=[{"chain": "signet"}, {"fee": "0.00001001"}])
        with self.assertRaisesRegex(RuntimeError, "cap"):
            fund_data(rpc, "00")
        self.assertEqual(rpc.call_count, 2)
        rpc = Mock(return_value={"chain": "main"})
        with self.assertRaises(ValueError):
            fund_data(rpc, "00")
        self.assertEqual(rpc.call_count, 1)

    def test_prepare_before_broadcast_and_no_second_spend(self):
        from unittest.mock import patch
        from tools.signet import run

        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            rows = [receipt(0), receipt(1)]
            (out / "receipts.json").write_text(json.dumps(rows))
            raw, txid = fixture_tx(bytes.fromhex(batch(rows)[0]))
            with patch.object(run, "fund_data", return_value=(txid, raw)) as fund, \
                    patch.object(run, "core", side_effect=TimeoutError) as send, \
                    patch("builtins.print"):
                with self.assertRaises(TimeoutError):
                    run.anchor(out)
                with self.assertRaisesRegex(RuntimeError, "already prepared"):
                    run.anchor(out)
                fund.assert_called_once()
                send.assert_called_once_with("sendrawtransaction", raw)
            self.assertEqual(json.loads((out / "anchor.json").read_bytes())["txid"], txid)
            record = dict(txid=txid, hex=raw, confirmations=0)
            with patch.object(run, "core", return_value=record), \
                    self.assertRaisesRegex(RuntimeError, "unconfirmed"):
                run.check(out)
            self.assertFalse((out / "proof-0.json").exists())
            with patch.object(run, "core", return_value=dict(record, confirmations=1)), \
                    patch("builtins.print"):
                run.check(out)
            for i in range(2):
                self.assertTrue(verify(json.loads((out / f"proof-{i}.json").read_bytes()), txid))
