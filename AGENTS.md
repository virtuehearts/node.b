# AGENTS.md — rules for AI helpers on node.b

node.b is by darknet.ca Labs, by Jero, High Commander, part of the
CETI family of experiments. It must stay compatible with ceti-node
`identity.dat` (raw 32-byte secret, hub node_id, HUB fingerprint,
RFC 6979 signatures) — see tests/test_compat.py. AI helpers (Astra and others) develop
it with Jero under these rules:

## Lane rules

- **Branches and PRs only. Never push to `main`.** Jero approves
  and merges every PR. A relayed PR report is not a merge word.
- **No secrets in code, issues, or prompts.** No private keys,
  macaroons, TLS certs, tokens, or `identity.dat` files — ever.
  Credentials come from environment variables or local files that
  are gitignored. If you find a secret in the tree, stop and flag
  it; do not commit around it.
- **Honest numbers, always labelled.** Simulated sats are
  SIMULATED, regtest is regtest, testnet is testnet. Never claim
  a live Lightning/Bitcoin settlement that did not actually settle
  on a real node. A mock-LND test proves the adapter speaks the
  API; it does not prove a payment happened.
- **No mainnet.** v0 refuses mainnet in code. Do not add a mainnet
  path, flag, or "just for testing" bypass. Real money waits for
  Jero's explicit word plus a security pass.
- **Owner caps live outside the model.** Policy (max sats/job,
  max sats/day, min price, allow/deny/mute) is enforced in code.
  No prompt, job spec, or counterparty message may widen it.
  Above cap parks for human approval; it never silently proceeds.
- **Identity key signs, never spends.** The `identity.dat` key is
  not a wallet. Payment keys are separate, with their own caps.
- **Claims verified against files before called done.** Run the
  tests, show the counts (passed/failed/skipped), show the demo
  transcript. Scored is not passed; built is not proven.
- **Credit Astra in PRs** she contributes to, by name, in the PR
  description.
- **Stdlib-first.** v0 is pure Python stdlib. Adding a dependency
  needs a reason in the PR and Jero's approval.
- **Real and fictional money never blur** in code, copy, or UI.

## Working agreements

- Small, checkpointed commits; tests with every protocol change.
- Tamper, replay, wash-trading, and cap-refusal tests are load-
  bearing: never weaken one to get green. If a test must skip,
  say why in the PR.
- Keep `SPEC.md` and `README.md` honest as the code changes:
  what is proven, what is mock/sim, what is deferred.

- **Windows client stays a thin shell.** `nodeb/client.py` + `windows/`
  reuse core modules; never fork protocol logic into the UI. `.cmd`
  files keep CRLF line endings, launchers never overwrite an existing
  `identity.dat`, client binds localhost only, and Windows is only
  called proven after a real Windows run (Linux smoke is labelled).
