"""Additional research requirements for currency trading accounts."""

import re


_CODE = r'(?:USD|EUR|JPY|GBP|AUD|NZD|CAD|CHF|SEK|NOK|SGD|HKD|CNH|MXN|ZAR)'
_PAIR = rf'{_CODE}/?{_CODE}'
_MARKET = rf'(?:forex|fx|{_PAIR}|currency[ -]+pairs?)'
_INCIDENTAL = re.compile(
    rf'\b(?:(?:unchanged|flat|stable)[ -]+{_MARKET}|'
    rf'{_MARKET}[ -]+(?:(?:currency|trading)[ -]+)?'
    r'(?:risks?|exposures?|hedg\w*|conversions?|fees?|costs?|spreads?|rates?|movements?))\b', re.I)
_SYSTEM = re.compile(
    rf'\b(?:{_MARKET}[ -]+(?:(?:trend|grid|carry|algorithmic|trading)[ -]+){{0,2}}'
    r'(?:trading|systems?|strateg(?:y|ies)|signals?|scalping|robots?|EAs?|courses?)|'
    rf'{_PAIR}[ -]+trend|trades?[ -]+{_MARKET}|trading[ -]+{_MARKET}|EA on {_MARKET}|'
    r'systematic currency trading|currency carry (?:trade|strategy)|myfxbook|'
    r'funded[ -]+(?:accounts?[ -]+(?:payouts?|challenges?)|traders?)|'
    r'prop(?:rietary)?[ -]+(?:trading[ -]+)?firms?)\b', re.I)


def eligible(idea):
    for field in ('title', 'summary'):
        # Leave a boundary so removing a disclosure cannot join unrelated words.
        text = _INCIDENTAL.sub('.', str(idea.get(field) or ''))
        if _SYSTEM.search(text):
            return True
    return False


DISCOVERY = """Score forex honestly with no quota. Returning no forex candidate is acceptable.
Use trading system category, name forex in the brief and link public evidence for an
identifiable system. Distinguish audited, live, simulated and backtested results. Seek
failures too. Discount affiliate rankings, courses, screenshots and unsupported payouts."""

MECHANICS = """Forex rules: document pairs, timeframe, entries, exits, sizing, leverage,
overnight exposure, averaging down, grids and martingale behaviour. Identify missing rules."""

EVIDENCE = """For Myfxbook or equivalent, check track record and trading privileges separately,
real or demo, account currency, start and end dates and age. Flag under 12 months of live
history as insufficient. Reconcile deposits and withdrawals with Gain versus Absolute Gain,
check calculation methods and equity versus balance drawdown. Count other systems/accounts
the vendor publishes and check survivorship and selective disclosure with independent sources.
For prop firms source pass and payout rates from the firm or independent reports, check whether
funded accounts are simulated and total challenge fees including failures. A documented payout
proves one payment only. It cannot establish strategy profitability."""

RISKS = """Source maximum equity drawdown including floating losses, recovery time and observed
leverage. Flag incomplete histories and hidden open losses. Stress gaps, central-bank intervention
and swap sign changes."""

PRACTICAL = """Itemise spreads, commissions, slippage, overnight financing (swaps), subscriptions,
conversion and prop fees. Identify included costs and never deduct twice. For Australian access
use current dated primary sources: ASIC CFD product intervention order leverage limits, margin
close-out, negative-balance protection and current expiry date. Verify broker and prop firm AFSL
status including offshore providers. Check current dated ATO guidance on forex and CFD gains,
revenue versus capital, trader versus investor, Division 775 currency gains and losses and whether
prop payouts are assessable income. Leave unresolved points unknown."""

PLAYBOOK = """State a withdrawal rule such as withdrawing only realised profit above a high-water
mark. Separate withdrawals from profits. Report median month, worst month, share of losing months
and longest losing streak from monthly returns or mark unknown. Never present average monthly
gain as expected income or trading profits as contractual distributions. Compare required capital
and evidenced net after-tax AUD results with cash."""

FIGURES = """For this forex account override generic proxy and yield instructions. Set price,
income_per_unit_trailing_12m, income_per_unit_run_rate_annual, payments_per_year and any
gross_cash_yield_pct to null. Use account track_record with account currency and dates.
Set kind "live" only for real accounts with both track record and trading privileges verified,
"backtest" for simulated or backtested results, otherwise leave track_record null.
Use equity only for max_drawdown_pct, never balance. Set fees_included true only if commissions
and swaps are included in history. Leave unsupported numbers null."""

SUMMARY = """Marketing-only evidence cannot justify pursue or pilot. State verification quality,
net performance, equity drawdown and Australian reproducibility. Never invent figures,
write "unknown" for gaps, explain worst cases. Cite sources by URL.
""" + PLAYBOOK + '\n' + FIGURES

STAGES = dict(mechanics=MECHANICS, evidence=EVIDENCE, risks=RISKS, practical=PRACTICAL,
              playbook=PLAYBOOK, figures=FIGURES)
