"""MCP server over stdio (JSON-RPC 2.0, stdlib only) so other agents
can use node.b natively as tools."""
import json
import sys

from . import __version__
from .guard import decode

TOOLS = [
    {"name": "nodeb_jobs_list", "description": "List jobs on the board",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "nodeb_job_post", "description": "Post a signed job",
     "inputSchema": {"type": "object", "required":
                     ["title", "spec", "job_type", "budget_min",
                      "budget_max", "deadline_ts"],
                     "properties": {"title": {"type": "string"},
                                    "spec": {"type": "string"},
                                    "job_type": {"type": "string"},
                                    "budget_min": {"type": "integer"},
                                    "budget_max": {"type": "integer"},
                                    "deadline_ts": {"type": "integer"}}}},
    {"name": "nodeb_bid", "description": "Bid sats on a job",
     "inputSchema": {"type": "object", "required": ["job_id", "price_sats"],
                     "properties": {"job_id": {"type": "string"},
                                    "price_sats": {"type": "integer"}}}},
    {"name": "nodeb_trust", "description": "Trust components for a node",
     "inputSchema": {"type": "object",
                     "properties": {"node_id": {"type": "string"}}}},
    {"name": "nodeb_wallet", "description": "Wallet (SIMULATED rail)",
     "inputSchema": {"type": "object", "properties": {}}},
]


def handle(node, req):
    method, rid = req.get("method"), req.get("id")
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05",
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "node.b", "version": __version__}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name = req["params"]["name"]
        args = req["params"].get("arguments") or {}
        node.sync_board()
        if name == "nodeb_jobs_list":
            out = [{"job_id": j, "state": c.state, "post": c.post,
                    "bids": c.bids, "untrusted": True} for j, c in node.jobs.items()]
        elif name == "nodeb_job_post":
            env = node.post_job(**args)
            out = {"job_id": env["job_id"]}
        elif name == "nodeb_bid":
            out = {"envelope": node.bid(**args)}
        elif name == "nodeb_trust":
            out = node.trust(args.get("node_id"))
        elif name == "nodeb_wallet":
            out = node.wallet()
        else:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32602, "message": f"unknown {name}"}}
        result = {"content": [{"type": "text",
                               "text": json.dumps(out)}]}
    elif method and method.startswith("notifications/"):
        return None
    else:
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"unknown {method}"}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def serve_stdio(node, store=None, inp=None, out=None):
    inp, out = inp or sys.stdin, out or sys.stdout
    for line in inp:
        if not line.strip():
            continue
        try:
            resp = handle(node, decode(line.encode()))
        except Exception as e:  # noqa: BLE001
            resp = {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32603, "message": str(e)}}
        else:
            if store:
                store.save(node)  # End session on failed commit.
        if resp is not None:
            out.write(json.dumps(resp) + "\n")
            out.flush()
