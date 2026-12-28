"""Manual default-signet harness. Credentials stay in the operator's local directories."""
import argparse
import json
import os
import subprocess
from decimal import Decimal
from pathlib import Path

from nodeb.anchor import batch, transaction, verify
from nodeb.identity import Identity
from nodeb.lightning import LightningHoldEscrow, LndRestClient
from nodeb.node import Node
from nodeb.policy import Policy
from nodeb.trust import compute_trust
from tools.regtest.run import _run_job, require, route_ready
from tools.signet.wallet import fund_data

# Bitcoin Core 28.1, src/kernel/chainparams.cpp, default SigNetParams.
CHALLENGE = ("512103ad5e0edad18cb1f0fc0d28a3d4f1f3e445640337489abb10404f2d1e086be4"
             "30210359ef5021964fe22d6f8e05b2463c9540ce96883fe3b278760f048f5189f2e6c452ae")


def core(method, *args):
    directory = Path(os.environ["NODEB_SIGNET_HOME"]).resolve() / "core"
    cmd = ["bitcoin-cli", "-signet", f"-datadir={directory}",
           "-rpcwallet=nodeb-anchor", "-rpcconnect=127.0.0.1", "-stdin", method]
    data = "".join((a if isinstance(a, str) else json.dumps(a)) + "\n" for a in args)
    result = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise RuntimeError(f"Core {method} failed. Check local wallet, sync and fees.")
    text = result.stdout.strip()
    if method == "sendrawtransaction":
        return text
    return json.loads(text, parse_float=Decimal)


def check_chain():
    info = core("getblockchaininfo")
    require(info["chain"] == "signet" and not info["initialblockdownload"]
            and info["blocks"] > 0 and info["blocks"] == info["headers"],
            "need a synchronized signet node")
    template = core("getblocktemplate", {"rules": ["segwit", "signet"]})
    require(template.get("signet_challenge") == CHALLENGE, "default signet required")


def lnd(role, port):
    directory = Path(os.environ["NODEB_SIGNET_HOME"]).resolve() / role
    client = LndRestClient(f"https://127.0.0.1:{port}", "signet",
                           macaroon_path=directory / "data/chain/bitcoin/signet/admin.macaroon",
                           tls_cert_path=directory / "tls.cert", timeout=60)
    info = client.get_info()
    require([(c["chain"], c["network"]) for c in info["chains"]] ==
            [("bitcoin", "signet")] and info["synced_to_chain"], "LND network or sync")
    return client, info["identity_pubkey"]


def jobs(out):
    buyer, buyer_key = lnd("buyer", 18081)
    worker, worker_key = lnd("worker", 18082)
    channel, = buyer._call("GET", "/v1/channels")["channels"]
    peer, = worker._call("GET", "/v1/channels")["channels"]
    require(channel["remote_pubkey"] == worker_key and peer["remote_pubkey"] == buyer_key
            and peer["channel_point"] == channel["channel_point"]
            and channel["active"] and peer["active"] and channel["private"]
            and route_ready(buyer, worker_key), "need one active private direct channel")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    print("signet channel", channel["channel_point"], "capacity_sats", channel["capacity"])
    escrow = LightningHoldEscrow(worker, buyer)
    payer = Node(Identity.generate(), policy=Policy(max_sats_per_job=3500,
                                                   max_sats_per_day=4500))
    seller = Node(Identity.generate())
    receipt = _run_job(payer, seller, escrow, 3500, False)
    (out / "receipts.json").write_text(json.dumps([receipt]), encoding="utf8")
    _run_job(payer, seller, escrow, 1000, True)


def anchor(out):
    require(not (out / "anchor.json").exists(), "anchor already prepared")
    rows = json.loads((out / "receipts.json").read_bytes())
    data, proofs = batch(rows)
    txid, raw = fund_data(core, data)
    bundles = [dict(item, raw_tx=raw) for item in proofs]
    require(all(verify(item, txid) for item in bundles), "invalid anchor")
    # Exclusive creation before submission. A retry must inspect this same txid.
    with (out / "anchor.json").open("x", encoding="utf8") as f:
        json.dump({"txid": txid, "bundles": bundles}, f)
        f.flush()
        os.fsync(f.fileno())
    print("signet prepared", txid, flush=True)
    require(core("sendrawtransaction", raw) == txid, "broadcast result mismatch")
    print("signet submitted", txid)


def check(out):
    record = json.loads((out / "anchor.json").read_bytes())
    txid, bundles = record["txid"], record["bundles"]
    require(bundles and all(verify(b, txid) for b in bundles), "bad inclusion proof")
    wallet = core("gettransaction", txid)
    require(wallet["txid"] == txid and wallet["confirmations"] > 0
            and transaction(wallet["hex"])[0] == txid, "anchor unconfirmed")
    rows = [b["receipt"] for b in bundles]
    for i, b in enumerate(bundles):
        (out / f"proof-{i}.json").write_text(json.dumps(b), encoding="utf8")
    for party in sorted({r[k] for r in rows for k in ("buyer", "worker")}):
        stats = compute_trust(party, rows, 0, anchor_bundles=[(txid, b) for b in bundles],
                              confirmed_signet_txids=[txid])
        print(party, "anchored receipts", stats["anchored_receipts"])
    print("signet confirmed", txid, "confirmations", wallet["confirmations"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["jobs", "anchor", "check"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    check_chain()
    {"jobs": jobs, "anchor": anchor, "check": check}[args.command](args.directory)


if __name__ == "__main__":
    main()
