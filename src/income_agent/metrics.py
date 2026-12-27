"""Deterministic income calculator.

The summary model call extracts a small block of numeric inputs (`metrics_inputs`);
this module turns them into reproducible figures: yields before and after costs and
tax, the spread over one named cash benchmark, break-even price falls, months to
recover trading costs, and stress / sensitivity tables. Formulas and assumptions are
documented in docs/metrics.md.

Conventions: every `*_pct` value is in percentage points (5.5 means 5.5 %), per-unit
amounts are in currency units (dollars, not cents), tax rates in the profile are
fractions (0.32). Inputs are never rescaled; implausible values only raise warnings.
`compute` never raises.
"""

import math
import re
from datetime import date
from urllib.parse import urlsplit

DEFAULT_MARGINAL_RATE = 0.32
DEFAULT_SENSITIVITY_RATES = [0.0, 0.32, 0.47]
DEFAULT_CAPITAL = 100000.0
GRID_INCOME_CHANGES = [0, -25, -50, -100]
GRID_PRICE_CHANGES = [-20, -10, 0, 10]
ANNUALISED_TOLERANCE_PP = 0.15

_CENTS = re.compile(r'¢|\bcents?\b|\d\s*c$', re.I)
_NUMBER = re.compile(r'[+-]?\d+(?:\.\d+)?')
# Within one clause; a "." only continues the clause inside a decimal number ("5.50%").
_CLAUSE = r'(?:[^.;]|(?<=\d)\.(?=\d)){0,80}?'
_BELOW = re.compile(
    r'\b(below|less than|lower than|under|trails?|behind|short of|beneath)\b'
    + _CLAUSE + r'\b(cash|savings?|deposits?|benchmark|risk-free)\b', re.I)
_ABOVE = re.compile(
    r'\b(above|more than|higher than|exceeds?|exceeding|beats?|ahead of|outperforms?)\b'
    + _CLAUSE + r'\b(cash|savings?|deposits?|benchmark|risk-free)\b', re.I)
_INTRO_WORDS = r'(?:intro|introductory|bonus|promo|promotional|honeymoon|teaser)'
_INTRO = re.compile(r'\b' + _INTRO_WORDS + r'\b', re.I)
# A negated clause ("no introductory rate or bonus activity requirement") runs from the
# negation to the next punctuation mark or contrasting word; intro words inside it are
# not a warning sign. "bonus-free" is negated too.
_NEGATED = re.compile(
    r'\b(?:no|not|without|non)\b[^.;,:!?]*?'
    r'(?=$|[.;,:!?]|\b(?:but|however|except|unless|plus|includes?|requires?|if)\b)', re.I)
_INTRO_FREE = re.compile(r'\b' + _INTRO_WORDS + r'[\s-]free\b', re.I)
TRACK_RECORD_MIN_YEARS = 10
MAX_REPAY_YEARS_FOR_PURSUE = 10
SHARPE_TOLERANCE = 0.15
# (label, must start on or before, must end on or after) as YYYY*12+month
_CRISES = [('2008', 2008 * 12 + 9, 2009 * 12 + 3), ('2020', 2020 * 12 + 2, 2020 * 12 + 4),
           ('2022', 2022 * 12 + 1, 2022 * 12 + 10)]


def looks_like_intro_rate(text):
    """True when the text mentions an intro/bonus rate outside a negated clause."""
    text = _INTRO_FREE.sub(' ', str(text or ''))
    return bool(_INTRO.search(_NEGATED.sub(' ', text)))


def _month_index(value):
    m = re.fullmatch(r'\s*(\d{4})(?:-(\d{1,2}))?(?:-\d{1,2})?\s*', str(value or ''))
    if not m:
        return None
    month = int(m.group(2) or 1)
    return int(m.group(1)) * 12 + month if 1 <= month <= 12 else None


def _phi(z):
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def _after_tax(x, m):
    """Tax positive returns at m; no tax credit for negative ones (conservative)."""
    return x * (1 - m) if x > 0 else x


def num(value):
    """Tolerant number parser: 1.55, "A$1.55", "5.5%", "5,265" -> float; None if unknown.

    Strings in cents ("8.16c", "8.16¢") are rejected because the unit is dollars."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or _CENTS.search(text):
        return None
    text = re.sub(r'(?i)\b(?:aud|usd|nzd|eur|gbp|pp|pa|p\.a\.)\b', '', text)
    text = re.sub(r'(?i)[a-z]{0,3}\$', '', text)
    text = text.replace(',', '').replace('%', '').replace(' ', '')
    if not re.fullmatch(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)', text):
        return None
    result = float(text)
    return result if math.isfinite(result) else None


def looks_like_fraction(value):
    """True for a *_pct value that was probably given as a fraction (0.0485 for 4.85 %)."""
    return value is not None and 0 < abs(value) < 0.2


def looks_like_cents(income_per_unit, price):
    """True when income ÷ price implies a yield above 25 %: income in cents, not dollars?"""
    return (income_per_unit is not None and price is not None and price > 0
            and income_per_unit / price * 100 > 25)


POLICY_GAP_PP = 1.0
INCOME_DIVERGENCE = 0.15


def _pct(x, digits=2):
    return 'n/a' if x is None else f'{x:+.{digits}f}' if x < 0 else f'{x:.{digits}f}'


def _money(x, currency=''):
    if x is None:
        return 'n/a'
    sign = '−' if x < 0 else ''
    return f'{sign}{currency}{abs(x):,.0f}'


def _currency(value):
    return value if isinstance(value, str) and re.fullmatch('[A-Z]{3}', value) else ''


def _fx_rate(fx, quote, home):
    if not isinstance(fx, dict) or fx.get('pair') != f'{quote} per {home}':
        return None
    rate = fx.get('value')
    if type(rate) not in (int, float) or not num(rate) or rate <= 0:
        return None
    source = str(fx.get('source'))
    try:
        day = str(fx.get('as_of'))
        if date.fromisoformat(day).isoformat() != day:
            return None
        if re.fullmatch(r'https://\S{1,492}', source) and urlsplit(source).hostname:
            return rate
    except ValueError:
        pass
    return None


def _round(x, digits=4):
    return None if x is None else round(x, digits)


COST_KINDS = ('purchase_tax', 'brokerage', 'levy', 'fx_conversion', 'quoted_spread')


def valid_costs(raw, warnings):
    items = {}
    for item in raw if isinstance(raw, list) else []:
        try:
            kind, side = item['kind'], item['side']
            source, day = item['source'], item['as_of']
            key = 'pct' if 'pct' in item else 'amount'
            value = item[key]
            if (kind not in COST_KINDS or side not in ('buy', 'sell')
                    or (kind == 'quoted_spread' and side != 'buy')
                    or not re.fullmatch(r'https://\S{1,492}', source)
                    or not urlsplit(source).hostname or date.fromisoformat(day).isoformat() != day
                    or type(value) not in (int, float) or num(value) is None or value < 0
                    or (key == 'pct' and ('amount' in item or value > 100))
                    or (key == 'amount' and not _currency(item.get('currency')))):
                raise ValueError
        except (KeyError, TypeError, ValueError, OverflowError):
            warnings.append('Invalid documented cost or evidence omitted.')
            continue
        pair = kind, side
        if pair in items:
            warnings.append(f'Duplicate {kind} {side} costs excluded.')
            items[pair] = None
            continue
        items[pair] = dict(kind=kind, side=side, source=source, as_of=day)
        items[pair][key] = value
        if key == 'amount':
            items[pair]['currency'] = item['currency']
    return [item for item in items.values() if item]


def _first_year(items, v, tables, warnings, capital, home, quote, fx, cur, total):
    recurring = v['after_tax_yield_before_costs_pct'] - v['benchmark_after_tax_pct']
    rows = [['Recurring edge before trading costs', _money(capital * recurring / 100, cur),
             f'{recurring:.2f}%']]
    floor = 0
    counted = set()
    for item in items:
        label = item['kind'].replace('_', ' ') + ' ' + item['side']
        if 'pct' in item:
            amount = capital * item['pct'] / 100
        else:
            unit = item['currency']
            rate = 1 if unit == home else (
                _fx_rate(fx, quote, home) if home and unit == quote else None)
            if not rate:
                rows.append([label, f"{item['amount']} {unit}", 'unconverted'])
                continue
            amount = item['amount'] / rate
        floor += amount
        counted.add(item['kind'])
        rows.append([label, _money(amount, cur), ''])
    if total is not None:
        if floor > capital * total / 100 + 1e-8:
            warnings.append('Documented costs exceed round_trip_cost_pct. Only the total was used.')
        return
    if counted:
        edge = recurring - floor / capital * 100
        cash = capital * edge / 100
        v.update(documented_cost_floor=floor, first_year_edge=cash,
                 first_year_breakeven_fall_pct=edge)
        move = f'{abs(edge):.2f}% ' + ('rise needed' if edge < 0 else 'fall')
        rows.append(['First-year edge at most', _money(cash, cur), move])
    missing = [k.replace('_', ' ') for k in COST_KINDS if k not in counted]
    rows.append(['Costs still unknown', ', '.join(missing + ['any uncovered charges']), ''])
    tables.append({'title': 'First year if sold at year end — costs paid on top of capital, '
                            'before remaining unknown costs',
                   'columns': ['Comparison with cash', 'Amount', 'Break-even price move'],
                   'rows': rows})


def _blended_rate(tiers, capital):
    if not isinstance(tiers, list):
        return None
    lower = weighted = 0
    for index, band in enumerate(tiers):
        if not isinstance(band, dict):
            return None
        upper = num(band.get('up_to'))
        if index == len(tiers) - 1 and 'up_to' in band and band['up_to'] is None:
            upper = float('inf')
        rate = num(band.get('rate_pct'))
        if upper is None or upper <= lower or rate is None or not 0 <= rate <= 15:
            return None
        weighted += max(0, min(capital, upper) - lower) * rate
        lower = upper
    return weighted / capital if lower >= capital else None


def _limited_rate(conditions, capital):
    for clause in re.split(r'[;\n]|\.\s+', str(conditions).lower()):
        if re.search(r'do not apply to (?:the )?full', clause):
            return True
        for match in re.finditer(
                r'(?:first|up to|below|under|capped at|limit(?: of)?|maximum|above|over|≤)'
                r'\s*(?:aud|a?\$)?\s*([\d,]+(?:\.\d+)?)\s*(k\b)?', clause):
            context = clause[max(0, match.start()-30):match.end()+25]
            if re.search(r'protection|guarantee|fcs\b|insurance', context):
                continue
            amount = num(match[1].replace(',', ''))
            if amount and amount * (1000 if match[2] else 1) < capital:
                return True
    return False


def _regular_table(history, price, quote, tax, values, warnings):
    from statistics import mean, median

    observations = history['observations']
    frequency = history['schedule']
    amounts = [a for _, a in observations]
    paid = [a for a in amounts if a]
    note = (f"{len(amounts)} {'monthly' if frequency == 12 else 'quarterly'} periods "
            f"({observations[0][0]} to {observations[-1][0]}), periods missed "
            f"{len(amounts)-len(paid)}. Mean and median include zeros for misses. ")
    if history['transition']:
        warning = 'Frequency change. Trailing total includes longer accrual, unsuitable as normal annual yield.'
        warnings.append(warning)
        note += warning + ' '
    rows = []
    if len(amounts) >= (6 if frequency == 12 else 4) and paid:
        average = mean(amounts)
        gross = average * frequency / price * 100
        values['gross_yield_regular_pct'] = gross
        note += f'Annualised mean {gross:.2f}% gross'
        if tax is not None:
            net = gross * (1-tax)
            note += f', {net:.2f}% after flat {tax:.1%} tax'
            if 'benchmark_after_tax_pct' in values:
                note += f", {net-values['benchmark_after_tax_pct']:+.2f} pp vs after-tax cash"
        note += ', before trading costs, excluding unverified franking. Historical only. '
        if len(amounts) < frequency:
            note += 'Less than one full year, seasonality not captured. '
        units = math.floor(values['units']) if 'units' in values else None
        for label, amount in [('Mean', average), ('Latest made', paid[-1]),
                              ('Median', median(amounts)), ('Lowest payment made', min(paid))]:
            cash = amount * units if units is not None else None
            row = [label, f'{amount:.6f}', 'unknown' if cash is None else f'{cash:,.2f}']
            if tax is not None:
                row.append('unknown' if cash is None else f'{cash*(1-tax):,.2f}')
            rows.append(row)
        if units is not None:
            note += f'{units:,} whole units. '
    else:
        note += 'Regular statistics unknown, insufficient history. '
    return dict(title=f'Regular distributions ({quote})', rows=rows,
                columns=['Period', 'Per unit', 'Gross cash'] + (['After tax'] if tax is not None else []),
                note=note + ' '.join(history['sources']))


def compute(inputs, profile=None, report=None, idea=None, extra_warnings=None):
    """Return {"values", "rows", "tables", "assumptions", "warnings", "inputs"}.

    `extra_warnings` (e.g. from merging the key-figures stage) are appended to the
    Checks. Keys starting with "_" (provenance) are metadata, not inputs."""
    warnings = []
    extra = [str(w) for w in extra_warnings or []]
    try:
        result = _compute(inputs, profile, report, idea, warnings)
        result['warnings'] += extra
        return result
    except Exception as exc:  # defensive: the report must never fail because of this
        warnings.append(f'Calculator error ({type(exc).__name__}); key numbers skipped.')
        warnings += extra
        return {'values': {}, 'rows': [], 'tables': [], 'assumptions': [],
                'warnings': warnings, 'inputs': inputs if isinstance(inputs, dict) else {}}


def _compute(inputs, profile, report, idea, warnings):
    if not isinstance(inputs, dict):
        if inputs is not None:
            warnings.append('metrics_inputs was not an object; key numbers skipped.')
        else:
            warnings.append('No metrics_inputs extracted; key numbers skipped.')
        inputs = {}
    report = report if isinstance(report, dict) else {}
    if profile is None:
        warnings.append('No investor profile given; default tax assumptions used.')
        profile = {}
    m = num(profile.get('marginal_tax_rate'))
    m = DEFAULT_MARGINAL_RATE if m is None else m
    rates = profile.get('tax_rates_for_sensitivity')
    rates = [num(r) for r in rates] if isinstance(rates, list) else list(DEFAULT_SENSITIVITY_RATES)
    rates = [r for r in rates if r is not None] or list(DEFAULT_SENSITIVITY_RATES)
    jurisdiction = str(profile.get('jurisdiction') or '')
    currency = str(profile.get('currency') or '')
    cur = 'A$' if currency.upper() == 'AUD' else (currency + ' ' if currency else '')

    def field(key):
        return num(inputs.get(key))

    price = field('price')
    if price is not None and price <= 0:
        warnings.append(f'Price {price} is not positive; per-unit yields skipped.')
        price = None
    capital = field('capital')
    if capital is None or capital <= 0:
        capital = DEFAULT_CAPITAL
    trailing = field('income_per_unit_trailing_12m')
    run_rate = field('income_per_unit_run_rate_annual')
    quote = _currency(inputs.get('quote_currency'))
    home = _currency(currency.upper())
    prefix = quote + ' ' if quote else ''
    fx = inputs.get('quote_units_per_profile_currency')
    sizing = []
    if price is not None:
        if not quote:
            warnings.append('Quote currency unknown. Units omitted.')
        if 'quote_currency' in inputs or 'income_currency' in inputs:
            if not quote or _currency(inputs.get('income_currency')) != quote:
                warnings.append('Income currency unknown or mismatched. Per-unit yields omitted.')
                trailing = run_rate = None
        else:
            sizing.append('Legacy figures assume income and price share a currency.')
        if quote != home or not quote:
            sizing.append('Portfolio income assumes full deployment and unchanged FX. '
                          'Only stated costs are included.')
    payments = field('payments_per_year')
    gross_input = field('gross_cash_yield_pct')
    cost = field('round_trip_cost_pct')
    holding = field('holding_years')
    if holding is None or holding <= 0:
        holding = 1.0
    franking_rate = field('franking_company_tax_rate_pct')
    franked = field('franked_share_pct')
    bench = inputs.get('cash_benchmark')
    bench = bench if isinstance(bench, dict) else {}
    bench_rate = num(bench.get('rate_pct'))
    payoff = str(inputs.get('payoff_type') or 'linear').strip().lower()
    category = str((idea or {}).get('category') or '').strip().lower()
    short_option = payoff == 'short_option' or category == 'options'
    treatment = inputs.get('benefit_tax_treatment')
    provenance = inputs.get('_provenance')
    proof = provenance.get('benefit_tax_treatment') if isinstance(provenance, dict) else None
    avoided = (treatment == 'avoided_private_cost' and isinstance(proof, dict)
               and proof.get('value') == treatment and gross_input is not None
               and payments == 0 and not short_option
               and (inputs.get('franked_share_pct') is None or franked == 0)
               and all(inputs.get(k) is None for k in (
                   'price', 'income_per_unit_trailing_12m', 'income_per_unit_run_rate_annual')))
    if treatment not in (None, 'taxable') and not avoided:
        warnings.append('Unsupported benefit_tax_treatment for these inputs. Using taxable.')
    benefit_rate = 0 if avoided else m

    # ---- plausibility checks (never rescale) -------------------------------------
    def fraction_check(name, value):
        if looks_like_fraction(value):
            warnings.append(f'{name} = {value} looks like a fraction; *_pct fields are '
                            'percentage points (5.5 means 5.5 %). Value used as given.')

    fraction_check('gross_cash_yield_pct', gross_input)
    fraction_check('cash_benchmark.rate_pct', bench_rate)
    scenarios = inputs.get('stress_scenarios')
    scenarios = [s for s in scenarios if isinstance(s, dict)] if isinstance(scenarios, list) else []
    for s in scenarios:
        for key in ('capital_change_pct', 'income_change_pct'):
            fraction_check(f'stress_scenarios[{s.get("name", "?")}].{key}', num(s.get(key)))
    if franked is not None and 0 < franked < 1:
        warnings.append(f'franked_share_pct = {franked} looks like a fraction (100 = fully franked).')
    if franking_rate is not None and 0 < franking_rate <= 1:
        warnings.append(f'franking_company_tax_rate_pct = {franking_rate} looks like a fraction '
                        '(30 = 30 % company tax).')

    # ---- yields -------------------------------------------------------------------
    v = {}
    if price is not None and trailing is not None:
        v['gross_yield_trailing_pct'] = trailing / price * 100
    if price is not None and run_rate is not None:
        v['gross_yield_run_rate_pct'] = run_rate / price * 100
    gross = v.get('gross_yield_run_rate_pct', v.get('gross_yield_trailing_pct', gross_input))
    if gross is None:
        warnings.append('Gross cash yield unknown (need price and income per unit, or '
                        'gross_cash_yield_pct): yields, comparison, break-evens and yield tables skipped.')
    else:
        v['gross_yield_pct'] = gross
        if gross > 25:
            warnings.append(f'Gross yield {gross:.1f} % is above 25 % — income per unit in cents '
                            'instead of dollars?')
    unknown_cost = cost is None and not avoided
    if cost is None:
        warnings.append('round_trip_cost_pct unknown; figures before unknown trading costs.')
        cost = 0.0
    cost_drag = cost / holding
    v['cost_drag_pct'] = cost_drag

    franking_on = bool(franking_rate and franked and franking_rate > 0 and franked > 0)
    t = (franking_rate or 0) / 100
    f = (franked or 0) / 100
    if franking_on and not (0 < t < 1 and 0 < f <= 1):
        warnings.append('Franking inputs out of range; franking ignored.')
        franking_on = False
    if franking_on and jurisdiction and 'australia' not in jurisdiction.lower():
        warnings.append('Franking credits are only relevant to Australian tax residents.')
    if franking_on and holding < 0.25:
        warnings.append('Holding period under 45 days: franking credits may be denied '
                        '(45-day holding-period rule).')

    if gross is not None:
        credit = gross * f * t / (1 - t) if franking_on else 0.0
        grossed = gross + credit
        v['net_yield_before_tax_pct'] = gross - cost_drag
        v['franking_credit_pct'] = credit
        v['grossed_up_yield_pct'] = grossed
        v['after_tax_yield_before_costs_pct'] = grossed * (1 - benefit_rate)
        v['after_tax_yield_pct'] = v['after_tax_yield_before_costs_pct'] - cost_drag
        v['cash_per_year'] = capital * gross / 100
        v['cash_per_month'] = v['cash_per_year'] / 12
        if payments and payments > 0:
            v['cash_per_payment'] = v['cash_per_year'] / payments
        if price is not None and quote:
            rate = 1 if quote == home else (_fx_rate(fx, quote, home) if home else None)
            if rate is None or not math.isfinite(capital * rate / price):
                warnings.append('Units omitted. Missing or invalid dated FX evidence for '
                                f'{quote} per {home}.')
            else:
                v['units'] = capital * rate / price
                if quote != home:
                    sizing.append(f'FX {rate} {quote} per {home} on {fx["as_of"]} ({fx["source"]}).')
        if cost > 0:
            v['months_to_recover_costs'] = cost / (gross / 12) if gross > 0 else None
        else:
            v['months_to_recover_costs'] = 0.0

    # ---- benchmark ----------------------------------------------------------------
    bench_name = str(bench.get('name') or '').strip()
    benchmark_basis = 'before tax'
    if 'tiers' in bench and bench_rate is not None:
        headline = bench_rate
        bench_rate = _blended_rate(bench['tiers'], capital)
        if bench_rate is not None:
            benchmark_basis = f'{headline:.2f}% headline, effective on {_money(capital, cur)} before tax'
    if bench_rate is None and 'tiers' in bench:
        warnings.append('Cash benchmark rate may not apply to the full amount. Invalid or incomplete tiers, comparison skipped.')
    elif bench_rate is None:
        warnings.append('No cash benchmark rate extracted; comparison with cash skipped.')
    else:
        if 'tiers' not in bench and _limited_rate(bench.get('conditions'), capital):
            warnings.append('Cash benchmark rate may not apply to the full amount. Verify balance limits.')
        if not 0 <= bench_rate <= 15:
            warnings.append(f'Cash benchmark rate {bench_rate} % is outside 0–15 %.')
        url = str(bench.get('url') or '')
        if not url.startswith('https://'):
            warnings.append('Cash benchmark has no https source URL.')
        if looks_like_intro_rate(str(bench.get('conditions') or '') + '. ' + bench_name):
            warnings.append('Cash benchmark looks like an intro/bonus rate; use an ongoing, '
                            'unconditional rate.')
        policy = num(inputs.get('policy_rate_pct'))
        if policy is not None and bench_rate < policy - POLICY_GAP_PP:
            prov = inputs.get('_provenance') if isinstance(inputs.get('_provenance'), dict) else {}
            p = prov.get('policy_rate_pct') if isinstance(prov.get('policy_rate_pct'), dict) else {}
            warnings.append(f'Cash benchmark {bench_rate:g}% is {policy - bench_rate:.2f} pp below '
                            f'the policy rate {policy:g}% (as of {p.get("as_of") or "date unknown"}); '
                            'a higher ongoing cash option may exist.')
        v['benchmark_rate_pct'] = bench_rate
        v['benchmark_after_tax_pct'] = bench_rate * (1 - m)
        if gross is not None:
            v['excess_before_tax_pp'] = v['net_yield_before_tax_pct'] - bench_rate
            v['excess_after_tax_pp'] = v['after_tax_yield_pct'] - v['benchmark_after_tax_pct']

    # ---- break-evens (linear payoffs only) ----------------------------------------
    if short_option:
        warnings.append('Option-selling payoff: break-even depends on strike/premium; see notes. '
                        'Break-even prices and the price grid are skipped.')
    elif gross is not None and not avoided:
        v['breakeven_fall_vs_zero_pct'] = v['after_tax_yield_pct'] * holding
        if price is not None:
            v['breakeven_price_vs_zero'] = price * (1 - v['breakeven_fall_vs_zero_pct'] / 100)
        if 'excess_after_tax_pp' in v:
            v['breakeven_fall_vs_cash_pct'] = v['excess_after_tax_pp'] * holding
            if price is not None:
                v['breakeven_price_vs_cash'] = price * (1 - v['breakeven_fall_vs_cash_pct'] / 100)

    # ---- tables -------------------------------------------------------------------
    tables = []
    if gross is not None:
        grossed = v['grossed_up_yield_pct']
        columns = ['Marginal tax rate', 'After-tax yield after costs %']
        if bench_rate is not None:
            columns += ['Cash after tax %', 'Excess over cash after tax (pp)']
        rows = []
        for r in rates:
            ay = grossed * (1 if avoided else 1 - r) - cost_drag
            row = [f'{r * 100:.0f}%', _pct(ay)]
            if bench_rate is not None:
                row += [_pct(bench_rate * (1 - r)), _pct(ay - bench_rate * (1 - r))]
            rows.append(row)
        tables.append({'title': 'Cash tax-rate sensitivity' if avoided else
                       'Tax-rate sensitivity (after tax; franking refunded in full)',
                       'columns': columns, 'rows': rows})

    if avoided:
        scenarios = [dict({'name': 'Scenario', 'capital_change_pct': 0}, **s) for s in scenarios]
    scenarios = [s for s in scenarios if isinstance(s.get('name'), str)
                 and s['name'].strip() and num(s.get('capital_change_pct')) is not None]
    if (bench_rate is not None and not avoided
            and not any(s.get('basis', 'price') in ('price', 'total_return') for s in scenarios)):
        warnings.append('No documented stress scenario supplied; loss comparison with cash not computed.')
    if scenarios:
        rows = []
        cash_after = capital * v.get('benchmark_after_tax_pct', 0) / 100
        for s in scenarios:
            c = num(s['capital_change_pct'])
            basis = s.get('basis', 'price')
            name = s['name'][:120]
            if basis != 'price':
                total = basis == 'total_return'
                result = capital * (c - cost_drag) / 100
                row = [name + (' (total return)' if total else ' (unknown basis)'),
                       _pct(c, 1), 'no income added',
                       _money(result, cur) if total else 'unknown', 'unknown']
                if bench_rate is not None:
                    row.append(_money(result - capital * bench_rate / 100, cur)
                               + ' before tax' if total else 'unknown')
                rows.append(row)
                continue
            if gross is None:
                row = [name + ' (price)', _pct(c, 1) + ' (' + _money(capital * c / 100, cur) + ')',
                       'unknown', 'unknown', 'unknown']
                if bench_rate is not None:
                    row.append('unknown')
                rows.append(row)
                continue
            change = num(s.get('income_change_pct'))
            i = change if change is not None else 0.0
            income_factor = max(0.0, 1 + i / 100)
            before = capital * (c + gross * income_factor - cost_drag) / 100
            after = capital * (c + v['after_tax_yield_before_costs_pct'] * income_factor - cost_drag) / 100
            label = 'price' if 'basis' in s else 'price assumed'
            row = [f'{name} ({label})', _pct(c, 1),
                   _pct(i, 1) if change is not None else 'income assumed unchanged',
                   _money(before, cur), _money(after, cur)]
            if bench_rate is not None:
                row.append(_money(after - cash_after, cur))
            rows.append(row)
        columns = ['Historical shock replayed once over one year', 'Shock %', 'Income change %',
                   f'Total return before tax on {_money(capital, cur)}',
                   f'Total return after tax at {m * 100:.0f}%']
        if bench_rate is not None:
            columns.append('After-tax gap to cash unless marked before tax')
            if avoided:
                columns[-1] += ' (cash rate held constant)'
        tables.append({'title': 'Stress scenarios (capital losses not tax-deductible)',
                       'columns': columns, 'rows': rows})

    if gross is not None:
        if not short_option and not avoided:
            rows = []
            for inc in GRID_INCOME_CHANGES:
                row = [f'Income {inc:+d}%' if inc else 'Income unchanged']
                for pc in GRID_PRICE_CHANGES:
                    row.append(_pct(pc + grossed * (1 - m) * (1 + inc / 100) - cost_drag))
                rows.append(row)
            tables.append({
                'title': f'1-year total return % after tax at {m * 100:.0f}% and costs '
                         '(income change × price change)',
                'columns': ['Income \\ price'] + [
                    f'Price {p:+d}%' + (f' ({prefix}{price * (1 + p / 100):,.3f})'
                                       if price and quote and quote != home else '')
                    for p in GRID_PRICE_CHANGES],
                'rows': rows})

    # ---- consistency checks against the model's text -------------------------------
    income = report.get('income') if isinstance(report.get('income'), dict) else {}
    stated = [float(x) for x in re.findall(r'(\d+(?:\.\d+)?)\s*%', str(income.get('annualised') or ''))]
    computed = [v[k] for k in ('gross_yield_trailing_pct', 'gross_yield_run_rate_pct', 'gross_yield_pct',
                               'net_yield_before_tax_pct', 'grossed_up_yield_pct',
                               'after_tax_yield_before_costs_pct', 'after_tax_yield_pct') if k in v]
    if stated and computed and not any(abs(s - c) <= ANNUALISED_TOLERANCE_PP
                                       for s in stated for c in computed):
        warnings.append('None of the stated annualised figures (' + ', '.join(f'{s:g}%' for s in stated)
                        + ') matches a computed yield within 0.15 pp.')
    excess = v.get('excess_after_tax_pp')
    reason = str(report.get('verdict_reason') or '')
    if excess is not None and reason:
        if excess > 0 and _BELOW.search(reason):
            warnings.append(f'Verdict reason says the income is below cash, but after tax it is '
                            f'{excess:+.2f} pp ahead of {bench_name or "the cash benchmark"}.')
        elif excess < 0 and _ABOVE.search(reason):
            warnings.append(f'Verdict reason says the income beats cash, but after tax it is '
                            f'{excess:+.2f} pp behind {bench_name or "the cash benchmark"}.')
    if excess is not None and excess < 0 and str(report.get('verdict', '')).lower() in {'pursue', 'pilot'}:
        warnings.append(f'Verdict is {report["verdict"]} although after-tax income is {excess:+.2f} pp '
                        'below cash.')
    open_q = report.get('open_questions')
    if str(report.get('confidence', '')).lower() == 'high' and isinstance(open_q, list) and len(open_q) >= 3:
        warnings.append(f'Confidence is "high" with {len(open_q)} open questions.')

    # ---- track record vs cash (works without a cash yield) ---------------------------
    tr_assumptions = []
    if 'track_record' in inputs and inputs.get('track_record') is not None:
        tr_assumptions = _track_record(inputs.get('track_record'), v, tables, warnings, m=m,
                                       rates=rates, bench_rate=bench_rate, cost_drag=cost_drag,
                                       capital=capital, cur=cur, currency=currency, report=report)

    # ---- display rows --------------------------------------------------------------
    mt = f'after tax at {m * 100:.0f}%'
    spec = [
        ('Gross cash yield (trailing 12m)', 'gross_yield_trailing_pct', '%', 'before tax'),
        ('Gross cash yield (run-rate)', 'gross_yield_run_rate_pct', '%', 'before tax'),
        ('Gross cash yield used', 'gross_yield_pct', '%', 'before tax'),
        ('Cost drag per year', 'cost_drag_pct', '%', 'round trip ÷ holding years'),
        ('Net yield after costs', 'net_yield_before_tax_pct', '%', 'before tax'),
        ('Franking credit', 'franking_credit_pct', '%', 'refundable credit'),
        ('Grossed-up yield', 'grossed_up_yield_pct', '%', 'before tax'),
        ('Yield after tax, before costs', 'after_tax_yield_before_costs_pct', '%', mt),
        ('Yield after tax and costs', 'after_tax_yield_pct', '%', mt),
        (f'Cash benchmark{": " + bench_name if bench_name else ""}', 'benchmark_rate_pct', '%',
         benchmark_basis),
        ('Cash benchmark after tax', 'benchmark_after_tax_pct', '%', mt),
        ('Excess over cash', 'excess_before_tax_pp', 'pp', 'before tax, after costs'),
        ('Excess over cash', 'excess_after_tax_pp', 'pp', mt + ', after costs'),
        ('Price fall that wipes out the income', 'breakeven_fall_vs_zero_pct', '%',
         f'{mt}, over {holding:g} year(s)'),
        ('Break-even price vs zero', 'breakeven_price_vs_zero', 'price', mt),
        ('Price fall that loses the edge over cash', 'breakeven_fall_vs_cash_pct', '%',
         f'{mt}; negative = price must rise'),
        ('Break-even price vs cash', 'breakeven_price_vs_cash', 'price', mt),
        ('Months of income to repay trading costs', 'months_to_recover_costs', 'months',
         'before-tax cash income'),
        (f'Units per {_money(capital, cur)}', 'units', 'units',
         'Illustrative fractional units before transaction costs and FX spreads'),
        (f'Cash income per year on {_money(capital, cur)}', 'cash_per_year', 'money', 'before tax'),
        (f'Cash income per month on {_money(capital, cur)}', 'cash_per_month', 'money', 'before tax'),
        (f'Cash per payment on {_money(capital, cur)}', 'cash_per_payment', 'money', 'before tax'),
    ]
    rows = []
    for label, key, unit, basis in spec:
        if avoided:
            label = label.replace('Cash income', 'Interest avoided (not a cash distribution)')
            label = label.replace('Gross cash yield used', 'Interest avoided as % of capital')
        x = v.get(key)
        if x is None:
            continue
        if unit == '%':
            text = _pct(x) + ' %'
        elif unit == 'pp':
            text = f'{x:+.2f} pp'
        elif unit == 'price':
            text = f'{prefix}{x:,.3f}'
        elif unit == 'months':
            text = f'{x:.1f}'
        elif unit == 'units':
            text = f'{x:,.2f}'
        else:
            text = _money(x, cur)
        if 'withdrawal_condition' in inputs and key.startswith('cash_per_'):
            label = label.replace('Cash income', 'Interest earned').replace('Cash per', 'Interest earned per')
            basis = 'before tax if every month qualifies, spendability depends on withdrawals'
        rows.append({'label': label, 'value': text, 'basis': basis})

    if 'withdrawal_condition' in inputs:
        _withdrawals(inputs['withdrawal_condition'], v, rows, capital, cur, m, warnings)
    duration = field('effective_duration_years')
    provenance = inputs.get('_provenance')
    edge = v.get('excess_after_tax_pp')
    if (duration and 0 < duration <= 100 and edge is not None and not short_option
            and payoff == 'linear' and category in {'credit', 'bonds', 'bond', 'fixed income', 'fixed_income'}
            and isinstance(provenance, dict) and 'effective_duration_years' in provenance
            and 'cash_benchmark.rate_pct' in provenance and bench_name and 0 <= bench_rate <= 15):
        if 'gross_yield_run_rate_pct' in v:
            income_key, basis = 'income_per_unit_run_rate_annual', 'regular run-rate'
        elif 'gross_yield_trailing_pct' in v:
            income_key, basis = 'income_per_unit_trailing_12m', 'trailing'
        else:
            income_key, basis = 'gross_cash_yield_pct', 'reported cash yield'
        if income_key in provenance:
            shock = edge * 100 / duration
            if edge <= 0:
                warnings.append('No positive annual after-tax income cushion over cash.')
            elif math.isfinite(shock):
                v['annual_rate_shock_vs_cash_bp'] = shock
                rows.append({
                    'label': 'Approximate rate rise erasing one year of extra after-tax income over cash',
                    'value': f'{shock:.2f} bp',
                    'basis': f'{basis} ({v["after_tax_yield_pct"]:.4f}% after tax, '
                             f'{cost_drag:g} pp annualised trading cost deducted), '
                             f'{duration:g} years effective duration. Immediate parallel interest-rate '
                             'rise with unchanged credit spreads, FX and income. First-order price '
                             'loss only. Excludes convexity, defaults and capital-loss tax effects. '
                             'Illustration only, no forecast or spread sensitivity implied.'})

    regular = (provenance or {}).get('income_per_unit_trailing_12m') if isinstance(provenance, dict) else None
    if (isinstance(regular, dict) and isinstance(regular.get('regular'), dict)
            and regular['regular'].get('schedule') == payments and quote and price and trailing
            and not short_option and not avoided):
        tables.append(_regular_table(regular['regular'], price, quote,
                                     num(profile.get('marginal_tax_rate')), v, warnings))
    # Only merged key figures carry provenance. Secondary prices have already
    # passed the two-vendor checks in research._secondary_close.
    if (quote and price and trailing is not None and run_rate is not None
            and min(trailing, run_rate) >= 0 and payments and payments > 0
            and payments.is_integer() and isinstance(provenance, dict)
            and 'price' in provenance and 'income_per_unit_run_rate_annual' in provenance
            and isinstance(history := provenance.get('income_per_unit_trailing_12m'), dict)
            and (history.get('count') == payments or
                 (isinstance(history.get('skip_history'), dict)
                  and history['skip_history'].get('schedule') == payments))):
        skipped = history.get('count') != payments
        if skipped:
            for row in rows:
                if row['label'].startswith(('Gross cash yield (run', 'Gross cash yield used',
                                            'Net yield', 'Yield after tax', 'Excess over cash',
                                            'Price fall', 'Break-even', 'Approximate rate rise',
                                            'Cash income per')):
                    row['basis'] += ', assumes every scheduled payment is made'
            warnings.append(f"{history['count']:g} of {payments:g} scheduled payments made "
                            "(ex-date basis). Actual amounts may vary.")
        columns = ['Basis', 'Gross %', 'After tax after costs %',
                   f'Annual net on {_money(capital, cur)}']
        if bench_rate is not None:
            columns.append('After-tax gap to cash (pp)')
        comparison = []
        winners = []
        for key, label in [('trailing', 'Trailing 12 months'), ('run_rate', 'Annualised run-rate')]:
            y = v[f'gross_yield_{key}_pct']
            credits = y * f * t / (1 - t) if franking_on else 0.0
            net = (y + credits) * (1 - m) - cost_drag
            v[f'after_tax_yield_{key}_pct'] = net
            cells = [label, _pct(y), _pct(net), _money(capital * net / 100, cur)]
            if bench_rate is not None:
                gap = net - v['benchmark_after_tax_pct']
                v[f'excess_after_tax_{key}_pp'] = gap
                cells.append(f'{gap:+.2f}')
                if gap > 0:
                    winners.append(label)
            comparison.append(cells)
        tables.append({'title': f'Income basis comparison (after tax at {m * 100:g}% and costs)',
                       'columns': columns, 'rows': comparison})
        if len(winners) == 1:
            warnings.append(f'Only the {winners[0].lower()} beats cash after tax and costs.')
        if (skipped or len(winners) == 1) and bench_rate is not None and not short_option and not avoided:
            # The last comparison row is the run-rate, including refundable credits.
            contribution = (net + cost_drag) / payments
            if contribution > 0:
                ratio = (v['benchmark_after_tax_pct'] + cost_drag) / contribution
                if math.isfinite(ratio):
                    required = max(0, math.floor(ratio + 1e-10) + 1)
                    qualifier = ' before unknown trading costs' if unknown_cost else ''
                    limit = ' Exceeds the schedule at this size.' if required > payments else ''
                    warnings.append(f'{required} latest-sized payments required to beat cash '
                                    f'after tax{qualifier} ({payments:g} scheduled). '
                                    f'Constant payment sensitivity, not a forecast.{limit}')
        # Same price, so compare amounts directly to avoid division by zero.
        if trailing != run_rate and max(trailing, run_rate) >= min(trailing, run_rate) * (1 + INCOME_DIVERGENCE):
            reason = ('the latest payout may be unusually high' if run_rate > trailing else
                      'possible distribution cut. The run-rate is the more conservative basis')
            warnings.append(f'Income bases diverge by at least {INCOME_DIVERGENCE:.0%} '
                            f'of the lower gross yield: {reason}.')

    assumptions = [
        f'Single marginal tax rate {m * 100:.0f}% (incl. Medicare levy where relevant); '
        'tax-rate sensitivity below.',
        'Trading costs are not tax-deductible; capital losses are not offset against income '
        '(conservative). Capital-gains tax is not modelled.',
    ]
    if avoided:
        assumptions.append('Avoided private interest is untaxed. Cash benchmark taxed at '
                           f'the marginal rate. {proof.get("note", "")}')
    if franking_on:
        assumptions.append('Franking credits are refunded in full, even at a 0% tax rate — true only '
                           'for Australian tax residents who meet the 45-day holding-period rule.')
    if short_option:
        assumptions.append('Option-selling payoff is non-linear: losses below the strike are not '
                           'captured by these figures.')
    assumptions += sizing + tr_assumptions

    if (not avoided and re.search(r'\baustralia(?:n)?\b', jurisdiction, re.I)
            and gross is not None and bench_rate is not None and 0 <= m < 1
            and num(profile.get('marginal_tax_rate')) is not None):
        if not 0 < t < 1:
            warnings.append('franking threshold skipped: company tax rate unknown or invalid.')
        else:
            bases = [('Regular', v.get('gross_yield_run_rate_pct')),
                     ('Trailing', v.get('gross_yield_trailing_pct'))]
            if all(y is None for _, y in bases):
                bases = [('Reported', gross)]
            thresholds = []
            for label, y in bases:
                if y is None or y * (1 - m) <= 0:
                    continue
                target = v['benchmark_after_tax_pct'] + cost_drag
                required = max(0, (target / (y * (1 - m)) - 1) * (1 - t) / t * 100)
                if math.isclose(required, 100, abs_tol=1e-12, rel_tol=0):
                    required = 100
                if required > 100:
                    outcome = 'Cannot match cash even fully franked'
                elif required == 0:
                    outcome = ('Beats cash without franking' if y * (1 - m) > target
                               else 'Matches cash without franking')
                else:
                    outcome = 'Matches cash at this share'
                thresholds.append([
                    label, f'{holding:g} yr', f'{cost_drag:.2f}% pa',
                    '>100%' if required > 100 else f'{required:.2f}%',
                    f'{franked - required:+.2f}' if franking_on else 'unknown', outcome])
            if thresholds:
                tables.append({
                    'title': f'Usable franking to match cash ({franking_rate:g}% company tax)',
                    'columns': ['Income', 'Holding', 'Cost drag', 'Required', 'Headroom (pp)', 'Outcome'],
                    'rows': thresholds})
                assumptions.append(
                    'Franking sensitivity assumes eligible, fully usable credits and ordinary '
                    'income. Actual tax components may differ. Matching income does not cover '
                    'capital risk or justify a verdict upgrade.')
                if holding * 365 < 45 and not franking_on:
                    warnings.append('Under 45 days, franking credits may be denied entirely.')

    if unknown_cost:
        qualifier = 'before unknown trading costs'
        for row in rows:
            if row['label'] in ('Cost drag per year', 'Months of income to repay trading costs'):
                row['value'] = 'unknown'
            elif row['label'].startswith(('Net yield', 'Yield after tax and costs', 'Excess over cash',
                                          'Price fall', 'Break-even', 'Approximate rate rise')):
                row['label'] = row['label'].replace(' after costs', '').replace(' and costs', '')
                row['basis'] = row['basis'].replace(', after costs', '').replace(
                    '0 pp annualised trading cost deducted', 'cost unknown') + ', ' + qualifier
        for table in tables:
            table['title'] += ' — ' + qualifier
            if 'Cost drag' in table['columns']:
                index = table['columns'].index('Cost drag')
                for cells in table['rows']:
                    cells[index] = 'unknown'
    if not short_option and not avoided and edge is not None:
        items = valid_costs(inputs.get('documented_costs'), warnings)
        if items:
            _first_year(items, v, tables, warnings, capital, home, quote, fx, cur,
                        None if unknown_cost else cost)
    if (isinstance(provenance, dict) and isinstance(provenance.get('price'), dict)
            and provenance['price'].get('tier') == 'indicative'):
        for row in rows:
            row['basis'] += ' — indicative calculation (unverified market price)'
        for table in tables:
            table['title'] += ' — indicative calculation (unverified market price)'
    return {'values': {k: _round(x) for k, x in v.items()}, 'rows': rows, 'tables': tables,
            'assumptions': assumptions, 'warnings': warnings, 'inputs': inputs}


WITHDRAWAL_LABELS = ('Spendable interest', 'Interest retained', 'Interest withdrawn with replacement',
                     'One sacrificed month per year, uneven withdrawals')


def _withdrawals(rule, v, rows, capital, cur, tax, warnings):
    gross = v.get('gross_yield_pct')
    if not rule or gross is None or gross < rule['fallback_rate_pct']:
        rows.append(dict(label='Spendable interest', value='unknown', basis='Check qualification terms'))
        if rule:
            warnings.append('Qualifying rate missing or below fallback. Spendable interest unknown.')
        return
    basis = ('Constant principal, equal months, unchanged rates, before costs. '
             f'{rule["source"]} ({rule["as_of"]})')
    monthly = capital * gross / 1200
    net = monthly * (1 - tax)
    rows.append(dict(label='Interest retained', value=_money(net * 12, cur) + ' earned after tax per year',
                     basis='None withdrawn. ' + basis))
    if rule['kind'] == 'no_withdrawals':
        detail = 'Replacement cannot restore eligibility'
        note = f'Any withdrawal triggers {rule["fallback_rate_pct"]:g}% annual fallback that month'
    else:
        credit = monthly if rule['interest_counts_toward_growth'] else 0
        growth = rule['minimum_growth']
        replacement = max(0, net + growth - credit)
        spend = max(0, net - replacement)
        v['monthly_spendable'] = spend
        detail = f'{cur}{spend:,.2f} net spending cash per month'
        note = (f'Withdraw {cur}{net:,.2f}, contribute {cur}{replacement:,.2f}. '
                f'External funding gap {cur}{max(0, replacement - net):,.2f} before paying tax. '
                'Tax reserve stays in account. Contributions remain savings.')
    rows.append(dict(label='Interest withdrawn with replacement', value=detail, basis=note))
    rate = (11 * gross + rule['fallback_rate_pct']) * (1 - tax) / 12
    v['one_missed_month_after_tax_pct'] = rate
    benchmark = v.get('benchmark_after_tax_pct')
    comparison = 'unknown' if benchmark is None else f'{benchmark:.3f}%'
    rows.append(dict(label='One sacrificed month per year, uneven withdrawals',
                     value=f'{_money(capital * rate / 100, cur)} after tax ({rate:.3f}% vs cash {comparison})',
                     basis='11 qualifying months plus one fallback month. ' + basis))


def _track_record(tr, v, tables, warnings, *, m, rates, bench_rate, cost_drag, capital, cur,
                  currency, report):
    """Risk-adjusted, after-tax comparison of one proxy track record with cash.

    Adds `tr_*` values to v and a "Track record vs cash" table to tables; returns extra
    assumptions. The primary edge is period-matched: the record's return minus cash over
    the SAME window (put-write/buy-write index returns already include collateral
    interest, so today's cash rate is the wrong yardstick for a 2007-2026 return)."""
    if not isinstance(tr, dict):
        warnings.append('track_record was not an object; track-record figures skipped.')
        return []
    name = str(tr.get('name') or '').strip()[:120] or 'unnamed proxy'
    kind = str(tr.get('kind') or '').strip().lower()
    tr_currency = str(tr.get('currency') or '').strip().upper()
    start, end = str(tr.get('start') or '').strip(), str(tr.get('end') or '').strip()
    r = num(tr.get('annualised_total_return_pct'))
    vol = num(tr.get('annualised_volatility_pct'))
    mdd = num(tr.get('max_drawdown_pct'))
    longest = num(tr.get('longest_drawdown_months'))
    worst = num(tr.get('worst_calendar_year_pct'))
    period_cash = num(tr.get('same_period_cash_return_pct'))
    sharpe_pub = num(tr.get('sharpe_published'))
    sortino_pub = num(tr.get('sortino_published'))
    label = f'Track record ({name})'

    # ---- checks on the record itself -------------------------------------------------
    for key, value in (('annualised_total_return_pct', r), ('annualised_volatility_pct', vol),
                       ('max_drawdown_pct', mdd), ('same_period_cash_return_pct', period_cash)):
        if value is not None and 0 < abs(value) < 0.2:
            warnings.append(f'track_record.{key} = {value} looks like a fraction; *_pct fields are '
                            'percentage points. Value used as given.')
    if not str(tr.get('url') or '').startswith('https://'):
        warnings.append(f'{label} has no https source URL.')
    if kind in {'backtest', 'mixed'}:
        warnings.append(f'{label} is a {kind}, not a live record: backtests usually flatter '
                        'returns and understate costs.')
    if tr_currency and currency and tr_currency != currency.upper():
        warnings.append(f'{label} is in {tr_currency}, the investor in {currency.upper()}: '
                        'currency moves and hedging costs are not included.')
    if str(tr.get('fees_included')).strip().lower() == 'false':
        warnings.append(f'{label} excludes fund fees; real returns will be lower.')
    if mdd is not None and mdd > 0:
        warnings.append(f'track_record.max_drawdown_pct = {mdd} is positive; treated as −{mdd} %.')
        mdd = -mdd
    if mdd is not None and mdd < -100:
        warnings.append(f'track_record.max_drawdown_pct = {mdd} is below −100 %; drawdown skipped.')
        mdd = None
    if mdd == 0:
        mdd = None
    if vol is not None and vol <= 0:
        warnings.append(f'track_record.annualised_volatility_pct = {vol} is not positive; skipped.')
        vol = None
    if worst is not None and mdd is not None and worst < mdd - 0.5:
        warnings.append(f'Worst calendar year {worst:+.1f} % is deeper than the maximum drawdown '
                        f'{mdd:+.1f} %; one of the extracted figures is wrong.')
    a, b = _month_index(start), _month_index(end)
    years = (b - a + 1) / 12 if a is not None and b is not None and b >= a else None
    if years is None:
        warnings.append(f'{label} has no usable start/end (YYYY-MM); length and crisis '
                        'coverage unknown.')
    else:
        v['tr_years'] = years
        if years < TRACK_RECORD_MIN_YEARS:
            warnings.append(f'{label} covers only {years:.1f} years (< {TRACK_RECORD_MIN_YEARS}).')
        missed = [c for c, s, e in _CRISES if not (a <= s and b >= e)]
        if missed:
            warnings.append(f'{label} does not cover the {", ".join(missed)} stress period(s).')
    if r is None:
        warnings.append(f'{label}: annualised total return unknown; edge over cash skipped.')
    if period_cash is not None and not 0 <= period_cash <= 15:
        warnings.append(f'track_record.same_period_cash_return_pct {period_cash} % is outside 0–15 %.')

    # ---- figures ---------------------------------------------------------------------
    cash_ref = period_cash
    if period_cash is None and bench_rate is not None and r is not None:
        cash_ref = bench_rate
        warnings.append('Same-period cash return unknown: the track-record edge compares a '
                        "historical return with today's cash rate and may be biased.")
    if r is not None:
        r_net = r - cost_drag
        v['tr_return_pct'] = r
        v['tr_return_net_pct'] = r_net
        v['tr_after_tax_return_pct'] = _after_tax(r_net, m)
        if cash_ref is not None:
            excess = r_net - cash_ref
            v['tr_excess_vs_period_cash_pp'] = excess
            v['tr_excess_after_tax_pp'] = _after_tax(excess, m)
        if period_cash is not None and bench_rate is not None:
            fwd = bench_rate + (r_net - period_cash)
            v['tr_forward_return_est_pct'] = fwd
            v['tr_forward_excess_after_tax_pp'] = _after_tax(fwd, m) - _after_tax(bench_rate, m)
        if mdd is not None:
            v['tr_return_to_drawdown'] = r / abs(mdd)
        if vol is not None and cash_ref is not None:
            v['tr_sharpe'] = (r - cash_ref) / vol
            if period_cash is None:
                warnings.append("tr_sharpe uses today's cash rate, not same-period cash.")
            elif sharpe_pub is not None and abs(v['tr_sharpe'] - sharpe_pub) > SHARPE_TOLERANCE:
                warnings.append(f'Computed Sharpe {v["tr_sharpe"]:.2f} differs from the published '
                                f'{sharpe_pub:.2f} by more than {SHARPE_TOLERANCE}: check the '
                                'extracted return, volatility, cash and period.')
        if vol is not None:
            mu = r + vol * vol / 200  # arithmetic mean ≈ geometric + σ²/2 (in pp)
            v['tr_arithmetic_mean_est_pct'] = mu
            v['tr_prob_negative_year_pct'] = _phi(-mu / vol) * 100
            if cash_ref is not None:
                v['tr_prob_below_cash_year_pct'] = _phi(-(mu - cash_ref) / vol) * 100
    edge = v.get('tr_excess_after_tax_pp')
    if mdd is not None:
        v['tr_max_drawdown_pct'] = mdd
        v['tr_mdd_loss_on_capital'] = capital * mdd / 100
        if edge is not None and edge > 0:
            v['tr_years_of_edge_to_repay_mdd'] = abs(mdd) / edge
    for key, value in (('tr_volatility_pct', vol), ('tr_worst_calendar_year_pct', worst),
                       ('tr_longest_drawdown_months', longest), ('tr_period_cash_pct', period_cash),
                       ('tr_sharpe_published', sharpe_pub), ('tr_sortino_published', sortino_pub)):
        if value is not None:
            v[key] = value

    # ---- verdict checks --------------------------------------------------------------
    verdict = str(report.get('verdict', '')).lower()
    if verdict in {'pursue', 'pilot'}:
        if edge is not None and edge < 0:
            warnings.append(f'Verdict is {verdict} although {name} trailed cash by {edge:+.2f} pp '
                            'a year after tax.')
        repay = v.get('tr_years_of_edge_to_repay_mdd')
        if mdd is not None and edge is not None and (repay is None or repay > MAX_REPAY_YEARS_FOR_PURSUE):
            text = 'never (no edge over cash)' if repay is None else f'{repay:.1f} years'
            warnings.append(f'Verdict is {verdict} although repaying the {mdd:+.1f} % maximum '
                            f'drawdown from the after-tax edge over cash takes {text}.')

    # ---- table -----------------------------------------------------------------------
    mt = f'after tax at {m * 100:.0f}%'
    cash_basis = 'same-period cash' if period_cash is not None else "today's cash rate (biased)"
    period = f'{start or "?"} to {end or "?"}' + (f' ({years:.1f} y)' if years else '')
    rows = [['Proxy', name, f'{kind or "kind unknown"}, {tr_currency or "currency unknown"}'],
            ['Period', period, '']]

    def add(text, key, fmt, basis):
        x = v.get(key)
        if x is not None:
            rows.append([text, fmt(x), basis])

    pct = lambda x: _pct(x) + ' %'
    pp = lambda x: f'{x:+.2f} pp'
    add('Annualised total return', 'tr_return_pct', pct, 'after fund fees, before tax')
    add('Return after own trading costs', 'tr_return_net_pct', pct, 'before tax')
    add('Return after costs and tax', 'tr_after_tax_return_pct', pct, mt + '; losses untaxed')
    add('Cash over the same period', 'tr_period_cash_pct', pct, 'T-bill / cash, record currency')
    add('Excess over cash', 'tr_excess_vs_period_cash_pp', pp, 'before tax, vs ' + cash_basis)
    add('Excess over cash', 'tr_excess_after_tax_pp', pp, mt + ', vs ' + cash_basis)
    add("Forward estimate (premium + today's cash)", 'tr_forward_return_est_pct', pct,
        "historical premium over cash added to today's cash rate; not a forecast")
    add('Forward estimate: excess over cash', 'tr_forward_excess_after_tax_pp', pp, mt)
    add('Maximum drawdown', 'tr_max_drawdown_pct', pct, 'peak to trough')
    add(f'Maximum drawdown on {_money(capital, cur)}', 'tr_mdd_loss_on_capital',
        lambda x: _money(x, cur), 'same drawdown today')
    add('Longest drawdown', 'tr_longest_drawdown_months', lambda x: f'{x:.0f} months',
        'time under water, published')
    if mdd is not None and edge is not None:
        repay = v.get('tr_years_of_edge_to_repay_mdd')
        rows.append(['Years of after-tax edge to repay the max drawdown',
                     'never (no edge over cash)' if repay is None else f'{repay:.1f}',
                     '|max drawdown| ÷ after-tax excess'])
    add('Return per unit of drawdown', 'tr_return_to_drawdown', lambda x: f'{x:.2f}',
        'annual return ÷ |max drawdown| (Calmar/MAR)')
    add('Worst calendar year', 'tr_worst_calendar_year_pct', pct, 'actual')
    add('Volatility', 'tr_volatility_pct', pct, 'annualised')
    add('Sharpe ratio (computed)', 'tr_sharpe', lambda x: f'{x:.2f}',
        '(return − cash) ÷ volatility, vs ' + cash_basis)
    add('Sharpe ratio (published)', 'tr_sharpe_published', lambda x: f'{x:.2f}', 'as published')
    add('Sortino ratio (published)', 'tr_sortino_published', lambda x: f'{x:.2f}', 'as published')
    approx = 'normal approximation; understates option/credit tails — see worst year and drawdown'
    add('Chance of a losing year', 'tr_prob_negative_year_pct', lambda x: f'{x:.0f} %', approx)
    add('Chance of a year below cash', 'tr_prob_below_cash_year_pct', lambda x: f'{x:.0f} %', approx)
    tables.append({'title': f'Track record vs cash: {name}', 'columns': ['Measure', 'Value', 'Basis'],
                   'rows': rows})

    if r is not None and cash_ref is not None:
        srows = []
        for rate in rates:
            e = _after_tax(r - cost_drag - cash_ref, rate)
            row = [f'{rate * 100:.0f}%', _pct(e)]
            if mdd is not None:
                row.append(f'{abs(mdd) / e:.1f}' if e > 0 else 'never')
            srows.append(row)
        columns = ['Marginal tax rate', 'After-tax excess over cash (pp)']
        if mdd is not None:
            columns.append('Years to repay max drawdown')
        tables.append({'title': f'Track record: tax-rate sensitivity ({cash_basis})',
                       'columns': columns, 'rows': srows})

    return [
        f'Track record ({name}) is a proxy: its history may differ from the proposed '
        'implementation (strikes, currency, fees, period). Past returns are not a forecast.',
        'Track-record return is taxed in full at the marginal rate when positive (no CGT '
        'discount, no timing benefit); negative returns get no tax credit. The same rule '
        'applies to the excess over cash.',
        'The edge over cash uses cash over the SAME period as the record; put-write and '
        'buy-write index returns already include their T-bill collateral interest.',
        'Loss probabilities use a normal distribution with arithmetic mean ≈ annualised '
        'return + volatility²/2; they understate fat tails of option and credit strategies.',
    ]


def _cell(text):
    return str(text).replace('|', '/').replace('\n', ' ')


def markdown_lines(metrics):
    """The report section "Key numbers (computed)" as Markdown lines."""
    if not isinstance(metrics, dict):
        return []
    out = ['## Key numbers (computed)', '',
           '_Calculated deterministically from the extracted inputs below; see docs/metrics.md._', '']
    rows = metrics.get('rows') or []
    if rows:
        out += ['| Measure | Value | Basis |', '|---|---|---|']
        out += [f'| {_cell(r["label"])} | {_cell(r["value"])} | {_cell(r["basis"])} |' for r in rows]
    else:
        if not metrics.get('tables'):
            out.append('No figures could be computed.')
    for table in metrics.get('tables') or []:
        out += ['', f'**{_cell(table["title"])}**', '',
                '| ' + ' | '.join(_cell(c) for c in table['columns']) + ' |',
                '|' + '---|' * len(table['columns'])]
        out += ['| ' + ' | '.join(_cell(c) for c in row) + ' |' for row in table['rows']]
        if table.get("note"):
            out += ["", _cell(table["note"])]
    if metrics.get('assumptions'):
        out += ['', '**Assumptions**'] + [f'- {a}' for a in metrics['assumptions']]
    if metrics.get('warnings'):
        out += ['', '**Checks**'] + [f'- ⚠ {w}' for w in metrics['warnings']]
    raw_inputs = metrics.get('inputs') if isinstance(metrics.get('inputs'), dict) else {}
    prov = raw_inputs.get('_provenance')
    if isinstance(prov, dict) and prov:
        out += ['', '**Figure sources** (key-figures check)']
        for key, p in prov.items():
            if isinstance(p, dict):
                out.append(f'- `{key}` = {_cell(p.get("value"))}: '
                           f'{_cell(p.get("source") or "no source")} (as of {_cell(p.get("as_of") or "?")})')
    inputs = {k: x for k, x in raw_inputs.items() if not str(k).startswith('_')}
    if inputs:
        out += ['', '**Extracted inputs**']
        for key, value in inputs.items():
            if isinstance(value, dict):
                value = ', '.join(f'{k}: {x}' for k, x in value.items())
            elif isinstance(value, list):
                value = '; '.join(', '.join(f'{k}: {x}' for k, x in s.items()) if isinstance(s, dict)
                                  else str(s) for s in value)
            out.append(f'- `{key}`: {_cell(value)}')
    return out


def redemption_rows(figures, profile):
    """Separate historical scenario, never an input to executable yields."""
    r = figures.get('redemption')
    if not r:
        return []
    cash = figures.get('cash_benchmark') or {}
    tax = num((profile or {}).get('marginal_tax_rate'))
    rate = (_blended_rate(cash['tiers'], DEFAULT_CAPITAL) if 'tiers' in cash
            else cash.get('rate_pct'))
    basis = f"Illustrative at the {r['price_date']} price, not executable. "
    if (r['convention'] != 'clean' or not cash.get('url') or not cash.get('as_of')
            or rate is None or not 0 <= rate <= 100 or tax is None or not 0 <= tax < 1):
        return [dict(label='Redemption comparison', value='unknown',
                     basis=basis + 'Requires clean price, sourced dated cash rate and tax rate.')]
    years = (date.fromisoformat(r['maturity']) - date.fromisoformat(r['price_date'])).days / 365
    cost = r.get('purchase_cost')
    fee = cost or 0
    price = r['purchase_price']
    count = math.floor((DEFAULT_CAPITAL - fee) / price)
    if count < 1:
        return [dict(label='Redemption comparison', value='unknown', basis=basis + 'No whole note fits.')]
    spent = count * price
    interest = count * r['annual_coupon'] * (1 - tax)
    alternative = (spent + fee) * rate / 100 * (1 - tax)
    edge = interest - alternative
    delta = count * (r['redemption_amount'] - price)
    period = 'per year' if years >= 1 else 'total to maturity'
    basis += (f"{count} × {price:g} clean ({r['price_source']}), invested {spent:,.2f} of "
              f"{DEFAULT_CAPITAL:,.2f}, residual {DEFAULT_CAPITAL-spent-fee:,.2f} earns cash. "
              f"Constant coupon {r['annual_coupon']:g} ({r['coupon_date']} {r['coupon_source']}) "
              f"and cash {rate:g}% ({cash['as_of']} {cash['url']}), tax {tax:.1%}. "
              f"Annual net interest {interest:,.2f} vs cash {alternative:,.2f}. "
              f"Repayment {r['redemption_amount']:g} on {r['maturity']} ({r['terms_source']}), "
              f"{years:.4f} years ACT/365, gross change {delta:,.2f}. "
              "Ignores accrued interest funding, default and calls. Simple comparison, not YTM. ")
    basis += ('before unknown purchase costs' if cost is None else
              f"Purchase cost {fee:.2f} once ({r['cost_source']}), no sale.")
    rows = []

    def add(label, amount):
        rows.append(dict(label=label, value=f'{amount:,.2f} {period}', basis=basis))

    scale = min(years, 1)
    add('After-tax income advantage over cash', edge * scale)
    for factor, label in ([(1, 'no relief'), (1-tax, 'if deductible at marginal rate')]
                          if delta < 0 else [(1-tax, 'gain taxed at marginal rate' if delta else 'par')]):
        add('Redemption-adjusted advantage, ' + label,
            edge * scale + (delta * factor - fee) / max(years, 1))
    return rows


def dividend_table(start, cash):
    """After-tax dollars on equal capital. Year one precedes any payout change."""
    if start >= cash:
        return None
    low, high = 0., 1.
    for _ in range(50):
        mid = (low + high) / 2
        if sum(start * (1 + mid)**i for i in range(10)) < cash * 10:
            low = mid
        else:
            high = mid
    parity = f'{high:.1%}' if high < 1 else '100% or more'
    rows = []
    for growth in (0, 2, 4, 6, -25):
        annual = start
        total = 0.
        first = recovered = '>30'
        for year in range(1, 31):
            if year == 2 or (year > 2 and growth > 0):
                annual *= 1 + growth / 100
            total += annual
            if annual > cash and first == '>30':
                first = str(year)
            if total > cash * year and recovered == '>30':
                recovered = str(year)
            if year == 10:
                tenth, gap = annual, total - cash * year
        rows.append([f'{growth}%' if growth >= 0 else '−25% year 2 then flat',
                     f'{tenth:,.0f}', f'{gap:+,.0f}', first, recovered])
    return {
        'title': f'Hypothetical after-tax income on A$100,000 — year one A${start:,.0f} '
                 f'vs A${cash:,.0f} cash. Ten-year cumulative parity needs {parity} annual growth.',
        'columns': ['Growth from year 2', 'Year 10 A$', '10-year gap A$',
                    'First year above cash', 'First cumulative year above cash'],
        'rows': rows,
        'note': 'Undiscounted run-rate income only. Constant cash rate, FX and tax. No reinvestment, '
                'entry costs or capital gains/losses. At constant yield growth implies a rising price, '
                'but price falls can erase income. >30 means no crossover within 30 years. '
                'No verdict upgrade from crossover. Total return and drawdown tests still apply.'}
