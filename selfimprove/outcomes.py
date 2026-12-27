"""PROTECTED: did the verdicts turn out right? Checks finished ideas against real prices.

No model is involved. For every researched idea with a listed ticker, the price and the
distributions since the report date come from Yahoo's public chart data, are converted to
AUD, and are compared with the cash rate the report itself used. Checkpoints are 30, 90,
180 and 365 days. Results are stored once and never revised.

One product's month is mostly luck, so this never accepts or rejects a change. It answers
a slower question for the owner: do 'pilot' ideas beat cash, and 'avoid' ideas not?

    python -m selfimprove.outcomes          (records what is due, prints the table)
"""

from datetime import datetime, timezone
import json
import re
import sqlite3
import time
from urllib import parse, request

CHECKPOINTS = (30, 90, 180, 365)
DAY = 86400
SUFFIX = (('ASX', '.AX'), ('LSE', '.L'), ('XETRA', '.DE'), ('TSX', '.TO'), ('SGX', '.SI'), ('CBOE AUSTRALIA', '.XA'),
          ('NYSE ARCA', ''), ('NYSE', ''), ('NASDAQ', ''), ('CBOE', ''))
TABLE = """CREATE TABLE IF NOT EXISTS outcomes (
    idea_id INTEGER NOT NULL, horizon_days INTEGER NOT NULL, symbol TEXT NOT NULL, verdict TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '', price_return_pct REAL NOT NULL, income_return_pct REAL NOT NULL,
    total_return_pct REAL NOT NULL, cash_return_pct REAL, predicted_yield_pct REAL, at REAL NOT NULL,
    PRIMARY KEY (idea_id, horizon_days))"""


def symbol(title):
    """'Name (ASX: CLW)' -> 'CLW.AX'; None when the title names no exchange ticker."""
    match = re.search(r'\(([A-Za-z ]+)(?:/[A-Za-z ]+)?:\s*([A-Z0-9.]{1,8})\)', title)
    if not match:
        return None
    exchange = match.group(1).strip().upper()
    for name, suffix in SUFFIX:
        if exchange == name:
            return match.group(2) + suffix
    return None


def fetch_chart(sym, start, end):
    url = (f'https://query1.finance.yahoo.com/v8/finance/chart/{parse.quote(sym)}?period1={int(start)}'
           f'&period2={int(end)}&interval=1d&events=div%2Csplit')
    with request.urlopen(request.Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=20) as reply:
        result = json.loads(reply.read(2_000_000))['chart']['result'][0]
    closes = [(t, c) for t, c in zip(result['timestamp'], result['indicators']['quote'][0]['close']) if c]
    events = result.get('events') or {}
    return {'currency': result['meta'].get('currency') or 'AUD', 'closes': closes,
            'dividends': [(d['date'], d['amount']) for d in (events.get('dividends') or {}).values()]}


def _at(closes, ts):
    """Last close on or before ts (within ten days); None when there is no such price."""
    before = [c for c in closes if c[0] <= ts + DAY]
    return before[-1][1] if before and ts - before[-1][0] <= 10 * DAY else None


def measure(sym, start, end, fetch=fetch_chart):
    """Price, income and total return in AUD between two dates, in percent; None if unknown.

    Closes are split-adjusted at the source. Dividends count from the day after the start."""
    chart = fetch(sym, start - 12 * DAY, end + DAY)
    p0, p1 = _at(chart['closes'], start), _at(chart['closes'], end)
    if not p0 or not p1:
        return None
    currency, fx0, fx1 = chart['currency'], 1.0, 1.0
    if currency != 'AUD':  # pence cancel out: only the ratio of rates is used
        rates = fetch(f'{currency.upper()}AUD=X', start - 12 * DAY, end + DAY)['closes']
        fx0, fx1 = _at(rates, start), _at(rates, end)
        if not fx0 or not fx1:
            return None
    fx = fx1 / fx0
    paid = sum(a for t, a in chart['dividends'] if start + DAY / 2 < t <= end)
    price = 100 * (p1 * fx / p0 - 1)
    income = 100 * paid * fx / p0
    return {'price': round(price, 3), 'income': round(income, 3), 'total': round(price + income, 3)}


def due(db, now):
    db.execute(TABLE)
    have = {(r[0], r[1]) for r in db.execute('SELECT idea_id,horizon_days FROM outcomes')}
    for r in db.execute("""SELECT id,title,report,completed_at,completed_version FROM ideas
            WHERE status='complete' AND report IS NOT NULL AND completed_at IS NOT NULL ORDER BY completed_at"""):
        sym = symbol(r[1])
        if not sym:
            continue
        for days in CHECKPOINTS:
            if (r[0], days) not in have and r[3] + days * DAY <= now - DAY:
                yield {'id': r[0], 'symbol': sym, 'report': json.loads(r[2]), 'start': r[3], 'version': r[4] or '',
                       'days': days}


def record_due(db, now=None, fetch=fetch_chart, limit=20, log=lambda m: None):
    """Record up to `limit` checkpoints; a source failure is retried on the next daily run."""
    now, saved = now or time.time(), 0
    for item in list(due(db, now))[:limit]:
        try:
            result = measure(item['symbol'], item['start'], item['start'] + item['days'] * DAY, fetch)
        except Exception as exc:  # noqa: BLE001 - network or format trouble must not stop the loop
            log(f'outcome {item["symbol"]}: {str(exc)[:120]}')
            continue
        if not result:
            continue
        inputs = item['report'].get('metrics_inputs') or {}
        rate = (inputs.get('cash_benchmark') or {}).get('rate_pct')
        cash = round(rate * item['days'] / 365, 3) if isinstance(rate, (int, float)) else None
        predicted = ((item['report'].get('metrics') or {}).get('values') or {}).get('gross_yield_pct')
        db.execute('INSERT OR IGNORE INTO outcomes VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (item['id'], item['days'], item['symbol'], item['report'].get('verdict', ''), item['version'],
                    result['price'], result['income'], result['total'], cash, predicted, now))
        saved += 1
    db.commit()
    return saved


def markdown(db):
    db.execute(TABLE)
    out = ['# Outcomes: what happened after each verdict',
           'Total return in AUD before tax and trading costs, against the cash rate in the report. Few ideas and '
           'short periods are mostly luck: read a row only once it has 20 or more ideas.', '',
           '| Days | Verdict | Ideas | Beat cash | Average gap to cash | Income predicted → paid (annualised) |',
           '|---|---|---|---|---|---|']
    rows = db.execute("""SELECT horizon_days,verdict,count(*),avg(total_return_pct>cash_return_pct),
        avg(total_return_pct-cash_return_pct),avg(predicted_yield_pct),
        avg(CASE WHEN predicted_yield_pct IS NOT NULL THEN income_return_pct*365.0/horizon_days END)
        FROM outcomes WHERE cash_return_pct IS NOT NULL GROUP BY 1,2 ORDER BY 1,2""").fetchall()
    for days, verdict, n, beat, gap, want, got in rows:
        income = f'{want:.1f}% → {got:.1f}%' if want is not None and got is not None else 'unknown'
        out.append(f'| {days} | {verdict} | {n} | {beat:.0%} | {gap:+.1f} pp | {income} |')
    if not rows:
        first = [r[0] for r in db.execute("SELECT completed_at,title FROM ideas WHERE status='complete' "
                                          "ORDER BY completed_at") if symbol(r[1])]
        when = (datetime.fromtimestamp(first[0] + (CHECKPOINTS[0] + 1) * DAY, timezone.utc).date().isoformat()
                if first else 'unknown')
        out.append(f'\nNothing is due yet. First 30-day results: {when}.')
    return '\n'.join(out)


if __name__ == '__main__':
    from selfimprove.loop import DB_PATH
    connection = sqlite3.connect(DB_PATH, timeout=30)
    print(record_due(connection, log=print), 'new checkpoint(s)\n')
    print(markdown(connection))
