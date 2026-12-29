"""Local signed SIM board. Board content is inert data, including media references."""
from copy import deepcopy
from .envelope import canonical, make_envelope, sha256_hex, verify_envelope
from .policy import PolicyRefusal

FEES = {"thread": 100, "job": 250, "reply": 10, "bump": 25}
TREASURY = "router.darknet.ca"


def submit(node, request_id, kind, text="", parent="", media="", rail="SIMULATED"):
    with node.board.lock:
        if rail != "SIMULATED":
            raise ValueError("fees support SIMULATED only")
        if kind not in FEES or not all(isinstance(v, str) for v in
                                        (request_id, text, parent, media)):
            raise ValueError("invalid board fields")
        if (not 1 <= len(request_id) <= 96 or len(text) > 4096 or len(media) > 512
                or (kind != "bump" and not text.strip())):
            raise ValueError("invalid board request")
        if kind in ("reply", "bump"):
            root = node.forum.get(parent)
            if not root or root["status"] != "posted" or root["data"]["parent"]:
                raise ValueError("unknown thread")
        elif parent:
            raise ValueError("unexpected parent")
        data = dict(kind=kind, text=text, parent=parent, media=media,
                    request_id=request_id, rail=rail, treasury=TREASURY,
                    fee_sats=FEES[kind] + (50 if media else 0), untrusted=True,
                    owner=node.node_id)
        old = node.forum.get(request_id)
        if old:
            if old["data"] != data:
                raise ValueError("request ID already used")
            return deepcopy(old)
        digest = sha256_hex(canonical(data))
        row = dict(data=data, digest=digest, status="pending", needs_human=True)
        policy = node.policy
        check_enabled(policy)
        amount = data["fee_sats"]
        day = sum(r["data"]["fee_sats"] for r in node.forum.values()
                  if r["status"] == "posted" and node.clock() - r["receipt"]["ts"] < 86400)
        if (amount > policy.board_max_per_post or day + amount > policy.board_max_per_day
                or node.spent_today() + amount > policy.max_sats_per_day):
            node.forum[request_id] = row
            return deepcopy(row)
        return publish(node, row)


def check_enabled(policy):
    if policy.board_enabled is not True:
        raise PolicyRefusal("board kill switch active")


def decide(node, request_id, digest, approve):
    """Owner CLI only. The daemon and MCP never dispatch this function."""
    with node.board.lock:
        row = node.forum[request_id]
        if row["digest"] != digest or row["status"] != "pending":
            raise ValueError("stale decision")
        if approve is True:
            return publish(node, row)
        row.update(status="rejected", needs_human=False)
        return deepcopy(row)


def publish(node, row):
    check_enabled(node.policy)
    data = row["data"]
    if (row["digest"] != sha256_hex(canonical(data)) or data["owner"] != node.node_id
            or data["rail"] != "SIMULATED" or data["treasury"] != TREASURY
            or data["fee_sats"] != FEES[data["kind"]] + (50 if data["media"] else 0)):
        raise ValueError("changed board terms")
    fee = data["fee_sats"]
    if node.ledger.balance(node.node_id) < fee:
        raise ValueError("insufficient SIMULATED funds")
    receipt = make_envelope(node.identity, "BOARD_POST", data["request_id"],
                            deepcopy(data), ts=node.clock())
    if not verify_envelope(receipt):
        raise ValueError("invalid receipt")
    node.ledger.fund_account(node.node_id, -fee)
    node.ledger.fund_account(TREASURY, fee)
    node._spent.append((receipt["ts"], fee))
    row.update(status="posted", needs_human=False, receipt=receipt)
    node.forum[data["request_id"]] = row
    return deepcopy(row)


def view(node):
    return dict(rail="SIMULATED", treasury=TREASURY, untrusted=True,
                treasury_sats=node.ledger.balance(TREASURY),
                posts=deepcopy(list(node.forum.values())))


def validate(node):
    for key, row in node.forum.items():
        data = row["data"]
        if (key != data["request_id"] or data["owner"] != node.node_id or
                row["digest"] != sha256_hex(canonical(data)) or
                row["status"] not in ("posted", "pending", "rejected")):
            raise ValueError("corrupt board record")
        if row["status"] == "posted":
            receipt = row["receipt"]
            if (not verify_envelope(receipt) or receipt["type"] != "BOARD_POST"
                    or receipt["sender"] != node.node_id or receipt["payload"] != data
                    or receipt["job_id"] != key):
                raise ValueError("invalid board receipt")
