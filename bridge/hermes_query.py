#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import shlex
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

MAIN_DB = Path(os.environ.get('HERMES_MAIN_DB', '/root/.hermes/state.db'))
WORK_DB = Path(os.environ.get('HERMES_WORK_DB', '/root/.hermes-work/state.db'))
BRAINPACK = Path(os.environ.get('HERMES_BRAINPACK', '/opt/hermes-bridge/knowledge/brainpack/HERMES_CONTEXT.md'))
GRAPH_DB = Path(os.environ.get('HERMES_GRAPH_DB', '/opt/hermes-bridge/knowledge/agency_graph.db'))

# Which transcript sources to query. Set HERMES_SOURCES=comma,separated to
# restrict; by default every source present in the session DBs is included.
DBS = (('main', MAIN_DB), ('work', WORK_DB))


def _discover_sources() -> tuple[str, ...]:
    forced = tuple(filter(None, os.environ.get('HERMES_SOURCES', '').split(',')))
    if forced:
        return forced
    found: set[str] = set()
    for _, db_path in DBS:
        con = open_db(db_path)
        if con is None:
            continue
        try:
            if table_exists(con, 'sessions'):
                for r in con.execute('SELECT DISTINCT source FROM sessions'):
                    if r[0]:
                        found.add(str(r[0]))
        except sqlite3.Error:
            pass
        finally:
            con.close()
    return tuple(sorted(found)) or ('cli',)


_SOURCES_CACHE: tuple[str, ...] | None = None


def sources() -> tuple[str, ...]:
    global _SOURCES_CACHE
    if _SOURCES_CACHE is None:
        _SOURCES_CACHE = _discover_sources()
    return _SOURCES_CACHE


def fmt(ts: Any) -> str:
    return datetime.fromtimestamp(float(ts)).strftime('%Y-%m-%d %H:%M:%S') if ts else 'unknown'


def open_db(path: Path) -> sqlite3.Connection | None:
    if not path.exists():
        return None
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    return c


def table_exists(con: sqlite3.Connection, table: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def iter_dbs():
    for name, path in DBS:
        con = open_db(path)
        if con is None:
            continue
        try:
            if table_exists(con, 'sessions') and table_exists(con, 'messages'):
                yield name, path, con
        finally:
            con.close()


def title_for(con: sqlite3.Connection, sid: str, title: str | None) -> str:
    if title:
        return title
    row = con.execute(
        "SELECT content FROM messages WHERE session_id=? AND role='user' ORDER BY timestamp,id LIMIT 1",
        (sid,),
    ).fetchone()
    if row and row['content']:
        clean = str(row['content']).replace('\n', ' ').strip()
        return clean[:137] + '...' if len(clean) > 140 else clean
    return sid


def context(args):
    print(BRAINPACK.read_text(encoding='utf-8', errors='replace') if BRAINPACK.exists() else 'HERMES_CONTEXT.md has not been generated yet.')


def status(args):
    print('Hermes bridge: OK')
    for db_name, db_path in DBS:
        con = open_db(db_path)
        if con is None:
            print(f'{db_name}: missing {db_path}')
            continue
        try:
            if not table_exists(con, 'sessions'):
                print(f'{db_name}: sessions table missing')
                continue
            for src in sources():
                r = con.execute(
                    'SELECT COUNT(*), MAX(COALESCE(ended_at,started_at)) FROM sessions WHERE source=?',
                    (src,),
                ).fetchone()
                print(f'{src}@{db_name}: sessions={r[0]} latest={fmt(r[1]) if r[1] else "none"}')
        finally:
            con.close()


def recent(args):
    n = int(args[0]) if args and args[0].isdigit() else 15
    n = max(1, min(n, 50))
    rows: list[dict[str, Any]] = []
    for db_name, db_path in DBS:
        con = open_db(db_path)
        if con is None:
            continue
        try:
            if not table_exists(con, 'sessions') or not table_exists(con, 'messages'):
                continue
            for r in con.execute(
                f'''
                SELECT id, source, title, started_at, ended_at, message_count
                FROM sessions
                WHERE source IN ({','.join('?' for _ in sources())})
                ORDER BY COALESCE(ended_at,started_at) DESC
                LIMIT ?
                ''',
                (*sources(), n),
            ):
                d = dict(r)
                d['db'] = db_name
                d['db_path'] = str(db_path)
                d['title'] = title_for(con, d['id'], d.get('title'))
                rows.append(d)
        finally:
            con.close()
    rows.sort(key=lambda r: r.get('ended_at') or r.get('started_at') or 0, reverse=True)
    for r in rows[:n]:
        print(
            f"\n---\n{fmt(r['ended_at'] or r['started_at'])} | {r['source']}@{r['db']} | "
            f"messages={r['message_count']}\n{r['id']}\n{r['title']}"
        )


def search_legacy(args):
    if not args:
        print('Usage: hermes-search "query terms"')
        return
    q = ' '.join(args).strip()

    def collect_exact() -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for db_name, db_path in DBS:
            con = open_db(db_path)
            if con is None:
                continue
            try:
                if not table_exists(con, 'sessions') or not table_exists(con, 'messages'):
                    continue
                matches = con.execute(
                    f'''
                    SELECT s.id, s.source, s.title, m.role, m.timestamp, substr(m.content,1,700) snippet
                    FROM messages m JOIN sessions s ON s.id=m.session_id
                    WHERE s.source IN ({','.join('?' for _ in sources())}) AND m.role IN ('user','assistant') AND m.content LIKE ?
                    ORDER BY m.timestamp DESC
                    LIMIT 20
                    ''',
                    (*sources(), f'%{q}%'),
                ).fetchall()
                for r in matches:
                    d = dict(r)
                    d['db'] = db_name
                    d['title'] = title_for(con, d['id'], d.get('title'))
                    found.append(d)
            finally:
                con.close()
        return found

    def collect_broad() -> list[dict[str, Any]]:
        terms = [x for x in q.split() if len(x) > 2][:5]
        if not terms:
            return []
        where = ' OR '.join('m.content LIKE ?' for _ in terms)
        found: list[dict[str, Any]] = []
        for db_name, db_path in DBS:
            con = open_db(db_path)
            if con is None:
                continue
            try:
                if not table_exists(con, 'sessions') or not table_exists(con, 'messages'):
                    continue
                matches = con.execute(
                    f'''
                    SELECT s.id, s.source, s.title, m.role, m.timestamp, substr(m.content,1,700) snippet
                    FROM messages m JOIN sessions s ON s.id=m.session_id
                    WHERE s.source IN ({','.join('?' for _ in sources())}) AND m.role IN ('user','assistant') AND ({where})
                    ORDER BY m.timestamp DESC
                    LIMIT 20
                    ''',
                    (*sources(), *[f'%{t}%' for t in terms]),
                ).fetchall()
                for r in matches:
                    d = dict(r)
                    d['db'] = db_name
                    d['title'] = title_for(con, d['id'], d.get('title'))
                    found.append(d)
            finally:
                con.close()
        return found

    rows = collect_exact()
    if not rows and ' ' in q:
        rows = collect_broad()
    rows.sort(key=lambda r: r.get('timestamp') or 0, reverse=True)
    for r in rows[:20]:
        print(f"\n---\n{fmt(r['timestamp'])} | {r['source']}@{r['db']} | {r['role']}\n{r['id']}\n{r['title']}\n{r['snippet']}")
    if not rows:
        print(f'No Hermes matches for: {q}')


def search(args):
    if not args:
        print('Usage: hermes-search [--full] "query terms"')
        return
    if args[0] == '--full':
        search_legacy(args[1:])
        return

    q = ' '.join(args).strip()
    max_results = 8
    max_bytes = 6000
    words = [''.join(ch for ch in token if ch.isalnum() or ch in ('-', '_')) for token in q.split()]
    words = [word for word in words if word][:10]
    fts_query = ' AND '.join('"' + word.replace('"', '""') + '"' for word in words)

    def clean(value: Any, limit: int) -> str:
        text = ' '.join(str(value or '').split())
        return text[:limit - 3] + '...' if len(text) > limit else text

    def collect_fts() -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        if not fts_query:
            return found
        for db_name, db_path in DBS:
            con = open_db(db_path)
            if con is None:
                continue
            try:
                if not all(table_exists(con, table) for table in ('sessions', 'messages', 'messages_fts')):
                    continue
                matches = con.execute(
                    f'''SELECT m.id message_id, s.id, s.source, s.title, m.role, m.timestamp,
                               snippet(messages_fts,0,'[',']',' ... ',28) snippet,
                               bm25(messages_fts) rank
                        FROM messages_fts
                        JOIN messages m ON m.id=messages_fts.rowid
                        JOIN sessions s ON s.id=m.session_id
                        WHERE messages_fts MATCH ?
                          AND s.source IN ({','.join('?' for _ in sources())})
                          AND m.role IN ('user','assistant')
                        ORDER BY rank, m.timestamp DESC
                        LIMIT 16''',
                    (fts_query, *sources()),
                ).fetchall()
                for r in matches:
                    d = dict(r)
                    d['db'] = db_name
                    d['title'] = title_for(con, d['id'], d.get('title'))
                    found.append(d)
            except sqlite3.Error:
                continue
            finally:
                con.close()
        return found

    def collect_like() -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        terms = words[:5] or [q]
        where = ' OR '.join('m.content LIKE ?' for _ in terms)
        for db_name, db_path in DBS:
            con = open_db(db_path)
            if con is None:
                continue
            try:
                if not table_exists(con, 'sessions') or not table_exists(con, 'messages'):
                    continue
                matches = con.execute(
                    f'''SELECT m.id message_id, s.id, s.source, s.title, m.role, m.timestamp,
                               substr(m.content,1,420) snippet, 0 rank
                        FROM messages m JOIN sessions s ON s.id=m.session_id
                        WHERE s.source IN ({','.join('?' for _ in sources())})
                          AND m.role IN ('user','assistant') AND ({where})
                        ORDER BY m.timestamp DESC LIMIT 16''',
                    (*sources(), *[f'%{term}%' for term in terms]),
                ).fetchall()
                for r in matches:
                    d = dict(r)
                    d['db'] = db_name
                    d['title'] = title_for(con, d['id'], d.get('title'))
                    found.append(d)
            finally:
                con.close()
        return found

    rows = collect_fts()
    if rows:
        rows.sort(key=lambda r: (float(r.get('rank') or 0), -(r.get('timestamp') or 0)))
    else:
        rows = collect_like()
        rows.sort(key=lambda r: r.get('timestamp') or 0, reverse=True)

    unique: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for row in rows:
        identity = (row['db'], row['id'], row.get('message_id'))
        if identity in seen:
            continue
        seen.add(identity)
        unique.append(row)
        if len(unique) >= max_results:
            break

    if not unique:
        print(f'No Hermes matches for: {q}')
        return

    chunks: list[str] = []
    used = 0
    for row in unique:
        chunk = (
            f"---\n{fmt(row['timestamp'])} | {row['source']}@{row['db']} | {row['role']}\n"
            f"{row['id']}\n{clean(row['title'], 180)}\n{clean(row['snippet'], 460)}\n"
        )
        encoded = chunk.encode('utf-8')
        remaining = max_bytes - used
        if remaining <= 0:
            break
        if len(encoded) > remaining:
            encoded = encoded[:remaining]
            while True:
                try:
                    chunk = encoded.decode('utf-8')
                    break
                except UnicodeDecodeError:
                    encoded = encoded[:-1]
        chunks.append(chunk)
        used += len(encoded)
    sys.stdout.write('\n'.join(chunks))

def session(args):
    if not args:
        print('Usage: hermes-session <session_id>')
        return
    sid = args[0]
    for db_name, db_path in DBS:
        con = open_db(db_path)
        if con is None:
            continue
        try:
            if not table_exists(con, 'sessions') or not table_exists(con, 'messages'):
                continue
            s = con.execute(
                'SELECT id, source, title, started_at, ended_at, message_count FROM sessions WHERE id=?',
                (sid,),
            ).fetchone()
            if not s:
                continue
            title = title_for(con, sid, s['title'])
            print(
                f"# {title}\nSession: {s['id']}\nSource: {s['source']}@{db_name}\n"
                f"Time: {fmt(s['started_at'])} -> {fmt(s['ended_at'])}\nMessages: {s['message_count']}\n"
            )
            # Exact recall is the default: stream every stored message row in
            # deterministic transcript order, with content returned verbatim and
            # without arbitrary row or character limits.
            messages = con.execute(
                "SELECT role,timestamp,content FROM messages WHERE session_id=? ORDER BY timestamp,id",
                (sid,),
            )
            for m in messages:
                content = m['content'] if m['content'] is not None else ''
                print(f"\n--- {m['role']} | {fmt(m['timestamp'])}\n{content}")
            return
        finally:
            con.close()
    print(f'No session: {sid}')


def open_graph() -> sqlite3.Connection | None:
    con = open_db(GRAPH_DB)
    if con is None:
        return None
    if not table_exists(con, 'graph_entities'):
        con.close()
        return None
    return con


def graph_scalar(con: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> Any:
    row = con.execute(sql, params).fetchone()
    return row[0] if row else None


def find_client_entity(con: sqlite3.Connection, query: str | None) -> sqlite3.Row | None:
    if not query:
        return None
    q = ' '.join(query.split()).strip()
    q_norm = ' '.join(''.join(ch.lower() if ch.isalnum() else ' ' for ch in q).split())
    slug = '-'.join(q_norm.split())
    row = con.execute(
        """
        SELECT * FROM graph_entities
        WHERE entity_type='client' AND (lower(canonical_name)=lower(?) OR slug=? OR sot_client_id=?)
        LIMIT 1
        """,
        (q, slug, q),
    ).fetchone()
    if row:
        return row
    row = con.execute(
        """
        SELECT e.* FROM graph_aliases a JOIN graph_entities e ON e.id=a.entity_id
        WHERE e.entity_type='client' AND (a.alias_norm=? OR a.alias_norm LIKE ? OR lower(a.alias) LIKE lower(?))
        ORDER BY length(a.alias_norm) LIMIT 1
        """,
        (q_norm, f'%{q_norm}%', f'%{q}%'),
    ).fetchone()
    if row:
        return row
    return con.execute(
        "SELECT * FROM graph_entities WHERE entity_type='client' AND lower(canonical_name) LIKE lower(?) ORDER BY canonical_name LIMIT 1",
        (f'%{q}%',),
    ).fetchone()


def graph_status(args):
    con = open_graph()
    if con is None:
        print(f'Agency Memory Graph: missing or not initialized at {GRAPH_DB}')
        return
    try:
        print('Agency Memory Graph: OK')
        print(f'Graph DB: {GRAPH_DB}')
        for key, sql in [
            ('clients', "SELECT COUNT(*) FROM graph_entities WHERE entity_type='client'"),
            ('entities', 'SELECT COUNT(*) FROM graph_entities'),
            ('sessions', 'SELECT COUNT(*) FROM graph_sessions'),
            ('messages', 'SELECT COUNT(*) FROM graph_messages'),
            ('open_loops', "SELECT COUNT(*) FROM graph_open_loops WHERE status='open'"),
            ('credential_gaps', "SELECT COUNT(*) FROM graph_credential_pointers WHERE availability IN ('missing','blocked','unavailable','permission_denied')"),
            ('decisions', 'SELECT COUNT(*) FROM graph_decisions'),
            ('health_warnings', "SELECT COUNT(*) FROM graph_health_checks WHERE status <> 'ok'"),
        ]:
            print(f'{key}: {graph_scalar(con, sql)}')
        latest = con.execute('SELECT status, started_at, ended_at FROM graph_runs ORDER BY id DESC LIMIT 1').fetchone() if table_exists(con, 'graph_runs') else None
        if latest:
            print(f"latest_run: {latest['status']} {fmt(latest['started_at'])} -> {fmt(latest['ended_at'])}")
    finally:
        con.close()


def client(args):
    if not args:
        print('Usage: hermes-client <client name|slug|alias>')
        return
    con = open_graph()
    if con is None:
        print(f'Agency Memory Graph not found at {GRAPH_DB}')
        return
    try:
        ent = find_client_entity(con, ' '.join(args))
        if not ent:
            print(f'No client match: {" ".join(args)}')
            return
        cid = ent['id']
        print(f"# {ent['canonical_name']}")
        print(f"Graph entity: {cid}")
        print(f"SOT client ID: {ent['sot_client_id'] or 'unknown'}")
        aliases = con.execute('SELECT alias, system FROM graph_aliases WHERE entity_id=? ORDER BY system, alias LIMIT 20', (cid,)).fetchall()
        if aliases:
            print('\nAliases:')
            for a in aliases:
                print(f"- {a['alias']} ({a['system']})")
        print('\nCredential pointers:')
        creds = con.execute('SELECT system, credential_type, label, locator, availability, verified_at FROM graph_credential_pointers WHERE entity_id=? ORDER BY system, credential_type LIMIT 50', (cid,)).fetchall()
        if creds:
            for cr in creds:
                print(f"- {cr['system']} / {cr['credential_type']}: {cr['availability']} · {cr['label'] or ''} · {cr['locator']} · verified {fmt(cr['verified_at'])}")
        else:
            print('- none')
        print('\nOpen loops:')
        loops = con.execute('SELECT loop_type, priority, title, session_id, detected_at FROM graph_open_loops WHERE entity_id=? AND status="open" ORDER BY CASE priority WHEN "high" THEN 0 ELSE 1 END, detected_at DESC LIMIT 20', (cid,)).fetchall()
        if loops:
            for l in loops:
                print(f"- [{l['priority']}] {l['loop_type']}: {l['title']} · {l['session_id']} · {fmt(l['detected_at'])}")
        else:
            print('- none')
        print('\nRecent sessions:')
        sessions = con.execute('''
            SELECT gs.session_id, gs.source, gs.title, gs.started_at, gs.ended_at
            FROM graph_sessions gs JOIN graph_evidence ev ON ev.session_id=gs.session_id
            WHERE ev.entity_id=?
            GROUP BY gs.session_id
            ORDER BY COALESCE(gs.ended_at, gs.started_at) DESC LIMIT 10
        ''', (cid,)).fetchall()
        for s in sessions:
            print(f"- {fmt(s['ended_at'] or s['started_at'])} · {s['source']} · {s['session_id']} · {s['title']}")
        if not sessions:
            print('- none')
    finally:
        con.close()


def open_loops(args):
    con = open_graph()
    if con is None:
        print(f'Agency Memory Graph not found at {GRAPH_DB}')
        return
    try:
        ent = find_client_entity(con, ' '.join(args)) if args else None
        params: tuple[Any, ...] = (ent['id'],) if ent else ()
        where = 'WHERE gl.status="open" AND gl.entity_id=?' if ent else 'WHERE gl.status="open"'
        rows = con.execute(f'''
            SELECT gl.*, ge.canonical_name FROM graph_open_loops gl LEFT JOIN graph_entities ge ON ge.id=gl.entity_id
            {where}
            ORDER BY CASE gl.priority WHEN 'high' THEN 0 ELSE 1 END, gl.detected_at DESC LIMIT 100
        ''', params).fetchall()
        title = f"Open loops for {ent['canonical_name']}" if ent else 'Open loops'
        print(f'# {title}')
        for r in rows:
            print(f"- [{r['priority']}] {r['canonical_name'] or 'General'} · {r['loop_type']} · {r['title']} · {r['session_id']} · {fmt(r['detected_at'])}")
        if not rows:
            print('- none')
    finally:
        con.close()


def credentials(args):
    con = open_graph()
    if con is None:
        print(f'Agency Memory Graph not found at {GRAPH_DB}')
        return
    query = ' '.join(args).strip().lower()
    try:
        if query:
            rows = con.execute('''
                SELECT gp.*, ge.canonical_name FROM graph_credential_pointers gp LEFT JOIN graph_entities ge ON ge.id=gp.entity_id
                WHERE lower(gp.system) LIKE ? OR lower(gp.credential_type) LIKE ? OR lower(gp.label) LIKE ? OR lower(gp.account_identifier) LIKE ?
                ORDER BY gp.availability, gp.system, ge.canonical_name LIMIT 100
            ''', tuple([f'%{query}%'] * 4)).fetchall()
        else:
            rows = con.execute('''
                SELECT gp.*, ge.canonical_name FROM graph_credential_pointers gp LEFT JOIN graph_entities ge ON ge.id=gp.entity_id
                ORDER BY CASE gp.availability WHEN 'missing' THEN 0 WHEN 'blocked' THEN 1 ELSE 2 END, gp.system, ge.canonical_name LIMIT 100
            ''').fetchall()
        print('# Credential pointers')
        for r in rows:
            print(f"- {r['canonical_name'] or 'Global'} · {r['system']} / {r['credential_type']} · {r['availability']} · {r['label'] or ''} · {r['locator']}")
        if not rows:
            print('- none')
    finally:
        con.close()


def policies(args):
    con = open_graph()
    if con is None:
        print(f'Agency Memory Graph not found at {GRAPH_DB}')
        return
    query = ' '.join(args).strip().lower()
    try:
        if query:
            like = f'%{query}%'
            rows = con.execute('''
                SELECT * FROM graph_standing_policies
                WHERE status='active' AND (lower(policy_key) LIKE ? OR lower(category) LIKE ? OR lower(directive) LIKE ?)
                ORDER BY CASE risk_class WHEN 'red' THEN 0 WHEN 'orange' THEN 1 ELSE 2 END, category, policy_key
            ''', (like, like, like)).fetchall()
        else:
            rows = con.execute('''
                SELECT * FROM graph_standing_policies WHERE status='active'
                ORDER BY CASE risk_class WHEN 'red' THEN 0 WHEN 'orange' THEN 1 ELSE 2 END, category, policy_key
            ''').fetchall()
        print('# Standing policies')
        for r in rows:
            print(f"- {r['policy_key']} · {r['category']} · risk {r['risk_class']} · {r['enforcement']} · {r['directive']}")
        if not rows:
            print('- none')
    finally:
        con.close()


def continue_last(args):
    con = open_graph()
    if con is None:
        print(BRAINPACK.read_text(encoding='utf-8', errors='replace') if BRAINPACK.exists() else f'Agency Memory Graph not found at {GRAPH_DB}')
        return
    topic = ' '.join(args).strip()
    try:
        ent = find_client_entity(con, topic) if topic else None
        print('# Continue-last context')
        if ent:
            print(f"Client: {ent['canonical_name']} ({ent['sot_client_id'] or ent['id']})")
            client([ent['slug']])
            return
        if topic:
            print(f'Topic: {topic}')
            like = f'%{topic}%'
            rows = con.execute('''
                SELECT gs.session_id, gs.source, gs.title, gs.started_at, gs.ended_at, gm.role, gm.content_excerpt
                FROM graph_messages gm JOIN graph_sessions gs ON gs.session_id=gm.session_id
                WHERE gm.content_excerpt LIKE ? OR gs.title LIKE ?
                ORDER BY COALESCE(gm.timestamp, gs.ended_at, gs.started_at) DESC LIMIT 12
            ''', (like, like)).fetchall()
        else:
            rows = con.execute('''
                SELECT gs.session_id, gs.source, gs.title, gs.started_at, gs.ended_at, NULL role, NULL content_excerpt
                FROM graph_sessions gs ORDER BY COALESCE(gs.ended_at, gs.started_at) DESC LIMIT 12
            ''').fetchall()
        print('\nRecent matching sessions:')
        for r in rows:
            print(f"- {fmt(r['ended_at'] or r['started_at'])} · {r['source']} · {r['session_id']} · {r['title']}")
            if r['content_excerpt']:
                print(f"  {r['role']}: {r['content_excerpt'][:220]}")
        if not rows:
            print('- none')
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--ssh-command', default=None)
    ap.add_argument('argv', nargs='*')
    ns = ap.parse_args()
    argv = shlex.split(ns.ssh_command or '') if ns.ssh_command is not None else ns.argv
    if not argv:
        argv = ['context']
    funcs = {
        'context': context,
        'status': status,
        'recent': recent,
        'search': search,
        'session': session,
        'graph-status': graph_status,
        'client': client,
        'open-loops': open_loops,
        'continue-last': continue_last,
        'credentials': credentials,
        'policies': policies,
        'hermes-graph-status': graph_status,
        'hermes-client': client,
        'hermes-open-loops': open_loops,
        'hermes-continue-last': continue_last,
        'hermes-credentials': credentials,
        'hermes-policies': policies,
    }
    if argv[0] not in funcs:
        print('Allowed commands: context, status, recent, search, session, graph-status, client, open-loops, continue-last, credentials, policies', file=sys.stderr)
        return 2
    funcs[argv[0]](argv[1:])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
