"""Command line entry point."""

import argparse
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]


def owner_request(path, text=None, today=None):
    """Append an owner improvement request (an open checklist item) or list them.

    The file lives in data/, outside git and the cycle worktrees, so cycles read it
    (copied into each cycle folder) but cannot edit it. Tick an item ([x]) when done.
    """
    import datetime as dt

    path = Path(path)
    if text and text.strip():
        day = (today or dt.date.today()).isoformat()
        new = not path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a') as handle:
            if new:
                handle.write('# Owner improvement requests\n\n'
                             'Open items are "- [ ]"; tick done ones as "- [x]".\n\n')
            handle.write(f'- [ ] {day}: {" ".join(text.split())}\n')
        print(f'Request saved in {path}; the next improvement cycle considers it first.')
        return 0
    print(path.read_text() if path.exists() else 'No requests yet. Add one: ./agent request "..."')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog='agent', description='Income ideas research agent')
    parser.add_argument('--config', default=str(ROOT / 'config' / 'agent.toml'))
    parser.add_argument('--db', default=str(ROOT / 'data' / 'agent.sqlite3'))
    parser.add_argument('--reports', default=str(ROOT / 'data' / 'reports'))
    sub = parser.add_subparsers(dest='command', required=True)
    worker = sub.add_parser('worker', help='Run the research worker')
    worker.add_argument('--once', action='store_true', help='One tick, then exit (live work)')
    dash = sub.add_parser('dashboard', help='Serve the dashboard')
    dash.add_argument('--host', default='127.0.0.1')
    dash.add_argument('--port', type=int, default=8767)
    sub.add_parser('status', help='Ideas and queue as JSON')
    sub.add_parser('pause')
    sub.add_parser('resume')
    sub.add_parser('discover', help='Request a discovery run on the next tick')
    add = sub.add_parser('add', help='Add your own idea to research next')
    add.add_argument('title')
    retry = sub.add_parser('retry', help='Retry a failed or blocked task')
    retry.add_argument('task_id', type=int)
    report = sub.add_parser('report', help='Print an idea\'s Markdown report')
    report.add_argument('idea_id', type=int)
    request = sub.add_parser('request', help='Suggest an improvement for the self-improvement cycles '
                                             '(no text: list your requests)')
    request.add_argument('text', nargs='?')
    sub.add_parser('doctor', help='Check configuration (no model call)')
    sub.add_parser('telegram-setup', help='Find your chat with the bot, save it, send a test message')
    digest = sub.add_parser('digest', help='Print the daily digest (add --send to send it now)')
    digest.add_argument('--send', action='store_true')
    args = parser.parse_args(argv)

    from income_agent.settings import load_settings
    from income_agent.state import open_db

    if args.command == 'request':
        return owner_request(Path(args.db).parent / 'owner-requests.md', args.text)
    config = load_settings(args.config)
    if args.command == 'dashboard':
        from income_agent.dashboard import serve

        return serve(args.config, args.db, args.host, args.port)
    if args.command == 'doctor':
        return doctor(config, args)
    if args.command == 'telegram-setup':
        return telegram_setup()
    db = open_db(args.db)
    if args.command == 'worker':
        from income_agent.runtime import Worker, run_forever, worker_lock

        with worker_lock(args.db):
            run_forever(Worker(db, config, args.reports), once=args.once)
    elif args.command == 'status':
        from income_agent.dashboard import snapshot

        state = snapshot(db, config)
        print(json.dumps({k: state[k] for k in ('current', 'ideas', 'paused', 'worker_online',
                                                 'calls_today', 'call_limit', 'config_problems')},
                         indent=2, default=str))
    elif args.command in {'pause', 'resume', 'discover'}:
        from income_agent.dashboard import control

        control(db, {'action': args.command})
        print('ok')
    elif args.command == 'retry':
        from income_agent.dashboard import control

        control(db, {'action': 'retry', 'task_id': args.task_id})
        print('ok')
    elif args.command == 'add':
        from income_agent.dashboard import idea_action

        idea_action(db, {'action': 'add', 'title': args.title})
        print('Added; it will be researched next.')
    elif args.command == 'report':
        row = db.execute('SELECT report_path FROM ideas WHERE id=?', (args.idea_id,)).fetchone()
        if not row or not row[0]:
            print('No report yet for that idea', file=sys.stderr)
            return 1
        print(Path(row[0]).read_text())
    elif args.command == 'digest':
        import time

        from income_agent import __version__
        from income_agent.notify import digest_message, send_telegram

        text = digest_message(db, __version__, config.get('dashboard_url', 'http://127.0.0.1:8767/'),
                              time.time())
        print(text)
        if args.send:
            ok, message = send_telegram(text)
            print(f'\nTelegram: {message}')
            return 0 if ok else 1
    return 0


def telegram_setup():
    from income_agent import notify

    token, chat, where = notify.telegram_source()
    if not token:
        print(f'''No bot token found. Create Income Desk's own bot:
  1. In Telegram, message @BotFather, send /newbot and follow the prompts.
  2. Save the token it gives you in the Keychain (you will be asked to paste it):
       security add-generic-password -U -s {notify.OWN_SERVICE} -a bot_token -T /usr/bin/security -w
  3. Open your new bot in Telegram and press Start.
  4. Run ./agent telegram-setup again.''')
        return 1
    print(f'Bot token: found ({where})')
    chat_id, name = notify.find_chat(token)
    if chat_id is None:
        if chat:
            print(f'Using the saved chat id ({name})')
            chat_id = chat
        else:
            print(name)
            return 1
    else:
        print(f'Chat: {name} ({chat_id})')
        if where == 'environment':
            print(f'Set TELEGRAM_CHAT_ID={chat_id} in your environment.')
        elif where != notify.OWN_SERVICE:
            print(f'Using the shared {where} bot; its chat id is left unchanged.')
        elif str(chat_id) != str(chat):
            print('Saved chat id to the Keychain.' if notify.store_chat_id(chat_id, where)
                  else 'Could not save the chat id to the Keychain.')
    import os

    os.environ['TELEGRAM_CHAT_ID'] = str(chat_id)
    ok, message = notify.send_telegram('Income Desk is connected. You will get a message when an idea '
                                       'is researched and a daily digest each morning.')
    print(f'Test message: {message}')
    return 0 if ok else 1


def doctor(config, args):
    from income_agent.llm import codex_config

    ok = True
    print(f'Python: {sys.version.split()[0]}')
    print(f'Config: {args.config}')
    print(f'Database: {args.db}')
    print(f'Backend: {config["runtime"]["backend"]} · web_search={config["runtime"]["web_search"]}')
    if config['runtime']['backend'] == 'codex':
        _, problems = codex_config()
        for problem in problems:
            ok = False
            print('  ✗ ' + problem)
        if not problems:
            print('  ✓ Codex CLI available, OpenAI API key present')
    print(f'Profile: {config["profile"]["jurisdiction"]}, {config["profile"]["currency"]}, '
          f'capital {config["profile"]["capital"]}')
    print(f'Discovery: {len(config["discovery"]["queries"])} queries, '
          f'{len(config["discovery"]["feeds"])} feeds')
    print('Keychain helper: ' + ('available' if shutil.which('security') else 'not on this OS'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
