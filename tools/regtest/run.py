"""Disposable regtest only. Run from the checkout with python -m tools.regtest.run."""
import base64
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.error import URLError

from nodeb.escrow import new_preimage
from nodeb.identity import Identity
from nodeb.lightning import LightningError, LightningHoldEscrow, LndRestClient
from nodeb.node import Node


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def wait(label, check, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.25)
    raise TimeoutError(label)


def ports(count):
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(count)]
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        return [f"127.0.0.1:{s.getsockname()[1]}" for s in sockets]


@contextmanager
def daemon(args):
    # Never publish daemon logs, wallet material or RPC responses.
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def start_lnd(stack, directory, addresses, backend):
    p2p, grpc, rest = addresses
    directory.mkdir()
    proc = stack.enter_context(daemon([
        "lnd", f"--lnddir={directory}", "--noseedbackup", "--bitcoin.active",
        "--bitcoin.regtest", "--bitcoin.node=bitcoind", "--nobootstrap",
        f"--listen={p2p}", f"--rpclisten={grpc}", f"--restlisten={rest}",
        *backend]))
    cert = directory / "tls.cert"
    auth = directory / "data/chain/bitcoin/regtest/admin.macaroon"

    def ready():
        require(proc.poll() is None, f"{directory.name} LND exited during startup")
        if cert.exists() and auth.exists():
            try:
                client = LndRestClient("https://" + rest, "regtest",
                                       macaroon_path=auth, tls_cert_path=cert,
                                       timeout=60)
                info = client.get_info()
            except (URLError, LightningError, OSError):
                return None
            chains = [(c["chain"], c["network"]) for c in info["chains"]]
            require(chains == [("bitcoin", "regtest")], "unexpected LND chain")
            if info.get("synced_to_chain"):
                return client, info["identity_pubkey"]

    return wait(directory.name + " LND sync", ready)


def route_ready(buyer, pubkey):
    try:
        routes = buyer._call("GET", f"/v1/graph/routes/{pubkey}/3500")
    except LightningError:
        return False
    return bool(routes.get("routes"))


def setup(stack, root):
    rpc, blocks, tx, *listeners = ports(9)
    port = rpc.split(":")[1]
    common = ["-regtest", f"-datadir={root}", f"-rpcport={port}"]
    stack.enter_context(daemon([
        "bitcoind", *common, "-listen=0", "-connect=0", "-dnsseed=0",
        "-txindex=1", "-fallbackfee=0.0002", "-printtoconsole=0",
        f"-zmqpubrawblock=tcp://{blocks}", f"-zmqpubrawtx=tcp://{tx}"]))

    def bitcoin(*args):
        return subprocess.check_output(
            ["bitcoin-cli", *common, "-rpcwait", "-rpcwaittimeout=30", *args],
            text=True, timeout=45).strip()

    require(json.loads(bitcoin("getblockchaininfo"))["chain"] == "regtest",
            "unexpected Bitcoin chain")
    bitcoin("createwallet", "miner")
    miner = bitcoin("getnewaddress")

    def mine(count):
        bitcoin("generatetoaddress", str(count), miner)

    mine(101)
    print("regtest Bitcoin ready", flush=True)
    backend = [f"--bitcoind.rpchost={rpc}",
               f"--bitcoind.rpccookie={root / 'regtest/.cookie'}",
               f"--bitcoind.zmqpubrawblock=tcp://{blocks}",
               f"--bitcoind.zmqpubrawtx=tcp://{tx}"]
    buyer, _ = start_lnd(stack, root / "buyer", listeners[:3], backend)
    worker, pubkey = start_lnd(stack, root / "worker", listeners[3:], backend)
    print("regtest both LND nodes synced", flush=True)
    address = buyer._call("GET", "/v1/newaddress")["address"]
    bitcoin("sendtoaddress", address, "0.1")
    mine(6)
    wait("buyer balance", lambda: int(buyer._call(
        "GET", "/v1/balance/blockchain")["confirmed_balance"]) >= 10000000)
    buyer._call("POST", "/v1/peers", {
        "addr": {"pubkey": pubkey, "host": listeners[3]}})
    buyer._call("POST", "/v1/channels", {
        "node_pubkey": base64.b64encode(bytes.fromhex(pubkey)).decode(),
        "local_funding_amount": "1000000", "sat_per_vbyte": "5",
        "private": True})
    wait("channel funding transaction", lambda: json.loads(bitcoin("getrawmempool")))
    mine(6)
    for client in (buyer, worker):
        wait("active channel", lambda: any(c["active"] for c in
             client._call("GET", "/v1/channels").get("channels", [])))
    # The link may be active before the router has its first channel update.
    wait("outgoing route", lambda: route_ready(buyer, pubkey))
    print("regtest channel active", flush=True)
    return LightningHoldEscrow(worker, buyer), bitcoin, mine


def settled_balance(client):
    """This disposable payer has exactly one channel."""
    def read():
        channel, = client._call("GET", "/v1/channels")["channels"]
        if not channel.get("pending_htlcs"):
            return int(channel["local_balance"])

    return wait("pending HTLCs to clear", read, 15)


def run_job(buyer, worker, escrow, amount, cancel):
    require(escrow.network == "regtest", "regtest only")
    return _run_job(buyer, worker, escrow, amount, cancel)


def _run_job(buyer, worker, escrow, amount, cancel):
    """Shared signed flow after the harness has checked the network."""
    require(escrow.network in ("regtest", "signet"), "unsupported network")
    post = buyer.post_job(escrow.network, "Deliver a report", "research",
                          100, 5000, int(time.time()) + 600)
    job = post["job_id"]
    worker.receive(post)
    buyer.receive(worker.bid(job, amount + 500))
    worker.receive(buyer.counter(job, amount))
    worker.receive(buyer.accept(job, worker.node_id, amount))
    buyer.receive(worker.accept(job))
    chain = buyer.jobs[job]
    require(chain.state == "ACCEPTED" and chain.price == amount, "terms mismatch")
    preimage, ph = new_preimage()
    hold = escrow.create_hold(amount, ph)
    invoice = hold["payment_request"]
    decoded = escrow.buyer._call("GET", "/v1/payreq/" + invoice)
    require(decoded["payment_hash"] == ph and int(decoded["num_msat"]) == amount * 1000
            and decoded["destination"] == escrow.worker.get_info()["identity_pubkey"],
            "invoice mismatch")
    buyer.policy.check_spend(amount, chain.terms["job_type"], worker.node_id,
                             buyer.spent_today())
    worker.policy.check_earn(amount, chain.terms["job_type"], buyer.node_id)

    def invoice_state():
        record = escrow.worker._call("GET", "/v1/invoice/" + ph)
        require(base64.b64decode(record["r_hash"]).hex() == ph
                and int(record["value"]) == amount, "wrong invoice")
        return record["state"]

    before = settled_balance(escrow.buyer)
    # SendPaymentSync blocks until settle/cancel. Observe the receiver first.
    with ThreadPoolExecutor(max_workers=1) as pool:
        payment = pool.submit(escrow.buyer.pay_invoice, invoice, fee_limit_sats=0)
        try:
            wait("held HTLC", lambda: payment.done() or invoice_state() == "ACCEPTED", 25)
            if payment.done():
                payment.result()
                raise RuntimeError("payment finished before hold")
            worker.receive(buyer.fund_escrow_lightning(job, escrow, hold))
            if cancel:
                worker.receive(buyer.dispute(job, "operator cancellation"))
                proof = escrow.cancel(ph)
                try:
                    payment.result(timeout=15)
                except LightningError:
                    pass  # Verify the terminal payer record below.
                else:
                    raise RuntimeError("canceled payment unexpectedly succeeded")
                payments = escrow.buyer._call("GET", "/v1/payments?include_incomplete=true")
                require(any(p["payment_hash"] == ph and p["status"] == "FAILED"
                            for p in payments["payments"]), "payer failure unconfirmed")
                require(invoice_state() == "CANCELED", "invoice cancellation unconfirmed")
                event, expected = "REFUND", "REFUNDED"
            else:
                buyer.receive(worker.deliver(job, b"job report"))
                worker.receive(buyer.accept_delivery(job))
                proof = escrow.settle(preimage)
                paid = payment.result(timeout=15)
                require(base64.b64decode(paid["payment_preimage"]) == preimage
                        and invoice_state() == "SETTLED", "settlement unconfirmed")
                event, expected = "RELEASE", "SETTLED"
        finally:
            if not payment.done() and invoice_state() in ("OPEN", "ACCEPTED"):
                escrow.cancel(ph)
    delta = before - settled_balance(escrow.buyer)
    require(delta == (0 if cancel else amount), "unexpected buyer balance change")
    worker.receive(buyer._emit(event, job, {"amount_sats": amount,
                                           "payment_proof": proof}))
    require(chain.state == worker.jobs[job].state == expected, "job state mismatch")
    print(f"{escrow.network} {expected} {amount} sats payment_hash={ph} buyer_debit={delta}",
          flush=True)
    return chain.receipt()


def check_data_transaction(bitcoin, mine, receipt):
    """Exercise the same PSBT and txid code with a distinct regtest marker."""
    from nodeb.anchor import batch, verify
    from tools.signet.wallet import fund_data

    def rpc(method, *args):
        values = [x if isinstance(x, str) else json.dumps(x) for x in args]
        return json.loads(bitcoin(method, *values))

    data, proofs = batch([receipt], network="regtest")
    txid, raw = fund_data(rpc, data)
    require(bitcoin("sendrawtransaction", raw) == txid, "txid mismatch")
    mine(1)
    record = rpc("gettransaction", txid)
    bundle = dict(proofs[0], raw_tx=record["hex"])
    require(record["confirmations"] >= 1 and verify(bundle, txid, network="regtest"),
            "regtest inclusion failed")
    require(not verify(bundle, txid), "regtest incorrectly credited as signet")
    changed = dict(bundle, receipt=dict(receipt, amount_sats=receipt["amount_sats"] + 1))
    require(not verify(changed, txid, network="regtest"), "modified receipt accepted")
    print("regtest OP_RETURN confirmed", txid)


def main():
    for binary in ("bitcoind", "bitcoin-cli", "lnd"):
        require(shutil.which(binary), "missing " + binary)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="nodeb-") as temp, ExitStack() as stack:
        escrow, bitcoin, mine = setup(stack, Path(temp))
        buyer, worker = Node(Identity.generate()), Node(Identity.generate())
        receipt = run_job(buyer, worker, escrow, 3500, False)
        run_job(buyer, worker, escrow, 1000, True)
        check_data_transaction(bitcoin, mine, receipt)


if __name__ == "__main__":
    main()
