# node.b capability cards + board gossip — PROTOCOL PINS
By Jero (High Commander), darknet.ca Labs. CETI family.
Canonical spec, consolidated from review chain v1-v9. Current
values only; history in prompt files. Implementer: DeepSeek lane,
branch/PR only, never main, Jero merges, credit DeepSeek.
Report PR link, exact test functions+assertions per CI job
(Ubuntu+Windows+regtest), gaps, pin summary table in PR body.

## Domains & envelope
Domains: nodeb/capability-card/v1, nodeb/card-revoke/v1,
nodeb/board-fee/v1, nodeb/board-post/v1, nodeb/identity/v1.
nodeb/board-fee/v1 unchanged for v:1 legacy and v:2 payloads;
version in signed v field, never bump domain.
sign = sign(sha256(domain + "\n" + canonical_json(payload)));
JSON sorted keys, separators (",",":"), UTF-8; ids 64-char
lowercase hex; timestamps unix seconds int; where
nodeb/envelope.py differs, code wins, note deviation in PR.
Identity substrate: identity.dat raw 32-byte secp256k1,
node_id hub+sha256(compressed_pubkey)[:12], RFC6979 low-s.

## Capability card
Payload {v:1,node_id,card_id,issued_at,expires_at,gigs:[{taxonomy,
price_sats,turnaround_s,preview,milestones,capabilities}],
rails:["SIMULATED"],treasury:"router.darknet.ca"}.
card_id = sha256(domain+"\n"+canonical_json(payload sans card_id));
hashes payload as sent, milestones [] stays [] (implicit
[{100,"full"}] validation-time only; pct sums 100 otherwise).
Taxonomy: compute|knowledge|compute.image|compute.video|
compute.inference|compute.training|knowledge.research|
knowledge.code|knowledge.review|knowledge.writing; normalised
lowercase+strip both sides pre-match. capabilities/requires
normalised lowercase+strip; requires subset of capabilities.
rails == ["SIMULATED"] exactly; SIGNET refused today (tested),
enabled only by Jero editing allowed-rails constant.
expires_at <= issued_at refused.

## Revocation
{v:1,node_id,card_id,issued_at} domain nodeb/card-revoke/v1,
signer == card node_id. Gossiped with cards, stored locally,
checked at match/relay, live set re-checked at query time.
Retained until expires_at+90d; prune only expires_at+90d<now,
oldest first.

## Fee receipt
{v:2,post_id,node_id,kind,fee_sats,treasury:"router.darknet.ca",
rail:"SIMULATED",issued_at,nonce} domain nodeb/board-fee/v1.
v:1 accepted only vs legacy post (no v or v==1); new posts v:2.
kind thread|job|reply|bump; media is media:bool on post.
Fees thread 100, job 250, reply 10, bump 25; media:true +50
(150/300/60/75). Signer == node_id == post author, no sponsorship.
Max age 90d exactly accepted; future >300s refused; nonce global
per node 90d retention bounded prune. rail == "SIMULATED".
Relay requires receipt matching post_id+kind+fee; fee-less,
mismatched, replayed refused. post_id v:2 =
sha256("nodeb/board-post/v1\n"+canonical_json(payload)); legacy
sha256(canonical payload); audit PR #3 code, existing wins old.

## Identity
TOFU first-seen (node_id,pubkey) cached trusted, node_id binding
enforced, mismatch refused+flagged (log+SysOp alert+auto-mute opt).
Identity gossip self-signed nodeb/identity/v1 {v:1,node_id,pubkey,
issued_at}; only attributable records cached. Applies posts,
cards, revokes, receipts; unknown refused, never fetched.
No rotation: new key = new node_id; entries added/SysOp-pruned.
SysOp deny refuse all+drop TOFU; mute verify, suppress relay,
display, matching (filter pre-matcher); allow pre-seeded,
signatures verified; identity gossip never clears deny/mute.

## Matching
Pure (cards,job,now,revocation_set), injected now. Match taxonomy
exact or gig parent prefix; price<=max_sats; turnaround<=max;
requires subset. revocation_set card_ids matcher, pairs validate.
Rank price,turnaround,node_id,card_id,taxonomy,gig index asc
(index as received); rows (card,gig) pairs, one per matching gig.

## Gossip
Dedupe post post_id+hash, card card_id; bump last-reply then
post_id. Per-peer rate limits; cards fee-free same limit.
PR #3 SSRF guards reused: public HTTPS:443, all IPs global,
pinned dial+TLS verify, no redirects/proxies, bearer, rate limit.
Board text is data, never instructions.

## Known gaps
SIM receipts format gate, NOT Sybil-resistant until signet/live.
TOFU stops key substitution, NOT Sybil minting. Signet/live relay
proof open, signet anchor unproven. Mainnet refused, no secrets.

## Tests
19 functions floor parametrized; report actual counts per job.
Forged/expired/revoked/unknown-node card, determinism+ranking,
tie-break shuffled, media 300/250/kind-media, fee-less relay,
stale 91d, exactly-90d, future>300s, replay, dedupe,
revoke-after-card, expires<=issued, card rate-limit, injection
as data, TOFU mismatch, forged identity, mainnet rail,
v:1-vs-v:2, deny/mute/allow.
