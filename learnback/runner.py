#!/usr/bin/env python3
"""Hermes learn-back runner.

Pulls a batch of sessions from a transcript lane DB, distills durable facts
via an Anthropic-compatible chat endpoint, and files them as PENDING
candidates in learnback.db. Nothing enters agent memory without human
approval on the dashboard.

Lanes are configured in config.json (see config.example.json):

    "lanes": {
      "claude": {"db": "...", "sessions": "...", "messages": "...", "id_col": "..."}
    }

Table/column identifiers come from config, so they are validated against
^[A-Za-z0-9_]+$ before being interpolated into SQL.
"""
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request

PII = re.compile(r"\d{3}-\d{3}-\d{4}|[\w.+-]+@[\w-]+\.[\w.]+|\+1 \d")
IDENT = re.compile(r"^[A-Za-z0-9_]+$")

BASE = os.environ.get("HERMES_LEARNBACK_BASE", os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(BASE, "config.json")))

PROMPT = """You extract durable operational facts from AI coding-agent session digests for a small team that runs many AI CLIs across several machines.

Keep ONLY facts useful to a FUTURE agent session across any CLI: confirmed fixes, discovered gotchas and their resolutions, infrastructure facts that changed, stable owner preferences, reusable procedures that worked. The fact must be understandable without seeing the session.

NEVER include: transient task status, staleable metrics, session chatter, credentials, tokens, phone numbers, client PII. Keep each fact under 240 chars, one fact per string, terse operational style.

Return STRICT JSON only, no markdown: {"facts": ["...", "..."]} with at most 12 facts. Empty array if nothing durable."""


def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    with open(os.path.join(BASE, "runner.log"), "a") as f:
        f.write(line + "\n")


def db():
    c = sqlite3.connect(os.path.join(BASE, "learnback.db"))
    c.execute("""CREATE TABLE IF NOT EXISTS candidates(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT DEFAULT (datetime('now')),
        batch_id INTEGER, lane TEXT, source_ref TEXT,
        fact TEXT, status TEXT DEFAULT 'pending', decided_at TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS processed(
        lane TEXT, session_id TEXT, processed_at TEXT DEFAULT (datetime('now')),
        PRIMARY KEY(lane, session_id))""")
    c.execute("""CREATE TABLE IF NOT EXISTS batches(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at TEXT DEFAULT (datetime('now')), lane TEXT,
        n_sessions INTEGER, n_candidates INTEGER)""")
    return c


def lane_cfg(lane):
    cfg = CFG["lanes"][lane]
    for key in ("sessions", "messages", "id_col"):
        if not IDENT.match(str(cfg[key])):
            raise ValueError(f"invalid identifier for {lane}.{key}: {cfg[key]!r}")
    return cfg["db"], cfg["sessions"], cfg["messages"], cfg["id_col"]


def fetch_batch(lane, limit, since_hours=None):
    path, sess_tbl, msg_tbl, idc = lane_cfg(lane)
    db()  # ensure processed/batches tables exist
    src = sqlite3.connect(path)
    src.execute(f"ATTACH DATABASE '{os.path.join(BASE, 'learnback.db').replace(chr(39), chr(39)*2)}' AS lb")
    having = ""
    args = [lane]
    if since_hours:
        cutoff = time.time() - since_hours * 3600
        having = "HAVING max(m.timestamp) >= ?"
        args.append(cutoff)
    rows = src.execute(f"""
        SELECT s.{idc} AS sid, s.title, datetime(max(m.timestamp),'unixepoch') AS d,
               count(m.line_no) AS n
        FROM {sess_tbl} s JOIN {msg_tbl} m ON m.{idc} = s.{idc}
        WHERE s.{idc} NOT IN (SELECT session_id FROM lb.processed WHERE lane=?)
        GROUP BY s.{idc} {having}
        ORDER BY max(m.timestamp) DESC LIMIT ?""",
        args + [limit]).fetchall()
    picked = rows
    digests, dates = [], []
    for thread_id, title, d, n in picked:
        first_user = src.execute(
            f"SELECT substr(content,1,600) FROM {msg_tbl} WHERE {idc}=? AND role='user' ORDER BY line_no LIMIT 1",
            (thread_id,)).fetchone()
        last_asst = src.execute(
            f"SELECT substr(content,1,300) FROM {msg_tbl} WHERE {idc}=? AND role='assistant' ORDER BY line_no DESC LIMIT 1",
            (thread_id,)).fetchone()
        fu = (first_user[0] if first_user else "").replace("\n", " ")[:600]
        la = (last_asst[0] if last_asst else "").replace("\n", " ")[:300]
        digests.append(f"[{d} | {lane} | {title or 'untitled'} | {n} msgs]\nuser-start: {fu}\nagent-end: {la}")
        dates.append(d)
    src.close()
    return picked, digests, dates


def distill(digests):
    body = {"model": CFG["model"], "max_tokens": 2000, "system": PROMPT,
            "messages": [{"role": "user", "content": "Session digests:\n\n" + "\n---\n".join(digests)}]}
    headers = {"content-type": "application/json", "anthropic-version": "2023-06-01"}
    if CFG.get("api_key"):
        headers["x-api-key"] = CFG["api_key"]
    req = urllib.request.Request(
        CFG["router_base"] + "/v1/messages",
        data=json.dumps(body).encode(),
        headers=headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                out = json.load(r)
            text = "".join(p.get("text", "") for p in out.get("content", []))
            m = re.search(r"\{.*\}", text, re.S)
            facts = json.loads(m.group(0))["facts"] if m else []
            return [f.strip() for f in facts if f.strip()][:12]
        except Exception as e:
            log(f"  distill attempt {attempt+1} failed: {e}")
            time.sleep(10)
    return []


def run(lane, limit):
    c = db()
    picked, digests, dates = fetch_batch(lane, limit, CFG.get("since_hours"))
    if not digests:
        log(f"[{lane}] no unprocessed sessions left")
        return
    log(f"[{lane}] batch of {len(digests)} sessions -> {CFG['model']}")
    facts = distill(digests)
    clean = [f for f in facts if not PII.search(f)]
    pii = [f for f in facts if PII.search(f)]
    if pii:
        log(f"  auto-rejected {len(pii)} PII-bearing facts")
    # Provenance is batch-level by design: the distiller returns a flat fact
    # list, so we record the lane + date range of the batch it came from.
    ref = f"{lane} {dates[-1]}..{dates[0]} ({len(digests)} sessions)"
    c.execute("INSERT INTO batches(lane,n_sessions,n_candidates) VALUES(?,?,?)",
              (lane, len(digests), len(facts)))
    batch_id = c.execute("SELECT last_insert_rowid()").fetchone()[0]
    for fact in clean:
        c.execute("INSERT INTO candidates(batch_id,lane,source_ref,fact) VALUES(?,?,?,?)",
                  (batch_id, lane, ref, fact))
    for fact in pii:
        c.execute("INSERT INTO candidates(batch_id,lane,source_ref,fact,status,decided_at) VALUES(?,?,?,?,'rejected',datetime('now'))",
                  (batch_id, lane, ref, fact))
    for thread_id, *_ in picked:
        c.execute("INSERT OR IGNORE INTO processed(lane,session_id) VALUES(?,?)", (lane, thread_id))
    c.commit()
    log(f"[{lane}] batch {batch_id}: {len(clean)} candidate facts filed PENDING ({len(pii)} PII auto-rejected)")
    for f in clean:
        log(f"   + {f[:120]}")


if __name__ == "__main__":
    lane = sys.argv[1] if len(sys.argv) > 1 else sorted(CFG["lanes"])[0]
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else CFG["batch_size"]
    run(lane, limit)
