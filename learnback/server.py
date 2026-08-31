#!/usr/bin/env python3
"""Hermes learn-back dashboard + approval gate.

Escaped output, paginated pending queue (50/page), bulk page actions,
optional token auth. Bind address/port and auth come from config.json.

Approve appends the fact to the agent memory file and triggers the
knowledge sync so every workstation receives it on the next push.
"""
import html
import json
import os
import re
import sqlite3
import subprocess
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.environ.get("HERMES_LEARNBACK_BASE", os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(BASE, "config.json")))
BIND = (CFG.get("bind_host", "127.0.0.1"), int(CFG.get("bind_port", 3312)))
TOKEN = CFG.get("auth_token") or ""
AUTH_ENABLED = bool(TOKEN) and not TOKEN.startswith("CHANGE-ME")
PAGE_SIZE = 50

RE_RULES = re.compile(r"\b(never|always|must not|do not|don't|hard rule|mandatory|forbidden|required|only (?:via|through|from))\b", re.I)
RE_INFRA = re.compile(r"(/root/|/Users/|/opt/|/srv/|/var/|endpoint|systemd|timer|service|database|\.db\b|port \d|runs? on|lives? at|source of truth|\bSOT\b|gateway|syncs?)", re.I)
RE_FIXES = re.compile(r"\b(fix(?:ed|es)?|root cause|bug|broke(?:n)?|resolv(?:ed|es)|gotcha|workaround|failure mode|corrupt(?:ed|ion)?)\b", re.I)
RE_METRICS = re.compile(r"(\d+(?:\.\d+)?%|\$\d|\bCPL\b|\bCTR\b|\bRPC\b|rating|as of \d|queue.{0,24}\d|~?\d{3,} (?:messages|files|rows|sessions|leads)|\b(complete[dm]?|blocked|pending review)\b)", re.I)

def category(fact):
    if RE_RULES.search(fact): return "rules"
    if RE_METRICS.search(fact): return "metrics"
    if RE_INFRA.search(fact): return "infra"
    if RE_FIXES.search(fact): return "fixes"
    return "other"

def db():
    c = sqlite3.connect(os.path.join(BASE, "learnback.db"))
    c.row_factory = sqlite3.Row
    try:
        c.execute("ALTER TABLE candidates ADD COLUMN category TEXT")
        c.commit()
    except sqlite3.OperationalError:
        pass
    todo = c.execute("SELECT id, fact FROM candidates WHERE category IS NULL OR category=''").fetchall()
    if todo:
        for r in todo:
            c.execute("UPDATE candidates SET category=? WHERE id=?", (category(r["fact"]), r["id"]))
        c.commit()
    return c

def memory_append(fact):
    with open(CFG["memory_path"], "a", encoding="utf-8") as f:
        f.write("\u00a7\n" + fact.strip() + "\n")

def trigger_sync():
    try:
        subprocess.run(["systemctl", "start", "--no-block", CFG.get("sync_service", "hermes-knowledge-sync.service")])
    except Exception as e:
        print(f"sync trigger skipped: {e}", flush=True)

def esc(s):
    return html.escape(str(s or ""), quote=True)

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hermes Bridge - Learning</title>
<style>
:root{{color-scheme:dark}}
body{{font-family:-apple-system,system-ui,sans-serif;background:#0d1117;color:#e6edf3;margin:0;padding:24px;max-width:980px;margin:0 auto}}
h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:14px;color:#8b949e;margin:28px 0 12px;text-transform:uppercase;letter-spacing:.08em}}
.sub{{color:#8b949e;font-size:13px;margin-bottom:20px}}
.cards{{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:8px}}
.stat{{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:12px 18px;min-width:110px}}
.stat b{{font-size:22px;display:block}} .stat span{{color:#8b949e;font-size:11px}}
.card{{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:14px;margin-bottom:10px}}
.fact{{font-size:14px;line-height:1.5;word-wrap:break-word}}
.meta{{color:#8b949e;font-size:11px;margin-top:8px}}
button{{border:0;border-radius:6px;padding:6px 14px;font-size:12px;cursor:pointer;margin-right:8px;margin-top:10px}}
.app{{background:#238636;color:#fff}} .rej{{background:#da3633;color:#fff}} .rej2{{background:transparent;color:#8b949e;border:1px solid #30363d}}
.pager{{margin:14px 0;color:#8b949e;font-size:13px}} .pager a{{color:#58a6ff;text-decoration:none;margin:0 8px}}
.empty{{color:#8b949e;font-size:13px;padding:20px;border:1px dashed #30363d;border-radius:8px}}
.approved .fact{{color:#3fb950}} .rejected .fact{{color:#8b949e;text-decoration:line-through}}
</style></head><body>
<h1>Hermes Bridge - Learning</h1>
<div class="sub">{total_sessions}+ sessions distilled by {model} &middot; nothing reaches the CLIs until you approve &middot; auto-refresh 30s</div>
<div class="cards">
<div class="stat"><b>{pending}</b><span>PENDING</span></div>
<div class="stat"><b>{approved}</b><span>APPROVED</span></div>
<div class="stat"><b>{rejected}</b><span>REJECTED</span></div>
<div class="stat"><b>{batches}</b><span>BATCHES</span></div>
</div>
<h2>Pending approval {pager}</h2>
{catnav}
<div class="pager">{bulk}<a href="?page={prev}&filter={f}&token={t}#p">&larr; newer</a> page {page} of {pages} <a href="?page={next}&filter={f}&token={t}#p">older &rarr;</a></div>
{pending_html}
<div class="pager"><a href="?page={prev}&filter={f}&token={t}#p">&larr; newer</a> page {page} of {pages} <a href="?page={next}&filter={f}&token={t}#p">older &rarr;</a></div>
<h2>Approved (newest 50 - in agent memory, syncing to every CLI)</h2>
{approved_html}
<h2>Rejected (newest 50)</h2>
{rejected_html}
<script>
const T=new URLSearchParams(location.search).get('token')||'';
function decide(id,ok){{fetch('/decide?id='+id+'&ok='+(ok?1:0)+'&token='+encodeURIComponent(T),{{method:'POST'}}).then(()=>document.getElementById('c'+id).style.opacity=.35)}}
function bulk(ok){{if(!confirm(ok?'Approve every fact on this page?':'Reject every fact on this page?'))return;const p=new URLSearchParams(location.search);let a='page='+(p.get('page')||'1');if(p.get('filter'))a+='&filter='+encodeURIComponent(p.get('filter'));if(p.get('ids'))a+='&ids='+encodeURIComponent(p.get('ids'));a+='&token='+encodeURIComponent(T);fetch('/bulk?ok='+(ok?1:0)+'&'+a,{{method:'POST'}}).then(()=>location.reload())}}
setTimeout(()=>location.reload(),30000)
</script>
</body></html>"""

class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="text/html"):
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        if not AUTH_ENABLED:
            return True
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        supplied = (q.get("token", [""])[0] or
                    self.headers.get("X-Auth-Token", ""))
        return supplied == TOKEN

    def page_rows(self, c, page, cat=None, ids=None):
        if ids:
            marks = ",".join("?" for _ in ids)
            where = f"status='pending' AND id IN ({marks})"
            args = list(ids)
        elif cat:
            where = "status='pending' AND category=?"
            args = [cat]
        else:
            where = "status='pending'"
            args = []
        total = c.execute(f"SELECT count(*) n FROM candidates WHERE {where}", args).fetchone()["n"]
        pages = max(1, -(-total // PAGE_SIZE))
        page = max(1, min(page, pages))
        rows = c.execute(
            f"SELECT * FROM candidates WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            args + [PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
        return rows, total, pages, page

    def do_GET(self):
        if not self._authorized():
            return self._send(401, b"unauthorized", "text/plain")
        if self.path.startswith("/api/state"):
            c = db()
            state = {r["status"]: r["n"] for r in c.execute(
                "SELECT status, count(*) n FROM candidates GROUP BY status")}
            return self._send(200, json.dumps(state).encode(), "application/json")
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        page = int(q.get("page", ["1"])[0])
        cat = q.get("filter", [None])[0]
        if cat not in ("rules", "infra", "fixes", "metrics", "other", None):
            cat = None
        ids = [int(x) for x in q.get("ids", [""])[0].split(",") if x.strip().isdigit()]
        c = db()
        stats = c.execute("""SELECT
            (SELECT count(*) FROM candidates WHERE status='pending') p,
            (SELECT count(*) FROM candidates WHERE status='approved') a,
            (SELECT count(*) FROM candidates WHERE status='rejected') r,
            (SELECT count(*) FROM batches) b,
            (SELECT ifnull(sum(n_sessions),0) FROM batches) s""").fetchone()
        rows, total, pages, page = self.page_rows(c, page, cat, ids)

        def card(r):
            st = "approved" if r["status"] == "approved" else ("rejected" if r["status"] == "rejected" else "")
            btns = (f'<button class="app" onclick="decide({r["id"]},1)">Approve</button>'
                    f'<button class="rej" onclick="decide({r["id"]},0)">Reject</button>') if r["status"] == "pending" else ""
            rej2 = ('<button class="rej2" onclick="decide(%d,0)">Reject</button>' % r["id"]) if r["status"] == "approved" else ""
            return (f'<div class="card {st}" id="c{r["id"]}"><div class="fact">{esc(r["fact"])}</div>'
                    f'<div class="meta">#{r["id"]} &middot; {esc(r["lane"])} &middot; {esc(r["source_ref"])} &middot; {esc(r["created_at"])}</div>'
                    f'{btns}{rej2}</div>')

        cats = c.execute("SELECT category, count(*) n FROM candidates WHERE status='pending' GROUP BY category").fetchall()
        catnav = ' '.join(
            f'<a href="?filter={k}&token={esc(TOKEN) if AUTH_ENABLED else ""}" style="margin-right:12px;{("color:#3fb950;font-weight:600" if cat == k else "")}">{k} {n}</a>'
            for k, n in sorted(cats, key=lambda x: {"rules": 0, "infra": 1, "fixes": 2, "other": 3, "metrics": 4}.get(x["category"] or "other", 9)))
        catnav = f'<div class="pager">{catnav}<a href="?token={esc(TOKEN) if AUTH_ENABLED else ""}">all</a></div>'
        bulk = (f'<button class="app" onclick="bulk(1)">Approve all on this page</button>'
                f'<button class="rej" onclick="bulk(0)">Reject all on this page</button>') if rows else ""
        pend = "".join(card(r) for r in rows) or '<div class="empty">Nothing pending.</div>'
        appr = "".join(card(r) for r in c.execute(
            "SELECT * FROM candidates WHERE status='approved' ORDER BY decided_at DESC LIMIT 50")) or '<div class="empty">Nothing approved yet.</div>'
        rej = "".join(card(r) for r in c.execute(
            "SELECT * FROM candidates WHERE status='rejected' ORDER BY decided_at DESC LIMIT 50")) or '<div class="empty">Nothing rejected.</div>'
        html_out = PAGE.format(
            pending=stats["p"], approved=stats["a"], rejected=stats["r"],
            batches=stats["b"], total_sessions=stats["s"], model=esc(CFG.get("model", "model")),
            pending_html=pend, approved_html=appr, rejected_html=rej,
            page=page, pages=pages, prev=max(1, page - 1), next=min(pages, page + 1),
            pager=f"({total} total)", bulk=bulk + " ", f=cat or "",
            t=esc(TOKEN) if AUTH_ENABLED else "", catnav=catnav)
        self._send(200, html_out.encode())

    def do_POST(self):
        if not self._authorized():
            return self._send(401, b"unauthorized", "text/plain")
        parsed = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(parsed.query)
        c = db()
        def decide(cid, approve):
            row = c.execute("SELECT fact,status FROM candidates WHERE id=?", (cid,)).fetchone()
            if row and row["status"] == "pending":
                if approve:
                    memory_append(row["fact"])
                    c.execute("UPDATE candidates SET status='approved', decided_at=datetime('now') WHERE id=?", (cid,))
                else:
                    c.execute("UPDATE candidates SET status='rejected', decided_at=datetime('now') WHERE id=?", (cid,))
                return True
            if row and row["status"] == "approved" and not approve:
                c.execute("UPDATE candidates SET status='rejected', decided_at=datetime('now') WHERE id=?", (cid,))
                return True
            return False
        if parsed.path == "/decide":
            decide(q["id"][0], q["ok"][0] == "1")
            c.commit()
            if q["ok"][0] == "1":
                trigger_sync()
            return self._send(200, b"ok", "text/plain")
        if parsed.path == "/bulk":
            page = int(q.get("page", ["1"])[0])
            cat = q.get("filter", [None])[0]
            if cat not in ("rules", "infra", "fixes", "metrics", "other", None):
                cat = None
            ids = [int(x) for x in q.get("ids", [""])[0].split(",") if x.strip().isdigit()]
            rows, *_ = self.page_rows(c, page, cat, ids)
            n = sum(1 for r in rows if decide(r["id"], q["ok"][0] == "1"))
            c.commit()
            if q["ok"][0] == "1" and n:
                trigger_sync()
            return self._send(200, f"{n} decided".encode(), "text/plain")
        self._send(404, b"no")

    def log_message(self, *a):
        pass

if __name__ == "__main__":
    print(f"hermes-learnback serving on {BIND[0]}:{BIND[1]} auth={'on' if AUTH_ENABLED else 'off'}", flush=True)
    ThreadingHTTPServer(BIND, H).serve_forever()
