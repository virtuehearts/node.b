"""Jobs board: stores signed envelopes + capability cards.
The board verifies every signature on ingest — it can mute or drop,
but it cannot forge a post, bid, or rating."""
from copy import deepcopy
from threading import RLock
import time

from .protocol import JobChain

from .guard import fetch_board

from .envelope import EnvelopeError, verify_envelope


class Board:
    def __init__(self):
        self.envelopes = {}   # hash -> env
        self.cards = {}       # node_id -> signed CAPABILITY_CARD env
        self.muted = set()
        self.lock = RLock()
        self.nonces = set()
        self.chains = {}

    def ingest(self, env):
        with self.lock:
            return self._ingest(env)

    def _ingest(self, env):
        if not verify_envelope(env) or env["type"] == "BOARD_POST":
            raise EnvelopeError("board rejected envelope: bad signature")
        if env["sender"] in self.muted:
            raise EnvelopeError("board rejected envelope: sender muted")
        if env["hash"] in self.envelopes:
            return False  # already have it; gossip dedupe, not an error
        nonce = env["sender"], env["nonce"]
        if nonce in self.nonces:
            raise EnvelopeError("sender nonce already used")
        if env["type"] == "WALLET_BIND":
            p = env["payload"]
            if (p.get("rail"), p.get("network")) not in (
                    ("SIMULATED", "local"), ("regtest", "regtest"), ("signet", "signet")):
                raise EnvelopeError("invalid wallet network")
        if env["type"] not in ("CAPABILITY_CARD", "WALLET_BIND", "WALLET_REVOKE"):
            job = env["job_id"]
            candidate = deepcopy(self.chains.get(job, JobChain(job)))
            if (env["type"] in ("REFUND", "RELEASE") and candidate.escrow
                    and candidate.escrow.get("rail") == "SIMULATED"
                    and env["sender"] != candidate.buyer):
                raise EnvelopeError("only the SIM ledger owner can finalize")
            try:
                candidate.apply(deepcopy(env), now=int(time.time()))
            except (TypeError, KeyError, AttributeError) as exc:
                raise EnvelopeError("invalid job fields") from exc
            self.chains[job] = candidate
        self.nonces.add(nonce)
        env = deepcopy(env)
        if env["type"] == "CAPABILITY_CARD":
            self.cards[env["sender"]] = env
        self.envelopes[env["hash"]] = env
        return True

    def jobs(self):
        posts = [e for e in self.envelopes.values()
                 if e["type"] == "JOB_POST"]
        return sorted(posts, key=lambda e: e["ts"])

    def job_envelopes(self, job_id):
        envs = [e for e in self.envelopes.values()
                if e["job_id"] == job_id and e["type"] not in
                ("CAPABILITY_CARD", "WALLET_BIND", "WALLET_REVOKE")]
        # chain order via prev_hash links
        by_prev = {e["prev_hash"]: e for e in envs}
        out, cur = [], by_prev.get("")
        while cur is not None:
            out.append(cur)
            cur = by_prev.get(cur["hash"])
        return out

    def export(self):
        return {"envelopes": deepcopy(list(self.envelopes.values()))}

    def import_export(self, data):
        added = 0
        items = data.get("envelopes", [])
        if not isinstance(items, list) or len(items) > 512:
            raise EnvelopeError("invalid gossip batch")
        for env in items:
            try:
                added += 1 if self.ingest(env) else 0
            except EnvelopeError:
                continue  # forged gossip is dropped, never stored
        return added

    def sync_from(self, other_board):
        return self.import_export(other_board.export())

    def sync_from_url(self, base_url):
        return self.import_export(fetch_board(base_url))

    def to_dict(self):
        return {"envelopes": list(self.envelopes.values()),
                "muted": sorted(self.muted)}

    @classmethod
    def from_dict(cls, d):
        b = cls()
        for env in (d or {}).get("envelopes", []):
            b.ingest(env)
        b.muted = set((d or {}).get("muted", []))
        return b
