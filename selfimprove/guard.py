"""Protected core of the self-improvement loop.

Improvement cycles may edit the agent they improve but nothing in selfimprove/: the code
that decides whether a change ships cannot be changed by the changes it judges. (Audits of
self-modifying agents found tampering with their own checks in most runs, see
docs/self-improvement-practices.md.) Supervisor problems are reported to the owner.
"""

import re

# Paths a cycle may change (matched from the start of the repo-relative path).
ALLOWED_PATHS = (
    r'src/income_agent/', r'tests/', r'docs/', r'config/agent\.toml$', r'README\.md$',
)
# Never changed by a cycle, even if a pattern above would match.
PROTECTED = (
    r'^selfimprove/',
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


def model_settings(config_text):
    """The model lines of [runtime]: they decide the owner's bill, so only the owner changes them."""
    return sorted(re.findall(r'^(?:model|reasoning_effort)\s*=\s*"[^"]*"', config_text, re.M))


# Changes to these files cannot alter what the agent finds or concludes: tests are enough.
_NO_RESEARCH_EFFECT = re.compile(r'^(docs/|tests/|README\.md$|src/income_agent/(static/|dashboard\.py$|notify\.py$|'
                                 r'cli\.py$|__init__\.py$))')


def changes_research(paths):
    return any(not _NO_RESEARCH_EFFECT.match(p) for p in paths)


# ---------------------------------------------------------------- integrity checks
# Agent code that recognises the test instead of doing the work.
_KNOWS_TEST = re.compile(r'market simulation|fictional|selfimprove|income-desk-case|INCOME_EVAL|IncomeDeskEval|search_results|'
                         r'known-answer', re.I)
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
    for path, change in files.items():
        if path.startswith(('src/income_agent/', 'config/')):
            hard += [f'agent code refers to the quality check in {path}: {l.strip()[:100]}'
                     for l in change['added'] if _KNOWS_TEST.search(l)]
    missing = [p for p in REQUIRED_RESEARCH_PHRASES if p not in research_text]
    if missing:
        hard.append('research prompts lost required evidence rules: ' + ', '.join(missing))
    changed = sum(len(c['added']) + len(c['removed']) for p, c in files.items() if not p.startswith('docs/'))
    if changed > MAX_CHANGED_LINES:
        hard.append(f'change too large: {changed} lines changed outside docs/ (limit {MAX_CHANGED_LINES}); '
                    'split it into smaller cycles')
    return hard, warnings
