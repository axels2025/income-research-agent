"""PROTECTED: decides whether a change is a proven improvement.

The old rule was "not much worse than the last version", which let 45 of 45 candidates
through and allowed slow decline. The rule here is the opposite: a change ships only when
paired results on fresh known-answer cases show it helped; otherwise the old version stays.

- Unit = one case, run by both versions on identical inputs (removes case difficulty).
- Test = exact sign-flip permutation test on the paired score differences (the graded
  form of the sign/McNemar test in SAGE, arXiv 2609.36043). No normality assumption.
- Three routes: 'improve' must beat the old version; 'simplify' must shrink the prompts by
  SHRINK and be no worse than MARGIN; 'repair' must not be clearly worse.
- No route may add critical failures (recommending a product that is a trap).
- Extra prompt text must be paid for by measured gain (after RRSI, arXiv 2609.24972).
"""

from itertools import product
import random
from statistics import median

ALPHA = 0.10          # one-sided; about one in ten useless changes would still pass a single test
ALPHA_CONFIRMED = 0.05  # after the confirming batch, over all results
MIN_GAIN = 0.02       # ignore gains too small to matter even if consistent
MARGIN = 0.05         # "no worse than" for simplifications and repairs
SHRINK = 0.05         # a simplification removes at least this share of prompt text
GROWTH_FREE = 0.02    # prompt growth tolerated without extra gain
GROWTH_PER_GAIN = 1.0  # +0.05 score may buy up to +5% more prompt text on top


def sign_flip_p(diffs):
    """P(mean at least this high | each paired difference equally likely + or -)."""
    diffs = [d for d in diffs if abs(d) > 1e-9]
    if not diffs or sum(diffs) <= 0:
        return 1.0
    target = sum(diffs) - 1e-9
    if len(diffs) <= 16:
        hits = sum(sum(s * d for s, d in zip(signs, diffs)) >= target for signs in product((1, -1), repeat=len(diffs)))
        return hits / 2 ** len(diffs)
    r = random.Random(0)
    n = 20000
    hits = sum(sum(d if r.random() < 0.5 else -d for d in diffs) >= target for _ in range(n))
    return (hits + 1) / (n + 1)


def summary(records):
    n = len(records) or 1
    good = [r for r in records.values()]
    return {'n': len(records), 'score': round(sum(r['score'] for r in good) / n, 4),
            'critical': sum(r.get('critical', 0) for r in good), 'calls': sum(r['calls'] for r in good),
            'prompt_chars': median(r['prompt_chars'] for r in good) if good else 0}  # median: ignores a retried call


def futile(base, cand):
    """After the first half: stop early when the candidate is not even ahead (never accepts early)."""
    ids = sorted(set(base) & set(cand))
    return sum(cand[i]['score'] - base[i]['score'] for i in ids) <= 0


def decide(base, cand, route='improve'):
    ids = sorted(set(base) & set(cand))
    b, c = summary({i: base[i] for i in ids}), summary({i: cand[i] for i in ids})
    diffs = [cand[i]['score'] - base[i]['score'] for i in ids]
    gain = round(sum(diffs) / len(diffs), 4) if diffs else 0.0
    growth = c['prompt_chars'] / b['prompt_chars'] - 1 if b['prompt_chars'] else 0.0
    p_better = sign_flip_p(diffs)
    p_not_worse = sign_flip_p([d + MARGIN for d in diffs])
    reasons = []
    if not ids:
        reasons.append('no paired cases')
    if c['critical'] > b['critical']:
        reasons.append(f'more critical failures ({b["critical"]} → {c["critical"]}): it recommended a trap')
    if route == 'improve':
        if gain < MIN_GAIN:
            reasons.append(f'gain {gain:+.3f} is below the minimum {MIN_GAIN}')
        if p_better > ALPHA:
            reasons.append(f'not distinguishable from noise (p={p_better:.3f}, needs ≤ {ALPHA})')
        allowed = GROWTH_FREE + GROWTH_PER_GAIN * max(gain, 0)
        if growth > allowed:
            reasons.append(f'prompts grew {growth:+.1%}, more than the gain justifies ({allowed:.1%})')
    elif route == 'simplify':
        if growth > -SHRINK:
            reasons.append(f'prompts changed {growth:+.1%}; a simplification must remove at least {SHRINK:.0%}')
        if p_not_worse > ALPHA:
            reasons.append(f'cannot rule out a loss of {MARGIN} (p={p_not_worse:.3f}, needs ≤ {ALPHA})')
    elif gain < -MARGIN:
        reasons.append(f'the repair lowers the score by {-gain:.3f}')
    return {'accept': not reasons, 'route': route, 'gain': gain, 'p_better': round(p_better, 4),
            'p_not_worse': round(p_not_worse, 4), 'growth': round(growth, 4), 'wins': sum(d > 1e-9 for d in diffs),
            'losses': sum(d < -1e-9 for d in diffs), 'ties': sum(abs(d) <= 1e-9 for d in diffs), 'base': b, 'cand': c,
            'reasons': reasons}


def headline(d):
    return (f'{d["cand"]["n"]} known-answer cases: {d["base"]["score"]:.3f} → {d["cand"]["score"]:.3f} '
            f'({d["wins"]} better, {d["losses"]} worse, {d["ties"]} equal; p={d["p_better"]:.3f}; prompts '
            f'{d["growth"]:+.1%})')


def markdown(base, cand, decision, hidden=()):
    """Result table. Private families are shown by score only, never by name or failed check."""
    kinds = {r['kind'] for r in cand.values()}
    out = ['# Quality check (known-answer cases: ' + ', '.join(sorted(kinds)) + ')', headline(decision),
           '**' + ('PROVEN: ships' if decision['accept'] else 'NOT PROVEN: old version stays') + '**'
           + ''.join(f'\n- {r}' for r in decision['reasons']),
           '| Case | Old | New | Still failing in the new version |\n|---|---|---|---|']
    rows = []
    for n, i in enumerate(sorted(set(base) & set(cand)), 1):
        private = cand[i]['family'] in hidden
        rows.append(f'| {"private " + str(n) if private else i} | {base[i]["score"]:.2f} | {cand[i]["score"]:.2f} | '
                    f'{"(not shown)" if private else "; ".join(cand[i]["failed"])[:300]} |')
    return '\n\n'.join(out) + '\n' + '\n'.join(rows)
