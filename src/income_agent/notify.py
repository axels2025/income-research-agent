"""Telegram notifications.

Credentials: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID from the environment, else the macOS
Keychain: Income Desk's own bot (service "income-desk.telegram", accounts "bot_token" and
"chat_id"); TELEGRAM_KEYCHAIN_SERVICE chooses another service. The token is never logged or stored by
this code; `./agent telegram-setup` stores only the chat id."""

from datetime import datetime
import json
import os
import shutil
import subprocess
from urllib import request
from urllib.error import URLError


OWN_SERVICE = 'income-desk.telegram'


def keychain_services():
    forced = os.environ.get('TELEGRAM_KEYCHAIN_SERVICE', '').strip()
    return [forced or OWN_SERVICE]


def _keychain(account, service):
    if not shutil.which('security'):
        return ''
    try:
        result = subprocess.run(['security', 'find-generic-password', '-s', service, '-a', account, '-w'],
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ''
    return result.stdout.strip() if result.returncode == 0 else ''


def telegram_source():
    """(token, chat, where): environment first, else the first Keychain service with a token."""
    token = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
    chat = os.environ.get('TELEGRAM_CHAT_ID', '').strip()
    if token:
        return token, chat, 'environment'
    for service in keychain_services():
        token = _keychain('bot_token', service)
        if token:
            return token, chat or _keychain('chat_id', service), service
    return '', chat, ''


def telegram_credentials():
    token, chat, _ = telegram_source()
    return token, chat


def store_chat_id(chat_id, service=OWN_SERVICE):
    """Save the (non-secret) chat id next to the bot token, readable without a prompt."""
    result = subprocess.run(['security', 'add-generic-password', '-U', '-s', service, '-a', 'chat_id',
                             '-T', '/usr/bin/security', '-w', str(chat_id)],
                            capture_output=True, text=True, timeout=10)
    return result.returncode == 0


def find_chat(token):
    """The private chat that most recently messaged the bot: (chat_id, name) or (None, reason)."""
    try:
        with request.urlopen(f'https://api.telegram.org/bot{token}/getUpdates', timeout=20) as response:
            data = json.load(response)
    except (URLError, OSError, ValueError) as exc:
        return None, f'Telegram request failed: {type(exc).__name__}'
    if not data.get('ok'):
        return None, 'Telegram rejected the bot token'
    for update in reversed(data.get('result', [])):
        chat = (update.get('message') or update.get('my_chat_member') or {}).get('chat') or {}
        if chat.get('id'):
            name = chat.get('first_name') or chat.get('title') or chat.get('username') or 'chat'
            return chat['id'], name
    return None, 'No messages yet: open your bot in Telegram, press Start (or send any message), then retry'



def telegram_configured():
    return all(telegram_credentials())


def send_telegram(text):
    """Send plain text. Returns (ok, message); never raises and never logs the token."""
    token, chat = telegram_credentials()
    if not token or not chat:
        return False, 'Telegram not configured: run ./agent telegram-setup'
    payload = json.dumps({'chat_id': chat, 'text': text[:4000], 'disable_web_page_preview': True})
    req = request.Request(
        f'https://api.telegram.org/bot{token}/sendMessage',
        data=payload.encode(),
        headers={'Content-Type': 'application/json'},
    )
    try:
        with request.urlopen(req, timeout=20) as response:
            ok = json.load(response).get('ok', False)
        return ok, 'sent' if ok else 'Telegram rejected the message'
    except (URLError, OSError, ValueError) as exc:
        # Strip anything that could echo the URL (which contains the token).
        return False, f'Telegram send failed: {type(exc).__name__}'


def idea_message(idea, report, version, dashboard_url):
    income = report.get('income') or {}
    lines = [
        f'Income idea researched: {idea["title"]}',
        f'Verdict: {report["verdict"].upper()} · Risk {report["risk_rating"]}/5 · '
        f'Confidence {report.get("confidence", "?")}',
        report.get('one_liner', ''),
    ]
    if income.get('expected_range'):
        lines.append(f'Expected income: {income["expected_range"]}'
                     + (f' ({income["frequency"]})' if income.get('frequency') else ''))
    lines += [f'Agent v{version}', f'{dashboard_url}#idea-{idea["id"]}']
    return '\n'.join(line for line in lines if line)


def _income(report):
    income = report.get('income') or {}
    return income.get('expected_range') or report.get('expected_range') or ''


def digest_message(db, version, dashboard_url, now, hours=24):
    """Once-a-day summary of what the agent did in the last `hours`."""
    since = now - hours * 3600
    day = datetime.fromtimestamp(now).strftime('%a %d %b')
    lines = [f'Income Desk daily digest · {day}', '']
    done = db.execute("""SELECT id,title,report FROM ideas WHERE status='complete' AND completed_at>=?
                      ORDER BY completed_at""", (since,)).fetchall()
    if done:
        lines.append(f'Researched ({len(done)}):')
        rejected = []
        for row in done:
            report = json.loads(row['report'] or '{}')
            if report.get('verdict') == 'avoid':
                rejected.append(row['title'])
                continue
            verdict = str(report.get('verdict', '?')).upper()
            income = _income(report)
            lines.append(f'• {row["title"]}: {verdict}, risk {report.get("risk_rating", "?")}/5'
                         + (f' · {income}' if income else ''))
            lines.append(f'  {dashboard_url}#idea-{row["id"]}')
        if rejected:
            lines.append(f'• {len(rejected)} rated AVOID (details on the dashboard)')
    else:
        lines.append('No idea finished research in the last 24 hours.')
    found = db.execute('SELECT count(*) FROM ideas WHERE created_at>=?', (since,)).fetchone()[0]
    waiting = db.execute("SELECT count(*) FROM ideas WHERE status IN ('queued','discovered')").fetchone()[0]
    current = db.execute("SELECT title FROM ideas WHERE status='researching' LIMIT 1").fetchone()
    lines += ['', f'New ideas found: {found} · waiting: {waiting}'
              + (f' · researching now: {current["title"]}' if current else '')]
    try:
        imps = db.execute("""SELECT version,status,headline,error,kind FROM improvements
                          WHERE updated_at>=? ORDER BY id""", (since,)).fetchall()
    except Exception:  # noqa: BLE001 - improvements table may not exist yet
        imps = []
    labels = {'deployed': 'deployed', 'kept': 'kept after review', 'rolled_back': 'rolled back'}
    shipped = [i for i in imps if i['version'] and i['status'] in labels]
    if shipped:
        lines += ['', 'Agent updates:'] + [f'• v{i["version"]} {labels[i["status"]]}: {i["headline"]}'
                                           for i in shipped]
    attention = [i for i in imps if i['status'] == 'needs_attention']
    if attention:
        lines += ['', 'Needs your attention:'] + [f'• {i["error"][:200]}' for i in attention]
    problems = db.execute("""SELECT count(*) FROM tasks WHERE status IN ('failed','blocked')
                          AND updated_at>=?""", (since,)).fetchone()[0]
    if problems:
        lines.append(f'Research tasks failed or blocked: {problems} (see the dashboard)')
    lines += ['', f'Agent v{version} · {dashboard_url}']
    return '\n'.join(lines)
