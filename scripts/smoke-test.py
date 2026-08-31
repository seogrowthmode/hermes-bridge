#!/usr/bin/env python3
"""End-to-end smoke test for the Hermes bridge learn-back pipeline.

Builds a fake transcript lane DB and a stub Anthropic-compatible router,
runs the real runner.py against them, then exercises the real dashboard
server: auth, PII auto-reject, approve -> memory file write.

Usage: python3 scripts/smoke-test.py [--keep]
"""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNNER = os.path.join(REPO, "learnback", "runner.py")
SERVER = os.path.join(REPO, "learnback", "server.py")

GOOD_FACT = "Deploy scripts must run from the repo root or relative asset paths break."
PII_FACT = "Contact ops at 555-123-4567 or ops@example.com for deploy access."
STUB_RESPONSE = {"content": [{"type": "text", "text": json.dumps(
    {"facts": [GOOD_FACT, PII_FACT]})}]}


class StubRouter(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("content-length", 0))
        self.rfile.read(n)
        body = json.dumps(STUB_RESPONSE).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def make_fake_lane(path):
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE s_sessions(sid TEXT PRIMARY KEY, title TEXT)")
    c.execute("CREATE TABLE s_messages(sid TEXT, role TEXT, content TEXT, timestamp INTEGER, line_no INTEGER)")
    now = int(time.time())
    c.execute("INSERT INTO s_sessions VALUES('t1','fix deploy script')")
    c.execute("INSERT INTO s_messages VALUES('t1','user','the deploy script breaks when run from subdir',?,1)", (now - 100,))
    c.execute("INSERT INTO s_messages VALUES('t1','assistant','fixed: run from repo root',?,2)", (now - 90,))
    c.execute("INSERT INTO s_sessions VALUES('t2','db migration notes')")
    c.execute("INSERT INTO s_messages VALUES('t2','user','migration locked',?,1)", (now - 50,))
    c.execute("INSERT INTO s_messages VALUES('t2','assistant','added timeout',?,2)", (now - 40,))
    c.commit()
    c.close()


def http(method, url, token=None):
    req = urllib.request.Request(url, method=method)
    if token:
        req.add_header("X-Auth-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def main():
    keep = "--keep" in sys.argv
    work = tempfile.mkdtemp(prefix="hermes-bridge-smoke.")
    print(f"workspace: {work}")
    router_port, dash_port = free_port(), free_port()
    router = ThreadingHTTPServer(("127.0.0.1", router_port), StubRouter)
    threading.Thread(target=router.serve_forever, daemon=True).start()

    make_fake_lane(os.path.join(work, "lane.db"))
    memory = os.path.join(work, "MEMORY.md")
    cfg = {
        "router_base": f"http://127.0.0.1:{router_port}",
        "model": "stub-model",
        "batch_size": 10,
        "memory_path": memory,
        "bind_host": "127.0.0.1",
        "bind_port": dash_port,
        "auth_token": "smoke-test-token",
        "lanes": {"claude": {"db": os.path.join(work, "lane.db"),
                             "sessions": "s_sessions", "messages": "s_messages",
                             "id_col": "sid"}},
    }
    with open(os.path.join(work, "config.json"), "w") as f:
        json.dump(cfg, f)
    env = dict(os.environ, HERMES_LEARNBACK_BASE=work)

    # 1. runner distills a batch
    out = subprocess.run([sys.executable, RUNNER, "claude", "10"], env=env,
                         capture_output=True, text=True, timeout=120)
    print(out.stdout.strip())
    assert "candidate facts filed PENDING" in out.stdout, "runner did not file candidates"

    con = sqlite3.connect(os.path.join(work, "learnback.db"))
    con.row_factory = sqlite3.Row
    rows = con.execute("SELECT id, fact, status FROM candidates ORDER BY id").fetchall()
    statuses = {r["fact"]: r["status"] for r in rows}
    assert statuses.get(GOOD_FACT) == "pending", f"good fact not pending: {statuses}"
    assert statuses.get(PII_FACT) == "rejected", f"PII fact not auto-rejected: {statuses}"
    good_id = [r["id"] for r in rows if r["fact"] == GOOD_FACT][0]
    print(f"PASS runner: good fact pending (#{good_id}), PII fact auto-rejected")

    # 2. dashboard auth + approve flow
    dash = subprocess.Popen([sys.executable, SERVER], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{dash_port}"
    try:
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                code, _ = http("GET", base + "/api/state")
                break
            except Exception:
                time.sleep(0.3)
        code, _ = http("GET", base + "/api/state")
        assert code == 401, f"unauthenticated request not rejected: {code}"
        code, body = http("GET", base + "/api/state", token="smoke-test-token")
        state = json.loads(body)
        assert code == 200 and state.get("approved", 0) == 0, f"authed state failed: {code} {body}"
        print("PASS auth: 401 without token, state OK with token")

        code, body = http("GET", base + "/", token="smoke-test-token")
        assert code == 200 and GOOD_FACT[:40] in body, "dashboard page missing pending fact"
        print("PASS dashboard: pending fact rendered")

        code, _ = http("POST", f"{base}/decide?id={good_id}&ok=1", token="smoke-test-token")
        assert code == 200, f"approve failed: {code}"
        code, body = http("GET", base + "/api/state", token="smoke-test-token")
        assert json.loads(body).get("approved") == 1, f"approve not recorded: {body}"
        mem = open(memory).read()
        assert GOOD_FACT in mem, "approved fact not written to memory file"
        print("PASS approve: fact appended to memory file and counted")

        out2 = subprocess.run([sys.executable, RUNNER, "claude", "10"], env=env,
                              capture_output=True, text=True, timeout=60)
        assert "no unprocessed sessions left" in out2.stdout, "re-run should find nothing new"
        print("PASS dedupe: second run finds no unprocessed sessions")
    finally:
        dash.terminate()
        router.shutdown()
        if not keep:
            import shutil
            shutil.rmtree(work, ignore_errors=True)
    print("\nALL SMOKE TESTS PASSED")


if __name__ == "__main__":
    main()
