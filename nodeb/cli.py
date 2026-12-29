"""nodeb CLI. Usage: python3 -m nodeb --home DIR <command> ..."""
import argparse
import os
import json
import sys
import time

from . import __version__
from .client import serve_client
from .mcp import serve_stdio
from .forum import decide, submit, view
from .node import NodeStore
from .policy import PolicyRefusal
from .server import make_server


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="nodeb",
        description="node.b — headless CETI-node for agents, "
                    "by darknet.ca Labs. By Jero, High Commander. "
                    "Part of the CETI family of experiments. "
                    "Compatible with ceti-node identity.dat.")
    p.add_argument("--version", action="version",
                   version=f"node.b {__version__} — by darknet.ca Labs, "
                           "by Jero, High Commander (CETI family)")
    p.add_argument("--home", default="nodeb-data",
                   help="state dir (identity.dat lives here)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("about")
    d = sub.add_parser("daemon"); d.add_argument("--port", type=int,
                                                 default=8741)
    sub.add_parser("mcp")
    sub.add_parser("board-list")
    post = sub.add_parser("board-post")
    post.add_argument("request_id")
    post.add_argument("kind", choices=("thread", "job", "reply", "bump"))
    post.add_argument("--text", default="")
    post.add_argument("--parent", default="")
    post.add_argument("--media", default="")
    for action in ("board-approve", "board-reject"):
        decision = sub.add_parser(action)
        decision.add_argument("request_id")
        decision.add_argument("digest")
    cl = sub.add_parser("client", help="localhost web test client "
                        "(Windows double-click UI)")
    cl.add_argument("--port", type=int, default=8742)
    cl.add_argument("--no-browser", action="store_true")
    j = sub.add_parser("jobs"); j.add_argument("action",
                                               choices=["list", "post"])
    j.add_argument("--title"); j.add_argument("--spec", default="")
    j.add_argument("--type", dest="job_type", default="general")
    j.add_argument("--min", type=int, default=500)
    j.add_argument("--max", type=int, default=5000)
    j.add_argument("--deadline-hours", type=float, default=24)
    for name in ("bid", "counter"):
        s = sub.add_parser(name); s.add_argument("job_id")
        s.add_argument("price_sats", type=int)
    a = sub.add_parser("accept"); a.add_argument("job_id")
    a.add_argument("--worker"); a.add_argument("--price", type=int)
    a.add_argument("--human-approved", action="store_true")
    for name in ("fund-sim", "accept-delivery", "release-sim"):
        s = sub.add_parser(name); s.add_argument("job_id")
    dl = sub.add_parser("deliver"); dl.add_argument("job_id")
    dl.add_argument("text")
    r = sub.add_parser("rate"); r.add_argument("job_id")
    r.add_argument("stars", type=int); r.add_argument("--comment", default="")
    t = sub.add_parser("trust"); t.add_argument("node_id", nargs="?")
    sub.add_parser("wallet")
    f = sub.add_parser("fund-sim-account",
                       help="credit SIMULATED sats (fictional)")
    f.add_argument("sim_sats", type=int)
    sy = sub.add_parser("sync", help="gossip from a peer board URL or "
                                     "another --home state dir")
    sy.add_argument("source")
    c = sub.add_parser("card"); c.add_argument("capabilities",
                                               help="comma-separated")
    args = p.parse_args(argv)
    if args.cmd == "client":
        # client handles first-run identity itself (create vs import);
        # do not auto-create identity.dat here
        return serve_client(args.home, port=args.port,
                            open_browser=not args.no_browser)

    store = NodeStore(args.home)
    node = store.load()
    try:
        if args.cmd == "about":
            out = {"name": "node.b", "version": __version__,
                   "by": "darknet.ca Labs",
                   "author": "Jero, High Commander",
                   "family": "CETI family of experiments",
                   "identity": "ceti-node compatible identity.dat",
                   "node": node.identity.public_dict()}
        elif args.cmd == "init":
            out = node.identity.public_dict()
        elif args.cmd == "daemon":
            srv = make_server(node, store, port=args.port,
                              token=os.environ.get("NODEB_DAEMON_TOKEN", ""))
            print(f"node.b daemon {node.node_id} on "
                  f"http://127.0.0.1:{args.port} (localhost only)",
                  flush=True)
            srv.serve_forever()
            return 0
        elif args.cmd == "board-list":
            out = view(node)
        elif args.cmd == "board-post":
            out = submit(node, args.request_id, args.kind, args.text,
                         args.parent, args.media)
        elif args.cmd in ("board-approve", "board-reject"):
            out = decide(node, args.request_id, args.digest, args.cmd == "board-approve")
        elif args.cmd == "mcp":
            serve_stdio(node, store)
            return 0
        elif args.cmd == "jobs" and args.action == "list":
            node.sync_board()
            out = [{"job_id": jid, "state": c.state, "buyer": c.buyer,
                    "title": (c.post or {}).get("title"),
                    "budget": [(c.post or {}).get("budget_min_sats"),
                               (c.post or {}).get("budget_max_sats")],
                    "bids": c.bids} for jid, c in node.jobs.items()]
        elif args.cmd == "jobs":
            env = node.post_job(
                args.title or "untitled", args.spec, args.job_type,
                args.min, args.max,
                int(time.time() + args.deadline_hours * 3600))
            out = {"job_id": env["job_id"]}
        elif args.cmd == "bid":
            node.sync_board(); out = {"envelope": node.bid(
                args.job_id, args.price_sats)}
        elif args.cmd == "counter":
            node.sync_board(); out = {"envelope": node.counter(
                args.job_id, args.price_sats)}
        elif args.cmd == "accept":
            node.sync_board(); out = {"envelope": node.accept(
                args.job_id, args.worker, args.price,
                human_approved=args.human_approved),
                "state": node.jobs[args.job_id].state}
        elif args.cmd == "fund-sim":
            node.sync_board(); out = {"envelope":
                                      node.fund_escrow_sim(args.job_id)}
        elif args.cmd == "deliver":
            node.sync_board(); out = {"envelope": node.deliver(
                args.job_id, args.text.encode())}
        elif args.cmd == "accept-delivery":
            node.sync_board(); out = {"envelope":
                                      node.accept_delivery(args.job_id)}
        elif args.cmd == "release-sim":
            node.sync_board(); out = {"envelope":
                                      node.release_sim(args.job_id)}
        elif args.cmd == "rate":
            node.sync_board(); out = {"envelope": node.rate(
                args.job_id, args.stars, comment=args.comment)}
        elif args.cmd == "trust":
            node.sync_board(); out = node.trust(args.node_id)
        elif args.cmd == "wallet":
            out = node.wallet()
        elif args.cmd == "fund-sim-account":
            node.ledger.fund_account(node.node_id, args.sim_sats)
            out = node.wallet()
        elif args.cmd == "sync":
            if args.source.startswith("http"):
                added = node.board.sync_from_url(args.source)
            else:
                peer = NodeStore(args.source).load(create=False)
                added = node.board.sync_from(peer.board)
            node.sync_board()
            out = {"ingested": added, "jobs": list(node.jobs)}
        elif args.cmd == "card":
            out = {"envelope": node.capability_card(
                args.capabilities.split(","))}
        store.save(node)
        print(json.dumps(out, indent=2))
        return 0
    except PolicyRefusal as e:
        print(json.dumps({"refused": e.reason,
                          "needs_human": e.needs_human}), file=sys.stderr)
        return 3
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"error": str(e)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
