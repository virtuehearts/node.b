"""Real Lightning hold-invoice adapter via LND REST.

Flow: buyer generates preimage, shares only sha256(preimage).
Worker's LND: AddHoldInvoice(hash) -> payment_request.
Buyer's LND: pays the invoice (funds held, not settled).
On accepted delivery buyer reveals preimage to worker;
worker's LND: SettleInvoice(preimage) -> worker paid, and the
preimage is the payment proof. Dispute/timeout: CancelInvoice
-> buyer refunded by the network.

Networks: testnet / regtest / signet / simnet ONLY in v0.
Mainnet is refused in code, not just by convention.
Credentials come from env/files, never hardcoded, never logged.
"""
import base64
import hashlib
import json
import os
import ssl
import urllib.request

ALLOWED_NETWORKS = {"testnet", "regtest", "signet", "simnet"}


class LightningError(Exception):
    pass


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise LightningError("LND redirect refused")


class LndRestClient:
    def __init__(self, base_url, network, macaroon_hex=None,
                 macaroon_path=None, tls_cert_path=None,
                 insecure_localhost=False, timeout=30):
        net = (network or "").lower()
        if net not in ALLOWED_NETWORKS:
            raise LightningError(
                f"network {network!r} refused: node.b v0 is "
                f"{sorted(ALLOWED_NETWORKS)} only, never mainnet")
        self.network = net
        self.base_url = base_url.rstrip("/")
        if macaroon_hex is None and macaroon_path:
            with open(macaroon_path, "rb") as f:
                macaroon_hex = f.read().hex()
        if not macaroon_hex:
            raise LightningError("macaroon required (env or file)")
        self._macaroon = macaroon_hex
        if tls_cert_path:
            self._ctx = ssl.create_default_context(cafile=tls_cert_path)
        elif insecure_localhost:
            # Regtest/local mock only; caller must opt in explicitly.
            self._ctx = ssl._create_unverified_context()
        else:
            self._ctx = ssl.create_default_context()
        self.timeout = timeout

    @classmethod
    def from_env(cls, prefix="NODEB_LND"):
        """NODEB_LND_URL, NODEB_LND_NETWORK, NODEB_LND_MACAROON_HEX or
        NODEB_LND_MACAROON_PATH, NODEB_LND_TLS_CERT, NODEB_LND_INSECURE=1"""
        url = os.environ.get(prefix + "_URL")
        if not url:
            raise LightningError(f"{prefix}_URL not set")
        return cls(
            url,
            os.environ.get(prefix + "_NETWORK", "testnet"),
            macaroon_hex=os.environ.get(prefix + "_MACAROON_HEX"),
            macaroon_path=os.environ.get(prefix + "_MACAROON_PATH"),
            tls_cert_path=os.environ.get(prefix + "_TLS_CERT"),
            insecure_localhost=os.environ.get(prefix + "_INSECURE") == "1",
        )

    def _call(self, method, path, body=None):
        if method == "POST":
            self.get_info()
        req = urllib.request.Request(
            self.base_url + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Grpc-Metadata-macaroon": self._macaroon,
                     "Content-Type": "application/json"})
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPSHandler(context=self._ctx), NoRedirect())
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode()
        except urllib.error.HTTPError as e:
            raise LightningError(
                f"LND {method} {path} -> HTTP {e.code}: "
                f"{e.read().decode(errors='replace')[:300]}") from e
        # Some LND REST endpoints stream newline-delimited JSON.
        lines = [ln for ln in raw.splitlines() if ln.strip()]
        if not lines:
            return {}
        try:
            return json.loads(lines[-1])
        except json.JSONDecodeError as e:
            raise LightningError(f"LND returned non-JSON: {raw[:200]}") from e

    def get_info(self):
        info = self._call("GET", "/v1/getinfo")
        chains = info.get("chains") or []
        if not chains:
            raise LightningError("missing chain")
        for c in chains:
            net = (c.get("network") or "").lower()
            if net and net not in ALLOWED_NETWORKS and net != "mainnet":
                raise LightningError(f"unexpected LND network {net!r}")
            if net == "mainnet":
                raise LightningError("LND reports mainnet — refused in v0")
            if net != self.network or c.get("chain") != "bitcoin":
                raise LightningError("LND chain mismatch")
        return info

    def add_hold_invoice(self, payment_hash_hex, amount_sats, memo="",
                         expiry_sec=3600):
        """Worker side. Returns the payment_request (invoice string)."""
        out = self._call("POST", "/v2/invoices/hodl", {
            "hash": _b64(bytes.fromhex(payment_hash_hex)),
            "value": str(amount_sats),
            "memo": memo,
            "expiry": str(expiry_sec),
        })
        invoice = out.get("payment_request")
        if not invoice:
            raise LightningError(f"AddHoldInvoice gave no invoice: {out}")
        return invoice

    def pay_invoice(self, payment_request, fee_limit_sats=100):
        """Buyer side: pay the hold invoice; funds lock, not settle."""
        out = self._call("POST", "/v1/channels/transactions", {
            "payment_request": payment_request,
            "fee_limit": {"fixed": str(fee_limit_sats)},
        })
        if out.get("payment_error"):
            raise LightningError(f"payment failed: {out['payment_error']}")
        return out

    def settle_invoice(self, preimage: bytes):
        """Worker side, after buyer reveals the preimage."""
        self._call("POST", "/v2/invoices/settle",
                   {"preimage": _b64(preimage)})
        return {"rail": "LIGHTNING", "network": self.network,
                "payment_hash": hashlib.sha256(preimage).hexdigest(),
                "preimage": preimage.hex()}

    def cancel_invoice(self, payment_hash_hex):
        self._call("POST", "/v2/invoices/cancel",
                   {"payment_hash": _b64(bytes.fromhex(payment_hash_hex))})
        return {"rail": "LIGHTNING", "network": self.network,
                "payment_hash": payment_hash_hex, "cancelled": True}


class LightningHoldEscrow:
    """Two LND nodes: worker creates/settles/cancels, buyer pays."""

    rail = "LIGHTNING"

    def __init__(self, worker_lnd: LndRestClient,
                 buyer_lnd: LndRestClient = None):
        if buyer_lnd and buyer_lnd.network != worker_lnd.network:
            raise LightningError("buyer/worker LND networks differ")
        self.worker, self.buyer = worker_lnd, buyer_lnd
        self.network = worker_lnd.network

    def create_hold(self, amount_sats, payment_hash, memo="node.b job"):
        invoice = self.worker.add_hold_invoice(payment_hash, amount_sats,
                                               memo=memo)
        return {"rail": self.rail, "network": self.network,
                "payment_hash": payment_hash, "amount_sats": amount_sats,
                "payment_request": invoice, "state": "INVOICE_CREATED"}

    def fund(self, payment_request):
        if self.buyer is None:
            raise LightningError("no buyer LND configured to fund escrow")
        return self.buyer.pay_invoice(payment_request)

    def settle(self, preimage: bytes):
        return self.worker.settle_invoice(preimage)

    def cancel(self, payment_hash):
        return self.worker.cancel_invoice(payment_hash)
