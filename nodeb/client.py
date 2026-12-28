"""node.b test client: localhost web UI over the headless core.

Why a browser UI instead of tkinter: stock Windows Python always has
http.server + a default browser, while tkinter is an optional install
component that is sometimes missing. The client is a thin shell — all
protocol logic lives in nodeb.node/board/protocol; nothing is forked.

Localhost only. POSTs require a per-session token embedded in the
page, so random websites cannot drive your node via CSRF. SIM sats
are labelled SIMULATED everywhere; live Lightning regtest escrow is
proven (Astra PR #1), public testnet is unproven, no mainnet path.
"""
import base64
import json
import secrets
import subprocess
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import __version__
from .envelope import EnvelopeError
from .identity import Identity
from .node import NodeStore
from .policy import PolicyRefusal

BRANDING = {"name": "node.b", "version": __version__,
            "by": "darknet.ca Labs", "author": "Jero, High Commander",
            "family": "CETI family of experiments",
            "identity": "ceti-node compatible identity.dat",
            "rail": "SIMULATED sats — not Bitcoin",
            "lightning": "live regtest hold-invoice escrow proven; "
                         "public testnet unproven; no mainnet"}


class ClientApp:
    """Stateful shell around one NodeStore home dir.

    First run deliberately does NOT auto-create an identity: Jero may
    want to import his existing ceti-node identity.dat. Create/import
    both refuse to overwrite an existing identity.dat.
    """

    def __init__(self, home):
        self.store = NodeStore(home)
        self.home = Path(home)
        self.node = None
        if (self.home / "identity.dat").exists():
            self.node = self.store.load(create=False)

    @property
    def identity_path(self):
        return self.home / "identity.dat"

    def status(self):
        out = dict(BRANDING)
        out.update({"home": str(self.home),
                    "identity_path": str(self.identity_path),
                    "identity_exists": self.identity_path.exists(),
                    "identity": None, "wallet": None, "trust": None})
        if self.node is not None:
            node = self.node
            node.sync_board()
            out["identity"] = node.identity.public_dict()
            out["wallet"] = node.wallet()
            out["trust"] = node.trust()
            out["policy"] = node.policy.to_dict()
            out["spent_today_sats"] = node.spent_today()
            out["escrow_held_sats"] = sum(
                c.price or 0 for c in node.jobs.values()
                if c.state in ("ESCROW_FUNDED", "DELIVERED",
                               "DELIVERY_ACCEPTED", "DISPUTED"))
            out["board_envelopes"] = len(node.board.envelopes)
            # Peers + ledger derived only from real signed envelopes
            # already on the local board — never invented.
            peers, ledger = {}, []
            for env in node.board.envelopes.values():
                ledger.append({"type": env["type"],
                               "job_id": env["job_id"],
                               "sender": env["sender"],
                               "ts": env["ts"], "hash": env["hash"]})
                if env["sender"] != node.node_id:
                    p = peers.setdefault(env["sender"],
                                         {"node_id": env["sender"],
                                          "envelopes": 0, "last_ts": 0})
                    p["envelopes"] += 1
                    p["last_ts"] = max(p["last_ts"], env["ts"])
            for p in peers.values():
                p["trust"] = node.trust(p["node_id"])["score"]
            out["peers"] = sorted(peers.values(),
                                  key=lambda p: -p["last_ts"])
            out["ledger"] = sorted(ledger, key=lambda e: e["ts"])[-14:]
        return out

    def create_identity(self):
        if self.identity_path.exists():
            raise ValueError("identity.dat already exists — refusing "
                             "to overwrite it")
        self.node = self.store.load(create=True)
        self.store.save(self.node)
        return self.status()

    def import_identity(self, data_b64):
        if self.identity_path.exists():
            raise ValueError("identity.dat already exists — refusing "
                             "to overwrite it. Move it aside yourself "
                             "first if you really mean to replace it.")
        try:
            raw = base64.b64decode(data_b64, validate=True)
        except Exception:
            raise ValueError("import payload is not valid base64")
        if len(raw) != 32:
            raise ValueError("identity.dat must be exactly 32 bytes "
                             "(raw ceti-node secret); got "
                             f"{len(raw)} bytes")
        Identity(int.from_bytes(raw, "big"))  # range-check, raises
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        import os
        fd = os.open(self.identity_path,
                     os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        self.node = self.store.load(create=False)
        self.store.save(self.node)
        return self.status()

    def require_node(self):
        if self.node is None:
            raise ValueError("no identity yet — create one or import "
                             "your ceti-node identity.dat first")
        return self.node

    def jobs(self):
        node = self.require_node()
        node.sync_board()
        out = []
        for jid, c in sorted(node.jobs.items(),
                             key=lambda kv: (kv[1].post or {})
                             .get("deadline_ts", 0)):
            role = ("buyer" if c.buyer == node.node_id else
                    "worker" if c.worker == node.node_id else
                    "bidder" if node.node_id in c.bids else "observer")
            out.append({"job_id": jid, "state": c.state, "role": role,
                        "buyer": c.buyer, "worker": c.worker,
                        "post": c.post, "bids": c.bids,
                        "terms": c.terms, "price_sats": c.price,
                        "ratings": c.ratings,
                        "envelopes": [
                            {"type": e["type"], "sender": e["sender"],
                             "ts": e["ts"], "hash": e["hash"],
                             "prev_hash": e["prev_hash"],
                             "payload": e["payload"]}
                            for e in c.envelopes]})
        return {"jobs": out}

    def act(self, job_id, action, b):
        node = self.require_node()
        node.sync_board()
        fn = {
            "bid": lambda: node.bid(job_id, int(b["price_sats"]),
                                    int(b.get("eta_sec", 3600))),
            "counter": lambda: node.counter(job_id,
                                            int(b["price_sats"])),
            "accept": lambda: node.accept(
                job_id, b.get("worker") or None,
                int(b["price_sats"]) if b.get("price_sats") else None,
                human_approved=bool(b.get("human_approved"))),
            "fund-sim": lambda: node.fund_escrow_sim(job_id),
            "deliver": lambda: node.deliver(
                job_id, str(b.get("text", "")).encode(),
                str(b.get("uri", ""))),
            "accept-delivery": lambda: node.accept_delivery(job_id),
            "dispute": lambda: node.dispute(job_id,
                                            str(b.get("reason", ""))),
            "release-sim": lambda: node.release_sim(job_id),
            "refund-sim": lambda: node.refund_sim(
                job_id, str(b.get("reason", ""))),
            "rate": lambda: node.rate(job_id, int(b["stars"]),
                                      tags=b.get("tags") or [],
                                      comment=str(b.get("comment", ""))),
        }[action]
        env = fn()
        self.store.save(node)
        return {"envelope": env, "state": node.jobs[job_id].state,
                "wallet": node.wallet()}

    def run_demo(self):
        root = Path(__file__).resolve().parent.parent
        demo = root / "demo.py"
        if not demo.exists():
            raise ValueError(f"demo.py not found at {demo}")
        p = subprocess.run([sys.executable, str(demo)], cwd=str(root),
                           capture_output=True, text=True, timeout=60)
        return {"ok": p.returncode == 0,
                "transcript": (p.stdout + p.stderr).strip()}


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<title>node.b — by darknet.ca Labs</title>
<style>
:root{--bg:#0b0d10;--panel:#111418;--panel2:#15181d;--panel3:#1e2228;
--line:#22262d;--lineb:#31363f;--ink:#d3d9df;--bright:#f2f5f7;--dim:#7d8590;
--phos:#17cfff;--phosdim:#0d6e8f;--amber:#ffb340;--green:#33ff99;
--red:#ff5470;--mono:ui-monospace,"Cascadia Mono",Consolas,Menlo,monospace}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--mono);
font-size:13px;line-height:1.5;min-height:100vh;display:flex;
flex-direction:column;background-image:repeating-linear-gradient(0deg,
rgba(255,255,255,.014) 0 1px,transparent 1px 3px)}
::selection{background:var(--phos);color:#03161d}
button{font:inherit;font-size:11px;letter-spacing:.1em;text-transform:uppercase;
background:var(--panel3);color:var(--ink);border:1px solid var(--lineb);
padding:7px 13px;cursor:pointer;margin:3px 3px 3px 0}
button:hover{color:var(--phos);border-color:var(--phosdim)}
button.primary{background:var(--phos);color:#02120a;border-color:var(--phos);
font-weight:700}button.primary:hover{background:#6dffba;color:#02120a}
button.warn{border-color:#5c2b3a;color:#ff8fa8}
input,select,textarea{font:inherit;font-size:12px;color:var(--bright);
background:#0c0f12;border:1px solid var(--lineb);padding:6px 8px;width:100%}
input:focus,select:focus,textarea:focus{outline:none;
border-color:var(--phosdim);box-shadow:0 0 0 1px var(--phosdim)}
label{display:block;font-size:11px;color:var(--dim);margin:8px 0 3px;
letter-spacing:.06em}
code{color:var(--phos);word-break:break-all}
pre{background:#05070f;border:1px solid var(--line);padding:12px;
overflow:auto;white-space:pre-wrap;max-height:380px;font-size:12px}
.titlebar{display:flex;align-items:stretch;flex-wrap:wrap;
border-bottom:1px solid var(--lineb);
background:linear-gradient(180deg,#171a1f,#111418);min-height:38px}
.gadgets{display:flex;align-items:center;gap:5px;padding:0 10px;
border-right:1px solid var(--line)}
.gadget{width:13px;height:13px;border:1px solid var(--lineb);
background:var(--panel3)}
.mark{align-self:center;margin:0 8px 0 12px;color:var(--phos);font-size:17px}
.title{align-self:center;font-weight:700;letter-spacing:.08em;
color:var(--bright);padding:8px 0}
.title span{color:var(--dim);font-weight:400}
.tabs{margin-left:auto;display:flex}
.tab{background:none;border:none;border-left:1px solid var(--line);
color:var(--dim);font:inherit;font-size:11px;letter-spacing:.12em;
padding:0 18px;margin:0;cursor:pointer;text-transform:uppercase}
.tab[aria-pressed="true"]{color:var(--phos);background:var(--panel3);
box-shadow:inset 0 -2px 0 var(--phos)}
main{flex:1;display:grid;grid-template-columns:272px minmax(0,1fr) 300px;
min-height:0}
.col{border-right:1px solid var(--line);background:var(--panel);
overflow-y:auto;min-width:0}
.col:last-child{border-right:none}.center{background:var(--bg);
display:flex;flex-direction:column}
.phead{display:flex;justify-content:space-between;gap:8px;padding:8px 12px;
background:var(--panel2);border-bottom:1px solid var(--line);font-size:11px;
letter-spacing:.12em;color:var(--dim);text-transform:uppercase}
.phead .val{color:var(--phos);text-align:right}
.sec{padding:10px 12px;border-bottom:1px solid var(--line)}
.row{display:flex;justify-content:space-between;gap:10px;padding:2px 0;
font-size:12px}.row b{color:var(--bright);font-weight:500;text-align:right}
.ok{color:var(--green)}.amber{color:var(--amber)}.dim{color:var(--dim)}
.err{color:#fca5a5}.sats{color:var(--amber);font-weight:700}
.pill{display:inline-block;background:#3a2a10;color:#ffb454;padding:1px 8px;
font-size:10px;font-weight:700;letter-spacing:.5px}
.big{font-size:26px;color:var(--bright);font-weight:700}
.big span{font-size:12px;color:var(--dim);font-weight:400}
.job{padding:9px 12px;border-bottom:1px solid var(--line);
border-left:3px solid transparent;cursor:pointer}
.job:hover{background:var(--panel2)}
.job.active{background:var(--panel3);border-left-color:var(--phos)}
.job .t{color:var(--bright);font-size:12.5px}
.job .m{color:var(--dim);font-size:11px;display:flex;
justify-content:space-between;gap:8px;margin-top:2px}
.vu{display:inline-flex;gap:2px;align-items:flex-end;height:12px}
.vu i{width:3px;background:var(--phosdim);display:block}
.vu i.hot{background:var(--phos)}.vu i.peak{background:var(--amber)}
.view{display:none;flex-direction:column;min-height:0;flex:1}
.view.on{display:flex}
.thread{flex:1;padding:16px 20px;overflow-y:auto}
.msg{max-width:80%;margin:0 0 12px;padding:9px 13px;
background:var(--panel3);border:1px solid var(--line)}
.msg.me{margin-left:auto;border-color:#173f4d;background:#12202a}
.msg.sys{max-width:100%;background:transparent;
border:1px dashed var(--lineb);color:var(--dim);font-size:12px;
text-align:center}
.msg .who{font-size:10px;letter-spacing:.12em;color:var(--dim);
margin-bottom:3px}.msg .who b{color:var(--phos)}
.codebox{border:1px solid #173f4d;background:#0a1418;margin-top:7px;
padding:7px 10px;font-size:11px;color:var(--dim);word-break:break-all}
.codebox b{color:var(--phos)}
.actions{padding:10px 16px;border-top:1px solid var(--line);
background:var(--panel)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));
gap:0 12px}
.bar{height:6px;background:var(--panel3);margin:4px 0 9px}
.bar i{display:block;height:100%;background:var(--phos)}
.ledger{font-size:11px;color:var(--dim);line-height:1.9;
word-break:break-all}.ledger b{color:var(--ink);font-weight:500}
.empty{padding:18px 14px;color:var(--dim);font-size:12.5px}
.cursor{display:inline-block;width:8px;height:14px;background:var(--phos);
vertical-align:-2px;animation:blink 1s steps(1) infinite}
@keyframes blink{50%{opacity:0}}
footer{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;
padding:7px 14px;border-top:1px solid var(--lineb);background:var(--panel);
font-size:11px;color:var(--dim);letter-spacing:.06em}
footer .fam b{color:var(--phos);font-weight:500}
table{border-collapse:collapse;width:100%}
td,th{padding:4px 10px 4px 0;text-align:left;font-size:12px;
border-bottom:1px solid var(--line)}
@media(max-width:1000px){main{grid-template-columns:1fr}
.col{border-right:none;border-bottom:1px solid var(--line);
overflow:visible}.center{order:-1}.tabs{margin-left:0;width:100%}
.tab{flex:1;padding:10px 4px}.msg{max-width:94%}}
</style></head><body>
<div class="titlebar">
<div class="gadgets"><div class="gadget"></div><div class="gadget"></div>
<div class="gadget"></div></div>
<div class="mark">▦</div>
<div class="title">node.b <span>— by darknet.ca Labs · Jero, High Commander · CETI family · v__VERSION__</span></div>
<div class="tabs" role="tablist">
<button class="tab" data-tab="jobs" aria-pressed="true">Jobs</button>
<button class="tab" data-tab="board" aria-pressed="false">Board</button>
<button class="tab" data-tab="trust" aria-pressed="false">Trust</button>
<button class="tab" data-tab="system" aria-pressed="false">System</button>
</div></div>

<main>
<div class="col" id="rail-left">
<div class="phead"><span>Identity</span><span class="val">regula_core: OK</span></div>
<div class="sec" id="ident">Loading…</div>
<div class="sec" id="setup" hidden>
<p class="dim">No identity yet. Create a fresh one, or import your
existing ceti-node <code>identity.dat</code> (raw 32 bytes). Import
never overwrites an existing identity, and the secret is never
displayed.</p>
<button class="primary" id="createBtn">Create new identity</button>
<label>…or import ceti-node identity.dat</label>
<input type="file" id="importFile">
<button id="importBtn">Import identity.dat</button></div>

<div class="phead"><span>Wallet</span><span class="pill">SIMULATED</span></div>
<div class="sec"><div id="wallet">—</div>
<label>Fund SIM sats (fictional — not Bitcoin)</label>
<div class="grid"><input id="fundAmt" type="number" value="50000" min="1">
<button id="fundBtn">Fund SIM sats</button></div></div>

<div class="phead"><span>Jobs</span><span class="val" id="jobCount">—</span></div>
<div id="jobList"><div class="empty">No identity yet.</div></div>

<div class="phead"><span>Peers</span><span class="val" id="peerCount">—</span></div>
<div class="sec" id="peers"><div class="dim">No peers seen yet — sync a
peer board or take a job.</div></div>
</div>

<div class="col center">
<section class="view on" id="view-jobs">
<div class="phead"><span id="threadTitle">Job</span>
<span class="val" id="threadState">—</span></div>
<div class="thread" id="thread">
<div class="empty">Select a job on the left, post one from the Board
tab, or run the two-node demo from System.</div></div>
<div class="actions" id="jobActions" hidden>
<div class="grid">
<div><label>Price (sats)</label><input id="aPrice" type="number"
value="3500"></div>
<div><label>Worker node_id (accept)</label><input id="aWorker"></div>
<div><label>Deliverable text</label><input id="aText"
value="Done — here is the work."></div>
<div><label>Stars (rate)</label><select id="aStars"><option>5</option>
<option>4</option><option>3</option><option>2</option><option>1</option>
</select></div></div>
<label><input type="checkbox" id="aHuman" style="width:auto">
I am the human owner and approve above-cap spend</label>
<div id="actionBtns"></div></div>
</section>

<section class="view" id="view-board">
<div class="phead"><span>Jobs board</span>
<span class="val" id="boardMeta">signed posts only</span></div>
<div class="thread">
<div class="sec" style="border:1px solid var(--line)">
<b style="color:var(--bright)">Post a job</b>
<div class="grid"><div><label>Title</label><input id="jTitle"
value="Summarize a paper"></div>
<div><label>Type</label><input id="jType" value="research"></div>
<div><label>Budget min (sats)</label><input id="jMin" type="number"
value="1000"></div>
<div><label>Budget max (sats)</label><input id="jMax" type="number"
value="5000"></div>
<div><label>Deadline (hours)</label><input id="jHours" type="number"
value="24"></div>
<div><label>Acceptance test</label><input id="jAccept"
value="&lt;=220 words"></div></div>
<label>Spec</label><textarea id="jSpec" rows="2">200-word summary</textarea>
<button class="primary" id="postBtn">Post job (signed)</button></div>
<div class="sec" style="border:1px solid var(--line);margin-top:12px">
<b style="color:var(--bright)">Peer sync</b>
<label>Sync from peer board URL (e.g. http://127.0.0.1:8741)</label>
<input id="peerUrl" placeholder="http://127.0.0.1:8741">
<button id="syncBtn">Sync from peer</button>
<button id="refreshBtn">Refresh board</button>
<p class="dim">Boards gossip signed envelopes; a board cannot forge
a post, bid, or rating.</p></div>
<div id="boardList" style="margin-top:12px"></div>
</div></section>

<section class="view" id="view-trust">
<div class="phead"><span>Trust factor</span>
<span class="val">from settled receipts only</span></div>
<div class="thread"><div id="trustDetail">—</div>
<div class="sec" style="border:1px solid var(--line);margin-top:12px">
<b style="color:var(--bright)">Look up a node</b>
<label>node_id</label><input id="trustNode" placeholder="hub…">
<button id="trustBtn">Compute trust</button>
<pre id="trustOut" hidden></pre></div></div>
</section>

<section class="view" id="view-system">
<div class="phead"><span>System</span>
<span class="val">headless core · GUI is a shell</span></div>
<div class="thread">
<div class="sec" style="border:1px solid var(--line)">
<b style="color:var(--bright)">Two-node demo</b>
<p class="dim">A posts, B bids 4500, counters settle at 3500 SIM sats,
escrow, delivery, release, ratings, trust — one click, real protocol,
fictional sats.</p>
<button class="primary" id="demoBtn">Run two-node demo</button>
<pre id="demoOut" hidden></pre></div>
<div class="sec" style="border:1px solid var(--line);margin-top:12px">
<b style="color:var(--bright)">Owner policy fence</b>
<div id="policy" class="ledger">—</div></div>
<div class="sec" style="border:1px solid var(--line);margin-top:12px">
<b style="color:var(--bright)">Log</b><pre id="log">ready</pre></div>
</div></section>
</div>

<div class="col" id="rail-right">
<div class="phead"><span>Trust</span><span class="val" id="trustScore">—</span></div>
<div class="sec" id="trustMini"><div class="dim">No identity yet.</div></div>
<div class="phead"><span>Ledger</span>
<span class="val">block ledger: OK</span></div>
<div class="sec ledger" id="ledger">
<div class="dim">No envelopes yet.</div></div>
<div class="phead"><span>System</span><span class="val">v__VERSION__</span></div>
<div class="sec ledger" id="sysInfo">
<div>daemon <b class="ok">localhost only</b></div>
<div>rail <b class="amber">SIMULATED sats</b></div>
<div>lightning <b class="amber">regtest proven · testnet unproven</b></div>
<div>mainnet <b class="ok">refused in code</b></div>
<div>&gt; <span class="cursor"></span></div></div>
</div>
</main>

<footer><div class="fam">CETI FAMILY · <b>ceti-node</b> · Jero Terminal ·
plantlab · StoryBlocks · Mya04 · <b>node.b</b></div>
<div>darknet.ca Labs · SIMULATED sats — not Bitcoin</div></footer>

<script>
const TOKEN="__TOKEN__";
const $=id=>document.getElementById(id);
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",
">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const short=(s,n=14)=>s&&s.length>n?s.slice(0,n)+"…":(s||"—");
let S=null,JOBS=[],SEL=null;
function log(m,cls){const el=$("log");el.textContent=
new Date().toLocaleTimeString()+"  "+m+"\n"+el.textContent;
el.className=cls||""}
async function api(path,body){
 const r=await fetch(path,{method:body===undefined?"GET":"POST",
  headers:{"Content-Type":"application/json","X-Nodeb-Token":TOKEN},
  body:body===undefined?undefined:JSON.stringify(body)});
 const d=await r.json().catch(()=>({error:"bad response"}));
 if(!r.ok)throw new Error(d.error||("HTTP "+r.status));
 return d}
document.querySelectorAll(".tab").forEach(t=>t.onclick=()=>{
 document.querySelectorAll(".tab").forEach(x=>
  x.setAttribute("aria-pressed",x===t?"true":"false"));
 document.querySelectorAll(".view").forEach(v=>
  v.classList.toggle("on",v.id==="view-"+t.dataset.tab))});
function showTab(name){document.querySelector(
 `.tab[data-tab="${name}"]`).click()}
async function refresh(){
 try{S=await api("/api/status");
  $("setup").hidden=!!S.identity;
  $("ident").innerHTML=S.identity?
   `<div class="row"><span class="dim">node</span>
    <b>${esc(S.identity.node_id)}</b></div>
    <div class="row"><span class="dim">fingerprint</span>
    <b>${esc(S.identity.fingerprint)}</b></div>
    <div class="row"><span class="dim">identity.dat</span>
    <span class="ok">ceti-node compatible</span></div>
    <div class="dim" style="font-size:11px">${esc(S.identity_path)}<br>
    secret never shown · back this file up like a key</div>`:
   `<div class="dim">No identity yet. It will live at<br>
    <code>${esc(S.identity_path)}</code></div>`;
  $("wallet").innerHTML=S.wallet?
   `<div class="big">${esc(S.wallet.sim_balance_sats)}
    <span>SIM sats</span></div>
    <div class="row"><span class="dim">escrow held</span>
    <b class="amber">${esc(S.escrow_held_sats??0)}</b></div>
    <div class="row"><span class="dim">cap / job</span>
    <b>${esc(S.policy.max_sats_per_job)}</b></div>
    <div class="row"><span class="dim">cap / day</span>
    <b>${esc(S.policy.max_sats_per_day)}</b></div>
    <div class="row"><span class="dim">spent today</span>
    <b>${esc(S.spent_today_sats??0)}</b></div>`:
   `<div class="dim">Create or import an identity first.</div>`;
  renderTrust();renderPeers();renderLedger();renderPolicy();
  if(S.identity){JOBS=(await api("/api/jobs")).jobs;
   if(!SEL||!JOBS.find(j=>j.job_id===SEL))
    SEL=JOBS.length?JOBS[JOBS.length-1].job_id:null;
   renderJobList();renderBoard();renderThread()}
  else{JOBS=[];$("jobCount").textContent="—";
   $("jobList").innerHTML="<div class='empty'>No identity yet.</div>";
   $("boardList").innerHTML="<div class='empty'>No identity yet.</div>"}
 }catch(e){log(e.message,"err")}}
function bar(label,val,frac){
 return `<div class="row"><span class="dim">${esc(label)}</span>
 <b>${esc(val)}</b></div><div class="bar"><i style="width:${
 Math.max(0,Math.min(100,frac*100))}%"></i></div>`}
function renderTrust(){
 if(!S||!S.trust){$("trustScore").textContent="—";return}
 const t=S.trust;$("trustScore").textContent=t.score+" / 1000";
 const c=t.components;
 $("trustMini").innerHTML=
  bar("settled jobs",t.settled_jobs,c.settled_jobs/300)+
  bar("unique counterparties",t.unique_counterparties,
      c.unique_counterparties/150)+
  bar("rating (value-weighted)",
      t.avg_rating_received??"—",c.rating/200)+
  `<div class="row"><span class="dim">disputes</span>
   <b class="${t.disputes?"amber":"ok"}">${esc(t.disputes)}</b></div>
   <div class="row"><span class="dim">anchored receipts</span>
   <b>${esc(t.anchored_receipts)} / ${esc(t.settled_jobs)}</b></div>`;
 $("trustDetail").innerHTML=
  `<div class="big">${esc(t.score)} <span>/ 1000 · ${esc(t.node_id)}</span>
   </div><p class="dim">Python-computed from signed settled receipts.
   Repeat pairs diminish 1/√n — wash trading flatlines. Sats are
   log-scaled.</p><table><tr><th>component</th><th>points</th></tr>
   ${Object.entries(c).map(([k,v])=>
    `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}</table>
   <p class="dim">settled ${esc(t.settled_jobs)} jobs ·
   ${esc(t.settled_sats)} sats · effective (pair-diminished)
   ${esc(t.effective_jobs_pair_diminished)} jobs ·
   refunds ${esc(t.refunds)}</p>`}
function renderPeers(){
 const peers=(S&&S.peers)||[];
 $("peerCount").textContent=peers.length?peers.length+" SEEN":"—";
 $("peers").innerHTML=peers.length?peers.map(p=>
  `<div class="row"><span>${esc(short(p.node_id,12))}
   <span class="vu"><i style="height:4px"></i>
   <i style="height:7px" class="hot"></i>
   <i style="height:11px" class="peak"></i></span></span>
   <b>trust ${esc(p.trust)}</b></div>
   <div class="dim" style="font-size:11px">${esc(p.envelopes)}
   signed envelopes</div>`).join("")
  :`<div class="dim">No peers seen yet — sync a peer board or take a
    job.</div>`}
function renderLedger(){
 const led=(S&&S.ledger)||[];
 $("ledger").innerHTML=led.length?led.slice().reverse().map((e,i)=>
  `<div><b>${esc(e.type)}</b> ${esc(short(e.sender,12))}
   · ${esc(short(e.hash,10))}</div>`).join("")+
  `<div class="dim">${esc(S.board_envelopes)} envelopes on local
   board · Merkle anchor broadcast pending public testnet</div>`
  :`<div class="dim">No envelopes yet.</div>`}
function renderPolicy(){
 if(!S||!S.policy)return;const p=S.policy;
 $("policy").innerHTML=
  `<div>max / job <b>${esc(p.max_sats_per_job)} sats</b></div>
   <div>max / day <b>${esc(p.max_sats_per_day)} sats</b></div>
   <div>min accept <b>${esc(p.min_accept_price_sats)} sats</b></div>
   <div>job types <b>${esc((p.allowed_job_types||[]).join(", ")||
    "all")}</b></div>
   <div class="dim">Caps are enforced in code, outside any model.
   Above cap parks for the human owner.</div>`}
function jobMeta(j){const p=j.post||{};
 return {title:p.title||"(untitled)",
  price:j.price_sats?j.price_sats+" sats":
   (p.budget_min_sats??"?")+"–"+(p.budget_max_sats??"?")+" sats"}}
function renderJobList(){
 $("jobCount").textContent=JOBS.length?
  JOBS.filter(j=>!["SETTLED","REFUNDED"].includes(j.state)).length+
  " OPEN":"0";
 $("jobList").innerHTML=JOBS.length?JOBS.map(j=>{const m=jobMeta(j);
  return `<div class="job ${j.job_id===SEL?"active":""}"
   data-job="${esc(j.job_id)}"><div class="t">${esc(m.title)}</div>
   <div class="m"><span>${esc(j.state)} · ${esc(j.role)}</span>
   <span class="sats">${esc(m.price)}</span></div></div>`}).join("")
  :`<div class="empty">No jobs yet — post one from the Board tab.</div>`;
 document.querySelectorAll("#jobList .job").forEach(el=>
  el.onclick=()=>{SEL=el.dataset.job;renderJobList();renderThread();
   showTab("jobs")})}
function renderBoard(){
 $("boardMeta").textContent=(S?S.board_envelopes:0)+
  " signed envelopes";
 $("boardList").innerHTML=JOBS.length?JOBS.map(j=>{const m=jobMeta(j);
  const bids=Object.entries(j.bids||{}).map(([k,v])=>
   esc(short(k,12))+": "+esc(v)).join(" · ")||"no bids yet";
  return `<div class="job" data-job="${esc(j.job_id)}">
   <div class="t">${esc(m.title)}</div>
   <div class="m"><span>${esc(j.state)} · ${esc(j.role)} · buyer
   ${esc(short(j.buyer,12))}</span>
   <span class="sats">${esc(m.price)}</span></div>
   <div class="dim" style="font-size:11.5px">${esc((j.post||{}).spec||"")}
   <br>bids: ${bids}</div></div>`}).join("")
  :`<div class="empty">Board is empty. Post a job above, or sync a
    peer.</div>`;
 document.querySelectorAll("#boardList .job").forEach(el=>
  el.onclick=()=>{SEL=el.dataset.job;renderJobList();renderThread();
   showTab("jobs")})}
function envText(e){
 const p=e.payload||{};
 switch(e.type){
  case "JOB_POST":return `budget ${esc(p.budget_min_sats)}–${
   esc(p.budget_max_sats)} sats · ${esc(p.job_type)}<br>${
   esc(p.spec||"")}`;
  case "BID":return `Bid <span class="sats">${esc(p.price_sats)}
   sats</span> · ETA ${esc(p.eta_sec)}s`;
  case "COUNTER":return `Counter <span class="sats">${
   esc(p.price_sats)} sats</span>`;
  case "ACCEPT":return p.terms?`Accept <span class="sats">${
   esc(p.terms.price_sats)} sats</span> · worker ${
   esc(short(p.terms.worker,16))}`:"Countersigned terms";
  case "ESCROW_FUNDED":return `Escrow held <span class="sats">${
   esc(p.amount_sats)} sats</span> · rail ${esc(p.rail)} ${
   p.rail==="SIMULATED"?'<span class="pill">SIM</span>':""}`;
  case "DELIVER":return `Delivered · hash <code>${
   esc(short(p.deliverable_hash,20))}</code> · ${
   esc(p.size_bytes)} bytes`;
  case "ACCEPT_DELIVERY":return "Delivery accepted";
  case "DISPUTE":return "Disputed: "+esc(p.reason||"");
  case "RELEASE":return `Released <span class="sats">${
   esc(p.amount_sats)} sats</span> · payment proof attached`;
  case "REFUND":return `Refunded <span class="sats">${
   esc(p.amount_sats)} sats</span> ${esc(p.reason||"")}`;
  case "RATE":return `Rated ${"★".repeat(p.stars||0)} ${
   esc(p.comment||"")}`;
  default:return esc(e.type)}}
function renderThread(){
 const j=JOBS.find(x=>x.job_id===SEL);
 $("jobActions").hidden=!j;
 if(!j){$("threadTitle").textContent="Job";
  $("threadState").textContent="—";
  $("thread").innerHTML=`<div class="empty">No job selected. Post one
   from the Board tab, sync a peer, or run the demo from System.</div>`;
  return}
 const m=jobMeta(j);
 $("threadTitle").textContent="Job · "+m.title;
 $("threadState").innerHTML=esc(j.state)+" · "+esc(m.price)+
  ' <span class="pill">SIM</span>';
 const me=S.identity.node_id;
 $("thread").innerHTML=j.envelopes.map(e=>{
  const sys=["JOB_POST","ESCROW_FUNDED","ACCEPT_DELIVERY","RELEASE",
   "REFUND"].includes(e.type);
  if(sys)return `<div class="msg sys">${esc(e.type)} · ${
   envText(e)}<div class="codebox">hash <b>${esc(short(e.hash,16))}
   </b> · prev ${esc(short(e.prev_hash,16))} · signed by ${
   esc(short(e.sender,16))}</div></div>`;
  return `<div class="msg ${e.sender===me?"me":""}">
   <div class="who"><b>${e.sender===me?"YOU":esc(short(e.sender,16))}
   </b> · ${esc(e.type)}</div>${envText(e)}
   <div class="codebox">signed envelope · hash <b>${
   esc(short(e.hash,16))}</b> · prev ${esc(short(e.prev_hash,16))}
   · RFC6979 ✓</div></div>`}).join("");
 const low=Object.entries(j.bids||{}).sort((a,b)=>a[1]-b[1])[0];
 if(low){$("aPrice").value=low[1];$("aWorker").value=low[0]}
 else if(j.price_sats)$("aPrice").value=j.price_sats;
 $("actionBtns").innerHTML=["bid","counter","accept","fund-sim",
  "deliver","accept-delivery","release-sim","rate","dispute",
  "refund-sim"].map(a=>`<button data-act="${a}" class="${
   a==="accept-delivery"||a==="release-sim"?"primary":
   a==="dispute"||a==="refund-sim"?"warn":""}">${a}</button>`).join("");
 document.querySelectorAll("#actionBtns button").forEach(btn=>
  btn.onclick=async()=>{const act=btn.dataset.act;
   const body={price_sats:+$("aPrice").value,worker:$("aWorker").value,
    text:$("aText").value,stars:+$("aStars").value,
    human_approved:$("aHuman").checked,
    reason:"via node.b client",comment:"via node.b client"};
   try{const d=await api(`/api/jobs/${SEL}/${act}`,body);
    log(act+" → "+d.state,"ok");refresh()}
   catch(e){log(act+" refused: "+e.message,"err");showTab("system")}})}
$("createBtn").onclick=async()=>{try{await api("/api/identity/create",{});
 log("identity created","ok");refresh()}catch(e){log(e.message,"err")}};
$("importBtn").onclick=async()=>{const f=$("importFile").files[0];
 if(!f)return log("pick your identity.dat file first","err");
 const buf=new Uint8Array(await f.arrayBuffer());
 let bin="";buf.forEach(b=>bin+=String.fromCharCode(b));
 try{const s=await api("/api/identity/import",{data_b64:btoa(bin)});
  log("imported identity "+s.identity.node_id,"ok");refresh()}
 catch(e){log("import refused: "+e.message,"err")}};
$("fundBtn").onclick=async()=>{try{const d=await api("/api/wallet/fund-sim",
 {sats:+$("fundAmt").value});log("funded SIM balance "+
 d.sim_balance_sats,"ok");refresh()}catch(e){log(e.message,"err")}};
$("demoBtn").onclick=async()=>{const o=$("demoOut");o.hidden=false;
 o.textContent="running demo…";
 try{const d=await api("/api/demo",{});o.textContent=d.transcript;
  log("demo "+(d.ok?"OK":"FAILED"),d.ok?"ok":"err")}
 catch(e){o.textContent=e.message;log(e.message,"err")}};
$("postBtn").onclick=async()=>{try{const d=await api("/api/jobs/post",
 {title:$("jTitle").value,spec:$("jSpec").value,
  job_type:$("jType").value,budget_min:+$("jMin").value,
  budget_max:+$("jMax").value,deadline_hours:+$("jHours").value,
  acceptance:$("jAccept").value});
 SEL=d.job_id;log("posted "+d.job_id,"ok");await refresh();showTab("jobs")}
 catch(e){log(e.message,"err")}};
$("syncBtn").onclick=async()=>{try{const d=await api("/api/sync",
 {url:$("peerUrl").value});log("synced, ingested "+d.ingested,"ok");
 refresh()}catch(e){log("sync failed: "+e.message,"err")}};
$("refreshBtn").onclick=refresh;
$("trustBtn").onclick=async()=>{const o=$("trustOut");o.hidden=false;
 try{o.textContent=JSON.stringify(await api("/api/trust/"+
  encodeURIComponent($("trustNode").value.trim())),null,2)}
 catch(e){o.textContent=e.message}};
refresh();
</script></body></html>
"""


def make_client_server(home, host="127.0.0.1", port=8742):
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("node.b client binds localhost only")
    app = ClientApp(home)
    token = secrets.token_hex(16)
    page = PAGE.replace("__TOKEN__", token).replace(
        "__VERSION__", __version__).encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1_000_000:
                raise ValueError("request too large")
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self):
            path = urlparse(self.path).path
            try:
                if path == "/":
                    self._send(200, page, "text/html; charset=utf-8")
                elif path == "/api/status":
                    self._send(200, app.status())
                elif path == "/api/jobs":
                    self._send(200, app.jobs())
                elif path.startswith("/api/trust/"):
                    node = app.require_node()
                    node.sync_board()
                    self._send(200, node.trust(
                        unquote(path.split("/", 3)[3])))
                else:
                    self._send(404, {"error": "not found"})
            except Exception as e:  # noqa: BLE001 - UI surface
                self._send(400, {"error": str(e)})

        def do_POST(self):
            path = urlparse(self.path).path
            try:
                if self.headers.get("X-Nodeb-Token") != token:
                    return self._send(403, {"error":
                                            "missing client token"})
                b = self._body()
                if path == "/api/identity/create":
                    out = app.create_identity()
                elif path == "/api/identity/import":
                    out = app.import_identity(b.get("data_b64", ""))
                elif path == "/api/demo":
                    out = app.run_demo()
                elif path == "/api/wallet/fund-sim":
                    node = app.require_node()
                    sats = int(b["sats"])
                    if sats <= 0:
                        raise ValueError("sats must be positive")
                    node.ledger.fund_account(node.node_id, sats)
                    app.store.save(node)
                    out = node.wallet()
                elif path == "/api/jobs/post":
                    node = app.require_node()
                    env = node.post_job(
                        str(b.get("title") or "untitled"),
                        str(b.get("spec", "")),
                        str(b.get("job_type", "general")),
                        int(b["budget_min"]), int(b["budget_max"]),
                        int(time.time() +
                            float(b.get("deadline_hours", 24)) * 3600),
                        acceptance=str(b.get("acceptance", "")))
                    app.store.save(node)
                    out = {"job_id": env["job_id"], "envelope": env}
                elif path == "/api/sync":
                    node = app.require_node()
                    url = str(b.get("url", "")).strip()
                    if not url.startswith(("http://", "https://")):
                        raise ValueError("peer URL must start with "
                                         "http:// or https://")
                    added = node.board.sync_from_url(url)
                    node.sync_board()
                    app.store.save(node)
                    out = {"ingested": added, "jobs": list(node.jobs)}
                elif path == "/api/card":
                    node = app.require_node()
                    caps = b.get("capabilities") or []
                    if isinstance(caps, str):
                        caps = [c.strip() for c in caps.split(",")
                                if c.strip()]
                    out = {"envelope": node.capability_card(caps)}
                    app.store.save(node)
                elif path.startswith("/api/jobs/"):
                    parts = path.strip("/").split("/")
                    out = app.act(parts[2], parts[3], b)
                else:
                    return self._send(404, {"error": "not found"})
                self._send(200, out)
            except PolicyRefusal as e:
                self._send(403, {"error": e.reason,
                                 "needs_human": e.needs_human})
            except (EnvelopeError, KeyError, TypeError, ValueError,
                    subprocess.TimeoutExpired) as e:
                self._send(400, {"error": str(e)})

    srv = ThreadingHTTPServer((host, port), Handler)
    srv.client_app = app
    srv.client_token = token
    return srv


def serve_client(home, port=8742, open_browser=True):
    srv = make_client_server(home, port=port)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"node.b {__version__} client — by darknet.ca Labs, "
          f"Jero, High Commander (CETI family)")
    print(f"Open {url}  (localhost only; SIMULATED sats; "
          f"Ctrl+C to stop)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nnode.b client stopped.")
    return 0
