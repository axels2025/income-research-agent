# Repository guidelines

Income Desk researches monthly/quarterly income ideas with the Codex CLI and
shows them on a local dashboard.

- Runtime: Python 3.12+, standard library only. Keep the dashboard buildless; render
  untrusted text with `textContent`, never `innerHTML`.
- Secrets only from environment/Keychain (`OPENAI_API_KEY`); Codex receives it as
  `CODEX_API_KEY`. Never put secrets in config, prompts,
  logs, task records or Git.
- One idea in research at a time (`Worker.select_next`). Preserve task dedupe keys,
  leases, bounded retries and model-call counting (failures count). The daily cap
  `max_model_calls_per_day` is off (0) by the owner's decision; 0 means unlimited.
- Discovery is open-minded (owner's decision): themes, seed ideas and queries are starting
  points, not limits. Self-improvement cycles may and should regularly improve how ideas are
  found and selected (prompts, sources, queries/feeds, themes, dedupe, ranking); about one
  improvement cycle in three focuses on discovery (`loop.choose_focus`).
- The agent reads public https sources and calls the model. It must not place trades,
  connect broker accounts or spend money. Reports are research, not advice; prompts
  must keep demanding evidence, realistic net figures and worst cases.
- Self-improvement cycles may edit the agent, its tests, docs and config, but nothing in
  `selfimprove/`, `scripts/`, `agent`, `improver`, `Makefile`, this file, or the model settings.
- A change to how ideas are found or analysed ships only when `selfimprove/gate.py` proves it
  better on known-answer cases; "not proven" keeps the old version. Never tune the agent to
  the cases or copy the private ones into the repository (docs/self-improvement-practices.md).
- Tests (`make test`) must not need network or credentials; inject fake backends/fetchers.
  `./agent worker --once` performs live, billable work — not a test.
