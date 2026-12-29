"""Job state machine over signed envelopes.

States: POSTED -> NEGOTIATING -> ACCEPTED (both signed terms)
-> ESCROW_FUNDED -> DELIVERED -> DELIVERY_ACCEPTED -> SETTLED
plus DISPUTED, REFUNDED. RATE only after SETTLED, once per side.
Timeouts evaluated with an injected clock (`now`), never wall time
hidden inside transitions.
"""
from .envelope import EnvelopeError, canonical, sha256_hex, verify_envelope


class ReplayError(EnvelopeError):
    pass


class TransitionError(EnvelopeError):
    pass


def terms_hash(terms) -> str:
    return sha256_hex(canonical(terms))


class JobChain:
    def __init__(self, job_id):
        self.job_id = job_id
        self.envelopes = []
        self.state = "EMPTY"
        self.buyer = None
        self.worker = None
        self.post = None
        self.bids = {}          # node_id -> price
        self.terms = None
        self.terms_hash = None
        self._accept_sigs = set()
        self.escrow = None
        self.delivery = None
        self.delivered_ts = None
        self.dispute = None
        self.release = None
        self.ratings = {}       # rater node_id -> payload
        self._seen_hashes = set()
        self._seen_nonces = set()   # (sender, nonce)

    # -- helpers -----------------------------------------------------
    @property
    def head_hash(self):
        return self.envelopes[-1]["hash"] if self.envelopes else ""

    @property
    def price(self):
        return self.terms["price_sats"] if self.terms else None

    def _require(self, cond, msg):
        if not cond:
            raise TransitionError(msg)

    # -- main entry --------------------------------------------------
    def apply(self, env, now=None):
        if not verify_envelope(env):
            raise EnvelopeError("bad signature/hash/sender binding")
        if env["job_id"] != self.job_id:
            raise TransitionError("envelope is for a different job")
        if env["hash"] in self._seen_hashes or \
                (env["sender"], env["nonce"]) in self._seen_nonces:
            raise ReplayError("replayed envelope refused")
        if self.envelopes and env["prev_hash"] != self.head_hash:
            raise TransitionError("prev_hash does not chain to head")
        if not self.envelopes and env["prev_hash"]:
            raise TransitionError("first envelope must have empty prev_hash")
        handler = getattr(self, "_on_" + env["type"].lower(), None)
        if handler is None:
            raise TransitionError(f"{env['type']} not valid in a job chain")
        handler(env, now)
        self.envelopes.append(env)
        self._seen_hashes.add(env["hash"])
        self._seen_nonces.add((env["sender"], env["nonce"]))
        return self.state

    # -- transitions -------------------------------------------------
    def _on_job_post(self, env, now):
        self._require(self.state == "EMPTY", "job already posted")
        p = env["payload"]
        for k in ("title", "spec", "job_type", "budget_min_sats",
                  "budget_max_sats", "deadline_ts"):
            self._require(k in p, f"JOB_POST missing {k}")
        self._require(all(type(p[k]) is int for k in (
            "deadline_ts", "budget_min_sats", "budget_max_sats")) and
            all(isinstance(p[k], str) for k in ("title", "spec", "job_type")) and
            type(p.get("auto_release_window_sec")) is int and
            p["auto_release_window_sec"] > 0, "bad job fields")
        self._require(0 < p["budget_min_sats"] <= p["budget_max_sats"],
                      "bad budget range")
        self.buyer, self.post, self.state = env["sender"], p, "POSTED"

    def _on_bid(self, env, now):
        self._require(self.state in ("POSTED", "NEGOTIATING"),
                      f"cannot bid in state {self.state}")
        self._require(env["sender"] != self.buyer, "buyer cannot bid")
        price = env["payload"].get("price_sats", 0)
        self._require(type(price) is int and price > 0, "bad bid price")
        self.bids[env["sender"]] = price
        self.state = "NEGOTIATING"

    def _on_counter(self, env, now):
        self._require(self.state in ("POSTED", "NEGOTIATING"),
                      f"cannot counter in state {self.state}")
        self._require(env["sender"] == self.buyer or env["sender"] in self.bids,
                      "only buyer or a bidder may counter")
        price = env["payload"].get("price_sats", 0)
        self._require(type(price) is int and price > 0, "bad counter price")
        if env["sender"] != self.buyer:
            self.bids[env["sender"]] = price
        self.state = "NEGOTIATING"

    def _on_accept(self, env, now):
        p = env["payload"]
        if self.state in ("POSTED", "NEGOTIATING"):
            terms = p.get("terms") or {}
            for k in ("worker", "price_sats", "deadline_ts",
                      "auto_release_window_sec"):
                self._require(k in terms, f"terms missing {k}")
            self._require(isinstance(terms, dict) and
                          type(terms["price_sats"]) is int and terms["price_sats"] > 0
                          and isinstance(terms["worker"], str) and
                          all(terms.get(k) == self.post[k] for k in
                              ("deadline_ts", "auto_release_window_sec", "job_type")),
                          "invalid terms")
            self._require(terms["worker"] in self.bids,
                          "accepted worker never bid")
            self._require(env["sender"] in (self.buyer, terms["worker"]),
                          "only buyer or chosen worker may accept")
            self._require(p.get("terms_hash") == terms_hash(terms),
                          "terms_hash mismatch")
            self.terms, self.terms_hash = terms, p["terms_hash"]
            self.worker = terms["worker"]
            self._accept_sigs = {env["sender"]}
            self.state = "ACCEPT_PENDING"
        elif self.state == "ACCEPT_PENDING":
            self._require(p.get("terms_hash") == self.terms_hash,
                          "countersignature is for different terms")
            self._require(env["sender"] in (self.buyer, self.worker),
                          "only buyer or worker may countersign")
            self._require(env["sender"] not in self._accept_sigs,
                          "same side signed twice; need the other side")
            self._accept_sigs.add(env["sender"])
            self.state = "ACCEPTED"   # terms hash now fixed for both
        else:
            raise TransitionError(f"cannot accept in state {self.state}")

    def _on_escrow_funded(self, env, now):
        self._require(self.state == "ACCEPTED",
                      "escrow only after both sides accept terms")
        self._require(env["sender"] == self.buyer, "only buyer funds escrow")
        p = env["payload"]
        self._require(p.get("amount_sats") == self.price,
                      "escrow amount must equal agreed price")
        self._require(p.get("terms_hash") == self.terms_hash,
                      "escrow not bound to agreed terms")
        self._require(p.get("rail") in ("SIMULATED", "LIGHTNING") and
                      p.get("network") in (("regtest", "signet", "testnet", "simnet")
                      if p["rail"] == "LIGHTNING" else (None, "local")),
                      "unsupported escrow network")
        self.escrow, self.state = p, "ESCROW_FUNDED"

    def _on_deliver(self, env, now):
        self._require(self.state == "ESCROW_FUNDED",
                      "no delivery before escrow is funded")
        self._require(env["sender"] == self.worker, "only worker delivers")
        self._require(bool(env["payload"].get("deliverable_hash")),
                      "delivery needs a deliverable hash")
        self.delivery = env["payload"]
        self.delivered_ts = env["ts"]
        self.state = "DELIVERED"

    def _on_accept_delivery(self, env, now):
        self._require(self.state == "DELIVERED", "nothing to accept")
        self._require(env["sender"] == self.buyer, "only buyer accepts")
        self.state = "DELIVERY_ACCEPTED"

    def _on_dispute(self, env, now):
        self._require(self.state in ("DELIVERED", "ESCROW_FUNDED"),
                      f"cannot dispute in state {self.state}")
        self._require(env["sender"] in (self.buyer, self.worker),
                      "only a party may dispute")
        self.dispute, self.state = env["payload"], "DISPUTED"

    def _on_release(self, env, now):
        p = env["payload"]
        auto = (self.state == "DELIVERED" and now is not None and
                now >= self.delivered_ts +
                self.terms["auto_release_window_sec"] and
                env["sender"] == self.worker)
        self._require(self.state == "DELIVERY_ACCEPTED" or auto,
                      "release needs accepted delivery, or the "
                      "auto-release window to have elapsed")
        self._require(env["sender"] in (self.buyer, self.worker),
                      "only a party may release")
        self._require(p.get("amount_sats") == self.price, "bad release amount")
        self._require(bool(p.get("payment_proof")),
                      "release needs a payment proof slot filled")
        self.release, self.state = p, "SETTLED"

    def _on_refund(self, env, now):
        p = env["payload"]
        deadline_passed = (now is not None and
                           now > self.terms["deadline_ts"] and
                           self.state == "ESCROW_FUNDED")
        self._require(self.state == "DISPUTED" or deadline_passed,
                      "refund needs a dispute or a missed deadline")
        self._require(env["sender"] in (self.buyer, self.worker),
                      "only a party may refund")
        self._require(bool(p.get("payment_proof")),
                      "refund needs a payment proof slot filled")
        self.release, self.state = p, "REFUNDED"

    def _on_rate(self, env, now):
        self._require(self.state == "SETTLED",
                      "rating is only possible after settlement")
        self._require(env["sender"] in (self.buyer, self.worker),
                      "only a party may rate")
        self._require(env["sender"] not in self.ratings,
                      "already rated; ratings are permanent")
        stars = env["payload"].get("stars")
        self._require(isinstance(stars, int) and 1 <= stars <= 5,
                      "stars must be 1..5")
        self.ratings[env["sender"]] = env["payload"]

    # -- timeouts ----------------------------------------------------
    def timeout_action(self, now):
        """What silence means at time `now`. Returns None or an action."""
        if self.state == "ESCROW_FUNDED" and self.terms and \
                now > self.terms["deadline_ts"]:
            return "REFUND_NO_DELIVERY"
        if self.state == "DELIVERED" and \
                now >= self.delivered_ts + \
                self.terms["auto_release_window_sec"]:
            return "AUTO_RELEASE"
        return None

    def receipt(self):
        """Settled receipt for trust computation; None unless settled."""
        if self.state not in ("SETTLED", "REFUNDED"):
            return None
        return {
            "receipt_id": self.envelopes[-1]["hash"],
            "job_id": self.job_id,
            "buyer": self.buyer, "worker": self.worker,
            "amount_sats": self.price,
            "settled_ts": self.envelopes[-1]["ts"],
            "outcome": self.state,
            "disputed": self.dispute is not None,
            "ratings": {k: v["stars"] for k, v in self.ratings.items()},
            "payment_proof": (self.release or {}).get("payment_proof"),
            "anchored": False,
        }
