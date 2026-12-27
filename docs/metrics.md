# Computed key numbers (`src/income_agent/metrics.py`)

For marginal cash tiers the effective annual percentage is the sum of each
band's dollars times its annual percentage, divided by example capital.
Each band runs from the previous upper limit (initially zero) to its
`up_to`, clipped to capital. Equal halves at 5.75% and 5.25% earn 5.50%.
Every band requires `up_to`. Only the final band may use explicit JSON
`null` for an unlimited balance. Invalid or incomplete schedules suppress comparisons. Without tiers the
calculator retains the quoted rate and flags detected balance restrictions.

## Private interest savings

`benefit_tax_treatment` defaults to `taxable`. Only the figures stage can supply
`avoided_private_cost` with an HTTPS source (prefer the tax authority), an
as_of date and a short note explaining why the interest is private and
non-deductible. A foreign security's local tax exemption does not qualify.
The calculator requires gross_cash_yield_pct, zero payments per year, no
price, per-unit income or franking, and no short option. Unsupported claims
trigger a warning and ordinary taxation.

The annual benefit equals interest saved less annual cost drag. Only cash
benchmark income takes the marginal tax haircut. Stress gaps hold that cash
rate constant. Price break-evens, price grids and franking thresholds do
not apply. Monthly savings represent an annual average, not a payout.

## Ordinary income

For Australian profiles with a stated marginal fraction 0 ≤ m < 1, positive gross
yield y and after-tax cash benchmark b, the required usable franked fraction is
`max(0, ((b + c) / (y * (1 - m)) - 1) * (1 - t) / t)`. Here c is round-trip
cost divided by holding years, using the calculator defaults (zero cost, one year)
when omitted. A missing, zero or invalid company rate t outside (0, 1) triggers
a warning instead of a guessed rate. Above 100% the target is impossible.
Headroom subtracts the unrounded requirement from the supplied positive franked
share in percentage points. Unknown shares still earn zero credit in calculated
income. This ordinary-income scenario assumes full eligibility and usable credits.
It establishes neither actual fund tax components nor compensation for capital risk.

The executive-summary model call also returns `metrics_inputs`: numbers copied from the
research notes (null when unknown). The agent then computes the figures below
deterministically, with no extra model call, and shows them as **Key numbers (computed)**
in the Markdown report and on the dashboard. The figures are research, not advice.

## Units

- Every `*_pct` input is in percentage points: `5.5` means 5.5 %. Values are never
  rescaled. A yield or rate between 0 and 0.2 raises a "looks like a fraction" warning.
  Costs are exempt from this check, because 0.05–0.2 % is a normal round trip.
- Per-unit amounts (`price`, `income_per_unit_*`) are in currency units (dollars, not
  cents). Strings in cents (`"8.16c"`) are rejected.
- Profile tax rates are fractions (`marginal_tax_rate = 0.32`).

## Inputs

| Input | Meaning |
|---|---|
| `price` | Unit price |
| `capital` | Example capital (default 100,000) |
| `income_per_unit_trailing_12m` | Cash paid per unit over the last 12 months |
| `income_per_unit_run_rate_annual` | Current payout rate per unit, annualised |
| `payments_per_year` | Payments per year (12, 4, …) |
| `gross_cash_yield_pct` | Yearly cash yield before tax, used only when there is no unit price |
| `round_trip_cost_pct` | Cost of buying and selling once, as % of capital (unknown → 0, with a warning) |
| `holding_years` | Assumed holding period (default 1) |
| `franking_company_tax_rate_pct`, `franked_share_pct` | Franking: company tax rate t, franked share f |
| `payoff_type` | `linear` (default) or `short_option`. Ideas in the `options` category are always `short_option`. |
| `cash_benchmark{name, rate_pct, url, conditions}` | One ongoing, unconditional cash rate |
| `stress_scenarios[{name, capital_change_pct, income_change_pct}]` | One-year stress cases |

## Formulas

Symbols: m is the marginal tax rate, h is `holding_years`, c is `round_trip_cost_pct`,
and B is the benchmark rate.

- **Gross yield:** trailing = trailing income ÷ price × 100; run-rate = run-rate income ÷
  price × 100. The *gross yield used* (G) is run-rate if known, else trailing, else
  `gross_cash_yield_pct`.
- **Cost drag** D = c ÷ h (% per year).
- **Net yield before tax** = G − D.
- **Franking credit** = G × f × t ÷ (1 − t). **Grossed-up yield** GU = G + credit.
- **After-tax yield before costs** = GU × (1 − m).
- **After-tax yield after costs** A = GU × (1 − m) − D. Costs are not tax-relieved.
- **Cash benchmark after tax** = B × (1 − m).
- **Excess over cash, before tax** = (G − D) − B. **After tax** X = A − B × (1 − m).
- **Break-even against zero** (the price fall that wipes out the income) = A × h, as % of
  capital. As a price: price × (1 − A × h ÷ 100). It uses **after-tax** net income.
- **Break-even against cash** (the price fall that loses the edge over cash) = X × h. As a
  price: price × (1 − X × h ÷ 100). A negative value means the price must *rise* for the
  idea to match cash.
- **Months to recover costs** = c ÷ (G ÷ 12). It uses **before-tax** cash income.
- **Cash per year** = capital × G ÷ 100. Cash per month is that ÷ 12. Cash per payment is
  that ÷ `payments_per_year`. Units = capital ÷ price.

### Tables

- **Tax-rate sensitivity:** A and X at each rate in `profile.tax_rates_for_sensitivity`.
- **Stress scenarios** (one year), for capital change C % and income change I % (income
  floored at zero):
  - before tax = capital × (C + G × (1 + I) − D) ÷ 100;
  - after tax = capital × (C + GU × (1 − m) × (1 + I) − D) ÷ 100;
  - gap to cash = after tax − capital × B × (1 − m) ÷ 100.
- **4×4 grid:** one-year after-tax total return % = P + GU × (1 − m) × (1 + I) − D,
  for income change I ∈ {0, −25, −50, −100} % and price change P ∈ {−20, −10, 0, +10} %.

### Worked example (WMX fixture, as tested)

The inputs are: price A$1.55, run-rate A$0.0816, trailing A$0.0698, c = 0.805 %, 100 %
franked at 30 %, m = 0.32, cash 5.50 %. They give:

- G = 5.26 % and trailing = 4.50 %;
- GU = 7.52 % and A = 4.31 %;
- cash after tax = 3.74 %;
- X = +0.57 pp after tax but −1.04 pp before tax;
- break-even price A$1.483 against zero and A$1.541 against cash;
- grid cell (income unchanged, price −10 %) = −5.69 %.

## Track record vs cash (v0.3.0)

Option and growth-plus-income ideas often have no cash yield, so the income figures
above are skipped for them. All of them, though, have a total-return **track record**,
so this block runs for every idea, `short_option` included. The summary call extracts one
proxy record into `metrics_inputs.track_record`:

| Field | Meaning |
|---|---|
| `name`, `url`, `kind` (`live`/`backtest`/`mixed`), `currency` | Which proxy, its source and status |
| `start`, `end` | Window, `YYYY-MM`; every figure must come from this one window |
| `annualised_total_return_pct` (R) | After fund fees, before investor tax |
| `annualised_volatility_pct` (σ), `max_drawdown_pct` (MDD, negative) | Risk |
| `longest_drawdown_months`, `worst_calendar_year_pct` | Shown as published |
| `same_period_cash_return_pct` (Cp) | T-bill/cash p.a. over the same window, in the record's currency |
| `sharpe_published`, `sortino_published`, `fees_included` | Cross-checks |

If `track_record` is missing or null, the output is exactly the same as in v0.2.0.

**Why same-period cash:** put-write and buy-write index returns already include the
interest on their T-bill collateral. A 2007–2026 return must therefore be compared with
cash over 2007–2026, not with today's rate. Comparing it with today's rate mixes periods,
and usually currencies too.

Formulas. D is the cost drag from above, m the marginal rate, and tax(x) = x × (1 − m)
if x > 0, else x. Negative returns get no tax credit.

- Net return = R − D. **After-tax return** = tax(R − D).
- **Excess over cash** E = R − D − Cp. **After tax:** tax(E). This is the primary edge.
- **Forward estimate** = B + (R − D − Cp): the historical premium over cash added to today's
  benchmark B. It is labelled "not a forecast". Its after-tax excess is
  tax(forward) − tax(B).
- **Years of edge to repay the maximum drawdown** = |MDD| ÷ tax(E). If tax(E) ≤ 0 the
  result is "never (no edge over cash)".
- **Return per unit of drawdown** (Calmar/MAR) = R ÷ |MDD|.
- **Sharpe** = (R − Cp) ÷ σ. The published Sortino is passed through, not computed.
- **Loss probabilities** (normal approximation, which understates option and credit
  tails): the arithmetic mean is μ ≈ R + σ²/200 (pp). Then P(losing year) = Φ(−μ/σ) and
  P(year below cash) = Φ(−(μ − Cp)/σ). They are always shown beside the actual worst
  year and the maximum drawdown.
- The drawdown is also shown on today's capital: capital × MDD ÷ 100.
- A tax-rate sensitivity table shows tax(E), and the years to repay, at every
  profile rate.

**Fallback:** when Cp is unknown, today's benchmark B stands in for it. A Check then says
"the edge compares a historical return with today's cash rate and may be biased", and
the table titles say so too. No forward estimate is shown.

**Checks:**
- the record is shorter than 10 years, or misses the 2008, 2020 or 2022 stress period;
- it is a backtest or mixed;
- its currency is not the profile currency;
- fees are excluded, or the URL is not https;
- the MDD is positive (sign corrected) or below −100 %; the volatility is ≤ 0; values look
  like fractions;
- the worst calendar year is deeper than the MDD;
- the computed Sharpe differs from the published one by more than 0.15;
- the verdict is pursue or pilot while tax(E) < 0, or while repaying the MDD takes more
  than 10 years (or never).

### Worked example (PUTY, as tested)

The inputs are R 6.9 %, MDD −28.9 %, Cp 1.3 %, σ 10 %, m 0.32, B 5.50 %, and no costs.
They give:

- E = 5.60 pp before tax and 3.81 pp after tax; after-tax return 4.69 %;
- 28.9 ÷ 3.81 ≈ **7.6 years** to repay the maximum drawdown;
- return per unit of drawdown 0.24 and Sharpe 0.56;
- forward estimate 11.1 %, which is +3.81 pp over cash after tax;
- μ = 7.4 %, P(losing year) ≈ 23 %, P(year below cash) ≈ 27 %.

Comparing the same record with today's 5.5 % instead (the fallback) would give +0.95 pp
and about 30 years: a biased figure, and the reason the period-matched edge is primary.

## Key figures (v0.4.0)

The summary call has no web access and sees truncated notes, so in v0.3.0 inputs the
notes already contained were often dropped ("Gross cash yield unknown"), and the cash
benchmark was an "illustrative" rate. The sixth research stage, **Key figures check**
(`research:{id}:figures`, a normal task with lease, bounded retries and call counting),
now sources the inputs with web search and returns a JSON data sheet:

- scalar fields (`price`, `income_per_unit_trailing_12m`, `income_per_unit_run_rate_annual`,
  `payments_per_year`, `gross_cash_yield_pct`, `round_trip_cost_pct`, `policy_rate_pct`, …)
  each as `{value, source, as_of, note}`; `income_per_unit_trailing_12m` also carries
  `count`, the number of declarations summed, and lists each ex-date and amount in `note`;
- `cash_benchmark {name, rate_pct, url, as_of, conditions}`: a current ongoing rate;
- `track_record` with ONE object-level `url`/`as_of` and plain numbers (it checks the proxy
  chosen in the evidence stage rather than picking a new one);
- `discrepancies [{field, values, sources}]` for second sources that differ by > 5 %.

Issuer, exchange and bank/central-bank pages rank first; aggregators only as the second
source. `research.parse_figures` never raises (no JSON → `{}`, and the report behaves as
in v0.3.0). Units go through the calculator's guards: `metrics.num` (cents strings
rejected, "unknown" dropped), `looks_like_fraction` for yields/rates (0.0485 → dropped),
`looks_like_cents` for income per unit (> 25 % yield → dropped), franking fractions, and a
trailing-12-month `count` that differs from `payments_per_year` (13 monthly payouts, a
missing quarter) → dropped. Every drop is a Check.

**Merge rule** (`research.merge_figures`, before `compute`), per field: a key figure
with an https source **and** an as-of date

1. fills a missing summary value;
2. replaces a summary value without its own source (the summary's sources are
   `metrics_inputs.input_sources[field]`, `cash_benchmark.url`, `track_record.url`); a
   difference > 5 % is reported as a Check;
3. when both are sourced and differ by > 5 %, the summary value is kept and a Check names
   both values and both sources; when they agree, the key figure is used.

Figures without a source or date are ignored (Check). Fields backed by a key figure are
listed in `metrics_inputs._provenance` (value, source, as-of) and shown as **Figure
sources** in the report and dashboard; the raw parsed sheet is stored as
`report.key_figures`. The summary prompt gets the figures as a separate `<key_figures>`
block (≈ 3 KB cap) and is told they replace illustrative rates, also in `verdict_reason`.

Cost: 7 model calls per idea instead of 6. Ideas whose summary was already queued at
release still summarise without the figures note; ideas mid-research get the figures
stage after the playbook.

## Assumptions printed with every report

- One marginal tax rate (assumed to include the Medicare levy), with a sensitivity table.
- Capital losses are not offset against income, which is conservative. Capital-gains tax
  is not modelled. Trading costs are not deductible.
- Franking credits are refunded in full, even at a 0 % rate. That is true only for
  Australian tax residents who meet the 45-day holding-period rule. The calculator warns
  when the profile's jurisdiction is not Australia, or when `holding_years` < 0.25. The
  small-shareholder exemption is not modelled.
- **Option selling** (`short_option`): the payoff is non-linear, so a "price fall that
  wipes out the income" based on a linear holding is wrong. Both break-evens and the
  price grid are skipped, with the warning "break-even depends on strike/premium; see
  notes". Yield, cash comparison, tax sensitivity and stress tables are still computed
  from `gross_cash_yield_pct`.

## Checks (warnings; they never change the verdict)

The calculator warns when:
- inputs are missing (it lists which measures were skipped);
- a value looks like a fraction;
- the gross yield is above 25 % (an amount in cents?);
- the price is ≤ 0;
- the benchmark is outside 0–15 %, has no https URL, or looks like an intro or bonus rate;
- no stated `income.annualised` percentage is within 0.15 pp of a computed yield;
- `verdict_reason` says the income is "below … cash/savings/deposit" while X > 0, or
  claims the reverse while X < 0 (only the verdict text is checked);
- the verdict is pursue or pilot while X < 0;
- confidence is "high" with three or more open questions;
- the cash benchmark is more than 1.0 pp below `policy_rate_pct` (informational: "a
  higher ongoing cash option may exist"; Australian ongoing savings rates often sit
  below the cash rate, so 4.0 % against 4.85 % does not fire, 3.5 % does);
- key figures were dropped, ignored or conflict with the summary (see Key figures);
- no profile was given.

## Currency and illustrative units (0.10.0)

The key figures note supplies the trading ISO code in `quote_currency` and
the shared denomination of both annual per-unit amounts in `income_currency`.
Use only matching amounts. Document any conversion in the notes or omit
the payout. An independent percentage yield remains usable. Legacy notes
without currency fields assume like-for-like amounts for yield only.
Stored reports retain their original labels until regenerated.

For foreign prices, `quote_units_per_profile_currency` is a JSON object
with numeric positive finite `value`, exact `pair` such as USD per AUD,
observation day `as_of` (YYYY-MM-DD) and HTTPS `source`. The calculator
checks the recorded evidence without fetching the URL. A summary alone
cannot supply a rate. Fractional units equal capital times rate divided by
price before costs and FX spreads. Matching codes use one. Portfolio
income assumes full deployment and constant FX, with unknown costs
treated as zero and flagged.

The mandatory synthetic PSA test uses AUD 100,000, USD 324.66, USD 12
annual income and 0.65 USD per AUD. Expect 200.21 units and about AUD
2,513 after 32% tax with zero costs. At release review, record foreign
sizing as unverified in production until a sourced foreign example
reconciles. For domestic ideas check parity, and for missing FX check
the omission warning separately.
## Bond fund rate sensitivity

For conventional bond funds in credit, bond or fixed income categories, the
calculator divides annual after-tax excess income in percentage points by
effective duration in years and multiplies by 100 for basis points. Round-trip
costs are spread over the holding period. Only the price break-even accumulates
the advantage over multiple years. Unknown costs still trigger the zero-cost warning.

The figures stage requests issuer evidence. Code requires the same HTTPS page
as the selected NAV, a ticker in the title, effective duration above zero and
at most 100 years, and both dates within the last 31 days including today.
This freshness rule allows monthly snapshots. It can exclude valid separate
factsheets. Matching metadata cannot authenticate the issuer or verify page content.
The selected income and cash rate must also have key-figure provenance.

For example, annualising a regular monthly payment of 0.149036 at NAV 25.04
gives 4.8568% after 32% tax. Against 3.74% after-tax cash with zero assumed
costs and 4.36 years effective duration, the illustrative immediate parallel
rate rise is 25.61 bp. A trailing gross distribution yield of 6.98% instead
gives 4.7464% after tax and 23.08 bp. Neither is a forecast. The approximation
holds spreads, income and FX constant and ignores convexity, defaults and
capital-loss tax effects.

## Comparing income bases

The comparison requires a positive sourced price (primary or accepted dual-vendor
close), matching currencies and two validated per-unit amounts. The trailing
declaration count must match payments per year. A reported yield cannot substitute.

For each basis, gross yield is 100 × annual distributions / price. Net yield is
(gross yield + applicable franking credit) × (1 − marginal rate) − round-trip
cost / holding years. Annual net income is capital × net yield / 100. The optional
gap subtracts the after-tax cash rate in percentage points.

The calculator names the sole basis beating cash, if any. A gross difference
of at least 15% of the lower yield (`INCOME_DIVERGENCE`) flags a possible high
payout or cut even when both trail cash. Equal yields show both rows without
a divergence warning. Trailing payments may include exceptional amounts and
the latest regular payment may change. Neither is a forecast. Run-rate still
takes precedence for break-evens, stress tests and interest-rate sensitivity.

### Credit verticals

Matched bull put and bear call spreads use gross credit per unit or in aggregate
and a separate aggregate cost through expiry. Unknown costs produce gross results
only. Covered calls, collars and cash-secured puts retain signed net premiums.
The vertical table uses settlement levels, including a rounded interior stress
level for widths over two units. Its limits assume intact legs and constant
fees. These scenarios supply no expected income or probability of profit.
