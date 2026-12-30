# Income Desk

An autonomous research agent that looks for **monthly and quarterly income streams**
(investments, trading systems and other financial ideas), researches **one idea at a time
in depth**, writes an honest **executive summary**, and shows everything on a live local
dashboard. It also **improves itself**: AI agents plan one improvement, build it, and ship it
only if a test with known answers proves that the new version is better than the old one.

> **Research, not financial advice.** Income Desk never trades, connects to a broker or
> spends money. It reads public web content and calls AI models. Every report is
> written for one private investor profile (see [Configuration](#configuration)) and
> must show evidence, realistic net figures and worst cases.

## What it aims to do

Most "earn 1% a month" claims online are marketing. Income Desk's job is to find such
ideas and test them the way a sceptical analyst would:

- **Find** candidate income ideas three times a day: options strategies (e.g. cash-secured
  puts), dividend and distribution assets, bonds, hybrids and term deposits, private
  credit, REITs, structured products (reverse convertibles, express certificates, AT1
  notes) and rules-based trading systems.
- **Research** one idea at a time through six evidence-gathering stages, with live web
  search and cited sources.
- **Decide**: a verdict of `pursue`, `pilot`, `watch` or `avoid`, a realistic after-tax
  income range, worst case, risk rating, getting-started steps and kill criteria.
- **Compare everything with a low-risk baseline**: Australian term deposits are
  researched first and shown at the top, as the safe alternative every idea has to beat.
- **Notify** you on Telegram only when an idea is worth a look (PURSUE or PILOT), plus a
  daily digest.
- **Get better over time** through self-improvement cycles that must prove each gain
  ([docs/self-improvement-practices.md](docs/self-improvement-practices.md)).

## How it works

```
discover (3× a day or on request) → idea list (scored 0-10, deduplicated)
      ↓ pick one: queued ideas first (baseline, your own; newest first), then highest score
How it works → Returns & evidence → Risks & stress tests → Requirements, costs & tax
      → Implementation playbook → Key figures check          (6 calls, web search)
      ↓
Executive summary + computed key numbers + Markdown report   (1 call)
      ↓ Telegram (PURSUE/PILOT) · next idea · self-improvement cycle
```

- **Discovery** combines Google News RSS searches (`[discovery].queries`) with the
  model's live web search and asks for up to 8 new ideas, scored for the investor after
  risk. Existing ideas are passed in so they are not repeated.
  Automatic research starts at `discovery.min_research_score` (default 5 out of 10).
  When none qualify, the highest remaining score at or above
  `discovery.min_exploration_score` (default 3) gets one logged exploratory
  slot per discovery interval. Waiting ideas remain available for Research next.
  Owner requests and queued baselines bypass the floor.
- **Deep research**: each stage is a separate model call that builds on the earlier
  notes and saves cited Markdown notes. Trading systems must be written out as a full
  rule set and judged on live or out-of-sample results; structured products must show
  issuer, coupon, barrier and payout in every case. The **Key figures check** sources
  every calculator input (price, trailing income, costs, the best current cash rate,
  the policy rate, a proxy track record) from primary pages, with URL and date, and
  cross-checks it against a second source.
- **Executive summary**: verdict, expected net income range, worked example, risk 1–5,
  worst case, key risks, evidence, steps, kill criteria, tax notes, open questions,
  confidence and sources.
- **Key numbers (computed)** are calculated in code, not by the model
  ([docs/metrics.md](docs/metrics.md)): after-tax yield against a named cash benchmark,
  break-evens, stress tables, and a track record compared with same-period cash
  (after-tax edge, years to repay the maximum drawdown, Sharpe).

One idea takes 7 model calls and roughly 20–30 minutes.

If Codex explicitly rejects the search tool, the worker records a scrubbed diagnostic
and uses news feeds for six hours across restarts. The next eligible discovery or
research call retries live search. Older failures without a deadline retry immediately.
Clear the failure on the dashboard to retry sooner. Timeouts and ordinary errors
leave the deadline unchanged. A successful request does not prove page retrieval.

## Architecture

```
                         ./improver  (protected launcher)
                               │ starts, applies or reverts supervisor self-updates
                               ▼
                    selfimprove/loop.py  (supervisor)
             ┌─────────────────┼──────────────────────────┐
             ▼                 ▼                          ▼
     ./agent worker     ./agent dashboard        improvement cycles
     (research queue)   (http://127.0.0.1:8767)  plan → critique → implement →
             │                 │                  verify → prove → deploy        
             ▼                 ▼                  → release review
        data/agent.sqlite3  (ideas, notes, tasks, events, improvements, quality scores)
             │
   Codex CLI (research + web search)   Claude Code (critic, reviewer)      
   Google News RSS                     Telegram Bot API          GitHub (origin)     
```

- **Worker** (`src/income_agent/runtime.py`): a SQLite work queue with leases, dedupe
  keys and bounded retries. Exactly one idea is in research at a time. Model calls are
  counted per UTC day (no cap by default).
- **Dashboard** (`src/income_agent/dashboard.py`, `static/`): a buildless, token-protected
  web page with narrow controls. Untrusted text is rendered with `textContent` only.
- **Supervisor** (`selfimprove/loop.py`): keeps the worker and dashboard running and runs
  the self-improvement cycles in git worktrees.
- **Protected core** (`selfimprove/`, `scripts/`, `agent`, `improver`, `Makefile`,
  `AGENTS.md`, `.gitignore`, `.git*`): the loop and the checks that cycles are judged by.
  Cycles cannot change these files, nor the model settings. They can change `src/`, `tests/`,
  `docs/`, `config/agent.toml` and `README.md`, so expect automated commits to those.

### Project map

| Path | Purpose |
| --- | --- |
| `src/income_agent/runtime.py` | Scheduler and executors: discover, research stage, summarise, digest |
| `src/income_agent/research.py` | Research stages, prompts, JSON parsing, report rendering |
| `src/income_agent/metrics.py` | Deterministic key numbers (yields, break-evens, track record) |
| `src/income_agent/llm.py` | Codex CLI adapter, timeouts, web-search fallback |
| `src/income_agent/sources.py` | Bounded https-only RSS/news reads with public-IP checks |
| `src/income_agent/state.py` | SQLite schema, queue, leases, events, usage counting |
| `src/income_agent/notify.py` | Telegram messages and the daily digest |
| `src/income_agent/dashboard.py`, `static/` | Dashboard server and page |
| `src/income_agent/cli.py`, `settings.py` | Commands and configuration validation |
| `selfimprove/loop.py`, `prompts/` | Supervisor and the agents' instructions |
| `selfimprove/guard.py` | Protected rules: allowed paths, backend, integrity checks |
| `selfimprove/cases.py`, `fullbench.py` | Invented products with known answers; runs the whole agent on them |
| `selfimprove/gate.py` | The ship decision: paired statistics, trap and prompt-growth limits |
| `selfimprove/outcomes.py` | What prices and payouts did after each verdict (30 to 365 days) |
| `selfimprove/scorecard.py` | Completeness score of live reports (monitoring only) |
| `selfimprove/launcher.py` | Protected launcher: self-update and automatic revert |
| `config/agent.toml` | Investor profile, runtime limits, discovery, notifications |
| `docs/` | Metrics, self-improvement method, one file per agent version |
| `tests/`, `selfimprove/test_*.py` | Offline tests (fake model, feeds and runner) |

## Requirements

| Dependency | Needed for | Notes |
| --- | --- | --- |
| Python 3.12+ | everything | Standard library only. macOS's built-in `python3` is 3.9: install a newer one (e.g. `brew install python`) so `python3` resolves to it |
| [Codex CLI](https://github.com/openai/codex) | research, planning, implementing | Must be on `PATH`; uses its default model |
| OpenAI API key | Codex calls | Required (a ChatGPT sign-in is not used). Read from `OPENAI_API_KEY`; a Keychain copy works only through `scripts/with-keychain.sh` |
| git | self-improvement | Worktrees, tags, revert |
| [Claude Code](https://claude.com/claude-code) | independent critic, reviewer and judge (optional) | Without it, Codex stands in and reports say so |
| Git remote `origin` | self-improvement (optional) | Every deploy and rollback is pushed to it; without a remote, pushing is skipped |
| Telegram bot | notifications (optional) | See [Telegram](#telegram) |
| Node.js | `make check` only | JavaScript syntax check |

Developed and run on macOS. Linux works if secrets come from environment variables
instead of the Keychain.

## Installation

The self-improvement loop pushes every deploy to `origin`. After cloning, point `origin`
at a fork or repository you own (or remove it), so pushes do not fail.

```sh
git clone https://github.com/axels2025/income-research-agent.git income-desk && cd income-desk
git remote set-url origin <your fork>   # or: git remote remove origin

# 1. Codex CLI (any one of these)
brew install --cask codex           # or: npm install -g @openai/codex

# 2. OpenAI API key (required; Income Desk runs Codex with the key only, never a
#    ChatGPT sign-in). Either in your shell profile...
echo 'export OPENAI_API_KEY=sk-...' >> ~/.zshrc && source ~/.zshrc
#    ...or in the macOS Keychain (prompted, so it stays out of shell history). The key is
#    then only available to commands started through scripts/with-keychain.sh.
security add-generic-password -a "$USER" -s OPENAI_API_KEY -w

# 3. Optional: Claude Code for the independent reviewer (run `claude` once to sign in)
# 4. Optional: Telegram, see below

# 5. Check the setup (no model call) and run the tests
./agent doctor                      # Keychain users: ./scripts/with-keychain.sh doctor
make test
```

There is nothing to build. `./agent` and `./improver` set `PYTHONPATH` themselves. `./agent`
uses `.venv/bin/python` if a `.venv/` exists; `./improver` always uses `python3` from `PATH`.

**On a new installation**, also add private test families, so that improvement cycles are
judged on cases they cannot read: `~/Library/Application Support/IncomeDeskEval/private_cases.py`
with a `FAMILIES` dict like the one in `selfimprove/cases.py` (another folder:
`INCOME_EVAL_PRIVATE_DIR`). Without it only the public families are used.

### First run

1. The first worker tick adds the low-risk baseline idea and queues a discovery run.
2. The dashboard creates `data/.dashboard-token` and asks for it once per browser tab.
3. The baseline is researched first (about 20-30 minutes), then the best-scored ideas.
4. The first improvement cycle starts after the first idea is complete.

## Running

**Production** (worker, dashboard and self-improvement together):

```sh
AGENT_ENTRY=improver ./scripts/with-keychain.sh >> data/improver.stdout 2>&1 &
echo $! > data/improver.pid          # the launcher's pid
```

`scripts/with-keychain.sh` copies `OPENAI_API_KEY` from the Keychain into the environment
when it is not already set (its "TELEGRAM_... not found in Keychain" warnings are
harmless: Telegram reads its own Keychain entries). Plain `./improver` works only if
`OPENAI_API_KEY` is in its environment, e.g. started from an interactive zsh that loaded
`~/.zshrc`; under launchd, cron or another shell it is missing. Without the key the
supervisor still runs the worker and dashboard but logs "improvement cycles disabled"
in `data/improver.stdout`, and research tasks are blocked.

**Stop**: `kill $(cat data/improver.pid)` (or `pkill -f selfimprove.launcher`). The
dashboard stops at once; the worker gets up to 2 minutes to finish its step. An
interrupted improvement cycle resumes from its last finished step on the next start.
**Status**: the dashboard, `./agent status`, or `tail -f data/improver.stdout`.

**Research only**, without self-improvement:

```sh
./agent worker          # research queue (add --once for a single tick)
./agent dashboard       # http://127.0.0.1:8767
```

Open **http://127.0.0.1:8767**. The page asks for a token once per browser tab: paste the
contents of `data/.dashboard-token` (created on first start). To serve beyond localhost,
run `./agent dashboard --host <address>` with `INCOME_DASHBOARD_TOKEN` set (32+
characters) behind an HTTPS reverse proxy; the server itself speaks plain HTTP.

### Dashboard

- **Researching now**: the current idea's stages, with live task state, retries and
  deferrals.
- **Ideas**: everything found, low-risk baseline first, then researched ideas by verdict
  and risk, then the waiting list. Filters: all, waiting, researched, dismissed.
- **Executive summary**: verdict, income figures, computed key numbers, worst case,
  steps, sources, the notes of every stage and a Markdown download.
- **Controls**: Discover new ideas (shows requested/running/last result), Pause/Resume,
  Research next, Dismiss, Add your own idea, Retry.
- **Improvements**: every agent version with a one-line headline linking to its details,
  measured result, release review, and cycles that did not ship.

## Configuration

Everything non-secret is in `config/agent.toml`:

| Section | What to set |
| --- | --- |
| `[profile]` | Jurisdiction (tax research), currency, risk tolerance, goal, capital, constraints, marginal tax rate. Defaults to Australia, AUD and conservative risk. Plain text constraints appear in every prompt. Mark a business checklist with `{ owner_work = "..." }` to include it in discovery and research unless the idea is clearly passive. Optional `owned_assets = []` lists confirmed assets as short strings. Empty means unknown. Avoid sensitive details. Queue previously capped ideas manually after confirmation. |
| `[runtime]` | `backend = "codex"`, `model` and `reasoning_effort` (empty = the Codex CLI's built-in default, which can change with an update; only the owner changes these), web search, worker interval, `discovery_hours` (8 = 3× a day), `max_model_calls_per_day` (0 = no cap), retries, lease, model and discovery timeouts. |
| `[discovery]` | Themes, seed ideas, news queries, extra RSS feeds, `baseline_ideas` (always researched first and shown on top). |
| `[notify]` | `per_idea`, `per_idea_verdicts` (default `["pursue", "pilot"]`), `daily_digest`, `daily_digest_hour`. |

Environment variables:

| Variable | Purpose |
| --- | --- |
| `OPENAI_API_KEY` | Codex authentication (passed to Codex as `CODEX_API_KEY`) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Override the Keychain Telegram settings |
| `TELEGRAM_KEYCHAIN_SERVICE` | Keychain service holding `bot_token`/`chat_id` (default `income-desk.telegram`) |
| `INCOME_DASHBOARD_TOKEN` | Dashboard token when serving beyond localhost |
| `CODEX_MODEL`, `IMPROVER_EFFORT` | Model (default: Codex's own default) and reasoning effort (default `high`) of the self-improvement agents |
| `IMPROVER_BENCH_PARALLEL` | Test cases run at the same time (default 6) |
| `IMPROVER_MAX_CYCLES_PER_DAY`, `IMPROVER_MIN_MINUTES`, `IMPROVER_REVIEW_TIMEOUT_HOURS` | Cycle limits (defaults 3, 60, 8); `IMPROVER_MAX_CYCLES_PER_DAY=0` turns self-improvement off |

An optional top-level `dashboard_url = "..."` in `config/agent.toml` sets the link used in
Telegram messages (default `http://127.0.0.1:8767/`).

## Telegram

You get a message when an idea's summary is ready with a verdict in
`per_idea_verdicts` (PURSUE and PILOT by default), a **daily digest** each morning (ideas
researched, with AVOID ones only counted; new ideas; agent versions; anything needing
attention), a **weekly self-improvement summary** on Monday mornings, and supervisor
messages for deploys, rollbacks and escalations.

Setup, once:

1. In Telegram, message @BotFather, send `/newbot` and follow the prompts.
2. Store the token (you are prompted to paste it):
   `security add-generic-password -U -s income-desk.telegram -a bot_token -T /usr/bin/security -w`
3. Open your bot in Telegram and press **Start**.
4. Run `./agent telegram-setup`: it finds your chat, saves the chat id and sends a test.

`./agent digest` previews today's digest; `./agent digest --send` sends it. Set
`TELEGRAM_KEYCHAIN_SERVICE` to keep the bot under another Keychain service.

## Self-improvement

`./improver` runs at most **3 cycles per UTC day, at least an hour apart**, each after a
newly finished research run, or after 8 hours without one. No new cycle starts while a deployed version awaits its
release review, so the daily maximum is a ceiling rather than a typical count:

1. **Evaluate and plan** (Codex): study what the agent measurably gets wrong, the latest
   research run, the health check and the results of earlier cycles; research better methods; plan one improvement.
2. **Critique** (Claude, a different model family): independent research and APPROVE,
   REVISE or REJECT.
3. **Implement** (Codex, in a git worktree): code, tests, version bump, headline.
4. **Verify**: only allowed paths changed; integrity checks; `make test` and `make check`.
   A failed verification gets one fix attempt.
5. **Prove it**: old and new version research the same invented products with known answers.
   The change ships only if it is better by more than chance, twice, without recommending
   a trap or bloating the prompts. Otherwise the old version stays. Dashboard, docs and
   notification changes need passing tests only.
6. **Deploy**: commit, tag `vX.Y.0`, push, restart, 3-minute smoke test (rollback if the
   worker or dashboard fails).
7. **Release review** (Claude): KEEP or ROLLBACK (git revert, push, restart). It runs after
   the first idea fully researched on the new version, or earlier after 3+ crashes or any
   failed or blocked task, or after 8 hours. A review without a clear decision keeps the
   version.

**Health check and repair.** A newer task of the same kind that completes after a
failure or block moves that earlier task to the informational section of the health
report. Research and summary tasks must also match the idea. Codex timeout events
include elapsed seconds, the deadline and up to 300 characters of scrubbed output.

Before every cycle the supervisor checks the last cycle,
failed or stuck research tasks, the worker heartbeat and crashes. A new problem starts a
repair cycle once 15 minutes have passed since the last cycle started and no cycle or
release review is in progress. The planner names the root cause (`DIAGNOSIS:` AGENT,
IMPLEMENTER, TRANSIENT, NONE or SUPERVISOR). Only faults in the protected core go to you,
through Telegram and the dashboard ("Needs your attention"). Usage limits and timeouts
pause a cycle and resume it 30 minutes later.

**The loop cannot change itself.** Everything in `selfimprove/` is protected; a planner that
finds a fault there reports it to you. After you change it, restart `./improver`.

**Safeguards** (method, limits and sources:
[docs/self-improvement-practices.md](docs/self-improvement-practices.md)):

- **Integrity**: deleted or skipped tests, removed tests or 3+ assertions, weakened evidence
  rules, agent code that refers to the quality check, changed model settings, or more than
  800 changed lines outside `docs/` reject a cycle.
- **Fresh and private cases**: the numbers change in every test, and some case families are
  stored where the building agents cannot read them.
- **No slow decline**: repairs and simplifications are compared with the last version that
  proved itself, not merely the previous one.
- **Independent critic**: Claude critiques and reviews; Codex builds. Without Claude, Codex
  stands in and every such output is marked.
- **Memory**: every attempt is listed with its measured result for the next planner. After two
  unproven cycles in a row, the next one removes prompt text instead of adding it.
- **Outcomes**: prices and payouts 30 to 365 days after each verdict are compared with cash.
- **Human oversight**: weekly Telegram summary of what shipped and what was not proven.

Cycle artefacts are in `data/cycles/NNNN/` (plan, critique, implementation, quality check,
review); every shipped version is documented in `docs/improvements/vX.Y.0.md`.

## Commands

| Command | Purpose |
| --- | --- |
| `./improver` | Production: launcher, supervisor, worker, dashboard, self-improvement |
| `./agent worker [--once]` | Research queue |
| `./agent dashboard [--port N] [--host ADDR]` | Dashboard (default 127.0.0.1:8767) |
| `./agent status` | Current idea, list and limits as JSON |
| `./agent add "idea"` | Queue your own idea to be researched next |
| `./agent discover` | Request a discovery run |
| `./agent pause` / `resume` | Stop or start new task claims |
| `./agent retry TASK_ID` | Retry a blocked or failed task |
| `./agent report IDEA_ID` | Print an idea's Markdown report |
| `./agent doctor` | Check the configuration without a model call |
| `./agent telegram-setup` | Connect your Telegram bot and send a test message |
| `./agent digest [--send]` | Preview or send the daily digest |

## Data and logs

All runtime data is in `data/` (not in git):

| Path | Contents |
| --- | --- |
| `agent.sqlite3` | Ideas, notes, tasks, events, improvements, quality scores |
| `reports/` | Markdown executive summaries |
| `cycles/NNNN/` | Self-improvement cycle artefacts |
| `eval/` | Results of the quality check on the public case families |
| `improver.stdout` | Launcher and supervisor log |
| `worker.log`, `dashboard.log` | Child process logs |

## Costs

Every model call is billed to your OpenAI account (Codex) or Claude plan. Roughly:

- **Research**: 7 calls per idea, plus discovery 3 times a day and retries. At 20-30
  minutes per idea, a full day of research is up to about 50 ideas, so a few hundred
  calls while the backlog lasts. Cap it with `max_model_calls_per_day`.
- **Self-improvement**: per cycle about 3-4 Codex calls and 2 Claude calls, plus the quality
  check: about 85 research calls when a change fails early, up to about 350 when it passes
  every step. These are not counted by `max_model_calls_per_day`; limit them with
  `IMPROVER_MAX_CYCLES_PER_DAY`.

## Updating, manual changes and rollback

The repository changes itself: cycles commit, tag and push on `main`.

- Make manual changes or `git pull` while the supervisor is stopped, or commit straight
  away; a dirty working tree makes cycles fail. If `main` moves during a cycle, the cycle
  rebases and re-runs the tests before deploying.
- Roll back a version by hand: `git revert <commit of vX.Y.0>`, then restart.
- **Research without self-improvement**: run `./agent worker` and `./agent dashboard`
  (no supervisor, so no automatic restarts after a crash), or keep `./improver` and set
  `IMPROVER_MAX_CYCLES_PER_DAY=0`.

## Security

- Secrets come only from the environment or the Keychain. Codex receives the key as
  `CODEX_API_KEY` with other key-like variables stripped, and keys never appear in
  prompts, logs or git.
- Agents: Codex plans read-only and implements with write access to its own worktree
  only; Claude judges with read-only tools. Protected files cannot be changed by cycles.
- Web pages are untrusted input to the model (prompt injection); prompts tell the model
  to treat them as data, and the dashboard renders text with `textContent` only.
- Never expose the dashboard without HTTPS and a strong `INCOME_DASHBOARD_TOKEN`.
- Self-made changes are pushed automatically to `origin`. They contain code and docs only;
  research data, reports and logs stay in `data/`, which is never committed.

## Uninstall or reset

Stop the launcher, then delete `data/` (database, reports, cycles, token, evaluation
files) and `.worktrees/`, run `git worktree prune`, and remove the Keychain entries
(`OPENAI_API_KEY`; `income-desk.telegram` with `bot_token` and `chat_id`).

## Licence

No licence has been chosen yet, so default copyright applies: you may read and fork the
code on GitHub, but not reuse it elsewhere without permission.

## Development

```sh
make test     # all tests, offline: no network, credentials or model calls
make check    # compile all Python, JavaScript syntax check
```

Rules for contributors, human or agent, are in [AGENTS.md](AGENTS.md): standard library
only, secrets only from the environment or Keychain, one idea in research at a time,
tests must not need the network, and `./agent worker --once` is live, billable work.

## Troubleshooting

- **`make check` cannot find Node.js**. The supervisor may inherit a different `PATH`
  from your terminal. Include the Node binary directory in its persistent launch
  environment, restart it and verify `make check` there before paid work starts.
- **Nothing is researched**: check the dashboard's Pause button and `./agent status`;
  `./agent doctor` reports a missing Codex CLI or API key.
- **"Port 8767 is already served by another Income Desk dashboard"**: an old dashboard
  is still running; it hands over once that one stops. Find it with
  `lsof -nP -iTCP:8767 -sTCP:LISTEN`.
- **"Needs your attention" on the dashboard**: a repair could not fix a problem, or it is
  in the protected core; the cycle folder named in the message has the proposed fix.
- **No Telegram messages**: run `./agent telegram-setup`; check the per-idea verdict
  filter, since AVOID ideas only appear in the daily digest.
- **Cycles fail with "uncommitted changes"**: the supervisor needs a clean working tree.
  Such a cycle counts as failed; its repair fails the same way and is escalated, and
  rollbacks are refused too. Commit or stash manual edits straight away.
- **"improvement cycles disabled"** in `data/improver.stdout`: `OPENAI_API_KEY` was not
  in the supervisor's environment; start it through `scripts/with-keychain.sh`.
