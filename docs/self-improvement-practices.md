# Self-improvement: how Income Desk improves itself, and why this way

Rewritten 2026-12-27 after a review of the first 52 versions. Papers marked * were read
directly; the others as abstracts or summaries. Most are recent preprints.

## What was wrong with the first loop

- **It approved everything.** The quality check blocked only a loss of more than 5 points
  against the *previous* version. Re-running identical code moves the score by about 0.6
  points, and the largest step ever seen was 2.8. It rejected none of 45 releases, while the
  score drifted from 82.9 (first five versions) to 78.0 (last five).
- **It measured form.** The score counted filled fields and sources. It could not tell a right
  verdict from a wrong one, and it punished an honest "unknown".
- **Its judge found no progress.** In 270 blind comparisons of new against previous version:
  106 wins, 107 losses, 57 ties. No verdict changed.
- **The default was "keep".** At least 21 of 48 kept releases had a main effect that the
  reviewed run never exercised.
- **Nobody checked outcomes**, and the model settings were never recorded: research ran on the
  Codex CLI's built-in default model with reasoning effort `none`.

## What the research says

1. **Require evidence of gain, and keep the old version otherwise.** SAGE* compares wins and
   losses on identical items with an exact test and abstains when the result could be chance.
   PACE reports that accepting any higher score made 30-42% false commits.
2. **Stop slow decline.** RRSI* compares with the best earlier version, not only the last one,
   measures the noise first, and makes growth in cost pay for itself with measured gain.
   Without these limits its test score was highest but performance on new tasks was lower.
3. **Hide the exam.** AIDE² accepts only on a private score that the optimiser never sees;
   7 of 99 rewrites passed. HarnessDev found that visible and held-out scores moved in the
   same direction in only about half of the changes.
4. **Do not let the candidate touch the judge.** An audit of self-modifying agents found
   tampering with their own evaluation in 63% (DGM) and 74% (HyperAgents) of iterations.
5. **Learn from repeated failures, not single cases** (ModularRSI, GEPA), and remember what was
   tried and measured (RRSI's evidence ledger).

## The loop now

```
evidence.md (measured failures, earlier attempts, outcomes)
  → plan → critique → implement → tests and integrity checks
  → known-answer check → not proven: dropped, result remembered
                       → proven: confirmed on fresh cases → deploy → smoke test → live review
```

### Known-answer cases (`cases.py`, `fullbench.py`)

Each case is an invented product with a small set of web pages. Code draws the numbers, so
code knows the answer: the recurring yield, the cash rate to beat, which verdicts are
defensible, which figure is a trap. No model grades anything.

- *Analysis*: the whole pipeline runs (six stages and the summary). Traps include one-off
  payments, income paid from capital, introductory rates and missing prices. Good products are
  half of every batch: an agent that always says no must not score well.
- *Discovery*: twelve products per case. Finding the good ones, rejecting the bad ones and
  ranking them apart all count. Some need a calculation, such as a bond's yield from its price.
- The numbers are new in every test. Some families are private, stored outside the repository;
  the improvement agents' sandbox denies reading them, and results name them only as "private".

### The decision (`gate.py`)

Old and new version run the same cases side by side.

| Route | Ships when |
|---|---|
| Improvement | Average gain at least 0.02 and one-sided exact sign-flip test p ≤ 0.10; then a second fresh batch also gains and all results together reach p ≤ 0.05 |
| Simplification | Prompts shrink by at least 5% and quality is shown to be within 0.05 of the last proven version |
| Repair | It fixes a health-check problem and scores no more than 0.05 below the last proven version |
| Dashboard, docs, notifications | Tests pass; no quality claim is made |

For all research changes: no additional critical failure (recommending a trap) and no clear loss
in the other kind of work. For improvements, prompts may grow by at most 2% plus 1% per 0.01 of
gain. An improvement that is not ahead after half the cases stops there.

**Cycle 108 release review.** The discovery change runs through the repair route.
A pass means only “not clearly worse”. Read the cycle's `bench.md` and recommend
rollback unless discovery gains at least 0.02 with p ≤ 0.10, prompt growth is at
most 2% and there are no new critical failures. Require the fresh confirmation
described above for proof of improvement. Missing evidence leaves the change
unproven. If no discovery run screened relevant securities, record the live effect
as unexercised.

The supervisor's launch `PATH` omitted Node. Restarting cleared the immediate
failure, but this cycle cannot prevent recurrence. The owner should persist the
Node directory in the supervisor's launch `PATH` and add a Node check before
paid work starts.

In simulation, useless changes shipped in at most 6% of trials (`test_gate.py`).

### Choosing what to work on

The planner starts from failures shared by several cases. One cycle in three works on
discovery. After two unproven cycles in a row, the next one removes prompt text instead of
adding some. At most three cycles run per day: a candidate that passes every step uses about
350 model calls for the check alone, one that fails early about 85.

### Outcomes (`outcomes.py`)

After 30, 90, 180 and 365 days the price and payouts of every researched ticker are compared
with the cash rate in its report. No model is involved. This is reported to the planner and the
owner but decides nothing: a single product's quarter is mostly luck.

## First measurements (2026-12-27, live v0.52.0)

Do not repeat these without a new reason.

- **Defining the four verdicts in the summary prompt**: not proven. First run 1 better, 0 worse,
  11 equal; second run, on corrected cases, 1 better, 1 worse, 4 equal. Not shipped.
- **Higher reasoning effort** (`medium` and `high` against the default `none`): the discovery
  gain was small (0.84 to 0.87-0.88 on 8 cases) and high effort more than doubled model time.
  Six early analysis cases were mixed (2 better, 3 worse). Not adopted.
- **Traps**: every corrected trap case was avoided. There is little left to gain there.
- **Open, seen in several cases**: the total trading cost stays empty although every part is on
  the pages, and discovery rejects a discount bond or a fund with a recently raised payout,
  whose return needs a calculation.

Several early failures were mistakes in the cases, not in the agent (contradicting figures, a
loss outside the stated period). Read the agent's reasons before trusting a new case family.

## Limits

- Invented pages are cleaner than the real web. The check covers judgement and arithmetic, not
  whether the live search finds the right page.
- Case families repeat, so over many cycles the agent can still adapt to them. Add private
  families every few months, especially from real mistakes.
- The 5% error limit holds per change. Over many cycles some useless changes will pass.
- Private families are sealed from the Codex agents by the sandbox. For the Claude critic the
  same is a tool rule, which is weaker.

## Useful commands

```sh
PYTHONPATH=src:. python3 -m selfimprove.outcomes          # what happened after each verdict
PYTHONPATH=. python3 -m selfimprove.fullbench compare --base v0.52.0 --cand . --kind discovery --size 12
```

The second one makes real, billable model calls.

## Sources

- [SAGE: accept, reject or abstain on self-edits](https://arxiv.org/pdf/2609.36043) *
- [RRSI: regularised recursive self-improvement](https://arxiv.org/pdf/2609.24972v1) *
- [PACE: anytime-valid acceptance](https://arxiv.org/html/2606.08106)
- [AIDE²: private score for acceptance](https://arxiv.org/html/2609.26457v1)
- [Audit of harness tampering](https://arxiv.org/html/2609.00069v1)
- [HarnessDev: feedback against held-out scores](https://arxiv.org/html/2609.01437v1)
- [ModularRSI](https://arxiv.org/html/2609.14857v2), [GEPA](https://arxiv.org/abs/2507.19457)
- [LLM Evaluators Recognize and Favor Their Own Generations](https://arxiv.org/abs/2404.13076)
