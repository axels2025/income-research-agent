"""PROTECTED: held-out benchmark runner.

Re-runs the executive-summary stage of fixed reference ideas with a given copy of the
agent's code (a cycle's worktree, or the live tree for the baseline), on a throwaway
copy of the database, and writes the resulting reports as JSON. The live database is
only read. The reference set lives in data/eval/golden.json: outside the worktree and
out of git, so cycles neither see nor edit it.

    python -m selfimprove.bench --src <tree>/src --config <tree>/config/agent.toml \
        --db data/agent.sqlite3 --ids 61,54 --out result.json

Uses the agent's stable interface: income_agent.settings.load_settings,
income_agent.state.open_db / enqueue / claim, income_agent.runtime.Worker.run_task and the
'summarize' task kind.
"""

import argparse
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import traceback


def copy_db(src_path, dst_path):
    src = sqlite3.connect(f'file:{src_path}?mode=ro', uri=True)
    dst = sqlite3.connect(dst_path)
    src.backup(dst)
    src.close()
    dst.close()


def run(config_path, db_path, ids, backend=None, log=print):
    """Summarise each reference idea with the importable income_agent; returns {id: report|{'error'}}."""
    from income_agent.runtime import Worker
    from income_agent.settings import load_settings
    from income_agent.state import claim, enqueue, open_db

    config = load_settings(config_path)
    config.setdefault('notify', {}).update(per_idea=False, daily_digest=False)
    config.setdefault('discovery', {})['baseline_ideas'] = []
    results = {}
    with tempfile.TemporaryDirectory(prefix='income-desk-bench-') as tmp:
        copy = Path(tmp) / 'bench.sqlite3'
        copy_db(db_path, copy)
        db = open_db(copy)
        db.execute("UPDATE controls SET value='false' WHERE key='paused'")
        db.execute("UPDATE tasks SET status='cancelled' WHERE status IN ('ready','running')")
        for idea_id in ids:
            row = db.execute('SELECT title FROM ideas WHERE id=?', (idea_id,)).fetchone()
            if not row:
                results[idea_id] = {'error': 'idea not found'}
                continue
            db.execute("UPDATE ideas SET status='researching',report=NULL WHERE id=?", (idea_id,))
            enqueue(db, 'summarize', f'Benchmark summary: {row[0]}', f'bench:summarize:{idea_id}', idea_id,
                    priority=1)
        db.commit()
        worker = Worker(db, config, Path(tmp) / 'reports', backend, lambda *a, **k: (False, 'benchmark'),
                        lambda text: (False, 'benchmark'))
        pending = {i for i in ids if i not in results}
        while pending:
            task = claim(db, config['runtime']['lease_seconds'], 1)
            if not task or task['kind'] != 'summarize' or task['idea_id'] not in pending:
                break
            pending.discard(task['idea_id'])
            log(f'benchmark: summarising idea {task["idea_id"]}')
            worker.run_task(task)
            report = db.execute('SELECT report FROM ideas WHERE id=?', (task['idea_id'],)).fetchone()[0]
            if report:
                results[task['idea_id']] = json.loads(report)
            else:
                error = db.execute('SELECT error FROM tasks WHERE id=?', (task['id'],)).fetchone()[0]
                results[task['idea_id']] = {'error': error or 'no report produced'}
        for idea_id in pending:
            results[idea_id] = {'error': 'not run'}
        db.close()
    return results


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--src', required=True)
    parser.add_argument('--config', required=True)
    parser.add_argument('--db', required=True)
    parser.add_argument('--ids', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    sys.path.insert(0, str(Path(args.src).resolve()))
    ids = [int(x) for x in args.ids.split(',') if x.strip()]
    try:
        results = run(args.config, args.db, ids, log=lambda m: print(m, file=sys.stderr, flush=True))
    except Exception:  # noqa: BLE001 - report the candidate's crash to the supervisor
        Path(args.out).write_text(json.dumps({'crash': traceback.format_exc()[-3000:]}))
        return 1
    Path(args.out).write_text(json.dumps({str(k): v for k, v in results.items()}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
