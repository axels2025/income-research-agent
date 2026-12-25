"""Single-expiry option scenarios, isolated from income and yield inputs."""
import json
import re
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit

FORMAT = """For a standard fully matched covered call, cash-secured put or protective
collar only, include ONE fenced block starting with ```expiry on its own line,
then a JSON object, then a closing fence. Use these keys:
underlying (ticker), currency (ISO), reference_price, shares (0 for cash-secured
put), legs (array of objects with type put|call, side long|short, strike,
contracts, multiplier in shares per contract, expiry YYYY-MM-DD), premium
(signed net opening amount, positive credit, negative debit), premium_basis
(per_share|aggregate), included_costs (brief text), evidence_urls (array of
primary https sources), status (executable|illustrative). Use one underlying,
currency in major units and common expiry. Verify contract sizes. Cite dated
executable prices or use explicitly illustrative assumptions only inside the
block with real sources for the mechanics. Never invent quotes. Omit the block
for unsupported or incomplete structures. Do not repeat hypothetical numbers
in prose or treat them as income.
Also include this block for matched same-expiry credit verticals (short higher
put or lower call, long the other, identical counts and multipliers). Use
shares 0, omit reference_price and replace premium, premium_basis and included_costs
with gross_credit, credit_basis (per_unit|aggregate), total_costs (aggregate
opening through settlement, null if incomplete), settlement (cash|physical),
exercise (american|european), settlement_reference (e.g. VRO for VIX).
Multiplier is currency per point for index contracts or shares per contract."""

_START = re.compile(r'(?mi)^[ \t]*```expiry[ \t]*$')
_END = re.compile(r'(?m)^[ \t]*```[ \t]*$')


def prose(idea, note):
    text = note['body']
    if idea.get('category') == 'options' and note['step'] == 'mechanics':
        return re.sub(r'(?ims)^[ \t]*```expiry\b.*?(?:^[ \t]*```[ \t]*$|\Z)', '', text)
    return text


class InvalidScenario(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise InvalidScenario(reason)


def unique_fields(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), 'duplicate scenario fields')
    return result


def number(value, integer=False):
    require(type(value) in (int, Decimal) and (not integer or type(value) is int),
            'invalid numeric units')
    n = Decimal(value)
    require(n.is_finite() and abs(n) <= 10**9 and n.as_tuple().exponent >= -8
            and (not integer or n > 0), 'invalid quantity or amount')
    return n


def calculate(record):
    ticker, currency = record['underlying'], record['currency']
    status = record['status']
    require(re.fullmatch(r'[A-Za-z0-9.:-]{1,30}', ticker)
            and re.fullmatch('[A-Z]{3}', currency)
            and status in ('illustrative', 'executable'), 'invalid scenario metadata')
    urls = record['evidence_urls']
    require(isinstance(urls, list) and urls and all(
        isinstance(u, str) and u.startswith('https://') and urlsplit(u).hostname
        for u in urls), 'missing HTTPS evidence')
    legs = record['legs']
    require(isinstance(legs, list) and len(legs) in (1, 2),
            'unsupported leg count (including iron condors)')
    if len(legs) == 2 and legs[0]['type'] == legs[1]['type']:
        return vertical(record, legs, ticker, currency, status)
    require(not {'gross_credit', 'credit_basis', 'total_costs'}.intersection(record),
            'unsupported spread or mixed premium conventions')
    costs = record['included_costs']
    require(isinstance(costs, str) and 0 < len(costs.strip()) <= 200
            and costs.isprintable(), 'invalid scenario metadata')
    spot = number(record['reference_price'])
    shares = record['shares']
    require(spot > 0 and type(shares) is int and shares >= 0, 'invalid price or shares')
    strikes = {}
    quantity = expiry = None
    for leg in legs:
        kind, side = leg['type'], leg['side']
        require(kind in ('put', 'call') and kind not in strikes and
                side == ('long' if shares and kind == 'put' else 'short'),
                'unsupported option structure')
        require(leg.get('currency', currency) == currency and leg.get('underlying', ticker) == ticker,
                'mixed currencies or underlyings')
        size = number(leg['contracts'], True) * number(leg['multiplier'], True)
        day = date.fromisoformat(leg['expiry'])
        require(size <= 10**9 and size == (shares or size) and quantity in (None, size),
                'unmatched share quantity')
        require(expiry in (None, day), 'different expiries')
        quantity, expiry = size, day
        strikes[kind] = number(leg['strike'])
        require(strikes[kind] > 0, 'invalid strike')
    put, call = strikes.get('put'), strikes.get('call')
    require((shares and call and (not put or put < call)) or (not shares and put and not call),
            'unsupported position or strike order')
    basis = record['premium_basis']
    require(basis in ('aggregate', 'per_share'), 'unknown premium basis')
    credit = number(record['premium']) * (quantity if basis == 'per_share' else 1)
    require(abs(credit) < quantity * (spot if shares else put), 'implausible net premium')

    strategy = 'Collar' if call and put else 'Covered call' if call else 'Cash-secured put'
    label = ('Illustrative — not executable quotes' if status == 'illustrative'
             else 'Reported executable quotes — see dated notes')
    title = f'{label} · {strategy} · {ticker} {currency} · {expiry} · expiry P&L'
    reference = 'Shares' if shares else 'Idle cash'

    def payoff(price):
        base = quantity * (price - spot) if shares else Decimal(0)
        delta = credit
        if call:
            delta -= quantity * max(0, price - call)
        if put:
            delta += (1 if shares else -1) * quantity * max(0, put - price)
        return base, base + delta, delta

    low = payoff(Decimal(0))[1]
    high = payoff(call or put)[1]
    root = (spot if shares else put) - credit / quantity
    breakeven = f'{root:.4f}' if low <= 0 <= high else 'none'
    if high == low == 0:
        breakeven = 'all prices'
    elif high == 0:
        breakeven += ' and above'
    elif low == 0 and put and shares:
        breakeven += ' and below'
    assumptions = [
        f'{strategy} · {quantity} units at reference {spot:f}, net opening {credit:+.2f} '
        f'({basis} input), costs included — {costs}.',
        f'Break-even {breakeven}, maximum loss {max(0, -low):.2f}, '
        f'maximum gain {max(0, high):.2f} ({currency}).',
        'Expiry only. Excludes dividends, interest, tax and costs outside the net premium. '
        'Early call assignment before ex-dividend can forfeit the dividend on the covered shares. '
        'Ignores liquidity and contract adjustments.',
    ]
    if shares:
        threshold = (f'above {call + credit / quantity:.4f}' if credit >= 0 else
                     f'above {put + credit / quantity:.4f}' if put and low + spot * quantity >= 0
                     else 'at all nonnegative prices')
        assumptions.append(f'Underperforms shares {threshold}.')
    else:
        assumptions.append(f'Reserved cash {put * quantity:.2f} {currency}.')
    prices = {spot * factor / 100 for factor in (80, 90, 95, 100, 105, 110, 120)}
    rows = [[f'{p:.4f}', *(f'{v:+.2f}' for v in payoff(p))]
            for p in sorted(prices.union(strikes.values()))]
    table = dict(title=title, columns=['Expiry price', reference, strategy, 'Incremental'], rows=rows)
    comparison = ' / '.join(f'at {p:.4f}, {payoff(p)[2]:+.2f} vs {reference.lower()}'
                            for p in (spot * 80 / 100, spot * 120 / 100))
    return table, assumptions, f'{title} — {comparison}'


def attach(idea, notes, report):
    if idea.get('category') != 'options':
        return
    body = next((n['body'] for n in notes if n['step'] == 'mechanics'), '')
    starts = list(_START.finditer(body))
    if not starts:
        return
    metrics = report['metrics']
    try:
        end = _END.search(body, starts[0].end())
        require(len(starts) == 1 and end, 'ambiguous or incomplete expiry block')
        raw = body[starts[0].end():end.start()]
        table, assumptions, highlight = calculate(json.loads(
            raw, parse_float=Decimal, object_pairs_hook=unique_fields))
    except (KeyError, TypeError, ValueError, ArithmeticError, RecursionError) as exc:
        reason = str(exc) if isinstance(exc, InvalidScenario) else 'missing or malformed fields'
        metrics['warnings'].append('Expiry payoff unknown — ' + reason)
        return
    metrics['tables'].append(table)
    metrics['assumptions'].extend(assumptions)
    metrics['warnings'] = [w for w in metrics['warnings'] if not w.startswith('Option-selling payoff:')]
    report['evidence_highlights'].insert(0, highlight)


def vertical(record, legs, ticker, currency, status):
    require(not {'premium', 'premium_basis', 'included_costs'}.intersection(record),
            'mixed premium conventions')
    kind = legs[0]['type']
    require(kind in ('put', 'call') and type(record['shares']) is int and record['shares'] == 0,
            'unsupported vertical position')
    style, mode = record['exercise'], record['settlement']
    ref = record['settlement_reference']
    require(style in ('american', 'european') and mode in ('cash', 'physical')
            and isinstance(ref, str) and ref.strip() and ref.isprintable()
            and ref.strip().lower() not in ('unknown', 'n/a', 'spot') and len(ref) <= 80,
            'unsupported settlement or exercise')
    count = number(legs[0]['contracts'], True)
    multiplier = number(legs[0]['multiplier'], True)
    units = count * multiplier
    require(units <= 10**9, 'invalid position size')
    if ticker.upper().lstrip(':') == 'VIX':
        require((style, mode, ref.upper(), multiplier, currency) ==
                ('european', 'cash', 'VRO', 100, 'USD'), 'unsupported VIX settlement')
    day = date.fromisoformat(legs[0]['expiry'])
    strikes = {}
    for leg in legs:
        require(all(leg.get(k, record[k]) == record[k] for k in
                    ('underlying', 'currency', 'exercise', 'settlement', 'settlement_reference'))
                and date.fromisoformat(leg['expiry']) == day, 'unmatched contracts')
        require(number(leg['contracts'], True) == count
                and number(leg['multiplier'], True) == multiplier, 'unsupported unequal ratios or multipliers')
        strikes[leg['side']] = number(leg['strike'])
    require(set(strikes) == {'short', 'long'}, 'unsupported vertical sides')
    short = strikes['short']
    direction = 1 if kind == 'call' else -1
    width = direction * (strikes['long'] - short)
    require(width > 0 and min(strikes.values()) > 0, 'unsupported debit spread or invalid strikes')
    basis = record['credit_basis']
    require(basis in ('per_unit', 'aggregate'), 'unknown credit basis')
    credit = number(record['gross_credit']) * (units if basis == 'per_unit' else 1)
    require(0 < credit < width * units, 'unsupported debit or invalid gross credit')
    best = credit
    label = 'gross, before costs'
    if record['total_costs'] is not None:
        fees = number(record['total_costs'])
        require(fees >= 0, 'invalid costs')
        best -= fees
        label = f'after {fees:.2f} {currency} costs'
    loss = width * units - best
    low, high = sorted(strikes.values())
    prices = {max(Decimal(0), low - width), low, high, high + width}
    if width > 2:
        prices.add(low + (width / 2).to_integral_value(rounding="ROUND_HALF_UP"))
    title = (f'{status.capitalize()} · {ticker} {kind} credit spread · {day} · '
             f'aggregate expiry P&L ({currency}, {label})')
    if best > 0:
        root = short + direction * best / units
        prices.add(root)
        summary = (f'Maximum gain {best:.2f}, maximum loss {loss:.2f}, '
                   f'break-even {ref} {root:.4f}, loss/gain {loss / best:.2f}x.')
    else:
        summary = f'No profitable outcome. Best {best:+.2f}, maximum loss {loss:.2f}.'
    rows = []
    for price in sorted(prices):
        intrinsic = min(width, max(0, direction * (price - short)))
        pnl = best - intrinsic * units
        rows.append([f'{price:.4f}', f'{pnl if abs(pnl) >= Decimal("0.005") else 0:+.2f}'])
    assumptions = [
        f'{count} spreads × {multiplier} multiplier, short {short:f}, long {strikes["long"]:f}, '
        f'aggregate gross credit {credit:.2f} {currency}, {style} exercise, {mode} settlement.',
        'Limits assume both legs stay intact to expiry. Costs when supplied are constant '
        'although exercise or settlement fees may vary by outcome. Excludes tax.',
    ]
    if style == 'american':
        assumptions.append('Early assignment may disrupt the hedge.')
    if mode == 'physical':
        assumptions.append('Between strikes, share delivery on the short leg may require funding or stock.')
    return dict(title=title, columns=[ref, f'P&L ({label})'], rows=rows), assumptions, f'{title} — {summary}'
