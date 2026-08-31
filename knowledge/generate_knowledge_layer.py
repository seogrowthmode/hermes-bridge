#!/usr/bin/env python3
"""Generate the shared knowledge brainpack from the hub's session DBs.

Outputs (brainpack/ + outbox/_Hermes Sync/):
- HERMES_CONTEXT.md      - context header for CLIs: recent sessions, entities, open loops
- RECENT_AI_SESSIONS.md  - last N sessions with excerpts
- CLIENT_ENTITY_INDEX.md - per-seed-entity session index
- OPEN_LOOPS.md          - open-loop candidates detected in recent messages
- Hermes AI Sync Status.md - generation stats

Client/tool seeds come from seeds.json (copy seeds.example.json), not from
this file. All exported text passes through redact_sensitive_text().
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_BASE = Path('/opt/hermes-bridge/knowledge')
DEFAULT_HERMES_DB = Path('/root/.hermes/state.db')
DEFAULT_WORK_DB = Path('/root/.hermes-work/state.db')
OPEN_LOOP_RE = re.compile(r'(?i)\b(todo|to do|need to|needs to|next|follow up|fix|broken|issue|bug|blocked|waiting|verify|check|audit|ship|deploy|finish|upgrade|sync|find)\b')
DOMAIN_RE = re.compile(r'\b(?:[a-z0-9-]+\.)+(?:com|net|org|io|ai|co|app|dev)\b', re.I)
CAP_PHRASE_RE = re.compile(r"\b(?:Dr\.?\s*)?[A-Z][A-Za-z0-9&''-]+(?:\s+[A-Z][A-Za-z0-9&''-]+){0,3}\b")
COMMON = {
    'I', 'User', 'Assistant', 'Done', 'What', 'The', 'This', 'That', 'If',
    'And', 'But', 'So', 'It', 'We', 'You', 'Yes', 'No', 'Useful', 'Manual',
    'Current', 'Latest', 'Source', 'Model'
}


def load_seeds(base: Path) -> tuple[list[str], list[str]]:
    path = base / 'seeds.json'
    if path.is_file():
        data = json.loads(path.read_text(encoding='utf-8'))
        return list(data.get('clients', [])), list(data.get('tools', []))
    return [], []


def ts_fmt(ts: Any) -> str:
    return datetime.fromtimestamp(float(ts)).strftime('%Y-%m-%d %H:%M:%S') if ts else 'unknown'


def redact_sensitive_text(text: Any) -> str:
    """Remove raw credential values from transcript-derived text before writing brainpack/outbox files."""
    s = str(text or '')
    if not s:
        return s
    sensitive_words = r'(?:password|passphrase|passwd|pwd|api[_-]?key|secret|client[_-]?secret|token|access[_-]?token|refresh[_-]?token|bearer|authorization)'
    # Redact assignments and natural-language forms: "password: X", "token is X".
    s = re.sub(
        rf'(?i)(\b{sensitive_words}\b\s*(?:[:=]|is|was|=>)?\s*)([`"\']?)([^\s`"\'<>]{{6,}})(\2)',
        r'\1[REDACTED_VALUE]',
        s,
    )
    # Redact nearby inline-code values after labels, e.g. "stored password (`abc...`)".
    s = re.sub(
        rf'(?i)(\b(?:stored\s+)?{sensitive_words}\b[^.\n]{{0,80}}?)`[^`\s]{{6,}}`',
        r'\1`[REDACTED_VALUE]`',
        s,
    )
    # Redact high-entropy standalone values with mixed case, digits, and strong symbols.
    s = re.sub(
        r'\b(?=[A-Za-z0-9_!@#$%^&*+=~.-]{18,}\b)(?=[A-Za-z0-9_!@#$%^&*+=~.-]*[A-Z])(?=[A-Za-z0-9_!@#$%^&*+=~.-]*[a-z])(?=[A-Za-z0-9_!@#$%^&*+=~.-]*\d)(?=[A-Za-z0-9_!@#$%^&*+=~.-]*[!@#$%^&*+=~])[A-Za-z0-9_!@#$%^&*+=~.-]+\b',
        '[REDACTED_VALUE]',
        s,
    )
    return s


def truncate_preserving_redactions(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    clipped = text[:limit]
    marker_start = clipped.rfind('[REDACTED_')
    if marker_start >= 0 and ']' not in clipped[marker_start:]:
        clipped = clipped[:marker_start] + '[REDACTED_VALUE]'
    return clipped


def md(text: str | None, limit: int | None = None) -> str:
    s = re.sub(r'\s+', ' ', str(text or '')).strip()
    s = redact_sensitive_text(s)
    return truncate_preserving_redactions(s, limit) if limit is not None else s


def connect_if_exists(path: Path) -> sqlite3.Connection | None:
    if not path.exists():
        return None
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    return con


def table_exists(con: sqlite3.Connection, table: str) -> bool:
    row = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    return row is not None


def discover_sources(dbs: list[tuple[str, Path]]) -> list[str]:
    forced = [s for s in os.environ.get('HERMES_SOURCES', '').split(',') if s]
    if forced:
        return forced
    found: set[str] = set()
    for _, db_path in dbs:
        con = connect_if_exists(db_path)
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
    return sorted(found) or ['cli']


def title_from_messages(messages: list[dict[str, Any]], fallback: str) -> str:
    for msg in messages:
        if msg.get('role') == 'user' and md(msg.get('content')):
            title = md(msg.get('content'), 140)
            return title
    return fallback


def fetch_sessions(db_path: Path, db_name: str, limit: int, sources: list[str]) -> list[dict[str, Any]]:
    con = connect_if_exists(db_path)
    if con is None:
        return []
    out: list[dict[str, Any]] = []
    try:
        if not table_exists(con, 'sessions') or not table_exists(con, 'messages'):
            return []
        placeholders = ','.join('?' for _ in sources)
        rows = con.execute(
            f'''
            SELECT id, title, source, model, started_at, ended_at, message_count, model_config
            FROM sessions
            WHERE source IN ({placeholders})
            ORDER BY COALESCE(ended_at, started_at) DESC
            LIMIT ?
            ''',
            (*sources, limit),
        ).fetchall()
        for r in rows:
            msgs = con.execute(
                '''
                SELECT role, content, timestamp
                FROM messages
                WHERE session_id=? AND role IN ('user','assistant')
                ORDER BY timestamp DESC, id DESC
                LIMIT 8
                ''',
                (r['id'],),
            ).fetchall()
            recent = [dict(m) for m in reversed(msgs)]
            row = dict(r)
            row['db'] = db_name
            row['db_path'] = str(db_path)
            row['title'] = md(row.get('title') or title_from_messages(recent, row['id']))
            row['recent_messages'] = recent
            row['text'] = '\n'.join(redact_sensitive_text(m.get('content') or '') for m in recent)
            out.append(row)
    finally:
        con.close()
    return out


def get_sessions(hermes_db: Path, work_db: Path | None, limit: int, sources: list[str]) -> list[dict[str, Any]]:
    sessions = fetch_sessions(hermes_db, 'main', limit, sources)
    if work_db:
        sessions.extend(fetch_sessions(work_db, 'work', limit, sources))
    sessions.sort(key=lambda s: s.get('ended_at') or s.get('started_at') or 0, reverse=True)
    return sessions[:limit]


def extract_entities(text: str, client_seeds: list[str], tool_seeds: list[str]) -> dict[str, list[str]]:
    tools = sorted({t for t in tool_seeds if re.search(r'\b' + re.escape(t) + r'\b', text, re.I)})
    clients = sorted({c for c in client_seeds if re.search(r'\b' + re.escape(c) + r'\b', text, re.I)})
    domains = sorted(set(DOMAIN_RE.findall(text)))[:20]
    caps: list[str] = []
    for m in CAP_PHRASE_RE.findall(text):
        c = m.strip()
        if c not in COMMON and len(c) > 2 and c not in tools and c not in clients:
            caps.append(c)
    return {
        'tools': tools,
        'clients': clients,
        'domains': domains,
        'candidate_entities': [x for x, _ in Counter(caps).most_common(30)],
    }


def loops(s: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for msg in s.get('recent_messages', []):
        for raw in (msg.get('content') or '').splitlines():
            line = md(raw.strip(' -\t'), 260)
            if 8 <= len(line) <= 260 and OPEN_LOOP_RE.search(line):
                out.append(line)
            if len(out) >= 5:
                return out
    return out


def build_outputs(sessions: list[dict[str, Any]], client_seeds: list[str], tool_seeds: list[str], sources: list[str]) -> dict[str, str]:
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    all_text = '\n'.join((s.get('title') or '') + '\n' + s.get('text', '') for s in sessions)
    all_entities = extract_entities(all_text, client_seeds, tool_seeds)
    open_loops: list[tuple[str, str]] = []
    client_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    tool_map: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for s in sessions:
        ents = extract_entities((s.get('title') or '') + '\n' + s.get('text', ''), client_seeds, tool_seeds)
        for c in ents['clients']:
            client_map[c].append(s)
        for t in ents['tools']:
            tool_map[t].append(s)
        for l in loops(s):
            open_loops.append((s['id'], l))

    context = [
        '# HERMES_CONTEXT',
        '',
        f'Generated: {now}',
        'Authority model:',
        '- Transcript truth: the hub session DBs.',
        '- Human-readable notes: synced Markdown output.',
        '- Durable preferences/procedures: agent memory/skills only when promoted.',
        '- Operational truth: the real upstream systems, not notes.',
        '',
        'How any CLI should pull context:',
        '1. Read this file first.',
        f'2. Use `hermes-search "topic/client/task"` for live search across sources.',
        '3. Use `hermes-recent` for latest imported sessions.',
        '4. Use `hermes-session <session_id>` for exact transcript recall.',
        '',
        '## Current synced sources',
    ]
    context += [f'- {src}' for src in sources]
    context += ['', '## Recently active sessions']
    for s in sessions[:25]:
        context.append(
            f"- {ts_fmt(s.get('ended_at') or s.get('started_at'))} | "
            f"source={s.get('source')} db={s.get('db')} | `{s.get('id')}` | {md(s.get('title'), 220)}"
        )

    context += ['', '## Client/entity candidates']
    context += ([f'- {c}: {len(v)} recent session(s)' for c, v in sorted(client_map.items(), key=lambda kv: len(kv[1]), reverse=True)]
                or ['- No seeded client names detected in recent sessions yet.'])
    context += ['', '## Tool/system entities']
    context += [f'- {t}: {len(v)} recent session(s)' for t, v in sorted(tool_map.items(), key=lambda kv: len(kv[1]), reverse=True)[:30]]
    context += ['', '## Open loop candidates']
    context += ([f'- `{sid}`: {l}' for sid, l in open_loops[:40]]
                or ['- No obvious open-loop phrases detected in the latest batch.'])

    recent = ['# Recent AI Sessions', '', f'Generated: {now}', '']
    for s in sessions[:80]:
        recent += [
            f"## {md(s.get('title'), 220) or s['id']}",
            f"- Session: `{s['id']}`",
            f"- Source: {s.get('source')}",
            f"- DB: {s.get('db')}",
            f"- Time: {ts_fmt(s.get('started_at'))} -> {ts_fmt(s.get('ended_at'))}",
            f"- Messages: {s.get('message_count')}",
            '',
        ]
        for msg in s.get('recent_messages', [])[-4:]:
            content = md(msg.get('content'), 500)
            recent.append(f"- {msg.get('role')}: {content}")
        recent.append('')

    entity = ['# Client and Entity Index', '', f'Generated: {now}', '']
    for c in sorted(client_seeds):
        entity += [f'## {c}']
        items = client_map.get(c, [])
        entity += ([f"`{s['id']}` | source={s.get('source')} db={s.get('db')} | {ts_fmt(s.get('ended_at') or s.get('started_at'))} | {md(s.get('title'), 220)}" for s in items[:25]]
                   or ['- No recent matches'])
        entity.append('')
    entity += ['## Candidate entities'] + [f'- {e}' for e in all_entities['candidate_entities'][:80]]
    entity += ['', '## Domains'] + [f'- {d}' for d in all_entities['domains']]

    loop_md = ['# Open Loops', '', f'Generated: {now}', '']
    loop_md += ([f'- [ ] `{sid}`: {l}' for sid, l in open_loops[:120]]
                or ['No open-loop candidates found in latest imported messages.'])

    status = [
        '# Hermes AI Sync Status',
        '',
        f'Generated: {now}',
        '',
        f'Sessions scanned: {len(sessions)}',
        f'Client candidates: {len(client_map)}',
        f'Tool/entity candidates: {len(tool_map)}',
        f'Open-loop candidates: {len(open_loops)}',
    ]
    by_db = Counter(s.get('db') for s in sessions)
    by_source = Counter(f"{s.get('source')} db={s.get('db')}" for s in sessions)
    status += ['', '## By DB'] + [f'- {k}: {v}' for k, v in sorted(by_db.items())]
    status += ['', '## By source'] + [f'- {k}: {v}' for k, v in sorted(by_source.items())]

    return {
        'HERMES_CONTEXT.md': '\n'.join(context) + '\n',
        'RECENT_AI_SESSIONS.md': '\n'.join(recent) + '\n',
        'CLIENT_ENTITY_INDEX.md': '\n'.join(entity) + '\n',
        'OPEN_LOOPS.md': '\n'.join(loop_md) + '\n',
        'Hermes AI Sync Status.md': '\n'.join(status) + '\n',
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default=str(DEFAULT_BASE))
    ap.add_argument('--hermes-db', default=str(DEFAULT_HERMES_DB))
    ap.add_argument('--work-db', default=str(DEFAULT_WORK_DB))
    ap.add_argument('--limit', type=int, default=160)
    args = ap.parse_args()

    base = Path(args.base)
    brain = base / 'brainpack'
    out = base / 'outbox/_Hermes Sync'
    brain.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)

    client_seeds, tool_seeds = load_seeds(base)
    dbs = [('main', Path(args.hermes_db))]
    if args.work_db:
        dbs.append(('work', Path(args.work_db)))
    sources = discover_sources(dbs)
    work_db = Path(args.work_db) if args.work_db else None
    sessions = get_sessions(Path(args.hermes_db), work_db, args.limit, sources)
    outputs = build_outputs(sessions, client_seeds, tool_seeds, sources)
    for name, content in outputs.items():
        (brain / name).write_text(content, encoding='utf-8')
        (out / name).write_text(content, encoding='utf-8')

    manifest = {
        'ok': True,
        'generated_at': time.time(),
        'sessions_scanned': len(sessions),
        'hermes_db': str(Path(args.hermes_db)),
        'work_db': str(work_db) if work_db else None,
        'brainpack': str(brain),
        'outbox': str(out),
        'files': sorted(outputs),
    }
    (base / 'manifest.json').write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding='utf-8')
    print(json.dumps(manifest, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
