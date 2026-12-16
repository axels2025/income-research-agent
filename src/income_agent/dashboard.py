"""Local dashboard: live idea list, current research, executive summaries, narrow controls."""

import errno
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
import signal
import os
from pathlib import Path
import secrets
import time
import urllib.request

from income_agent import __version__, research
from income_agent.llm import codex_config
from income_agent.settings import load_settings
from income_agent.state import (
    calls_today,
    event,
    get_control,
    get_idea,
    idea_dict,
    notes_for,
    now,
    open_db,
    set_control,
    set_idea_status,
    upsert_idea,
)

DEFAULT_PORT = 8767
APP_ID = 'income-desk'


def quality_for(db, improvement_id, base_version):
    """Held-out quality check of a cycle (written by the supervisor): live vs candidate mean."""
    try:
        cand = db.execute("""SELECT avg(composite), count(*) FROM quality_scores WHERE source='bench'
            AND improvement_id=? AND run_tag='candidate'""", (improvement_id,)).fetchone()
        base = db.execute("""SELECT avg(composite) FROM quality_scores WHERE source='bench'
            AND run_tag='baseline' AND version=?""", (base_version or '',)).fetchone()
    except sqlite3.OperationalError:  # table appears with the first quality check
        return None
    if not cand or not cand[1]:
        return None
    return {'candidate': round(cand[0], 1), 'live': round(base[0], 1) if base and base[0] is not None else None,
            'ideas': cand[1]}


def snapshot(db, config):
    ideas = [
        idea_dict(r)
        for r in db.execute(
            """SELECT * FROM ideas ORDER BY
            CASE status WHEN 'researching' THEN 0 WHEN 'queued' THEN 1 WHEN 'discovered' THEN 2
            WHEN 'complete' THEN 3 ELSE 4 END, priority DESC, score DESC, id DESC"""
        )
    ]
    for idea in ideas:
        idea.pop('report_path', None)
        report = idea.pop('report')
        idea['verdict'] = report['verdict'] if report else None
        idea['risk_rating'] = report['risk_rating'] if report else None
        idea['expected_range'] = (report.get('income') or {}).get('expected_range') if report else None
    status_rank = {'researching': 0, 'queued': 1, 'complete': 2, 'discovered': 3}
    verdict_rank = {'pursue': 0, 'pilot': 1, 'watch': 2, 'avoid': 3}
    # Researched results lead: low-risk baseline first, then best verdict, then lowest risk.
    ideas.sort(key=lambda i: (status_rank.get(i['status'], 4), i.get('origin') != 'baseline',
                              verdict_rank.get(i['verdict'], 4), i['risk_rating'] or 9))
    current = next((i for i in ideas if i['status'] == 'researching'), None)
    current_view = None
    if current:
        done = [n['step'] for n in notes_for(db, current['id'])]
        task = db.execute(
            """SELECT id,kind,title,status,attempts,error,available_at,payload FROM tasks
            WHERE idea_id=? AND status IN ('running','ready','blocked','failed')
            ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END, id LIMIT 1""",
            (current['id'],),
        ).fetchone()
        current_view = {'id': current['id'], 'title': current['title'], 'steps_done': done,
                        'task': dict(task, payload=json.loads(task['payload'])) if task else None}
    tasks = [
        dict(r)
        for r in db.execute(
            """SELECT id,kind,title,status,attempts,error,available_at,updated_at,idea_id
            FROM tasks ORDER BY updated_at DESC LIMIT 40"""
        )
    ]
    events = [dict(r) for r in db.execute('SELECT * FROM events ORDER BY id DESC LIMIT 60')]
    heartbeat = float(get_control(db, 'heartbeat', 0) or 0)
    runtime = config['runtime']
    _, problems = codex_config()
    improvements = []
    for r in db.execute('SELECT * FROM improvements ORDER BY id DESC LIMIT 200'):
        item = {k: r[k] for k in ('id', 'version', 'base_version', 'status', 'step', 'headline', 'summary',
                                  'expected_effect', 'evaluated_idea_id', 'review_idea_id', 'decision',
                                  'error', 'commit_sha', 'started_at', 'deployed_at', 'reviewed_at',
                                  'kind', 'trigger', 'retry_after')}
        item['changes'] = json.loads(r['changes'] or '[]')
        item['quality'] = quality_for(db, r['id'], r['base_version'])
        improvements.append(item)
    return {
        'version': __version__,
        'improvements': improvements,
        'ideas': ideas,
        'current': current_view,
        'stages': research.STAGES,
        'steps': [{'key': k, 'label': label} for k, label, _ in research.STEPS],
        'tasks': tasks,
        'events': events,
        'paused': get_control(db, 'paused') == 'true',
        'heartbeat': heartbeat,
        'worker_online': now() - heartbeat < runtime['interval_seconds'] + 120,
        'interval_seconds': runtime['interval_seconds'],
        'calls_today': calls_today(db),
        'call_limit': runtime['max_model_calls_per_day'],
        'backend': runtime['backend'],
        'web_search': bool(runtime['web_search'] and not get_control(db, 'web_search_unavailable')),
        'web_search_problem': get_control(db, 'web_search_unavailable'),
        'config_problems': problems if runtime['backend'] == 'codex' else [],
        'profile': config['profile'],
        'discovery': discovery_status(db, runtime),
        'now': now(),
    }


def discovery_status(db, runtime):
    """Whether a discovery run is requested/running, the last result and the next scheduled run."""
    active = db.execute("""SELECT status,updated_at FROM tasks WHERE kind='discover'
        AND status IN ('ready','running') ORDER BY id DESC LIMIT 1""").fetchone()
    last = db.execute("""SELECT updated_at,result FROM tasks WHERE kind='discover' AND status='complete'
        ORDER BY id DESC LIMIT 1""").fetchone()
    added = None
    if last and last['result']:
        try:
            added = json.loads(last['result']).get('added')
        except ValueError:
            pass
    period = runtime['discovery_hours'] * 3600
    return {
        'state': 'running' if active and active['status'] == 'running' else
                 'requested' if active or get_control(db, 'discover_requested') == 'true' else 'idle',
        'last_at': last['updated_at'] if last else None,
        'last_added': added,
        'next_at': (int(now() // period) + 1) * period,
        'per_day': round(24 / runtime['discovery_hours'], 1),
    }


def idea_detail(db, idea_id):
    idea = get_idea(db, idea_id)
    if not idea:
        raise ValueError('Unknown idea')
    idea.pop('report_path', None)
    idea['notes'] = notes_for(db, idea_id)
    return idea


IMPROVEMENT_TEXTS = ('plan', 'critique', 'final_plan', 'review')


def improvement_detail(db, imp_id):
    row = db.execute('SELECT * FROM improvements WHERE id=?', (imp_id,)).fetchone()
    if not row:
        raise ValueError('Unknown improvement')
    return {k: row[k] for k in ('id', 'version', *IMPROVEMENT_TEXTS)}


def control(db, body):
    action = body.get('action')
    with db:
        if action in {'pause', 'resume'}:
            set_control(db, 'paused', 'true' if action == 'pause' else 'false')
            event(db, action, f'Owner {action}d the worker; a running task may finish')
        elif action == 'discover':
            set_control(db, 'discover_requested', 'true')
            set_control(db, 'wake', 'true')
            event(db, 'request', 'Owner requested a discovery run')
        elif action == 'retry':
            row = db.execute('SELECT * FROM tasks WHERE id=?', (int(body['task_id']),)).fetchone()
            if not row or row['status'] not in {'failed', 'blocked'}:
                raise ValueError('Only failed or blocked tasks can be retried')
            db.execute(
                "UPDATE tasks SET status='ready',attempts=0,error=NULL,available_at=0,updated_at=? WHERE id=?",
                (now(), row['id']),
            )
            set_control(db, 'wake', 'true')
            event(db, 'retry', 'Owner retried: ' + row['title'], row['idea_id'], row['id'])
        elif action == 'clear_web_search_problem':
            db.execute("DELETE FROM controls WHERE key='web_search_unavailable'")
            event(db, 'web_search', 'Owner re-enabled web search attempts')
        else:
            raise ValueError('Unknown control action')


def idea_action(db, body):
    action = body.get('action')
    with db:
        if action == 'add':
            title = str(body.get('title', '')).strip()
            if not 3 <= len(title) <= 200:
                raise ValueError('Give the idea a title of 3–200 characters')
            idea_id = upsert_idea(db, {'title': title, 'summary': str(body.get('notes', ''))[:1500],
                                       'score': 7}, origin='owner')
            if not idea_id:
                raise ValueError('An idea with this name is already on the list')
            set_control(db, 'wake', 'true')
            return
        idea = get_idea(db, int(body['id']))
        if not idea:
            raise ValueError('Unknown idea')
        if action == 'prioritize':
            if idea['status'] not in {'discovered', 'dismissed', 'queued'}:
                raise ValueError('Only waiting or dismissed ideas can be moved up')
            top = db.execute('SELECT COALESCE(MAX(priority),0) FROM ideas').fetchone()[0]
            db.execute("UPDATE ideas SET status='queued',priority=?,updated_at=? WHERE id=?",
                       (top + 1, now(), idea['id']))
            set_control(db, 'wake', 'true')
            event(db, 'request', 'Owner moved to front of queue: ' + idea['title'], idea['id'])
        elif action == 'dismiss':
            if idea['status'] == 'complete':
                raise ValueError('Completed research stays on record')
            set_idea_status(db, idea['id'], 'dismissed')
            db.execute(
                """UPDATE tasks SET status='cancelled',updated_at=? WHERE idea_id=?
                AND status IN ('ready','blocked','failed')""",
                (now(), idea['id']),
            )
            set_control(db, 'wake', 'true')
            event(db, 'dismissed', 'Owner dismissed: ' + idea['title'], idea['id'])
        else:
            raise ValueError('Unknown idea action')


def make_handler(config_path, db_path, token, remote=False):
    assets = Path(__file__).parent / 'static'
    static = {
        '/': ('index.html', 'text/html; charset=utf-8'),
        '/app.js': ('app.js', 'application/javascript'),
        '/style.css': ('style.css', 'text/css'),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # never log tokens or content

        def respond(self, status, data, content_type='application/json'):
            if content_type == 'application/json':
                data = json.dumps(data).encode()
            elif isinstance(data, str):
                data = data.encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header(
                'Content-Security-Policy',
                "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'",
            )
            self.end_headers()
            self.wfile.write(data)

        def valid_host(self):
            return remote or self.headers.get('Host', '').split(':')[0] in {'localhost', '127.0.0.1'}

        def authorized(self):
            return hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + token)

        def do_GET(self):
            if not self.valid_host():
                return self.respond(403, {'error': 'Host rejected'})
            path = self.path.split('?', 1)[0]
            if path == '/healthz':
                return self.respond(200, {'status': 'ok', 'app': APP_ID, 'version': __version__})
            if path in static:
                name, mime = static[path]
                return self.respond(200, (assets / name).read_bytes(), mime)
            if not self.authorized():
                return self.respond(401, {'error': 'Dashboard token required'})
            db = open_db(db_path)
            try:
                if path == '/api/state':
                    return self.respond(200, snapshot(db, load_settings(config_path)))
                if path.startswith('/api/improvements/'):
                    return self.respond(200, improvement_detail(db, int(path.split('/')[3])))
                if path.startswith('/api/ideas/'):
                    parts = path.split('/')
                    idea_id = int(parts[3])
                    if len(parts) == 5 and parts[4] == 'report.md':
                        row = db.execute('SELECT report_path FROM ideas WHERE id=?', (idea_id,)).fetchone()
                        if not row or not row[0]:
                            return self.respond(404, {'error': 'Report not ready'})
                        return self.respond(200, Path(row[0]).read_text(), 'text/markdown; charset=utf-8')
                    return self.respond(200, idea_detail(db, idea_id))
                return self.respond(404, {'error': 'Not found'})
            except (ValueError, OSError, IndexError):
                return self.respond(400, {'error': 'Invalid request'})
            finally:
                db.close()

        def do_POST(self):
            if not self.valid_host() or not self.authorized():
                return self.respond(403, {'error': 'Authorization required'})
            if self.path not in {'/api/control', '/api/ideas'}:
                return self.respond(404, {'error': 'Not found'})
            if self.headers.get('Content-Type') != 'application/json':
                return self.respond(415, {'error': 'JSON required'})
            try:
                size = int(self.headers.get('Content-Length', 0))
                if not 0 < size <= 4096:
                    raise ValueError('Invalid body length')
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError('JSON object required')
                db = open_db(db_path)
                try:
                    (control if self.path == '/api/control' else idea_action)(db, body)
                finally:
                    db.close()
                return self.respond(200, {'ok': True})
            except ValueError as exc:
                return self.respond(400, {'error': str(exc)})
            except (KeyError, TypeError):
                return self.respond(400, {'error': 'Invalid request'})

    return Handler


def load_token(db_path, remote):
    token = os.environ.get('INCOME_DASHBOARD_TOKEN', '')
    if remote and len(token) < 32:
        raise ValueError('Remote dashboard requires INCOME_DASHBOARD_TOKEN (32+ chars) and HTTPS')
    if token:
        return token, None
    path = Path(db_path).parent / '.dashboard-token'
    if path.exists():
        return path.read_text().strip(), path
    token = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as handle:
        handle.write(token)
    return token, path


class _Server(ThreadingHTTPServer):
    daemon_threads = True  # open browser requests never delay shutdown past the supervisor's grace


def _probe_host(host):
    if host in {'', '0.0.0.0', 'localhost', '127.0.0.1'}:
        return '127.0.0.1'
    if host == '::':
        return '[::1]'
    if ':' in host and not host.startswith('['):
        return f'[{host}]'
    return host


def income_desk_occupant(host, port, timeout=2, opener=None):
    """Return the /healthz payload if another Income Desk dashboard serves host:port, else None.

    The legacy (pre-0.6) payload was exactly {'status': 'ok'}; it is accepted too.
    Proxies are bypassed so a system/env proxy cannot misroute the loopback probe.
    """
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f'http://{_probe_host(host)}:{port}/healthz', timeout=timeout) as response:
            data = json.loads(response.read(4096))
    except Exception:  # any failure means "not identifiably Income Desk"
        return None
    if not isinstance(data, dict):
        return None
    if data.get('app') == APP_ID or data == {'status': 'ok'}:
        return data
    return None


def bind_server(host, port, handler, *, factory=_Server, probe=income_desk_occupant,
                sleep=time.sleep, log=print, clock=time.monotonic, retry_s=5, log_every_s=600):
    """Bind; if another Income Desk dashboard holds the port, wait and take over once it is free.

    A foreign program on the port still fails fast with a clear message.
    """
    last_log = None
    while True:
        try:
            return factory((host, port), handler)
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            occupant = probe(host, port)
            if occupant is None:
                raise ValueError(f'Port {port} is in use; try --port {port + 1}') from exc
            if last_log is None or clock() - last_log >= log_every_s:
                version = occupant.get('version') or 'legacy/unknown'
                log(f'Port {port} is already served by another Income Desk dashboard (version {version}); '
                    f'waiting to take over (Ctrl-C to quit). Find it with: lsof -nP -iTCP:{port} -sTCP:LISTEN',
                    flush=True)
                last_log = clock()
            sleep(retry_s)


def serve(config_path, db_path, host='127.0.0.1', port=DEFAULT_PORT):
    remote = host not in {'127.0.0.1', 'localhost'}
    token, path = load_token(db_path, remote)
    if path:
        print(f'Dashboard token file: {path.resolve()}', flush=True)

    def stop(*_):
        raise KeyboardInterrupt  # SIGTERM exits cleanly (code 0), like Ctrl-C

    signal.signal(signal.SIGTERM, stop)
    server = None
    try:  # binding may wait for another dashboard; a stop during that wait is a clean exit too
        server = bind_server(host, port, make_handler(config_path, db_path, token, remote))
        print(f'Dashboard: http://{host}:{port}', flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if server is not None:
            server.server_close()
