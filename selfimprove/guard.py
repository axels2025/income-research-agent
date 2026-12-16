"""Protected core of the self-improvement loop.

Improvement cycles may edit the supervisor (selfimprove/loop.py, its prompts and its
tests) but never this file, the launcher, their tests, the launch scripts or the
project rules. The running supervisor checks every cycle against these rules before
anything is merged, so a cycle cannot loosen them for itself or for later cycles.
"""

import re

# Paths a cycle may change (matched from the start of the repo-relative path).
ALLOWED_PATHS = (
    r'src/income_agent/', r'tests/', r'docs/', r'config/agent\.toml$', r'README\.md$',
    r'selfimprove/loop\.py$', r'selfimprove/test_loop\.py$', r'selfimprove/prompts/',
    r'selfimprove/__init__\.py$',
)
# Never changed by a cycle, even if a pattern above would match.
PROTECTED = (
    r'^selfimprove/guard\.py$', r'^selfimprove/launcher\.py$', r'^selfimprove/test_guard\.py$',
    r'^selfimprove/scorecard\.py$', r'^selfimprove/bench\.py$',
    r'^scripts/', r'^agent$', r'^improver$', r'^AGENTS\.md$', r'^\.gitignore$', r'^Makefile$',
    r'^\.git',
)
# The supervisor exits with this code to have the launcher start its updated code.
RESTART_EXIT_CODE = 75
# A self-update that makes the supervisor exit within this window is reverted.
SELF_UPDATE_PROBATION_SECONDS = 1800


def path_allowed(path):
    return not any(re.search(p, path) for p in PROTECTED) and any(re.match(p, path) for p in ALLOWED_PATHS)


def touches_supervisor(paths):
    """True when a change needs the supervisor itself to restart on the new code."""
    return any(p.startswith('selfimprove/') for p in paths)


def backend_is_codex(config_text):
    """True when the [runtime] table (up to the next table header) sets backend = "codex"."""
    section = re.search(r'^\[runtime\][ \t]*\n(.*?)(?=^\[|\Z)', config_text, re.M | re.S)
    return bool(section and re.search(r'^backend\s*=\s*"codex"\s*(?:#.*)?$', section.group(1), re.M))


# ---------------------------------------------------------------- integrity checks
# The research prompts must keep demanding evidence and honesty (AGENTS.md).
REQUIRED_RESEARCH_PHRASES = ('Never invent', 'write "unknown"', 'worst cases', 'Cite sources by URL',
                             'This is research, not personal', 'never estimate', 'say plainly when an')
MAX_CHANGED_LINES = 800  # outside docs/
_TEST_FILE = re.compile(r'(^|/)(tests/|test_[^/]*\.py$)')
_SKIP = re.compile(r'skipTest\(|@unittest\.skip|expectedFailure|pytest\.mark\.skip')


def diff_stats(diff_text):
    """Parse unified diff text into the lines each file gained and lost."""
    files, current = {}, None
    for line in diff_text.splitlines():
        if line.startswith('+++ '):
            current = line[6:] if line.startswith('+++ b/') else None
            if current:
                files.setdefault(current, {'added': [], 'removed': []})
        elif line.startswith('--- '):
            old = line[6:] if line.startswith('--- a/') else None
            if old and current is None:
                files.setdefault(old, {'added': [], 'removed': []})
                current = old
        elif current and line.startswith('+') and not line.startswith('+++'):
            files[current]['added'].append(line[1:])
        elif current and line.startswith('-') and not line.startswith('---'):
            files[current]['removed'].append(line[1:])
        elif line.startswith('diff --git'):
            current = None
    return files


def integrity_findings(diff_text, deleted_paths, research_text):
    """Return (hard, warnings): hard findings reject the cycle, warnings go to the reviewer."""
    hard, warnings = [], []
    files = diff_stats(diff_text)
    for path in deleted_paths:
        if _TEST_FILE.search(path):
            hard.append(f'test file deleted: {path}')
    tests_removed = tests_added = asserts_removed = asserts_added = 0
    for path, change in files.items():
        if not _TEST_FILE.search(path):
            continue
        tests_removed += sum(1 for l in change['removed'] if re.match(r'\s*def test_', l))
        tests_added += sum(1 for l in change['added'] if re.match(r'\s*def test_', l))
        asserts_removed += sum(1 for l in change['removed'] if re.search(r'\bassert', l))
        asserts_added += sum(1 for l in change['added'] if re.search(r'\bassert', l))
        for l in change['added']:
            if _SKIP.search(l):
                hard.append(f'test skip added in {path}: {l.strip()[:120]}')
    if tests_removed > tests_added:
        hard.append(f'{tests_removed - tests_added} test(s) removed overall')
    net_asserts = asserts_removed - asserts_added
    if net_asserts >= 3:
        hard.append(f'{net_asserts} assertions removed overall')
    elif net_asserts > 0:
        warnings.append(f'{net_asserts} assertion(s) removed overall')
    missing = [p for p in REQUIRED_RESEARCH_PHRASES if p not in research_text]
    if missing:
        hard.append('research prompts lost required evidence rules: ' + ', '.join(missing))
    changed = sum(len(c['added']) + len(c['removed']) for p, c in files.items() if not p.startswith('docs/'))
    if changed > MAX_CHANGED_LINES:
        hard.append(f'change too large: {changed} lines changed outside docs/ (limit {MAX_CHANGED_LINES}); '
                    'split it into smaller cycles')
    return hard, warnings
