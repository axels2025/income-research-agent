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
in prose or treat them as income."""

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
    costs, status = record['included_costs'], record['status']
    require(re.fullmatch(r'[A-Za-z0-9.:-]{1,30}', ticker)
            and re.fullmatch('[A-Z]{3}', currency)
            and status in ('illustrative', 'executable')
            and isinstance(costs, str) and 0 < len(costs.strip()) <= 200
            and costs.isprintable(), 'invalid scenario metadata')
    urls = record['evidence_urls']
    require(isinstance(urls, list) and urls and all(
        isinstance(u, str) and u.startswith('https://') and urlsplit(u).hostname
        for u in urls), 'missing HTTPS evidence')
    spot = number(record['reference_price'])
    shares = record['shares']
    require(spot > 0 and type(shares) is int and shares >= 0, 'invalid price or shares')
    legs = record['legs']
    require(isinstance(legs, list) and len(legs) in (1, 2), 'unsupported leg count')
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
