"""Mock LND REST + HTTP API + MCP tests. The mock proves the adapter
speaks LND's hold-invoice API correctly; it is NOT a Lightning payment
and is never reported as one."""
import base64
import hashlib
import io
import json
import sys
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nodeb.escrow import new_preimage
from nodeb.identity import Identity
from nodeb.lightning import (LightningError, LightningHoldEscrow,
                             LndRestClient)
from nodeb.mcp import handle, serve_stdio
from nodeb.node import Node
from nodeb.server import make_server

NOW = 1_800_000_000


class MockLnd:
    """In-memory fake of LND REST hold-invoice endpoints."""

    def __init__(self):
        self.calls = []
        self.invoices = {}   # payment_hash hex -> state
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, obj):
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.calls.append(("GET", self.path, None,
                                    self.headers.get(
                                        "Grpc-Metadata-macaroon")))
                if self.path == "/v1/getinfo":
                    self._send({"identity_pubkey": "02" + "ab" * 32,
                                "chains": [{"chain": "bitcoin",
                                            "network": "regtest"}]})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                outer.calls.append(("POST", self.path, body,
                                    self.headers.get(
                                        "Grpc-Metadata-macaroon")))
                if self.path == "/v2/invoices/hodl":
                    ph = base64.b64decode(body["hash"]).hex()
                    outer.invoices[ph] = "OPEN"
                    self._send({"payment_request":
                                f"lnbcrt{body['value']}mock{ph[:12]}"})
                elif self.path == "/v1/channels/transactions":
                    self._send({"payment_error": "",
                                "payment_preimage": ""})
                elif self.path == "/v2/invoices/settle":
                    pre = base64.b64decode(body["preimage"])
                    ph = hashlib.sha256(pre).hexdigest()
                    assert outer.invoices.get(ph) == "OPEN", ph
                    outer.invoices[ph] = "SETTLED"
                    self._send({})
                elif self.path == "/v2/invoices/cancel":
                    ph = base64.b64decode(body["payment_hash"]).hex()
                    outer.invoices[ph] = "CANCELLED"
                    self._send({})
                else:
                    self.send_response(404); self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()

    def client(self, network="regtest"):
        return LndRestClient(self.url, network,
                             macaroon_hex="deadbeef",
                             insecure_localhost=True)


class TestLightningAdapter(unittest.TestCase):
    def setUp(self):
        self.mock = MockLnd()

    def tearDown(self):
        self.mock.server.shutdown()

    def test_hold_invoice_settle_flow(self):
        worker, buyer = self.mock.client(), self.mock.client()
        escrow = LightningHoldEscrow(worker, buyer)
        preimage, ph = new_preimage()
        hold = escrow.create_hold(3500, ph)
        self.assertTrue(hold["payment_request"].startswith("lnbcrt"))
        escrow.fund(hold["payment_request"])
        proof = escrow.settle(preimage)
        self.assertEqual(proof["payment_hash"], ph)
        self.assertEqual(proof["network"], "regtest")
        self.assertEqual(self.mock.invoices[ph], "SETTLED")
        paths = [c[1] for c in self.mock.calls if c[0] == "POST"]
        self.assertEqual([c[0] for c in self.mock.calls], ["GET", "POST"] * 3)
        self.assertEqual(paths, ["/v2/invoices/hodl",
                                 "/v1/channels/transactions",
                                 "/v2/invoices/settle"])
        self.assertTrue(all(c[3] == "deadbeef" for c in self.mock.calls))

    def test_cancel_flow(self):
        escrow = LightningHoldEscrow(self.mock.client(),
                                     self.mock.client())
        _, ph = new_preimage()
        escrow.create_hold(1000, ph)
        out = escrow.cancel(ph)
        self.assertTrue(out["cancelled"])
        self.assertEqual(self.mock.invoices[ph], "CANCELLED")

    def test_mainnet_refused(self):
        with self.assertRaises(LightningError):
            LndRestClient("https://127.0.0.1:8080", "mainnet",
                          macaroon_hex="aa")
        with self.assertRaises(LightningError):
            LndRestClient("https://127.0.0.1:8080", "",
                          macaroon_hex="aa")

    def test_get_info_network_check(self):
        info = self.mock.client().get_info()
        self.assertEqual(info["chains"][0]["network"], "regtest")


class TestHttpApi(unittest.TestCase):
    def test_api_roundtrip(self):
        node = Node(Identity.generate(), clock=lambda: NOW)
        node.ledger.fund_account(node.node_id, 10000)
        srv = make_server(node, port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            def call(method, path, body=None):
                req = urllib.request.Request(
                    base + path, method=method,
                    data=json.dumps(body).encode() if body else None,
                    headers={"Content-Type": "application/json",
                             "Authorization": "Bearer " + srv.auth_token})
                with urllib.request.urlopen(req, timeout=5) as r:
                    return json.loads(r.read())
            self.assertTrue(call("GET", "/health")["ok"])
            out = call("POST", "/jobs/post",
                       {"title": "t", "spec": "s", "job_type": "code",
                        "budget_min": 100, "budget_max": 500,
                        "deadline_ts": NOW + 3600})
            self.assertIn("job_id", out)
            jobs = call("GET", "/jobs")["jobs"]
            self.assertEqual(len(jobs), 1)
            self.assertEqual(call("GET", "/wallet")
                             ["sim_balance_sats"], 10000)
            trust = call("GET", f"/trust/{node.node_id}")
            self.assertEqual(trust["settled_jobs"], 0)
            export = call("GET", "/board/export")
            self.assertEqual(len(export["envelopes"]), 1)
        finally:
            srv.shutdown()


class TestMcp(unittest.TestCase):
    def test_tools_list_and_call(self):
        node = Node(Identity.generate(), clock=lambda: NOW)
        resp = handle(node, {"jsonrpc": "2.0", "id": 1,
                             "method": "tools/list"})
        names = [t["name"] for t in resp["result"]["tools"]]
        self.assertIn("nodeb_jobs_list", names)
        inp = io.StringIO(json.dumps(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "nodeb_wallet", "arguments": {}}}) + "\n")
        out = io.StringIO()
        serve_stdio(node, inp=inp, out=out)
        self.assertIn("SIMULATED", out.getvalue())


if __name__ == "__main__":
    unittest.main()
