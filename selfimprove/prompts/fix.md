{common}

ROLE: Implementer, second pass (cycle {cycle_id}). You are in the git worktree
{worktree}; edit files ONLY inside it. Your implementation of {cycle_dir}/plan.md was
checked by the supervisor before deploy and REJECTED:

{error}

Fix exactly this, without dropping the improvement:
- Changes outside the allowed paths: revert them (git diff shows them) and achieve the
  goal inside the allowed paths, or leave that part out.
- Failing tests/checks: run `make test` and `make check`, fix the code (not the tests,
  unless the test is wrong) until both pass.
- Version: __version__ must be '{next_version}' in src/income_agent/__init__.py.
- {worktree}/.improvement.json must exist and be valid JSON with headline (one
  sentence, ≤ 160 chars), summary, changes, expected_effect, tests.
Do not commit.

Reply with ONLY Markdown: "# What was wrong" then "# How it was fixed".
