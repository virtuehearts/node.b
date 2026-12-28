"""Escrow abstraction + clearly-labelled SIMULATED sats ledger.

Hold-invoice shape, same as Lightning: buyer generates a preimage,
only its sha256 (payment_hash) is shared; the worker's hold invoice
locks buyer funds; revealing the preimage settles to the worker;
cancel refunds the buyer. The sim ledger proves the flow locally.
SIM sats are fictional and labelled SIMULATED everywhere they appear.
"""
import hashlib
import secrets


class EscrowError(Exception):
    pass


def new_preimage():
    pre = secrets.token_bytes(32)
    return pre, hashlib.sha256(pre).hexdigest()


class SimLedger:
    """Fictional sats. Never real money, never labelled as such."""

    rail = "SIMULATED"

    def __init__(self, balances=None):
        self.balances = dict(balances or {})   # node_id -> sim sats
        self.holds = {}                        # payment_hash -> hold dict

    def fund_account(self, node_id, sim_sats):
        self.balances[node_id] = self.balances.get(node_id, 0) + sim_sats

    def balance(self, node_id):
        return self.balances.get(node_id, 0)

    def create_hold(self, buyer, worker, amount_sats, payment_hash):
        if payment_hash in self.holds:
            raise EscrowError("hold already exists for this payment_hash")
        if self.balance(buyer) < amount_sats:
            raise EscrowError("insufficient SIMULATED balance")
        self.balances[buyer] -= amount_sats
        self.holds[payment_hash] = {
            "buyer": buyer, "worker": worker, "amount_sats": amount_sats,
            "payment_hash": payment_hash, "state": "HELD", "rail": self.rail,
        }
        return dict(self.holds[payment_hash])

    def settle(self, payment_hash, preimage: bytes):
        hold = self._hold(payment_hash)
        if hashlib.sha256(preimage).hexdigest() != payment_hash:
            raise EscrowError("preimage does not match payment_hash")
        hold["state"] = "SETTLED"
        self.balances[hold["worker"]] = \
            self.balances.get(hold["worker"], 0) + hold["amount_sats"]
        return {"rail": self.rail, "payment_hash": payment_hash,
                "preimage": preimage.hex(),
                "amount_sats": hold["amount_sats"],
                "label": "SIMULATED sats — not Bitcoin"}

    def cancel(self, payment_hash, reason=""):
        hold = self._hold(payment_hash)
        hold["state"] = "CANCELLED"
        self.balances[hold["buyer"]] = \
            self.balances.get(hold["buyer"], 0) + hold["amount_sats"]
        return {"rail": self.rail, "payment_hash": payment_hash,
                "amount_sats": hold["amount_sats"], "reason": reason,
                "label": "SIMULATED sats — not Bitcoin"}

    def _hold(self, payment_hash):
        hold = self.holds.get(payment_hash)
        if hold is None:
            raise EscrowError("unknown payment_hash")
        if hold["state"] != "HELD":
            raise EscrowError(f"hold already {hold['state']}")
        return hold

    def to_dict(self):
        return {"balances": self.balances, "holds": self.holds}

    @classmethod
    def from_dict(cls, d):
        led = cls((d or {}).get("balances"))
        led.holds = (d or {}).get("holds", {})
        return led
