"""Compare blind cash-flow statement transcriptions before rolling forward."""
import json
import re
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlsplit


FORMAT = """
Only for directly held operating companies paying common dividends (never banks,
insurers, REITs, funds, ETFs, LICs, partnerships, MLPs or trusts), append one fenced block starting
with ```fcf and ending with ```. Use [] if unavailable. JSON layout:
["ticker","ISO currency","millions","YYYY-MM-DD",[
["FY","start","end","signed OCF","cash capex","cash dividends","https URL","page/table","optional issuer FCF"]],"common"]
Use uppercase ticker and currency, one scale (units/thousands/millions/billions),
latest fiscal year end and inclusive ISO dates. Repeat row for YTD and PRIOR_YTD
unless latest results are FY. Take both interim columns from the current filing.
Use decimal strings at disclosed precision, positive outflow magnitudes. The optional sixth header
element sets scope for every row (default "common"). Use "common" if no preferred
class exists or common cash payments are separately disclosed for all periods.
Otherwise use "all_shareholder_cash" only for cash dividends paid solely to the
parent's shareholders including preferred. Never subtract preferred dividends
from EPS notes or equity statements. Use [] for minority distributions, mixed
financing lines, buybacks or declared but unpaid amounts in the dividend line. Describe DRIP/scrip separately. Use []
for changed fiscal years, incompatible restatements, definitions or unclear scope.
Omit last field if unavailable. Never claim trailing coverage without a successful
FCF check. Discuss spectrum, acquisitions and lease principal separately.
"""


def eligible(idea):
    label = idea['title'] + ' ' + str(idea.get('category', ''))
    summary = str(idea.get('summary', ''))
    if re.search(r'\b(?:banks?|insurance|insurers?|reits?|funds?|etfs?|lics?|trusts?|'
                 r'partnerships?|mlps?|bonds?|deposits?|options?|preferred|hybrids?)\b',
                 label, re.I):
        return False
    return bool(re.search(r'\b(?:dividends?|stocks?|shares?|equities|equity)\b',
                          idea['title'] + ' ' + summary, re.I)
                or (idea.get('category') in ('business', 'dividends')
                    and re.search(r'\b(?:NYSE|NASDAQ|ASX|LSE|TSX|HKEX|SGX|NZX):\s*[A-Z0-9.-]+\b',
                                  idea['title'], re.I)
                    and re.search(r'\b(?:pays|payout ratio)\b', summary, re.I)))



def number(value):
    if not re.fullmatch(r'-?[0-9]{1,16}(?:\.[0-9]{1,8})?', value):
        raise ValueError
    return Decimal(value)


def parse(body):
    if '```fcf' not in body:
        return None
    if body.count('```fcf') != 1:
        raise ValueError
    raw, = re.findall(r'^\s*```fcf[ \t]*\n(.*?)^\s*```[ \t]*$', body, re.M | re.S)
    block = json.loads(raw)
    if block == []:
        return None
    if not isinstance(block, list):
        raise ValueError
    ticker, currency, scale, end, rows, *extra = block
    if extra not in ([], ['common'], ['all_shareholder_cash']):
        raise ValueError
    if (not re.fullmatch('[A-Z0-9.-]{1,16}', ticker)
            or not re.fullmatch('[A-Z]{3}', currency)
            or scale not in ('units', 'thousands', 'millions', 'billions')
            or not isinstance(rows, list) or len(rows) not in (1, 3)):
        raise ValueError
    result = {}
    for row in rows:
        if not isinstance(row, list) or len(row) not in (8, 9):
            raise ValueError
        key, start, stop, ocf, capex, paid, url, table, *reported = row
        source = urlsplit(url)
        if (source.scheme != 'https' or not source.hostname or source.username is not None
                or re.search(r'\s', url) or table.strip().lower() in ('', '?', 'unknown', 'n/a')):
            raise ValueError
        values = tuple(map(number, (ocf, capex, paid)))
        if min(values[1:]) < 0:
            raise ValueError
        stated = number(reported[0]) if reported else None
        dates = date.fromisoformat(start), date.fromisoformat(stop)
        if [d.isoformat() for d in dates] != [start, stop]:
            raise ValueError
        result[key] = (dates, values, (source.hostname, source.path.rstrip('/')), stated)
    if set(result) != set(('FY',) if len(rows) == 1 else ('FY', 'YTD', 'PRIOR_YTD')):
        raise ValueError
    first, last = result['FY'][0]
    if last.isoformat() != end or (last-first).days not in (363, 364, 365, 370):
        raise ValueError
    if len(rows) == 3:
        start, stop = result['YTD'][0]
        prior, comparative = result['PRIOR_YTD'][0]
        if (start != last + timedelta(days=1) or prior != first
                or not first <= comparative < last or not start <= stop
                or (stop-start).days >= 363 or not 358 <= (stop-comparative).days <= 372):
            raise ValueError
    return (ticker, currency, scale, end), result, extra == ['all_shareholder_cash']


def calculate(rows):
    amounts = list(rows['FY'][1])
    if 'YTD' in rows:
        amounts = [a+b-c for a, b, c in zip(amounts, rows['YTD'][1], rows['PRIOR_YTD'][1])]
    ocf, capex, paid = amounts
    if min(capex, paid) < 0:
        raise ValueError
    return ocf-capex, paid


def differs(row):
    _, (ocf, capex, _), _, stated = row
    return stated is not None and abs(stated - (ocf-capex)) > abs(stated) * Decimal('0.005')


def check(idea, notes):
    bodies = {n['step']: n['body'] for n in notes if n['step'] in ('mechanics', 'evidence')}
    if not eligible(idea) or any('```affo' in b for b in bodies.values()):
        return ''
    unknown = 'TTM FCF dividend coverage unknown. '
    try:
        main, other = (parse(bodies.get(k, '')) for k in ('mechanics', 'evidence'))
        if not main:
            main, other = other, None
        if not main:
            return unknown + 'No transcription supplied by either stage.'
        meta, rows, aggregate = main
        status = 'unverified single transcription'
        definition = any(map(differs, rows.values()))
        confirmed = False
        if other:
            identity, refs, other_aggregate = other
            if aggregate != other_aggregate and rows.keys() != refs.keys():
                return unknown + 'Different scopes with unmatched periods.'
            aggregate |= other_aggregate
            if identity != meta or any(rows[k][:2] != refs[k][:2] for k in rows.keys() & refs.keys()):
                return unknown + 'Conflicting disclosures.'
            if refs.keys() - rows.keys():
                return unknown + 'Missing interim in mechanics.'
            matches = sum(rows[k][2] != refs[k][2] for k in refs)
            definition |= any(map(differs, refs.values()))
            if any(rows[k][3] != refs[k][3] and None not in (rows[k][3], refs[k][3])
                   for k in refs):
                return unknown + 'Conflicting disclosures of issuer FCF.'
            confirmed = matches == len(rows) and all(rows[k][3] == refs[k][3] for k in refs)
            if matches:
                status = 'corroborated' if matches == len(rows) else 'partially corroborated'
        if definition and not confirmed:
            return unknown + 'Issuer FCF does not reconcile with OCF minus capex.'
        fcf, paid = calculate(rows)
    except (TypeError, ValueError, AttributeError, OverflowError, RecursionError):
        return unknown + 'Invalid periods or sources, malformed block or invalid cash flows.'
    period = 'FY' if len(rows) == 1 else 'FY + YTD − PRIOR_YTD'
    end = rows['FY' if len(rows) == 1 else 'YTD'][0][1]
    coverage = f'{fcf/paid:.4f}×' if paid else 'not applicable'
    payout = f'{paid*100/fcf:.4f}%' if fcf > 0 else 'not meaningful'
    warning = ' — dividends not covered by FCF' if fcf < paid else ''
    if 0 < paid <= fcf:
        warning = f', FCF fall to 1× at trailing dividends paid: {(fcf-paid)*100/fcf:.2f}%'
    note = ' Issuer FCF uses a different definition. Check uses OCF minus capex.' if definition else ''
    label = 'common cash dividends'
    if aggregate:
        label = 'all shareholder cash dividends (including preferred)'
        note += ' exact common-only coverage unknown'
        if 0 < paid <= fcf:
            note += ', not below this figure on the same cash flows'
        note += '.'
    return (f'{meta[0]} TTM ending {end} ({period}, {status}), {meta[1]} {meta[2]}. '
            f'FCF {fcf:f}, {label} {paid:f}, coverage {coverage}, '
            f'payout {payout}, cash left {fcf-paid:f}{warning}.{note}')
