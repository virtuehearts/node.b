"""Jobs board: stores signed envelopes + capability cards.
The board verifies every signature on ingest — it can mute or drop,
but it cannot forge a post, bid, or rating."""
import json
import urllib.request

from .envelope import EnvelopeError, verify_envelope


class Board:
    def __init__(self):
        self.envelopes = {}   # hash -> env
        self.cards = {}       # node_id -> signed CAPABILITY_CARD env
        self.muted = set()

    def ingest(self, env):
        if not verify_envelope(env):
            raise EnvelopeError("board rejected envelope: bad signature")
        if env["sender"] in self.muted:
            raise EnvelopeError("board rejected envelope: sender muted")
        if env["hash"] in self.envelopes:
            return False  # already have it; gossip dedupe, not an error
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
                if e["job_id"] == job_id]
        # chain order via prev_hash links
        by_prev = {e["prev_hash"]: e for e in envs}
        out, cur = [], by_prev.get("")
        while cur is not None:
            out.append(cur)
            cur = by_prev.get(cur["hash"])
        return out

    def export(self):
        return {"envelopes": list(self.envelopes.values())}

    def import_export(self, data):
        added = 0
        for env in data.get("envelopes", []):
            try:
                added += 1 if self.ingest(env) else 0
            except EnvelopeError:
                continue  # forged gossip is dropped, never stored
        return added

    def sync_from(self, other_board):
        return self.import_export(other_board.export())

    def sync_from_url(self, base_url):
        with urllib.request.urlopen(base_url.rstrip("/") + "/board/export",
                                    timeout=10) as resp:
            return self.import_export(json.loads(resp.read()))

    def to_dict(self):
        return {"envelopes": list(self.envelopes.values()),
                "muted": sorted(self.muted)}

    @classmethod
    def from_dict(cls, d):
        b = cls()
        b.muted = set((d or {}).get("muted", []))
        b.import_export({"envelopes": (d or {}).get("envelopes", [])})
        return b
