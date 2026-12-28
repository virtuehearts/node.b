"""Capped wallet funding for data commitments on test chains."""
from decimal import Decimal

from nodeb.anchor import transaction

MAX_FEE_SATS = 1000


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def fund_data(rpc, data):
    """Wallet creates only the data output and its own change."""
    if rpc("getblockchaininfo")["chain"] not in ("regtest", "signet"):
        raise ValueError("only regtest and signet wallets allowed")
    funded = rpc("walletcreatefundedpsbt", [], [{"data": data}], 0,
                 {"fee_rate": 2, "replaceable": False})
    fee = Decimal(str(funded["fee"])) * 100_000_000
    require(0 < fee <= MAX_FEE_SATS, "anchor fee outside owner cap")
    signed = rpc("walletprocesspsbt", funded["psbt"])
    require(signed["complete"], "wallet signing incomplete")
    result = rpc("finalizepsbt", signed["psbt"])
    require(result["complete"], "finalization incomplete")
    raw = result["hex"]
    txid, outputs = transaction(raw)
    payload = bytes.fromhex(data)
    expected = (0, bytes([106, len(payload)]) + payload)
    change = funded["changepos"]
    require([o for i, o in enumerate(outputs) if i != change] == [expected],
            "unexpected transaction outputs")
    if change != -1:
        decoded = rpc("decoderawtransaction", raw)
        address = decoded["vout"][change]["scriptPubKey"]["address"]
        require(rpc("getaddressinfo", address)["ismine"], "external change refused")
    return txid, raw
