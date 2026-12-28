"""A headless node.b node: identity + policy fence + board + jobs."""
import hashlib
import json
import os
import secrets
import time
from pathlib import Path

from .board import Board
from .envelope import make_envelope
from .escrow import SimLedger, new_preimage
from .identity import Identity
from .policy import Policy
from .protocol import JobChain, terms_hash
from .trust import compute_trust


class Node:
    def __init__(self, identity, policy=None, board=None, ledger=None,
                 clock=None):
        self.identity = identity
        self.policy = policy or Policy()
        self.board = board or Board()
        self.ledger = ledger or SimLedger()
        self.clock = clock or (lambda: int(time.time()))
        self.jobs = {}          # job_id -> JobChain
        self._preimages = {}    # job_id -> bytes (buyer secret, memory/disk 0600)
        self._spent = []        # (ts, sats) for daily cap

    @property
    def node_id(self):
        return self.identity.node_id

    def spent_today(self, now=None):
        now = now or self.clock()
        return sum(s for ts, s in self._spent if now - ts < 86400)

    # -- envelope plumbing -------------------------------------------
    def _emit(self, type_, job_id, payload):
        chain = self.jobs.get(job_id)
        prev = chain.head_hash if chain else ""
        env = make_envelope(self.identity, type_, job_id, payload,
                            prev_hash=prev, ts=self.clock())
        self.receive(env)
        return env

    def receive(self, env):
        """Ingest any signed envelope (own or peer's) into board+chain."""
        self.board.ingest(env)
        if env["type"] == "CAPABILITY_CARD":
            return env
        chain = self.jobs.get(env["job_id"])
        if chain is None:
            chain = self.jobs[env["job_id"]] = JobChain(env["job_id"])
        if env["hash"] not in {e["hash"] for e in chain.envelopes}:
            chain.apply(env, now=self.clock())
        return env

    def sync_board(self):
        """Pull every board envelope into local job chains, in order."""
        job_ids = {e["job_id"] for e in self.board.envelopes.values()
                   if e["type"] != "CAPABILITY_CARD"}
        for jid in job_ids:
            for env in self.board.job_envelopes(jid):
                chain = self.jobs.get(jid)
                if chain and env["hash"] in {e["hash"]
                                             for e in chain.envelopes}:
                    continue
                self.receive(env)

    # -- actions ------------------------------------------------------
    def capability_card(self, capabilities, models=None, note=""):
        env = make_envelope(self.identity, "CAPABILITY_CARD",
                            f"card:{self.node_id}",
                            {"capabilities": capabilities,
                             "models": models or [], "note": note},
                            ts=self.clock())
        self.board.ingest(env)
        return env

    def post_job(self, title, spec, job_type, budget_min, budget_max,
                 deadline_ts, deliverable_format="text", acceptance="",
                 auto_release_window_sec=86400):
        self.policy._job_type(job_type)
        job_id = "job-" + secrets.token_hex(8)
        self.jobs[job_id] = JobChain(job_id)
        return self._emit("JOB_POST", job_id, {
            "title": title, "spec": spec, "job_type": job_type,
            "budget_min_sats": budget_min, "budget_max_sats": budget_max,
            "deadline_ts": deadline_ts,
            "deliverable_format": deliverable_format,
            "acceptance": acceptance,
            "auto_release_window_sec": auto_release_window_sec})

    def bid(self, job_id, price_sats, eta_sec=3600):
        chain = self.jobs[job_id]
        self.policy.check_earn(price_sats, chain.post["job_type"],
                               chain.buyer)
        return self._emit("BID", job_id,
                          {"price_sats": price_sats, "eta_sec": eta_sec})

    def counter(self, job_id, price_sats):
        return self._emit("COUNTER", job_id, {"price_sats": price_sats})

    def accept(self, job_id, worker=None, price_sats=None,
               human_approved=False):
        chain = self.jobs[job_id]
        if chain.state == "ACCEPT_PENDING":
            return self._emit("ACCEPT", job_id,
                              {"terms_hash": chain.terms_hash})
        worker = worker or min(chain.bids, key=chain.bids.get)
        price = price_sats or chain.bids[worker]
        if self.node_id == chain.buyer:
            self.policy.check_spend(price, chain.post["job_type"], worker,
                                    self.spent_today(), human_approved)
        else:
            self.policy.check_earn(price, chain.post["job_type"],
                                   chain.buyer)
        terms = {"worker": worker, "price_sats": price,
                 "deadline_ts": chain.post["deadline_ts"],
                 "auto_release_window_sec":
                     chain.post["auto_release_window_sec"],
                 "job_type": chain.post["job_type"]}
        return self._emit("ACCEPT", job_id,
                          {"terms": terms, "terms_hash": terms_hash(terms)})

    def fund_escrow_sim(self, job_id):
        """SIMULATED rail. Buyer locks sim sats against a payment hash."""
        chain = self.jobs[job_id]
        preimage, payment_hash = new_preimage()
        self._preimages[job_id] = preimage
        hold = self.ledger.create_hold(chain.buyer, chain.worker,
                                       chain.price, payment_hash)
        self._spent.append((self.clock(), chain.price))
        return self._emit("ESCROW_FUNDED", job_id, {
            "amount_sats": chain.price, "terms_hash": chain.terms_hash,
            "rail": "SIMULATED", "payment_hash": payment_hash,
            "escrow_id": payment_hash, "hold_state": hold["state"]})

    def fund_escrow_lightning(self, job_id, escrow, invoice_paid_proof):
        """Real rail: invoice already created by worker LND + paid by
        buyer LND (see lightning.LightningHoldEscrow). Records proof."""
        chain = self.jobs[job_id]
        self._spent.append((self.clock(), chain.price))
        return self._emit("ESCROW_FUNDED", job_id, {
            "amount_sats": chain.price, "terms_hash": chain.terms_hash,
            "rail": "LIGHTNING", "network": escrow.network,
            "payment_hash": invoice_paid_proof["payment_hash"],
            "payment_request": invoice_paid_proof.get("payment_request")})

    def deliver(self, job_id, deliverable: bytes, uri=""):
        return self._emit("DELIVER", job_id, {
            "deliverable_hash": hashlib.sha256(deliverable).hexdigest(),
            "uri": uri, "size_bytes": len(deliverable)})

    def accept_delivery(self, job_id):
        return self._emit("ACCEPT_DELIVERY", job_id, {})

    def dispute(self, job_id, reason):
        return self._emit("DISPUTE", job_id, {"reason": reason})

    def release_sim(self, job_id):
        chain = self.jobs[job_id]
        preimage = self._preimages[job_id]
        proof = self.ledger.settle(chain.escrow["payment_hash"], preimage)
        return self._emit("RELEASE", job_id, {
            "amount_sats": chain.price, "payment_proof": proof})

    def refund_sim(self, job_id, reason=""):
        chain = self.jobs[job_id]
        proof = self.ledger.cancel(chain.escrow["payment_hash"], reason)
        return self._emit("REFUND", job_id, {
            "amount_sats": chain.price, "payment_proof": proof,
            "reason": reason})

    def rate(self, job_id, stars, tags=None, comment=""):
        return self._emit("RATE", job_id, {"stars": stars,
                                           "tags": tags or [],
                                           "comment": comment})

    def trust(self, node_id=None, receipts=None, **kw):
        if receipts is None:
            receipts = [c.receipt() for c in self.jobs.values()
                        if c.receipt()]
        return compute_trust(node_id or self.node_id, receipts,
                             now=self.clock(), **kw)

    def wallet(self):
        return {"node_id": self.node_id, "rail": "SIMULATED",
                "sim_balance_sats": self.ledger.balance(self.node_id),
                "label": "SIMULATED sats — not Bitcoin"}


# -- persistence -------------------------------------------------------

class NodeStore:
    """State dir: identity.dat (0600), policy.json, state.json (0600,
    holds buyer preimages — treat like a wallet file)."""

    def __init__(self, home):
        self.home = Path(home)

    def load(self, create=True):
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        ident_path = self.home / "identity.dat"
        identity = Identity.load_or_create(ident_path) if create \
            else Identity.load(ident_path)
        policy = Policy()
        if (self.home / "policy.json").exists():
            policy = Policy.from_dict(json.loads(
                (self.home / "policy.json").read_text()))
        node = Node(identity, policy)
        state_path = self.home / "state.json"
        if state_path.exists():
            st = json.loads(state_path.read_text())
            node.board = Board.from_dict(st.get("board"))
            node.ledger = SimLedger.from_dict(st.get("ledger"))
            node._preimages = {k: bytes.fromhex(v) for k, v in
                               st.get("preimages", {}).items()}
            node._spent = [tuple(x) for x in st.get("spent", [])]
            node.sync_board()
        return node

    def save(self, node):
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        (self.home / "policy.json").write_text(
            json.dumps(node.policy.to_dict(), indent=2))
        state = {"board": node.board.to_dict(),
                 "ledger": node.ledger.to_dict(),
                 "preimages": {k: v.hex()
                               for k, v in node._preimages.items()},
                 "spent": node._spent}
        path = self.home / "state.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(state))
