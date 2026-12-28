#!/usr/bin/env bash
# Dedicated public signet directories only. Stop with Ctrl+C.
set -euo pipefail
umask 077
: "${NODEB_SIGNET_HOME:?Set NODEB_SIGNET_HOME outside the checkout}"
[[ "$NODEB_SIGNET_HOME" = /* ]] || { echo "Use an absolute directory"; exit 1; }
cd "$NODEB_SIGNET_HOME"
mkdir -p core buyer worker
pids=()
cleanup() {
    for pid in "${pids[@]}"; do kill -TERM "$pid" 2>/dev/null || true; done
    wait || true
}
trap cleanup EXIT
trap 'exit 130' INT TERM
bitcoind -signet -datadir="$PWD/core" -listen=0 -txindex=1 -printtoconsole=0 \
    -daemon=0 &
pids+=("$!")
bitcoin-cli -signet -datadir="$PWD/core" -rpcwait -rpcwaittimeout=90 getblockchaininfo
start_lnd() {
    lnd --lnddir="$PWD/$1" --bitcoin.active --bitcoin.signet --bitcoin.node=bitcoind \
        --bitcoind.rpchost=127.0.0.1:38332 --bitcoind.rpccookie="$PWD/core/signet/.cookie" \
        --bitcoind.rpcpolling --nobootstrap --tlsdisableautofill --tlsextraip=127.0.0.1 \
        --listen="127.0.0.1:$2" --rpclisten="127.0.0.1:$3" \
        --restlisten="127.0.0.1:$4" >"$PWD/$1/console.log" 2>&1 &
    pids+=("$!")
}
start_lnd buyer 19735 11009 18081
start_lnd worker 19736 11010 18082
echo "Use lncli create or unlock in a second terminal. Ctrl+C stops the three daemons."
wait -n
