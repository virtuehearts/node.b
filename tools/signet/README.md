# Public signet operator run — manual, settlement unverified

Use the default public signet. Its fixed challenge lets the operator reject
custom signets. The local regtest CI job uses a different commitment tag.
The following commands are for a dedicated Linux workstation with outbound
Bitcoin peer access, two local LND instances and valueless signet coins.
Keep all wallets, logs and receipt exports outside the checkout.

## Install and start

From a clean checkout, use Python 3.10+, Bash, curl, tar and sha256sum.
On Linux x86-64 install Bitcoin Core 28.1 and LND 0.19.3-beta as follows.
Keep this dedicated directory for subsequent sessions.

```bash
export NODEB_SIGNET_HOME="$HOME/.nodeb-signet"
umask 077
mkdir -p "$NODEB_SIGNET_HOME"
(
  set -e
  cd "$NODEB_SIGNET_HOME"
  curl -fLsS https://bitcoincore.org/bin/bitcoin-core-28.1/bitcoin-28.1-x86_64-linux-gnu.tar.gz -o core.tar.gz
  curl -fLsS https://github.com/lightningnetwork/lnd/releases/download/v0.19.3-beta/lnd-linux-amd64-v0.19.3-beta.tar.gz -o lnd.tar.gz
  sha256sum -c <<'SUMS'
07f77afd326639145b9ba9562912b2ad2ccec47b8a305bd075b4f4cb127b7ed7  core.tar.gz
4f61f0606a528c01293b164cd46c5845c20e7251e947fd1e5a9b9ec6973ac07f  lnd.tar.gz
SUMS
  tar -xzf core.tar.gz bitcoin-28.1/bin/{bitcoind,bitcoin-cli}
  tar -xzf lnd.tar.gz lnd-linux-amd64-v0.19.3-beta/{lnd,lncli}
)
export PATH="$NODEB_SIGNET_HOME/bitcoin-28.1/bin:$NODEB_SIGNET_HOME/lnd-linux-amd64-v0.19.3-beta:$PATH"
bash tools/signet/start.sh
```

In a second terminal in the checkout repeat the two export lines above.
Define these helpers for this session.

```bash
btc() { bitcoin-cli -signet -datadir="$NODEB_SIGNET_HOME/core" "$@"; }
buyer() { lncli --network=signet --lnddir="$NODEB_SIGNET_HOME/buyer" --rpcserver=127.0.0.1:11009 "$@"; }
worker() { lncli --network=signet --lnddir="$NODEB_SIGNET_HOME/worker" --rpcserver=127.0.0.1:11010 "$@"; }
btc getconnectioncount
btc getblockchaininfo
```

Wait for peers, matching nonzero headers and blocks and initialblockdownload
false. If peers stay at zero check outbound TCP 38333 and DNS. Stop before
funding while unsynced. To stop the three processes press Ctrl+C in terminal 1.

## Fund and open one private channel

On first use only, run each create command interactively and keep recovery
material private. On restart use buyer unlock and worker unlock and load
the existing Core wallet if necessary. Check both getinfo responses for
bitcoin/signet and synced_to_chain true.

```bash
btc createwallet nodeb-anchor
buyer create
worker create
buyer getinfo
worker getinfo
buyer newaddress p2wkh
btc -rpcwallet=nodeb-anchor getnewaddress
```

Request coins for the **two distinct public addresses** from a
[default signet faucet](https://en.bitcoin.it/wiki/Signet#Using_online_faucet).
One option is [Alt Signet Faucet](https://signetfaucet.bublina.eu.org/).
Supply only the receiving address. Availability and limits vary. Budget
at least 120,000 sats on the buyer for a 100,000-sat channel plus fees,
and 5,000 sats in Core for the anchor. If a faucet cannot cover this,
wait for funding from another default signet operator. Use fresh wallets
dedicated to this exercise. Confirm balances and review the funding fee
before running the explicit channel-open command.

```bash
buyer walletbalance
btc -rpcwallet=nodeb-anchor getbalances
peer=$(worker getinfo | python3 -c 'import json,sys;print(json.load(sys.stdin)["identity_pubkey"])')
buyer connect "$peer@127.0.0.1:19736"
buyer openchannel --node_key="$peer" --local_amt=100000 --private --sat_per_vbyte=2
buyer listchannels
worker listchannels
```

Wait for both views to show one active channel with the same funding
outpoint. Do not repeat openchannel while waiting for confirmations.
The initial channel is operator-funded. The automated jobs have a
3,500-sat per-job and 4,500-sat total allowance for this two-job run.
Each explicit jobs invocation creates new in-memory signing identities.
Do not use repeated runs as a persistent daily spending policy.

## Run and inspect

```bash
out="$NODEB_SIGNET_HOME/run-01"
python3 -m tools.signet.run jobs "$out"
python3 -m tools.signet.run anchor "$out"
# After a block confirms the anchor:
python3 -m tools.signet.run check "$out"
```

Jobs requires a fresh directory name. Save the printed channel point,
capacity and two payment hashes. Expect a 3,500-sat release and 1,000-sat
dispute cancellation with zero net debit on cancellation. The payment
preimage appears only in the local settled receipt. Keep proofs private
unless you intend to disclose that receipt. For a batch, put a JSON list
of distinct settled signet receipt snapshots in receipts.json in a new
directory before the anchor command. Review each input before committing.

The Core wallet signs only the data transaction. The harness requests
2 sat/vB and refuses a fee above 1,000 sats. Anchor writes anchor.json
exclusively before submission. A prepared txid alone proves no broadcast.
After interruption inspect the same txid using
`btc -rpcwallet=nodeb-anchor gettransaction "$txid"` and
`btc getmempoolentry "$txid"`. Reconcile any pending holds with LND.
Do not create a second spend to resolve an ambiguous first result.

## Independent verification

Obtain the confirmed txid from your own synchronized default signet node
using `btc getrawtransaction "$txid" true` with txindex synced. Check
positive confirmations on the active chain. Copy nodeb/anchor.py and one
proof-N.json to an offline machine. Pass the independently checked txid.

```bash
python3 -I anchor.py proof-0.json "$txid"
```

Exit 0 verifies that exact receipt against the transaction. Exit 1 rejects
a mismatch. A txid by itself cannot establish network, confirmation, LND
settlement or that the parties performed useful work. Check confirmation
again after a reorganization. The check command reports trust for this
batch using the operator's confirmed Core wallet transaction. Callers of
Node.trust can supply anchor_bundles as (txid, bundle) pairs and a fresh
confirmed_signet_txids set. Missing evidence earns zero anchor points.
