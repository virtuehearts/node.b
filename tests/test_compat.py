"""ceti-node identity.dat compatibility — known-answer tests.

Expected values below were computed by actually running the canonical
code (ceti-node-dev/hub/identity.py for pubkey/node_id/fingerprint and
desktop-agent node/identity.py for RFC6979 signatures) on 2026-12-28,
not hand-derived. Secrets 1 and 12345 are throwaway test vectors,
never real keys.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nodeb.identity import Identity, verify

MSG = b"node.b compatibility test"
VECTORS = [
    # secret, pubkey, node_id, fingerprint, signature over MSG
    (1,
     "0279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798",
     "hub0f715baf5d4c", "HUB-0F71-5BAF-5D4C-2ED3",
     "a32b43cda4bd99359dfc738b74a10f81d487e5fbb35d2e66c5f8a64dac637ae"
     "2519919f0ab7709e16abb79102775aab03d53adc7e4427d790a8e627e17c325aa"),
    (12345,
     "03f01d6b9018ab421dd410404cb869072065522bf85734008f105cf385a023a80f",
     "hub23e862766880", "HUB-23E8-6276-6880-FB6E",
     "056bd414802ef3618607626312b6121c0c1538caf6895db025a0f19b6a4960fa"
     "515cc0a65c897a25bc3c1f1e00a9ccd7ec8af5c2f5e37c24fa7bf8d3fa7030eb"),
]


class TestCetiNodeCompat(unittest.TestCase):
    def test_known_answer_pubkey_node_id_fingerprint(self):
        for secret, pub, node_id, fp, _sig in VECTORS:
            ident = Identity(secret)
            self.assertEqual(ident.public_key.hex(), pub)
            self.assertEqual(ident.node_id, node_id)
            self.assertEqual(ident.fingerprint, fp)

    def test_known_answer_rfc6979_signature_byte_identical(self):
        for secret, pub, _nid, _fp, sig in VECTORS:
            ident = Identity(secret)
            # deterministic RFC6979: same key+message, same bytes as
            # ceti-node/desktop derivation
            self.assertEqual(ident.sign(MSG), sig)
            self.assertTrue(verify(pub, MSG, sig))

    def test_loads_ceti_node_identity_dat_unchanged(self):
        # a file exactly as ceti-node writes it: raw 32-byte secret
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "identity.dat"
            p.write_bytes((12345).to_bytes(32, "big"))
            ident = Identity.load(p)
            self.assertEqual(ident.node_id, "hub23e862766880")
            self.assertEqual(ident.fingerprint, "HUB-23E8-6276-6880-FB6E")

    def test_produces_identity_dat_ceti_node_loads_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "identity.dat"
            ident = Identity.load_or_create(p)
            raw = p.read_bytes()
            self.assertEqual(len(raw), 32)
            # ceti-node derivation from the same raw bytes:
            again = Identity(int.from_bytes(raw, "big"))
            self.assertEqual(again.node_id, ident.node_id)
            self.assertEqual(again.public_key, ident.public_key)


if __name__ == "__main__":
    unittest.main()
