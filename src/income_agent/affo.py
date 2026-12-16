"""Reconcile two blind extractions of issuer quarterly AFFO."""
import json
import re
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit


FORMAT = """
Only for directly held equity REITs reporting diluted AFFO per share, append one
fenced block starting with ```affo and ending with ```. Inside use a JSON array:
["issuer ticker","ISO currency","issuer AFFO definition identifier","original",
"diluted AFFO/share","regular common dividend/share","https disclosure URL",
"page and table",[[ "YYYY-MM-DD","FYyyyyQn","AFFO","dividend" ], ...]]
Replace all examples with actual data (use fiscal end date, fiscal label, diluted
AFFO and regular common dividend attributable to that quarter as decimal strings
at disclosed precision). Exclude specials and describe separately. Use stable
definition identifiers across releases only if comparable. Replace original with
restated for revisions or definition changes. Use [] for unavailable data.
"""


def amount(value):
    if not re.fullmatch(r'-?[0-9]{1,10}(?:\.[0-9]{1,10})?', value):
        raise ValueError
    return Decimal(value)


def extract(body):
    if body.count('```affo') != 1:
        raise ValueError
    raw, = re.findall(r'^\s*```affo[ \t]*\n(.*?)^\s*```[ \t]*$', body, re.M | re.S)
    block = json.loads(raw)
    if not isinstance(block, list):
        raise ValueError
    ticker, currency, definition, revision, basis, dividend, url, location, rows = block
    if not all(isinstance(x, str) and x.strip().lower() not in ('', 'unknown', 'n/a', '?')
               for x in block[:-1]):
        raise ValueError
    source = urlsplit(url)
    if (not re.fullmatch('[A-Z]{3}', currency) or revision != 'original'
            or basis != 'diluted AFFO/share' or dividend != 'regular common dividend/share'
            or source.scheme != 'https' or not source.hostname or source.username
            or not isinstance(rows, list) or not 1 <= len(rows) <= 4):
        raise ValueError
    periods = {}
    for row in rows:
        if not isinstance(row, list):
            raise ValueError
        end, label, affo, paid = row
        year, quarter = re.fullmatch(r'FY([0-9]{4})Q([1-4])', label).groups()
        index = int(year) * 4 + int(quarter)
        if index in periods or amount(paid) < 0:
            raise ValueError
        if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', end):
            raise ValueError
        periods[index] = date.fromisoformat(end), label, amount(affo), amount(paid)
    ordered = sorted(periods)
    for a, b in zip(ordered, ordered[1:]):
        if not 80 <= (periods[b][0] - periods[a][0]).days / (b - a) <= 100:
            raise ValueError
    return block[:3], (source.hostname, source.path.rstrip('/')), periods


def check(notes):
    bodies = {n['step']: n['body'] for n in notes if n['step'] in ('mechanics', 'evidence')}
    if not any('```affo' in body for body in bodies.values()):
        return ''
    unavailable = 'AFFO check unavailable. Treat trailing coverage and valuation as unknown.'
    try:
        meta, source, main = extract(bodies.get('mechanics', ''))
        other, reference, overlap = extract(bodies.get('evidence', ''))
    except (ValueError, TypeError, AttributeError, RecursionError, OverflowError):
        return unavailable
    if (meta != other or source == reference or len(main) != 4
            or max(main) - min(main) != 3):
        return unavailable
    common = sorted(main.keys() & overlap.keys())
    if not common:
        return unavailable
    conflicts = []
    mismatched_dates = False
    for key in common:
        end, label, value, dividend = main[key]
        second, _, alternate, paid = overlap[key]
        if end != second:
            mismatched_dates = True
            continue
        if (value, dividend) != (alternate, paid):
            conflicts.append(f'{label} ({end}) AFFO/dividend {value}/{dividend} vs {alternate}/{paid}')
    if conflicts:
        return ('WARNING — AFFO conflict. Disregard trailing payout, coverage, valuation multiples '
                'and sustainability claims anywhere in this report. ' + ', '.join(conflicts))

    if mismatched_dates:
        return unavailable
    status = 'verified across disclosures' if len(common) == 4 else 'partially corroborated'
    labels = ', '.join(main[k][1] for k in common)
    result = f'AFFO {status} ({len(common)}/4 matched: {labels}). '
    total = sum(row[2] for row in main.values())
    dividends = sum(row[3] for row in main.values())
    result += (f'Approximate trailing sums of quarterly per-share figures in {meta[1]} '
               f'(share counts may vary): AFFO {total}, regular dividends {dividends}. ')
    if total > 0:
        result += f'Payout {dividends / total:.1%}. '
        result += f'Coverage {total / dividends:.2f}×. ' if dividends else 'Coverage undefined. '
    else:
        result += 'Trailing ratios undefined. ' + ('Dividends uncovered. ' if dividends else '')
    payouts = []
    for _, label, value, paid in main.values():
        if value <= 0:
            result += f'{label} ' + ('uncovered. ' if paid else 'payout undefined. ')
        else:
            payouts.append((paid / value, label))
    if payouts:
        ratio, label = max(payouts)
        result += f'Highest defined quarterly payout {label} {ratio:.1%}.'
    return result
