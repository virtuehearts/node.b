#!/usr/bin/env bash
# From the repository root, Linux x86-64. Binaries and data are temporary.
set -euo pipefail
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
(
    cd "$work"
    curl --fail --silent --show-error --location --retry 3 --max-time 120 \
        https://bitcoincore.org/bin/bitcoin-core-28.1/bitcoin-28.1-x86_64-linux-gnu.tar.gz -o core.tar.gz
    curl --fail --silent --show-error --location --retry 3 --max-time 120 \
        https://github.com/lightningnetwork/lnd/releases/download/v0.19.3-beta/lnd-linux-amd64-v0.19.3-beta.tar.gz -o lnd.tar.gz
    sha256sum --check <<'DIGESTS'
07f77afd326639145b9ba9562912b2ad2ccec47b8a305bd075b4f4cb127b7ed7  core.tar.gz
4f61f0606a528c01293b164cd46c5845c20e7251e947fd1e5a9b9ec6973ac07f  lnd.tar.gz
DIGESTS
    tar -xzf core.tar.gz bitcoin-28.1/bin/{bitcoind,bitcoin-cli}
    tar -xzf lnd.tar.gz lnd-linux-amd64-v0.19.3-beta/lnd
)
PATH="$work/bitcoin-28.1/bin:$work/lnd-linux-amd64-v0.19.3-beta:$PATH" python3 -m tools.regtest.run
