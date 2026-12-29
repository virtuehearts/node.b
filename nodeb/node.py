"""A headless node.b node: identity + policy fence + board + jobs."""
import hashlib
import json
from copy import deepcopy
from functools import wraps

from .storage import exclusive, replace_json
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
from .wallet_ledger import apply_wallet_envelopes, ledger_view


def serial(fn):
    @wraps(fn)
    def run(self, *args, **kwargs):
        with self.board.lock:
            return fn(self, *args, **kwargs)
    return run


class Node:
    def __init__(self, identity, policy=None, board=None, ledger=None,
                 clock=None):
        self.identity = identity
        self.policy = policy or Policy()
        self.board = board or Board()
        self.ledger = ledger or SimLedger()
        self.clock = clock or (lambda: int(time.time()))
        self.forum = {}
        self.revision = 0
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
    @serial
    def _emit(self, type_, job_id, payload):
        chain = self.jobs.get(job_id)
        prev = chain.head_hash if chain else ""
        env = make_envelope(self.identity, type_, job_id, payload,
                            prev_hash=prev, ts=self.clock())
        self.receive(env)
        return env

    @serial
    def receive(self, env):
        """Ingest any signed envelope (own or peer's) into board+chain."""
        if env["type"] in ("CAPABILITY_CARD", "WALLET_BIND", "WALLET_REVOKE"):
            self.board.ingest(env)
            return env
        chain = self.jobs.get(env["job_id"])
        if chain is None:
            chain = JobChain(env["job_id"])
        if env["hash"] not in {e["hash"] for e in chain.envelopes}:
            candidate = deepcopy(chain)
            candidate.apply(deepcopy(env), now=self.clock())
            self.board.ingest(env)
            chain.__dict__.update(candidate.__dict__)
            self.jobs[env["job_id"]] = chain
        return env

    @serial
    def sync_board(self):
        """Pull every board envelope into local job chains, in order."""
        job_ids = {e["job_id"] for e in self.board.envelopes.values()
                   if e["type"] not in ("CAPABILITY_CARD",
                                        "WALLET_BIND", "WALLET_REVOKE")}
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

    @serial
    def post_job(self, title, spec, job_type, budget_min, budget_max,
                 deadline_ts, deliverable_format="text", acceptance="",
                 auto_release_window_sec=86400):
        self.policy._job_type(job_type)
        job_id = "job-" + secrets.token_hex(8)
        return self._emit("JOB_POST", job_id, {
            "title": title, "spec": spec, "job_type": job_type,
            "budget_min_sats": budget_min, "budget_max_sats": budget_max,
            "deadline_ts": deadline_ts,
            "deliverable_format": deliverable_format,
            "acceptance": acceptance,
            "auto_release_window_sec": auto_release_window_sec})

    @serial
    def bid(self, job_id, price_sats, eta_sec=3600):
        chain = self.jobs[job_id]
        self.policy.check_earn(price_sats, chain.post["job_type"],
                               chain.buyer)
        return self._emit("BID", job_id,
                          {"price_sats": price_sats, "eta_sec": eta_sec})

    @serial
    def counter(self, job_id, price_sats):
        return self._emit("COUNTER", job_id, {"price_sats": price_sats})

    @serial
    def accept(self, job_id, worker=None, price_sats=None,
               human_approved=False):
        chain = self.jobs[job_id]
        if chain.state == "ACCEPT_PENDING":
            if ((worker is not None and worker != chain.worker) or
                    (price_sats is not None and price_sats != chain.price)):
                raise ValueError("terms changed")
            if self.node_id == chain.buyer:
                self.policy.check_spend(chain.price, chain.post["job_type"],
                                        chain.worker, self.spent_today(), human_approved)
            else:
                self.policy.check_earn(chain.price, chain.post["job_type"], chain.buyer)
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

    @serial
    def fund_escrow_sim(self, job_id):
        """SIMULATED rail. Buyer locks sim sats against a payment hash."""
        chain = self.jobs[job_id]
        if chain.state != "ACCEPTED" or self.node_id != chain.buyer:
            raise ValueError("buyer must fund accepted terms once")
        self.policy.check_spend(chain.price, chain.post["job_type"], chain.worker,
                                self.spent_today())
        preimage, payment_hash = new_preimage()
        ledger = deepcopy(self.ledger)
        hold = ledger.create_hold(chain.buyer, chain.worker,
                                       chain.price, payment_hash)
        env = self._emit("ESCROW_FUNDED", job_id, {
            "amount_sats": chain.price, "terms_hash": chain.terms_hash,
            "rail": "SIMULATED", "payment_hash": payment_hash,
            "escrow_id": payment_hash, "hold_state": hold["state"]})
        self.ledger.__dict__.update(ledger.__dict__)
        self._spent.append((self.clock(), chain.price))
        self._preimages[job_id] = preimage
        return env

    @serial
    def fund_escrow_lightning(self, job_id, escrow, invoice_paid_proof):
        """Real rail: invoice already created by worker LND + paid by
        buyer LND (see lightning.LightningHoldEscrow). Records proof."""
        chain = self.jobs[job_id]
        if escrow.network not in ("regtest", "signet", "testnet", "simnet"):
            raise ValueError("unsupported network")
        env = self._emit("ESCROW_FUNDED", job_id, {
            "amount_sats": chain.price, "terms_hash": chain.terms_hash,
            "rail": "LIGHTNING", "network": escrow.network,
            "payment_hash": invoice_paid_proof["payment_hash"],
            "payment_request": invoice_paid_proof.get("payment_request")})
        self._spent.append((self.clock(), chain.price))
        return env

    def deliver(self, job_id, deliverable: bytes, uri=""):
        return self._emit("DELIVER", job_id, {
            "deliverable_hash": hashlib.sha256(deliverable).hexdigest(),
            "uri": uri, "size_bytes": len(deliverable)})

    def accept_delivery(self, job_id):
        return self._emit("ACCEPT_DELIVERY", job_id, {})

    def dispute(self, job_id, reason):
        return self._emit("DISPUTE", job_id, {"reason": reason})

    @serial
    def release_sim(self, job_id):
        chain = self.jobs[job_id]
        preimage = self._preimages[job_id]
        ledger = deepcopy(self.ledger)
        proof = ledger.settle(chain.escrow["payment_hash"], preimage)
        env = self._emit("RELEASE", job_id, {
            "amount_sats": chain.price, "payment_proof": proof})

        self.ledger.__dict__.update(ledger.__dict__)
        return env

    @serial
    def refund_sim(self, job_id, reason=""):
        chain = self.jobs[job_id]
        ledger = deepcopy(self.ledger)
        proof = ledger.cancel(chain.escrow["payment_hash"], reason)
        env = self._emit("REFUND", job_id, {
            "amount_sats": chain.price, "payment_proof": proof,
            "reason": reason})

        self.ledger.__dict__.update(ledger.__dict__)
        return env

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


    @serial
    def bind_wallet(self, rail, network, wallet_id, caps=None,
                    valid_until=None):
        """Identity signs a WALLET_BIND. Never includes private material.
        Caps are recorded; enforcement stays in policy.py (outside model)."""
        if (rail, network) not in {("SIMULATED", "local"), ("regtest", "regtest"), ("signet", "signet")}:
            raise ValueError("rail must be SIMULATED, regtest, or signet")
        payload = {
            "rail": rail,
            "network": network,
            "wallet_id": wallet_id,
            "caps": caps or {},
            "valid_until": valid_until,
        }
        return self._emit("WALLET_BIND", "wallet", payload)

    @serial
    def revoke_wallet(self, wallet_id=None, wallet_key=None,
                      binding_hash=None, reason=""):
        payload = {"reason": reason}
        if wallet_key:
            payload["wallet_key"] = wallet_key
        if wallet_id:
            payload["wallet_id"] = wallet_id
        if binding_hash:
            payload["binding_hash"] = binding_hash
        return self._emit("WALLET_REVOKE", "wallet", payload)

    @serial
    def wallet_ledger(self, now=None):
        """Identity ledger: bindings + balances computed from signed
        envelopes and receipts only."""
        now = now if now is not None else self.clock()
        envs = list(self.board.envelopes.values())
        state = apply_wallet_envelopes(envs, self.node_id, now)
        receipts = [c.receipt() for c in self.jobs.values() if c.receipt()]
        result = ledger_view(self.node_id, state, receipts,
                           sim_ledger=self.ledger,
                           rail_label="SIMULATED")
        result["board_fees_sats"] = sum(
            row["data"]["fee_sats"] for row in self.forum.values()
            if row["status"] == "posted" and row["data"]["owner"] == self.node_id)
        return result

    def wallet(self):
        view = self.wallet_ledger()
        return {
            "node_id": self.node_id,
            "rail": "SIMULATED",
            "sim_balance_sats": self.ledger.balance(self.node_id),
            "label": "SIMULATED sats — not Bitcoin",
            "board_fees_sats": view["board_fees_sats"],
            "bindings_active": view["bindings_active"],
            "earned_sats": view["earned_sats"],
            "spent_sats": view["spent_sats"],
            "settled_jobs": view["settled_jobs"],
            "active_bindings": view["active_bindings"],
        }


# -- persistence -------------------------------------------------------

class NodeStore:
    """State dir: identity.dat (0600), policy.json, state.json (0600,
    holds buyer preimages — treat like a wallet file)."""

    def __init__(self, home):
        self.home = Path(home)

    def load(self, create=True):
        with exclusive(self.home):
            return self._load(create)

    def _load(self, create):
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
            node.revision = st.get("revision", 0)
            node.forum = st.get("forum", {})
            from .forum import validate
            validate(node)
            node.board = Board.from_dict(st.get("board"))
            node.ledger = SimLedger.from_dict(st.get("ledger"))
            node._preimages = {k: bytes.fromhex(v) for k, v in
                               st.get("preimages", {}).items()}
            node._spent = [tuple(x) for x in st.get("spent", [])]
            node.sync_board()
        return node

    def save(self, node):
        with node.board.lock, exclusive(self.home):
            path = self.home / "state.json"
            revision = json.loads(path.read_text()).get("revision", 0) if path.exists() else 0
            if revision != node.revision:
                raise ValueError("stale writer, reload node home")
            policy = self.home / "policy.json"
            if not policy.exists():
                replace_json(policy, node.policy.to_dict())
            state = {"board": node.board.to_dict(), "ledger": node.ledger.to_dict(),
                     "revision": revision + 1, "forum": node.forum,
                     "preimages": {k: v.hex() for k, v in node._preimages.items()},
                     "spent": node._spent}
            replace_json(path, state)
            node.revision += 1
