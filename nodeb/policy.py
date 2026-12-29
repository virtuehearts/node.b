"""Owner policy fence. Code, outside any model. The agent negotiates
inside the fence; above cap parks for human approval, never proceeds."""
from dataclasses import dataclass, field


class PolicyRefusal(Exception):
    def __init__(self, reason, needs_human=False):
        super().__init__(reason)
        self.reason = reason
        self.needs_human = needs_human  # True = parked awaiting owner


@dataclass
class Policy:
    max_sats_per_job: int = 100_000
    max_sats_per_day: int = 250_000
    min_accept_price_sats: int = 100
    allowed_job_types: list = field(default_factory=list)  # empty = all
    allow: list = field(default_factory=list)   # empty = anyone not denied
    deny: list = field(default_factory=list)
    mute: list = field(default_factory=list)
    board_enabled: bool = True
    board_max_per_post: int = 250
    board_max_per_day: int = 1000

    def to_dict(self):
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d):
        return cls(**{k: v for k, v in (d or {}).items()
                      if k in cls.__dataclass_fields__})

    def _counterparty(self, node_id):
        if node_id in self.deny:
            raise PolicyRefusal(f"counterparty {node_id} is denied")
        if node_id in self.mute:
            raise PolicyRefusal(f"counterparty {node_id} is muted")
        if self.allow and node_id not in self.allow:
            raise PolicyRefusal(f"counterparty {node_id} not on allowlist")

    def _job_type(self, job_type):
        if self.allowed_job_types and job_type not in self.allowed_job_types:
            raise PolicyRefusal(f"job type {job_type!r} not allowed by owner")

    def check_spend(self, amount_sats, job_type, counterparty,
                    spent_today_sats=0, human_approved=False):
        self._counterparty(counterparty)
        self._job_type(job_type)
        if type(amount_sats) is not int or amount_sats <= 0:
            raise PolicyRefusal("amount must be positive sats")
        if amount_sats > self.max_sats_per_job and not human_approved:
            raise PolicyRefusal(
                f"{amount_sats} sats exceeds per-job cap "
                f"{self.max_sats_per_job}; parked for human approval",
                needs_human=True)
        if spent_today_sats + amount_sats > self.max_sats_per_day \
                and not human_approved:
            raise PolicyRefusal(
                f"daily cap {self.max_sats_per_day} sats would be exceeded; "
                "parked for human approval", needs_human=True)

    def check_earn(self, price_sats, job_type, counterparty):
        self._counterparty(counterparty)
        self._job_type(job_type)
        if price_sats < self.min_accept_price_sats:
            raise PolicyRefusal(
                f"{price_sats} sats below owner minimum "
                f"{self.min_accept_price_sats}")
