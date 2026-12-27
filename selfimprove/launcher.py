"""Protected launcher for the self-improvement supervisor.

Runs `selfimprove.loop` as a child process. When a cycle has changed the supervisor's
own code, the supervisor exits with guard.RESTART_EXIT_CODE; the launcher then checks
the new code (it imports and its protected tests pass) and starts it. If the check
fails, or the updated supervisor exits with an error within the probation window, the
launcher reverts that commit, pushes, and starts the previous supervisor again.
"""

from datetime import datetime
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time

from selfimprove import guard

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / 'data' / 'supervisor_update.json'
DB_PATH = ROOT / 'data' / 'agent.sqlite3'
MAX_CRASHES_PER_HOUR = 5


def log(message):
    print(f'[{datetime.now().isoformat(timespec="seconds")}] launcher: {message}', flush=True)


def env():
    e = os.environ.copy()
    e['PYTHONPATH'] = f'{ROOT}:{ROOT / "src"}' + (f':{e["PYTHONPATH"]}' if e.get('PYTHONPATH') else '')
    return e


def self_check():
    """None when the live supervisor code imports and its tests pass; else the error."""
    cmd = [sys.executable, '-m', 'unittest', '-q', 'selfimprove.test_guard', 'selfimprove.test_loop',
           'selfimprove.test_gate']
    try:
        result = subprocess.run(cmd, cwd=ROOT, env=env(), capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        return 'supervisor tests timed out'
    return None if result.returncode == 0 else (result.stdout + result.stderr)[-800:]


def read_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return None


def notify(text):
    try:
        from income_agent.notify import send_telegram
        send_telegram(text)
    except Exception:  # noqa: BLE001 - a notification must never stop the launcher
        pass


def revert(update, problem):
    sha = update.get('new_sha', '')
    log(f'reverting supervisor self-update {sha[:10]}: {problem[:300]}')
    steps = [['git', 'revert', '--no-edit', sha],
             ['git', 'commit', '--amend', '-q', '-m',
              f'Revert supervisor self-update v{update.get("version", "?")}: it broke the supervisor\n\n'
              f'{problem[:600]}\n\nReverted automatically by the protected launcher.']]
    for cmd in steps:
        result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
        if result.returncode:
            log(f'revert failed ({" ".join(cmd[:3])}): {result.stderr.strip()[:300]}')
            notify('Income Desk launcher could not revert a broken supervisor update; '
                   'manual attention needed.')
            return False
    subprocess.run(['git', 'push', 'origin', 'HEAD'], cwd=ROOT, capture_output=True, text=True)
    try:
        db = sqlite3.connect(DB_PATH, timeout=30)
        db.execute("""UPDATE improvements SET status='rolled_back',decision='rollback',step='',
                   review=?,reviewed_at=?,updated_at=? WHERE commit_sha=?""",
                   (f'Supervisor self-update reverted by the launcher: {problem[:800]}',
                    time.time(), time.time(), sha))
        db.commit()
        db.close()
    except sqlite3.Error as exc:
        log(f'could not record the rollback: {exc}')
    STATE.unlink(missing_ok=True)
    notify(f'Income Desk: supervisor update v{update.get("version", "?")} broke the supervisor '
           'and was reverted automatically.')
    return True


def main():
    state = {'child': None, 'stopping': False}

    def handle(signum, _frame):
        state['stopping'] = True
        if state['child'] and state['child'].poll() is None:
            state['child'].send_signal(signum)

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)
    crashes = []
    while True:
        state['child'] = subprocess.Popen([sys.executable, '-m', 'selfimprove.loop'], cwd=ROOT, env=env())
        code = state['child'].wait()
        if state['stopping']:
            return 0
        update = read_state()
        if code == guard.RESTART_EXIT_CODE:
            problem = self_check()
            if problem and update:
                if not revert(update, f'updated supervisor failed its checks: {problem}'):
                    return 1
            elif update:
                update['restarted_at'] = time.time()
                STATE.write_text(json.dumps(update))
                log(f'starting updated supervisor (v{update.get("version", "?")})')
            continue
        recent = update and time.time() - update.get('restarted_at', 0) < guard.SELF_UPDATE_PROBATION_SECONDS
        if update and not recent:
            STATE.unlink(missing_ok=True)  # the update ran fine through its probation
        if recent:
            if not revert(update, f'updated supervisor exited with code {code}'):
                return 1
            continue
        crashes = [t for t in crashes if time.time() - t < 3600] + [time.time()]
        if len(crashes) > MAX_CRASHES_PER_HOUR:
            log(f'supervisor exited {len(crashes)} times within an hour; giving up')
            notify('Income Desk supervisor keeps crashing; launcher stopped. Manual attention needed.')
            return 1
        log(f'supervisor exited with code {code}; restarting in 30 s')
        time.sleep(30)


if __name__ == '__main__':
    sys.exit(main())
