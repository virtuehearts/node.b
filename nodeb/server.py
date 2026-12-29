"""Localhost HTTP/JSON API + board gossip endpoints. Localhost only:
the daemon acts as its node, so do not expose it to a network."""
import json
import secrets
from .escrow import EscrowError
from .guard import read_request, Rate
from .forum import submit, view
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

from . import __version__
from .envelope import EnvelopeError
from .policy import PolicyRefusal


def make_server(node, store=None, host="127.0.0.1", port=0, *, token=None, rate=120):
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("node.b daemon binds localhost only in v0")

    if token is None:
        token = secrets.token_urlsafe(32)
    if len(token) < 32 or not token.isascii() or not token.isprintable():
        raise ValueError("daemon token must have at least 32 printable ASCII characters")
    limiter = Rate(rate)

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def _allowed(self):
            if not limiter.allow():
                self._send(429, {"error": "rate limited"})
                return False
            auth = self.headers.get_all("Authorization", [])
            if (len(auth) != 1 or not secrets.compare_digest(
                    auth[0].encode(), ("Bearer " + token).encode())):
                self._send(401, {"error": "daemon authentication required"})
                return False
            return True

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
            return read_request(self)

        def _save(self):
            if store:
                try:
                    store.save(node)
                except Exception:
                    self.server.unavailable = True
                    raise

        def do_GET(self):
            if not self._allowed():
                return
            if getattr(self.server, "unavailable", False):
                return self._send(503, {"error": "restart after storage failure"})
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
                         "post": c.post, "bids": c.bids, "untrusted": True,
                         "price_sats": c.price}
                        for jid, c in node.jobs.items()]})
                elif path == "/board/posts":
                    self._send(200, view(node))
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
            if not self._allowed():
                return
            if getattr(self.server, "unavailable", False):
                return self._send(503, {"error": "restart after storage failure"})
            path = urlparse(self.path).path
            try:
                b = self._body()
                if "human_approved" in b:
                    raise PolicyRefusal("owner approval is local only")
                if path == "/board/post":
                    out = submit(node, **b)
                elif path == "/board/ingest":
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
            except OSError:
                self._send(503, {"error": "storage or transport failure"})
            except (EnvelopeError, EscrowError, KeyError, IndexError, TypeError, AttributeError, ValueError) as e:
                self._send(400, {"error": str(e)})

    srv = HTTPServer((host, port), Handler)
    srv.auth_token = token
    return srv
