"""Localhost HTTP/JSON API + board gossip endpoints. Localhost only:
the daemon acts as its node, so do not expose it to a network."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import __version__
from .envelope import EnvelopeError
from .policy import PolicyRefusal


def make_server(node, store=None, host="127.0.0.1", port=0):
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("node.b daemon binds localhost only in v0")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def _save(self):
            if store:
                store.save(node)

        def do_GET(self):
            path = urlparse(self.path).path
            try:
                if path in ("/", "/health"):
                    self._send(200, {"ok": True, "name": "node.b",
                                     "version": __version__,
                                     "by": "darknet.ca Labs",
                                     "author": "Jero, High Commander",
                                     "family": "CETI family of "
                                               "experiments",
                                     "node": node.node_id,
                                     "fingerprint":
                                         node.identity.fingerprint})
                elif path == "/jobs":
                    node.sync_board()
                    self._send(200, {"jobs": [
                        {"job_id": jid, "state": c.state,
                         "buyer": c.buyer, "worker": c.worker,
                         "post": c.post, "bids": c.bids,
                         "price_sats": c.price}
                        for jid, c in node.jobs.items()]})
                elif path == "/board/export":
                    self._send(200, node.board.export())
                elif path == "/board/cards":
                    self._send(200, {"cards":
                                     list(node.board.cards.values())})
                elif path == "/wallet":
                    self._send(200, node.wallet())
                elif path.startswith("/trust/"):
                    node.sync_board()
                    self._send(200, node.trust(path.split("/", 2)[2]))
                else:
                    self._send(404, {"error": "not found"})
            except Exception as e:  # noqa: BLE001 - API surface
                self._send(400, {"error": str(e)})

        def do_POST(self):
            path = urlparse(self.path).path
            try:
                b = self._body()
                if path == "/board/ingest":
                    added = node.board.import_export(
                        {"envelopes": b.get("envelopes", [b])})
                    node.sync_board()
                    out = {"ingested": added}
                elif path == "/jobs/post":
                    env = node.post_job(**b)
                    out = {"job_id": env["job_id"], "envelope": env}
                elif path == "/card":
                    out = {"envelope": node.capability_card(**b)}
                elif path.startswith("/jobs/"):
                    parts = path.strip("/").split("/")
                    job_id, action = parts[1], parts[2]
                    node.sync_board()
                    fn = {"bid": lambda: node.bid(job_id, **b),
                          "counter": lambda: node.counter(job_id, **b),
                          "accept": lambda: node.accept(job_id, **b),
                          "fund-sim": lambda: node.fund_escrow_sim(job_id),
                          "deliver": lambda: node.deliver(
                              job_id, b.get("text", "").encode(),
                              b.get("uri", "")),
                          "accept-delivery":
                              lambda: node.accept_delivery(job_id),
                          "dispute": lambda: node.dispute(
                              job_id, b.get("reason", "")),
                          "release-sim": lambda: node.release_sim(job_id),
                          "refund-sim": lambda: node.refund_sim(
                              job_id, b.get("reason", "")),
                          "rate": lambda: node.rate(job_id, **b)}[action]
                    out = {"envelope": fn(),
                           "state": node.jobs[job_id].state}
                else:
                    return self._send(404, {"error": "not found"})
                self._save()
                self._send(200, out)
            except PolicyRefusal as e:
                self._send(403, {"error": e.reason,
                                 "needs_human": e.needs_human})
            except (EnvelopeError, KeyError, TypeError, ValueError) as e:
                self._send(400, {"error": str(e)})

    return ThreadingHTTPServer((host, port), Handler)
