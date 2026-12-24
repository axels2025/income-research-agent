"""Revenue reserves for conventional equity investment trusts."""
import re
from decimal import Decimal

FORMAT = """For conventional equity investment trusts open the latest audited annual report
or issuer results announcement. Check the chairman's statement, balance sheet,
distributable-reserves note and dividend note. Search "revenue reserve" and
"revenue reserve per share". Cite URL and sections, quote the short phrase establishing
before/after final or fourth interim dividend treatment. Include all FY dividends
declared or paid after year end. Disclose specials separately, exclude them from
ordinary annual dividends. Never include capital reserves. Write unknown only with
documents and sections checked. One issuer or regulatory filing suffices.
Transcribe one plain line (replace placeholders, decimal numbers or ? for missing):
RESERVE|FY-end YYYY-MM-DD|revenue earnings|ordinary annual dividends|revenue reserve|outstanding dividends|treatment|HTTPS URL|supporting quote
Append the same unit to each number e.g. 10.2 GBp/share (preferred) or 52.3 GBPm/total.
Use one FY and basis throughout, never infer share counts. Treatment must be
not deducted, already deducted or unknown. Use ? for missing quote."""

SUMMARY = """In income.reliability give sourced earnings cover, headroom and reported and
adjusted revenue reserve years with dividend treatment and URL, or list documents and
sections checked for unknowns. Years assume zero revenue and unchanged ordinary dividends,
not cash or a forecast. For existing reserve thresholds in kill_criteria show both readings,
test against adjusted when known and explicitly flag different outcomes. If adjusted is
unknown leave the test unresolved. Never add a threshold or override withheld results."""


def eligible(idea):
    title = idea.get('title', '').lower()
    return bool(re.search(r'\binvestment trust\b', title) and not re.search(
        r'\b(ukw|tfif|kkc|pci|reit[s]?|etfs?|unit trusts?|business development|bdc|'
        r'credit|debt|bond[s]?|income fund|infrastructure|renewables?|wind|property|'
        r'real estate|private equity|floating rate|structured)\b', title))


def check(notes):
    rows = {}
    for note in notes:
        if note['step'] not in ('mechanics', 'evidence'):
            continue
        for line in note['body'].splitlines():
            if not line.startswith('RESERVE|'):
                continue
            fields = [v.strip() for v in line.split('|')]
            if len(fields) != 9:
                return 'Reserve check unknown (invalid record)'
            _, year, *values, treatment, url, quote = fields
            if not (re.fullmatch(r'\d{4}-\d\d-\d\d', year)
                    and re.fullmatch(r'https://[\w.-]+/\S+', url)
                    and treatment in ('not deducted', 'already deducted', 'unknown')):
                return 'Reserve check unknown (invalid disclosure)'
            units, amounts = set(), []
            for value in values:
                if value == '?':
                    amounts.append(None)
                    continue
                match = re.fullmatch(r'(-?\d{1,16}(?:\.\d{1,8})?) ([A-Za-z]{3,6}/(?:share|total))', value)
                if not match:
                    return 'Reserve check unknown (invalid amount)'
                units.add(match[2])
                amounts.append(Decimal(match[1]))
            if len(units) != 1:
                return 'Reserve check unknown (inconsistent units)'
            if quote.lower() in ('?', 'unknown', ''):
                treatment = 'unknown'
            rows.setdefault((year, units.pop(), *amounts, treatment), (url, quote))
    if len(rows) != 1:
        return 'Reserve check unknown (missing or conflicting disclosures)'
    inputs, (url, quote) = rows.popitem()
    year, unit, earnings, dividend, reserve, unpaid, treatment = inputs
    if dividend is None or dividend <= 0:
        return 'Reserve check unknown (ordinary dividends unavailable or nonpositive)'

    def years(balance):
        if balance is None:
            return 'unknown'
        if balance < 0:
            return f'shortfall {-balance} {unit}'
        return f'{balance / dividend:.2f} years'

    adjusted = None
    if treatment == 'already deducted':
        adjusted = reserve
    elif treatment == 'not deducted' and reserve is not None and unpaid is not None and unpaid >= 0:
        adjusted = reserve - unpaid
    cover = 'unknown' if earnings is None else f'{earnings / dividend:.3f}×'
    cushion = 'unknown' if earnings is None else '0% (no cushion)'
    if earnings is not None and earnings > dividend:
        cushion = f'{100 * (earnings - dividend) / earnings:.2f}%'
    return (f'Reserve check (single issuer source, FY ending {year}, {unit}, {treatment}): '
            f'cover {cover}, headroom {cushion}, reported {years(reserve)}, '
            f'adjusted {years(adjusted)}. Source {url} — {quote}')
