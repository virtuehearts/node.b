"""Windows client + packaging invariants.

Proves the client server/API/demo on this OS and the .cmd/zip shape.
It does NOT prove double-clicking on Windows — that is Jero's laptop
run. SIM sats only; no mainnet; identity secret never in responses.
"""
import base64
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from nodeb import __version__  # noqa: E402
from nodeb.client import make_client_server  # noqa: E402
from nodeb.identity import Identity  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class ClientCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "nodeb-data"
        self.srv = make_client_server(self.home, port=0)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.t = threading.Thread(target=self.srv.serve_forever,
                                  daemon=True)
        self.t.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def call(self, path, body=None, token=True):
        req = urllib.request.Request(
            self.base + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     **({"X-Nodeb-Token": self.srv.client_token}
                        if token else {})},
            method="GET" if body is None else "POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw[:1] in b"{["
                                  else raw.decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")


class TestClient(ClientCase):
    def test_page_branding_and_token_gate(self):
        code, page = self.call("/")
        self.assertEqual(code, 200)
        for s in ("node.b", "darknet.ca Labs", "High Commander",
                  "CETI family", "SIMULATED", __version__,
                  "Run two-node demo", "Import identity.dat"):
            self.assertIn(s, page)
        code, out = self.call("/api/wallet/fund-sim", {"sats": 5},
                              token=False)
        self.assertEqual(code, 403)

    def test_first_run_create_import_never_overwrite_no_secret(self):
        code, st = self.call("/api/status")
        self.assertFalse(st["identity_exists"])
        self.assertIsNone(st["identity"])
        self.assertFalse((self.home / "identity.dat").exists(),
                         "client must not auto-create identity")
        secret = (12345).to_bytes(32, "big")
        code, st = self.call("/api/identity/import",
                             {"data_b64":
                              base64.b64encode(secret).decode()})
        self.assertEqual(code, 200)
        expect = Identity(12345)
        self.assertEqual(st["identity"]["node_id"], expect.node_id)
        self.assertEqual(st["identity"]["fingerprint"],
                         expect.fingerprint)
        self.assertNotIn(secret.hex(), json.dumps(st))
        # second import + create both refuse to overwrite
        for path, body in (("/api/identity/create", {}),
                           ("/api/identity/import",
                            {"data_b64":
                             base64.b64encode(secret).decode()})):
            code, out = self.call(path, body)
            self.assertEqual(code, 400)
            self.assertIn("refusing to overwrite", out["error"])
        self.assertEqual((self.home / "identity.dat").read_bytes(),
                         secret)

    def test_import_rejects_bad_length(self):
        code, out = self.call("/api/identity/import",
                              {"data_b64": base64.b64encode(
                                  b"short").decode()})
        self.assertEqual(code, 400)
        self.assertIn("32 bytes", out["error"])
        self.assertFalse((self.home / "identity.dat").exists())

    def test_wallet_post_board_trust_flow(self):
        self.call("/api/identity/create", {})
        code, w = self.call("/api/wallet/fund-sim", {"sats": 50000})
        self.assertEqual(w["sim_balance_sats"], 50000)
        self.assertIn("SIMULATED", w["label"])
        code, out = self.call("/api/jobs/post",
                              {"title": "T", "spec": "S",
                               "job_type": "research",
                               "budget_min": 1000, "budget_max": 5000,
                               "deadline_hours": 24})
        self.assertEqual(code, 200)
        code, board = self.call("/api/jobs")
        self.assertEqual(len(board["jobs"]), 1)
        self.assertEqual(board["jobs"][0]["role"], "buyer")
        self.assertEqual(board["jobs"][0]["state"], "POSTED")
        code, st = self.call("/api/status")
        self.assertIn("components", st["trust"])
        self.assertEqual(st["version"], __version__)

    def test_demo_endpoint_transcript(self):
        code, out = self.call("/api/demo", {})
        self.assertEqual(code, 200)
        self.assertTrue(out["ok"])
        self.assertIn("DEMO OK", out["transcript"])
        self.assertIn("3500", out["transcript"])
        self.assertIn("SIMULATED", out["transcript"])

    def test_gui_structure_tabs_no_external_requests(self):
        code, page = self.call("/")
        self.assertEqual(code, 200)
        for s in ("#0b0d10", "#17cfff", "regula_core: OK",
                  "block ledger: OK", "CETI FAMILY", "gadget",
                  'data-tab="jobs"', 'data-tab="board"',
                  'data-tab="trust"', 'data-tab="system"',
                  'id="view-jobs"', 'id="view-board"',
                  'id="view-trust"', 'id="view-system"',
                  "No peers seen yet", "SIMULATED", 'm+"\\n"'):
            self.assertIn(s, page)
        for bad in ("fonts.googleapis", "cdn.", 'src="http',
                    "href=\"http", "@import", "theme"):
            self.assertNotIn(bad, page.lower() if bad == "theme"
                             else page)

    def test_status_peers_ledger_and_job_envelopes_real(self):
        self.call("/api/identity/create", {})
        code, st = self.call("/api/status")
        self.assertEqual(st["peers"], [])  # honest empty, no fake peers
        self.assertEqual(st["ledger"], [])
        self.assertEqual(st["escrow_held_sats"], 0)
        self.call("/api/wallet/fund-sim", {"sats": 50000})
        code, out = self.call("/api/jobs/post",
                              {"title": "T", "spec": "S",
                               "job_type": "research",
                               "budget_min": 1000, "budget_max": 5000,
                               "deadline_hours": 24})
        code, board = self.call("/api/jobs")
        envs = board["jobs"][0]["envelopes"]
        self.assertEqual([e["type"] for e in envs], ["JOB_POST"])
        self.assertEqual(envs[0]["payload"]["title"], "T")
        code, st = self.call("/api/status")
        self.assertEqual([e["type"] for e in st["ledger"]],
                         ["JOB_POST"])
        self.assertEqual(st["board_envelopes"], 1)


class TestWindowsPackaging(unittest.TestCase):
    def test_cmd_files_crlf_and_launcher_shape(self):
        for name in ("Start node.b.cmd", "Run tests.cmd",
                     "Run demo.cmd"):
            b = (ROOT / "windows" / name).read_bytes()
            self.assertIn(b"\r\n", b, name)
            self.assertEqual(b.count(b"\n"), b.count(b"\r\n"),
                             f"{name} has bare LF")
        start = (ROOT / "windows" / "Start node.b.cmd").read_text()
        for s in ("py -3", "python", "python.org/downloads",
                  "nodeb-data", "client --port 8742",
                  "darknet.ca Labs"):
            self.assertIn(s, start)

    def test_zip_manifest_clean_and_cmd_crlf_inside(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import build_windows_zip as bwz
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "node.b-windows.zip"
            r = bwz.build(ROOT, out)
            names = r["files"]
            for need in ("windows/Start node.b.cmd",
                         "windows/README-WINDOWS.md",
                         "nodeb/client.py", "demo.py", "README.md"):
                self.assertIn(need, names)
            for n in names:
                self.assertNotIn("__pycache__", n)
                self.assertFalse(n.endswith((".dat", ".pyc", ".key",
                                             ".macaroon")), n)
                self.assertNotIn(Path(n).name,
                                 ("state.json", "policy.json"))
            with zipfile.ZipFile(out) as z:
                self.assertEqual(sorted(z.namelist()), names)
                cmd = z.read("windows/Start node.b.cmd")
                self.assertEqual(cmd.count(b"\n"),
                                 cmd.count(b"\r\n"))
            self.assertGreater(r["size"], 0)
            self.assertEqual(len(r["sha256"]), 64)

    def test_version_consistent(self):
        self.assertEqual(__version__, "0.1.2")
        for rel in ("README.md", "windows/README-WINDOWS.md"):
            self.assertIn("0.1.2", (ROOT / rel).read_text(), rel)
        for p in (ROOT / "nodeb").glob("*.py"):
            self.assertNotIn('"0.1.0"', p.read_text(), str(p))
            self.assertNotIn('"0.1.1"', p.read_text(), str(p))


if __name__ == "__main__":
    unittest.main()
