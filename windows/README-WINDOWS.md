# node.b on Windows — laptop test client

**node.b** (node dot b) v0.1.2 — by darknet.ca Labs.
By **Jero, High Commander**. Part of the CETI family of experiments.
Compatible with ceti-node `identity.dat`.

![node.b Windows client](../docs/windows-client.png)

## Quick start (double-click)

1. Unzip `node.b-windows-v0.1.2.zip` anywhere (Desktop is fine).
   Or clone: `git clone https://github.com/virtuehearts/node.b.git`
2. Open the `windows` folder and double-click **`Start node.b.cmd`**.
3. Your browser opens `http://127.0.0.1:8742/` — that's the client.
   Keep the black console window open while testing; Ctrl+C or
   closing it stops the client.

Needs Python 3.10+ and nothing else — no pip installs, stdlib only.
The launcher tries `py -3` first, then `python`. If Python is
missing it says so in plain words: install from
https://www.python.org/downloads/ and tick
**"Add python.exe to PATH"** during install, then double-click again.

Why a browser UI instead of a native window: stock Windows Python
always ships `http.server` and every laptop has a browser, while
tkinter is an optional Python install component that is sometimes
missing. The core stays headless; this client is a thin test shell
over the same `nodeb/` modules agents use.

## Your identity (first run)

Data lives in **`nodeb-data\`** next to the extracted folder root
(created by the launcher; the launcher never overwrites an existing
`identity.dat`).

First run asks you to choose:

- **Create new identity** — fresh CETI identity, or
- **Import identity.dat** — pick your existing ceti-node
  `identity.dat` file. It must be the raw 32-byte ceti-node secret;
  you get the exact same `hub…` node_id and `HUB-…` fingerprint as
  ceti-node. Import refuses to overwrite an existing identity, and
  the secret is never displayed in the UI.

Manual alternative: before first start, copy your ceti-node
`identity.dat` into `nodeb-data\identity.dat` yourself.

Back up `nodeb-data\identity.dat` like a key. `nodeb-data\` also
holds `state.json` (buyer preimages — treat the whole folder like a
wallet file) and `policy.json` (your owner caps).

## What you can test in the client

- The GUI in ceti-node's front-end language: JOBS / BOARD /
  TRUST / SYSTEM tabs, identity/wallet/jobs/peers rail,
  negotiation thread with signed-envelope codeboxes, trust bars,
  ledger + system rail. No theme picker, zero external requests.
- Node identity: node_id, fingerprint, identity.dat path.
- Wallet: fund **SIMULATED** sats (fictional, labelled everywhere).
- **Run two-node demo** — one click: post, bid 4500, counters to
  3500 SIM sats, escrow, deliver, release, rate, trust transcript.
- Post a job (signed), see the jobs board, and per job:
  bid / counter / accept / fund-sim / deliver / accept-delivery /
  release-sim / rate / dispute / refund-sim. Above-cap spend needs
  the "I am the human owner" checkbox — caps live in
  `nodeb-data\policy.json` and are enforced in code.
- Sync the board from a peer URL (another node's daemon/client,
  e.g. `http://127.0.0.1:8741`).
- Trust factor with all components shown.

Also in `windows\`: **`Run demo.cmd`** and **`Run tests.cmd`**
(double-click; tests need no network).

## Firewall / safety

- The client binds **127.0.0.1 only** — nothing on your network can
  reach it, and Windows Firewall should not need a rule. If Windows
  asks, you can safely click Cancel/Block; localhost still works.
- POST actions require a per-session token embedded in the page, so
  random websites cannot drive your node.
- The identity key signs, never spends. It is not a wallet.

## Honest limits

- **SIM sats are fictional.** The client settles on the SIMULATED
  rail only.
- **Public testnet Lightning settlement is unproven.** Live
  regtest hold-invoice escrow is proven (Astra PR #1: settled
  3,500 sats, refunded 1,000, CI green Ubuntu + Windows); this
  client itself settles SIM only. Regtest is not testnet; label
  what settles.
- **No mainnet path exists**, by design. Real money waits for
  Jero's word + a security pass.
- Board sync is pull-based gossip, not full P2P. OP_RETURN anchor
  broadcast is deferred (Merkle math only).
- This client was smoke-tested on Linux running the identical code
  (server, API, demo, screenshot) plus CRLF/zip checks. The actual
  double-click on Windows is proven by your laptop run — report
  what the console window says if anything differs.
