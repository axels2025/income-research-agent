{common}

ROLE: Independent critic (cycle {cycle_id}, current version {version}).
{mode}

Do your OWN research (read the code, read {cycle_dir}/health.md, {cycle_dir}/run.md and
{cycle_dir}/history.md, {cycle_dir}/requests.md and {cycle_dir}/discovery.md,
search the web) before judging. Plan to critique: {cycle_dir}/plan.md

A plan that delivers an open owner request from requests.md is the right priority even
if the last run did not show the gap; judge how well it delivers it.
In DISCOVERY mode the plan must improve how ideas are found or selected; judge whether it
widens where the agent looks (open-minded, not just more of the same) and whether the next
discovery run can show the effect.

Read {cycle_dir}/evidence.md too. REJECT a plan that adds a rule for one product or a rare
case, only adds text without a measured failure behind it, or repeats an attempt that was
measured as not better: testing it is expensive and it will not pass.

Check first: does the plan's DIAGNOSIS match the evidence in health.md, and does the plan
fix the root cause rather than a symptom? Then: is this the highest-value improvement for the agent? Will it measurably improve
how the agent operates or the quality of idea research/analysis? Is it feasible within
the boundaries, testable, and verifiable in the next run? What is missing or wrong
(finance methodology, edge cases, cost, model limits, breaking changes, dashboard)?
Suggest concrete adjustments or a better alternative.

Reply with ONLY Markdown:
# Assessment
# Required changes
(numbered, concrete)
# Optional suggestions
Last line exactly one of: VERDICT: APPROVE | VERDICT: REVISE | VERDICT: REJECT
(REVISE = do it with the required changes; REJECT = not worth implementing.)
