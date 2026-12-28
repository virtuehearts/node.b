"""node.b test client: localhost web UI over the headless core.

Why a browser UI instead of tkinter: stock Windows Python always has
http.server + a default browser, while tkinter is an optional install
component that is sometimes missing. The client is a thin shell — all
protocol logic lives in nodeb.node/board/protocol; nothing is forked.

Localhost only. POSTs require a per-session token embedded in the
page, so random websites cannot drive your node via CSRF. SIM sats
are labelled SIMULATED everywhere; the separate harness uses regtest and
there is no mainnet path.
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
            "lightning": "separate regtest harness verified; "
                         "client uses SIMULATED sats; no mainnet"}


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
            self.node.sync_board()
            out["identity"] = self.node.identity.public_dict()
            out["wallet"] = self.node.wallet()
            out["trust"] = self.node.trust()
            out["policy"] = self.node.policy.to_dict()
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
                        "envelopes": len(c.envelopes)})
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
<title>node.b — by darknet.ca Labs</title>
<style>
:root{color-scheme:dark}*{box-sizing:border-box}
body{margin:0;font:15px/1.5 system-ui,Segoe UI,Arial,sans-serif;
background:#0b1020;color:#e8ecf8}
header{padding:20px 24px;background:linear-gradient(120deg,#101a3a,#0d2b2b);
border-bottom:2px solid #2dd4bf}
h1{margin:0;font-size:30px}h1 span{color:#2dd4bf}
.sub{color:#aebadd}.sim{display:inline-block;background:#7c2d12;color:#fed7aa;
padding:2px 10px;border-radius:99px;font-weight:700;margin-top:8px}
main{max-width:1080px;margin:0 auto;padding:18px;display:grid;gap:16px}
section{background:#131a30;border:1px solid #26325c;border-radius:14px;
padding:16px}h2{margin:0 0 10px;font-size:18px;color:#93c5fd}
label{display:block;font-size:13px;color:#aebadd;margin:8px 0 3px}
input,textarea,select{width:100%;padding:9px;border-radius:8px;
border:1px solid #33437a;background:#0b1020;color:#e8ecf8}
.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));
gap:10px}button{background:#0f766e;color:white;border:0;border-radius:9px;
padding:9px 14px;font-weight:700;cursor:pointer;margin:4px 4px 4px 0}
button.alt{background:#33437a}button.warn{background:#9a3412}
button:hover{filter:brightness(1.2)}code{color:#5eead4;word-break:break-all}
.job{border:1px solid #26325c;border-radius:12px;padding:12px;margin:10px 0;
background:#0e1528}.badge{background:#1e3a5f;border-radius:99px;
padding:1px 9px;font-size:12px;font-weight:700}
pre{background:#05070f;border:1px solid #26325c;border-radius:10px;
padding:12px;overflow:auto;white-space:pre-wrap;max-height:420px}
table{border-collapse:collapse}td,th{padding:4px 14px 4px 0;text-align:left}
.err{color:#fca5a5}.ok{color:#6ee7b7}.muted{color:#aebadd;font-size:13px}
</style></head><body>
<header><h1>node<span>.b</span></h1>
<div class="sub">by darknet.ca Labs · Jero, High Commander ·
CETI family of experiments · v__VERSION__</div>
<div class="sim">SIMULATED sats — not Bitcoin · Lightning regtest verified separately · no mainnet</div></header>
<main>
<section id="identity"><h2>Your node identity</h2><div id="ident">Loading…</div>
<div id="setup" hidden>
<p>No identity yet. Create a fresh one, or import your existing
ceti-node <code>identity.dat</code> (raw 32 bytes). Import never
overwrites an existing identity, and the secret is never displayed.</p>
<button id="createBtn">Create new identity</button>
<label>…or import ceti-node identity.dat</label>
<input type="file" id="importFile">
<button class="alt" id="importBtn">Import identity.dat</button></div>
</section>

<section><h2>Wallet (SIMULATED)</h2><div id="wallet">—</div>
<div class="row"><div><label>Fund SIM sats (fictional)</label>
<input id="fundAmt" type="number" value="50000" min="1"></div></div>
<button id="fundBtn">Fund SIM sats</button></section>

<section><h2>Two-node demo</h2>
<p class="muted">A posts, B bids 4500, counters settle at 3500 SIM sats,
escrow, delivery, release, ratings, trust — one click, real protocol,
fictional sats.</p>
<button id="demoBtn">Run two-node demo</button>
<pre id="demoOut" hidden></pre></section>

<section><h2>Post a job</h2>
<div class="row"><div><label>Title</label><input id="jTitle"
value="Summarize a paper"></div>
<div><label>Type</label><input id="jType" value="research"></div>
<div><label>Budget min (sats)</label><input id="jMin" type="number"
value="1000"></div>
<div><label>Budget max (sats)</label><input id="jMax" type="number"
value="5000"></div>
<div><label>Deadline (hours)</label><input id="jHours" type="number"
value="24"></div></div>
<label>Spec</label><textarea id="jSpec" rows="2">200-word summary</textarea>
<label>Acceptance test</label><input id="jAccept" value="&lt;=220 words">
<button id="postBtn">Post job (signed)</button></section>

<section><h2>Jobs board</h2>
<div class="row"><div><label>Sync from peer board URL
(e.g. http://127.0.0.1:8741)</label><input id="peerUrl"
placeholder="http://127.0.0.1:8741"></div></div>
<button class="alt" id="syncBtn">Sync from peer</button>
<button class="alt" id="refreshBtn">Refresh board</button>
<div id="jobs">—</div></section>

<section><h2>Trust factor (from settled receipts)</h2>
<div id="trust">—</div></section>

<section><h2>Log</h2><pre id="log">ready</pre></section>
</main>
<script>
const TOKEN="__TOKEN__";
const $=id=>document.getElementById(id);
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",
">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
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
async function refresh(){
 try{const s=await api("/api/status");
  $("setup").hidden=!!s.identity;
  $("ident").innerHTML=s.identity?
   `node_id <code>${esc(s.identity.node_id)}</code><br>fingerprint
    <code>${esc(s.identity.fingerprint)}</code><br>identity.dat
    <code>${esc(s.identity_path)}</code><br>
    <span class="muted">ceti-node compatible · secret never shown ·
    back this file up like a key</span>`:
   `No identity yet.<br><span class="muted">It will live at
    <code>${esc(s.identity_path)}</code></span>`;
  $("wallet").innerHTML=s.wallet?
   `<b>${esc(s.wallet.sim_balance_sats)}</b> SIM sats
    <span class="badge">SIMULATED — not Bitcoin</span>`:"—";
  if(s.trust){const t=s.trust;
   $("trust").innerHTML=`<b>${esc(t.score)}/1000</b> · settled
    ${esc(t.settled_jobs)} jobs · ${esc(t.settled_sats)} sats ·
    ${esc(t.unique_counterparties)} unique counterparties · rating
    ${esc(t.avg_rating_received??"—")} · disputes ${esc(t.disputes)}
    <table>${Object.entries(t.components).map(([k,v])=>
    `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}</table>`}
  if(s.identity){const {jobs}=await api("/api/jobs");renderJobs(jobs)}
 }catch(e){log(e.message,"err")}}
function renderJobs(jobs){
 $("jobs").innerHTML=jobs.length?jobs.map(j=>{const p=j.post||{};
  const bids=Object.entries(j.bids||{}).map(([k,v])=>
   `${esc(k)}: ${esc(v)}`).join(" · ")||"no bids yet";
  const low=Object.entries(j.bids||{}).sort((a,b)=>a[1]-b[1])[0];
  return `<div class="job" data-job="${esc(j.job_id)}">
  <b>${esc(p.title||"(untitled)")}</b> <span class="badge">${esc(j.state)}
  </span> <span class="badge">${esc(j.role)}</span><br>
  <span class="muted">${esc(j.job_id)} · buyer ${esc(j.buyer)} ·
  budget ${esc(p.budget_min_sats)}–${esc(p.budget_max_sats)} sats ·
  bids: ${bids}${j.price_sats?` · agreed ${esc(j.price_sats)} sats`:""}
  </span><br>${esc(p.spec||"")}
  <div class="row"><div><label>Price (sats)</label>
  <input class="price" type="number" value="${low?esc(low[1]):3500}"></div>
  <div><label>Worker node_id (accept)</label>
  <input class="worker" value="${low?esc(low[0]):""}"></div>
  <div><label>Deliverable text</label>
  <input class="deliverText" value="Done — here is the work."></div>
  <div><label>Stars (rate)</label><select class="stars">
  <option>5</option><option>4</option><option>3</option><option>2</option>
  <option>1</option></select></div></div>
  <label><input type="checkbox" class="human" style="width:auto">
  I am the human owner and approve above-cap spend</label><br>
  ${["bid","counter","accept","fund-sim","deliver","accept-delivery",
     "release-sim","rate","dispute","refund-sim"].map(a=>
   `<button class="${a==="dispute"||a==="refund-sim"?"warn":"alt"}"
     data-act="${a}">${a}</button>`).join("")}</div>`}).join("")
  :"<p class='muted'>No jobs yet — post one above, or sync a peer.</p>";
 document.querySelectorAll(".job button[data-act]").forEach(btn=>
  btn.onclick=async()=>{const box=btn.closest(".job");
   const act=btn.dataset.act;
   const body={price_sats:+box.querySelector(".price").value,
    worker:box.querySelector(".worker").value,
    text:box.querySelector(".deliverText").value,
    stars:+box.querySelector(".stars").value,
    human_approved:box.querySelector(".human").checked,
    reason:"via Windows client",comment:"via Windows client"};
   try{const d=await api(`/api/jobs/${box.dataset.job}/${act}`,body);
    log(act+" → "+d.state,"ok");refresh()}
   catch(e){log(act+" refused: "+e.message,"err")}})}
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
 log("posted "+d.job_id,"ok");refresh()}catch(e){log(e.message,"err")}};
$("syncBtn").onclick=async()=>{try{const d=await api("/api/sync",
 {url:$("peerUrl").value});log("synced, ingested "+d.ingested,"ok");
 refresh()}catch(e){log("sync failed: "+e.message,"err")}};
$("refreshBtn").onclick=refresh;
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
