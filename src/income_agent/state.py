"""Durable SQLite state: ideas, research notes, task queue, events, usage, controls."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import time

IDEA_STATUSES = {'discovered', 'queued', 'researching', 'complete', 'dismissed'}


def open_db(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL')
    db.executescript("""
        CREATE TABLE IF NOT EXISTS ideas (
            id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT '', frequency TEXT NOT NULL DEFAULT '',
            estimated_yield TEXT NOT NULL DEFAULT '', risk TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '', why_now TEXT NOT NULL DEFAULT '',
            score REAL NOT NULL DEFAULT 5, origin TEXT NOT NULL DEFAULT 'discovered',
            status TEXT NOT NULL DEFAULT 'discovered', priority INTEGER NOT NULL DEFAULT 0,
            sources TEXT NOT NULL DEFAULT '[]', report TEXT, report_path TEXT,
            created_at REAL NOT NULL, updated_at REAL NOT NULL, completed_at REAL);
        CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY, idea_id INTEGER NOT NULL, step TEXT NOT NULL,
            body TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]', mode TEXT NOT NULL,
            created_at REAL NOT NULL, UNIQUE(idea_id, step),
            FOREIGN KEY(idea_id) REFERENCES ideas(id));
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
            dedupe_key TEXT NOT NULL UNIQUE, idea_id INTEGER, payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ready', priority INTEGER NOT NULL DEFAULT 50,
            attempts INTEGER NOT NULL DEFAULT 0, available_at REAL NOT NULL DEFAULT 0,
            lease_until REAL, result TEXT, error TEXT,
            created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS tasks_queue ON tasks(status, available_at, priority);
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY, idea_id INTEGER, task_id INTEGER,
            kind TEXT NOT NULL, message TEXT NOT NULL, at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS controls (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS model_usage (
            id INTEGER PRIMARY KEY, task_id INTEGER, day TEXT NOT NULL, at REAL NOT NULL);
    """)
    db.executescript(IMPROVEMENTS_SCHEMA)
    migrate_improvements(db)
    columns = {r[1] for r in db.execute('PRAGMA table_info(ideas)')}
    for column in ('started_version', 'completed_version'):
        if column not in columns:
            db.execute(f"ALTER TABLE ideas ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
    db.commit()
    return db


# Written by the self-improvement supervisor (selfimprove/), read by the dashboard.
# Keep identical to selfimprove/loop.py.
IMPROVEMENTS_SCHEMA = """
    CREATE TABLE IF NOT EXISTS improvements (
        id INTEGER PRIMARY KEY, version TEXT NOT NULL DEFAULT '', base_version TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL, step TEXT NOT NULL DEFAULT '', headline TEXT NOT NULL DEFAULT '',
        summary TEXT NOT NULL DEFAULT '', changes TEXT NOT NULL DEFAULT '[]',
        expected_effect TEXT NOT NULL DEFAULT '', evaluated_idea_id INTEGER, review_idea_id INTEGER,
        plan TEXT NOT NULL DEFAULT '', critique TEXT NOT NULL DEFAULT '', final_plan TEXT NOT NULL DEFAULT '',
        review TEXT NOT NULL DEFAULT '', decision TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
        commit_sha TEXT NOT NULL DEFAULT '', started_at REAL NOT NULL, deployed_at REAL,
        reviewed_at REAL, updated_at REAL NOT NULL, kind TEXT NOT NULL DEFAULT 'improve',
        trigger TEXT NOT NULL DEFAULT '', retry_after REAL,
        evidence TEXT NOT NULL DEFAULT '');
"""


IMPROVEMENTS_COLUMNS = (('kind', "TEXT NOT NULL DEFAULT 'improve'"), ('trigger', "TEXT NOT NULL DEFAULT ''"),
                        ('retry_after', 'REAL'), ('evidence', "TEXT NOT NULL DEFAULT ''"))


def migrate_improvements(db):
    """Add columns introduced after the table was first created (keep identical in both files)."""
    have = {r[1] for r in db.execute('PRAGMA table_info(improvements)')}
    for name, decl in IMPROVEMENTS_COLUMNS:
        if name not in have:
            try:
                db.execute(f'ALTER TABLE improvements ADD COLUMN {name} {decl}')
            except sqlite3.OperationalError:
                pass  # added concurrently by the other process
    db.commit()


def now():
    return time.time()


def utc_day():
    return datetime.now(timezone.utc).date().isoformat()


def slugify(text):
    words = re.sub(r'[^a-z0-9]+', ' ', text.lower()).split()
    stop = {'a', 'an', 'the', 'and', 'or', 'of', 'for', 'with', 'on', 'in', 'to', 'via'}
    return '-'.join(w for w in words if w not in stop)[:80] or 'idea'


def event(db, kind, message, idea_id=None, task_id=None):
    db.execute(
        'INSERT INTO events(idea_id,task_id,kind,message,at) VALUES(?,?,?,?,?)',
        (idea_id, task_id, kind, message[:1000], now()),
    )


def get_control(db, key, default=None):
    row = db.execute('SELECT value FROM controls WHERE key=?', (key,)).fetchone()
    return row[0] if row else default


def set_control(db, key, value):
    db.execute('INSERT OR REPLACE INTO controls(key,value) VALUES(?,?)', (key, str(value)))


def enqueue(db, kind, title, key, idea_id=None, payload=None, priority=50, available_at=0):
    t = now()
    cursor = db.execute(
        """INSERT OR IGNORE INTO tasks
        (kind,title,dedupe_key,idea_id,payload,priority,available_at,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?)""",
        (kind, title, key, idea_id, json.dumps(payload or {}), priority, available_at, t, t),
    )
    if cursor.rowcount:
        event(db, 'queued', title, idea_id, cursor.lastrowid)
        return cursor.lastrowid
    return None


def claim(db, lease_seconds, max_attempts):
    """Recover expired leases, then lease the next ready task (or None)."""
    db.execute('BEGIN IMMEDIATE')
    try:
        t = now()
        for row in db.execute(
            "SELECT * FROM tasks WHERE status='running' AND lease_until<?", (t,)
        ).fetchall():
            status = 'failed' if row['attempts'] >= max_attempts else 'ready'
            db.execute(
                'UPDATE tasks SET status=?,lease_until=NULL,updated_at=? WHERE id=?',
                (status, t, row['id']),
            )
            event(db, 'recovered', 'Recovered expired lease: ' + row['title'], row['idea_id'], row['id'])
        if get_control(db, 'paused') == 'true':
            db.commit()
            return None
        row = db.execute(
            """SELECT * FROM tasks WHERE status='ready' AND available_at<=?
            ORDER BY priority, id LIMIT 1""",
            (t,),
        ).fetchone()
        if row:
            db.execute(
                """UPDATE tasks SET status='running',attempts=attempts+1,lease_until=?,
                updated_at=? WHERE id=?""",
                (t + lease_seconds, t, row['id']),
            )
            event(db, 'started', row['title'], row['idea_id'], row['id'])
        db.commit()
        return dict(row, payload=json.loads(row['payload'])) if row else None
    except BaseException:
        db.rollback()
        raise


def finish(db, task_id, status, result=None, error=None, available_at=None):
    fields = 'status=?,lease_until=NULL,updated_at=?,result=?,error=?'
    params = [status, now(), json.dumps(result) if result is not None else None, error]
    if available_at is not None:
        fields += ',available_at=?'
        params.append(available_at)
    db.execute(f'UPDATE tasks SET {fields} WHERE id=?', (*params, task_id))


def reserve_model_call(db, task_id, limit):
    """Record one model call against today's UTC count; failures still count.
    A limit of 0 means no daily cap."""
    day = utc_day()
    db.execute('BEGIN IMMEDIATE')
    try:
        used = db.execute('SELECT count(*) FROM model_usage WHERE day=?', (day,)).fetchone()[0]
        if limit and used >= limit:
            db.rollback()
            return False
        db.execute('INSERT INTO model_usage(task_id,day,at) VALUES(?,?,?)', (task_id, day, now()))
        db.commit()
        return True
    except BaseException:
        db.rollback()
        raise


def calls_today(db):
    return db.execute('SELECT count(*) FROM model_usage WHERE day=?', (utc_day(),)).fetchone()[0]


def upsert_idea(db, item, origin='discovered'):
    """Insert a new idea; returns its id, or None when an equivalent idea exists."""
    title = str(item.get('title', '')).strip()[:200]
    if not title:
        return None
    slug = slugify(title)
    if db.execute('SELECT 1 FROM ideas WHERE slug=?', (slug,)).fetchone():
        return None
    try:
        score = float(item.get('score', 5))
    except (TypeError, ValueError):
        score = 5.0
    t = now()
    cursor = db.execute(
        """INSERT INTO ideas(slug,title,category,frequency,estimated_yield,risk,summary,
        why_now,score,origin,status,priority,sources,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            slug,
            title,
            str(item.get('category', ''))[:80],
            str(item.get('frequency', ''))[:80],
            str(item.get('estimated_yield', ''))[:120],
            str(item.get('risk', ''))[:40],
            str(item.get('summary', ''))[:1500],
            str(item.get('why_now', ''))[:800],
            max(0.0, min(10.0, score)),
            origin,
            'queued' if origin == 'owner' else 'discovered',
            1 if origin == 'owner' else 0,
            json.dumps(clean_sources(item.get('sources', []))),
            t,
            t,
        ),
    )
    event(db, 'idea', f'New idea ({origin}): {title}', cursor.lastrowid)
    return cursor.lastrowid


def clean_sources(items, limit=25):
    """Normalise source lists to [{'title','url'}] with http(s) URLs only, deduplicated."""
    seen, out = set(), []
    for item in items or []:
        if isinstance(item, str):
            item = {'url': item, 'title': item}
        if not isinstance(item, dict):
            continue
        url = str(item.get('url', '')).strip()
        if not re.match(r'https?://[^\s]+$', url) or url in seen:
            continue
        seen.add(url)
        out.append({'url': url[:2000], 'title': str(item.get('title') or url)[:300]})
        if len(out) >= limit:
            break
    return out


def idea_dict(row):
    item = dict(row)
    item['sources'] = json.loads(item['sources'] or '[]')
    item['report'] = json.loads(item['report']) if item['report'] else None
    return item


def get_idea(db, idea_id):
    row = db.execute('SELECT * FROM ideas WHERE id=?', (idea_id,)).fetchone()
    return idea_dict(row) if row else None


def notes_for(db, idea_id):
    return [
        dict(r, sources=json.loads(r['sources']))
        for r in db.execute('SELECT * FROM notes WHERE idea_id=? ORDER BY id', (idea_id,))
    ]


def set_idea_status(db, idea_id, status):
    if status not in IDEA_STATUSES:
        raise ValueError('Unknown idea status')
    db.execute('UPDATE ideas SET status=?,updated_at=? WHERE id=?', (status, now(), idea_id))
