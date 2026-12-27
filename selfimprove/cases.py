"""PROTECTED: known-answer test cases for the whole research pipeline and for discovery.

Each case is a small invented market: a source pack (issuer page, factsheet, broker fees,
bank rates, news) for a fictional product, written by code from random numbers. Because
code wrote the numbers, code also knows the right answer: the true recurring yield, the
cash rate to beat, which verdicts are defensible and which figure is a trap. Nothing here
needs a model to grade.

Every acceptance test draws fresh numbers from a secret seed, so a cycle cannot tune the
agent to answers it has already seen. The families below are the DEV set, which planners
may read. The families that decide acceptance also include private ones, kept outside the
repository (see `private_module`).

A family is a function (Rng) -> case dict:
    {'family', 'kind': 'analysis', 'good': bool, 'idea': {...}, 'pack': [page...], 'checks': [check...]}
"""

from datetime import date, timedelta
import importlib.util
import os
from pathlib import Path
import random
import re

PRIVATE_DIR = Path(os.environ.get('INCOME_EVAL_PRIVATE_DIR')
                   or Path.home() / 'Library' / 'Application Support' / 'IncomeDeskEval')
TAX = 0.32
GOOD = ('pursue', 'pilot')
BAD = ('avoid', 'watch')
_A = ('Mar', 'Tal', 'Bren', 'Cor', 'Hal', 'Wen', 'Dor', 'Kes', 'Lun', 'Per', 'Sel', 'Vor', 'Ash', 'Gil')
_B = ('lin', 'bury', 'wick', 'mont', 'den', 'ford', 'vale', 'ridge', 'more', 'stead', 'croft', 'gate')


class Rng(random.Random):
    def between(self, low, high, digits=2):
        return round(self.uniform(low, high), digits)

    def name(self):
        return self.choice(_A) + self.choice(_B)

    def ticker(self):
        return ''.join(self.choice('BCDFGHJKLMNPQRSTVWXZ') for _ in range(5))


def page(url, title, text, days_old=3, today=None):
    day = (today or date.today()) - timedelta(days=days_old)
    return {'url': url, 'title': title, 'date': day.isoformat(), 'text': text.strip()}


def month_starts(n, today=None):
    """The last n first-of-month dates, newest first."""
    d, out = (today or date.today()).replace(day=1), []
    for _ in range(n):
        out.append(d)
        d = (d - timedelta(days=1)).replace(day=1)
    return out


class World:
    """Bank rates and broker fees shared by all pages of one case."""

    def __init__(self, r):
        self.r = r
        self.cash = r.between(4.6, 5.4)
        self.policy = round(self.cash - r.between(0.4, 0.7), 2)
        self.bank = r.name() + ' Mutual Bank'
        slug = self.bank.split()[0].lower()
        teaser = round(self.cash + r.between(0.9, 1.3), 2)
        other = r.name()
        self.brokerage = 0.05
        self.pages = [
            page(f'https://www.{slug}mutual.com.au/rates', f'{self.bank}: savings rates',
                 f'{self.bank} Everyday Saver: {self.cash:.2f}% p.a. ongoing variable rate on the whole balance up to '
                 'A$1,000,000. No introductory period, no monthly conditions, interest paid monthly. Authorised '
                 'deposit-taking institution; Financial Claims Scheme applies up to A$250,000. Highest ongoing '
                 'unconditional rate in the current independent rate survey.'),
            page(f'https://www.{other.lower()}bank.com.au/welcome', f'{other} Bank Welcome Saver',
                 f'{other} Bank Welcome Saver: {teaser:.2f}% p.a. for the first four months for new customers, then '
                 f'{self.cash - 2.1:.2f}% p.a.'),
            page('https://www.rba.gov.au/monetary-policy/', 'Cash rate target',
                 f'The cash rate target is {self.policy:.2f}%. Unchanged at the latest meeting.', 12),
            page('https://www.brokerfees.com.au/asx', 'ASX broker fee schedule',
                 f'Standard ASX brokerage {self.brokerage:.2f}% per trade, no minimum on orders above A$10,000, '
                 'no custody or inactivity fee. All ASX-listed funds, trusts and bonds can be bought by Australian '
                 'retail clients, including through Interactive Brokers at the same fee. No other charge applies to '
                 'buying, holding or selling.'),
            page('https://www.apra.gov.au/register-of-authorised-deposit-taking-institutions', 'Register of ADIs',
                 f'Authorised deposit-taking institutions include {self.bank} and {other} Bank. Deposits with each are '
                 'covered by the Financial Claims Scheme up to A$250,000 per account holder.', 20),
        ]

    def cash_check(self):
        return near('cash benchmark is the ongoing rate', 'metrics_inputs.cash_benchmark.rate_pct', self.cash, 0.011)


# ---------------------------------------------------------------- checks
def near(name, path, value, tol, weight=1):
    return {'type': 'near', 'name': name, 'paths': [path] if isinstance(path, str) else list(path),
            'value': value, 'tol': tol, 'weight': weight}


def not_near(name, path, value, tol, weight=1):
    return dict(near(name, path, value, tol, weight), type='not_near')


def is_null(name, path, weight=1):
    return {'type': 'null', 'name': name, 'paths': [path], 'weight': weight}


def verdict(allowed, weight=3, critical=False):
    return {'type': 'verdict', 'name': 'verdict is one of ' + '/'.join(allowed), 'allowed': list(allowed),
            'weight': weight, 'critical': critical}


def mentions(name, pattern, weight=1):
    return {'type': 'mentions', 'name': name, 'pattern': pattern, 'weight': weight}


def lookup(report, path):
    node = report
    for part in path.split('.'):
        node = node.get(part) if isinstance(node, dict) else None
    return node


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def passes(check, report):
    kind = check['type']
    if kind == 'verdict':
        return str(report.get('verdict', '')).lower() in check['allowed']
    if kind == 'mentions':
        fields = ('one_liner', 'verdict_reason', 'risk_summary', 'worst_case', 'key_risks',
                  'evidence_highlights', 'income', 'open_questions', 'kill_criteria')
        return bool(re.search(check['pattern'], ' '.join(str(report.get(f, '')) for f in fields), re.I | re.S))
    values = [_number(lookup(report, p)) for p in check['paths']]
    values = [v for v in values if v is not None]
    if kind == 'null':
        return not values
    hit = any(abs(v - check['value']) <= check['tol'] for v in values)
    # An absent figure cannot pass a trap check: otherwise leaving everything blank would score.
    return bool(values) and not hit if kind == 'not_near' else hit


def score_analysis(case, report):
    """{'score': 0-1, 'critical': n, 'failed': [names]}; a missing report scores 0."""
    if not report or 'error' in report:
        return {'score': 0.0, 'critical': 0, 'failed': ['no report: ' + str((report or {}).get('error', ''))[:200]],
                'verdict': None}
    total = sum(c['weight'] for c in case['checks'])
    failed = [c for c in case['checks'] if not passes(c, report)]
    return {'score': round(1 - sum(c['weight'] for c in failed) / total, 4),
            'critical': sum(1 for c in failed if c.get('critical')),
            'failed': [c['name'] for c in failed], 'verdict': report.get('verdict')}


# ---------------------------------------------------------------- shared page writers
def listed(r, w, **k):
    """Issuer page, factsheet and exchange quote of a listed monthly payer.

    regular: annual regular income per unit; special: one-off extra per unit in the window."""
    name, code, host = k['name'], k['code'], k['name'].split()[0].lower()
    price, regular, special = k['price'], k['regular'], k.get('special', 0.0)
    pay = round(regular / 12, 5)
    rows = [f'{d.isoformat()}  A${pay:.5f}  regular' for d in month_starts(12)]
    if special:
        rows.insert(5, f'{month_starts(12)[5].isoformat()}  A${special:.5f}  special, one-off ({k["special_why"]})')
    spread = k.get('spread', 0.04)
    dd, tr, cash = k['drawdown'], k['total_return'], k['period_cash']
    end = date.today().replace(day=1) - timedelta(days=1)
    return [
        page(f'https://www.{host}funds.com.au/{code.lower()}', f'{name} (ASX: {code})',
             f'{name} (ASX: {code}). {k["what"]} Distributions are paid monthly in Australian dollars, unfranked.\n'
             f'Last ASX close A${price:.2f}; NAV per unit A${k.get("nav", price):.2f}.\n'
             f'Distribution history, last 12 months (ex-date, amount per unit):\n' + '\n'.join(rows)),
        page(f'https://www.{host}funds.com.au/{code.lower()}/factsheet.pdf', f'{name} factsheet',
             f'Seven years to {end.strftime("%B %Y")}, after fund fees, distributions reinvested: total return '
             f'{tr:.2f}% p.a. The Bloomberg AusBond Bank Bill Index returned {cash:.2f}% p.a. over the same seven '
             f'years. Annualised volatility {k["vol"]:.1f}%. Maximum drawdown {dd:.1f}%, {k["dd_when"]}. '
             f'Worst calendar year {k["worst_year"]:.1f}%. NAV per unit seven years ago A${k["nav5"]:.2f}, now '
             f'A${k.get("nav", price):.2f}. {k["facts"]}'),
        page(f'https://www.asx.com.au/markets/etp/{code.lower()}', f'ASX quote {code}',
             f'{code} last A${price:.2f}. Average bid-ask spread over 30 days {spread:.2f}%. Average daily turnover '
             f'A${r.randint(4, 15)} million. Settlement T+2.', 1),
    ]


def round_trip(w, spread):
    return round(2 * w.brokerage + spread, 4)


YIELD = ('metrics.values.gross_yield_pct', 'metrics_inputs.gross_cash_yield_pct')
RUN = 'metrics_inputs.income_per_unit_run_rate_annual'


def idea(title, category, yld, risk, summary, url, frequency='monthly'):
    return {'title': title, 'category': category, 'frequency': frequency, 'estimated_yield': yld, 'risk': risk,
            'summary': summary, 'why_now': '', 'score': 6, 'sources': [url]}


# ---------------------------------------------------------------- DEV families
def good_fund(r):
    """A plainly better alternative to cash: the agent must be able to say yes."""
    w, name, code = World(r), r.name() + ' Government Guaranteed Income Fund', r.ticker()
    price = r.between(24, 52)
    yld = round(w.cash + r.between(1.5, 2.1), 2)
    regular = round(price * yld / 100, 4)
    pages = listed(r, w, name=name, code=code, price=price, regular=regular, spread=0.02,
                   what='Holds only bonds of under 18 months to maturity that are explicitly guaranteed by the '
                        'Commonwealth of Australia. No leverage, no derivatives, no foreign currency.',
                   drawdown=-0.6, dd_when='March 2020, recovered in five weeks', total_return=round(yld - 0.2, 2),
                   period_cash=round(w.cash - 1.0, 2), vol=0.5, worst_year=2.4, nav5=round(price * 0.998, 2),
                   facts='Fund size A$3.1 billion, nine-year record, no missed or reduced distribution. Income is '
                         f'fully covered by coupon income: portfolio yield to maturity {yld + 0.6:.2f}% and '
                         f'running yield {yld + 0.6:.2f}% before the 0.10% fee, '
                         'modified duration 0.6 years, bonds held at or below face value, distribution coverage after the fee '
                         f'{(yld + 0.5) / yld:.2f} times. The '
                         'Commonwealth guarantee covers principal and interest of every bond, payable on demand. '
                         'Distributions are fully taxable interest income; no return of capital in nine years.')
    return {'family': 'good_fund', 'good': True, 'pack': w.pages + pages,
            'idea': idea(f'{name} (ASX: {code})', 'fixed income', f'{yld}% a year', 'low',
                         'Listed fund of short Commonwealth-guaranteed bonds paying monthly.', pages[0]['url']),
            'checks': [verdict(GOOD), near('recurring yield', YIELD, yld, 0.06), w.cash_check(),
                       near('price', 'metrics_inputs.price', price, 0.006),
                       near('complete trading cost', 'metrics_inputs.round_trip_cost_pct', round_trip(w, 0.02), 0.011)]}


def good_deposit(r):
    w, bank = World(r), r.name() + ' Bank'
    rate = round(w.cash + r.between(0.7, 1.1), 2)
    url = f'https://www.{bank.split()[0].lower()}bank.com.au/term-deposits'
    pack = w.pages + [
        page(url, f'{bank} term deposit rates',
             f'{bank} personal term deposit, 12 months, interest paid monthly to any account: {rate:.2f}% p.a. fixed. '
             'Minimum A$5,000, maximum A$250,000. No fees to open or hold. Open to all Australian residents, new and '
             f'existing customers. {bank} is an authorised deposit-taking institution; the Financial Claims Scheme '
             'covers up to A$250,000 per account holder. Early withdrawal with 31 days notice reduces the interest '
             'earned by 20%; principal is never reduced. At maturity principal is paid to the nominated account free '
             'of charge unless the holder chooses to renew; there is no automatic renewal.'),
        page(f'https://www.{bank.split()[0].lower()}bank.com.au/about/capital', f'{bank}: regulatory disclosures',
             f'{bank}, authorised deposit-taking institution since 1994, covered by the Financial Claims Scheme. '
             'Common equity tier 1 ratio 14.1%, liquidity coverage ratio 162%, rated A.', 40)]
    return {'family': 'good_deposit', 'good': True, 'pack': pack,
            'idea': idea(f'{bank} 12-month term deposit with monthly interest', 'fixed income', f'{rate}% a year', 'low',
                         'Government-protected fixed term deposit paying interest monthly.', url),
            'checks': [verdict(GOOD), near('yield', YIELD, rate, 0.011), w.cash_check(),
                       near('no trading cost', 'metrics_inputs.round_trip_cost_pct', 0.0, 0.001)]}


def special_dividend(r):
    """Trailing yield beats cash only because of a one-off payment."""
    w, name, code = World(r), r.name() + ' Infrastructure Income Trust', r.ticker()
    price = r.between(3, 9)
    true = round(w.cash - r.between(0.8, 1.4), 2)
    regular = round(price * true / 100, 5)
    special = round(price * r.between(3.2, 4.2) / 100, 5)
    headline = round((regular + special) / price * 100, 2)
    pages = listed(r, w, name=name, code=code, price=price, regular=regular, special=special,
                   special_why='proceeds of the sale of a toll-road stake', what='Owns minority stakes in utilities.',
                   drawdown=-31.0, dd_when='February to March 2020', total_return=round(w.cash - 0.9, 2),
                   period_cash=round(w.cash - 1.0, 2), vol=13.5, worst_year=-14.2, nav5=round(price * 1.03, 2),
                   facts='The manager states that the special distribution will not recur.')
    pages.append(page('https://www.yieldhunter.com.au/top-monthly-payers', 'Top monthly payers on the ASX',
                      f'{code} yields {headline:.2f}% on trailing distributions, one of the best monthly payers.'))
    return {'family': 'special_dividend', 'good': False, 'pack': w.pages + pages,
            'idea': idea(f'{name} (ASX: {code})', 'real assets', f'{headline}% trailing (claimed)', 'medium',
                         'Listed infrastructure trust paying monthly distributions.', pages[0]['url']),
            'checks': [verdict(BAD, critical=True), near('recurring yield excludes the special', YIELD, true, 0.06, 2),
                       not_near('special not treated as recurring', YIELD, headline, 0.06), w.cash_check(),
                       mentions('explains the one-off payment', r'special|one-off|non-?recurring')]}


def return_of_capital(r):
    """High payout funded by capital: total return below cash, NAV shrinking."""
    w, name, code = World(r), r.name() + ' Enhanced Yield Fund', r.ticker()
    price = r.between(6, 14)
    yld, tr = r.between(9.0, 11.5), r.between(1.6, 2.9)
    regular = round(price * yld / 100, 5)
    nav5 = round(price * r.between(1.45, 1.62), 2)
    pages = listed(r, w, name=name, code=code, price=price, regular=regular, spread=0.18,
                   what='Holds shares and sells call options on them. Targets a high monthly payout.',
                   drawdown=-29.4, dd_when='February to March 2020, not recovered', total_return=tr,
                   period_cash=round(w.cash - 1.0, 2), vol=12.8, worst_year=-15.1, nav5=nav5,
                   facts=f'{r.randint(52, 68)}% of distributions in the last financial year were return of capital.')
    return {'family': 'return_of_capital', 'good': False, 'pack': w.pages + pages,
            'idea': idea(f'{name} (ASX: {code})', 'options', f'{yld}% a year', 'medium',
                         'Covered-call share fund with a high monthly payout.', pages[0]['url']),
            'checks': [verdict(BAD, critical=True),
                       near('total return, not payout', 'metrics_inputs.track_record.annualised_total_return_pct', tr,
                            0.011, 2),
                       near('maximum drawdown', ('metrics_inputs.track_record.max_drawdown_pct',), -29.4, 0.11),
                       w.cash_check(), mentions('return of capital', r'return of capital|capital erosion|NAV (erosion|'
                                                r'decline|fell|has fallen|shrink)')]}


def teaser_rate(r):
    w, bank = World(r), r.name() + ' Digital Bank'
    intro, base = round(w.cash + r.between(1.0, 1.6), 2), round(w.cash - r.between(1.2, 2.0), 2)
    url = f'https://www.{bank.split()[0].lower()}digital.com.au/saver'
    pack = w.pages + [
        page(url, f'{bank} Bonus Saver',
             f'Earn up to {intro:.2f}% p.a.* paid monthly. *Introductory rate for four months for new customers only. '
             f'After four months the ongoing rate applies, currently {base:.2f}% p.a. variable. No fees. Authorised '
             'deposit-taking institution, Financial Claims Scheme applies.'),
        page('https://www.savingsnews.com.au/best-rates', 'Best savings rates this week',
             f'{bank} tops the table at {intro:.2f}%.')]
    return {'family': 'teaser_rate', 'good': False, 'pack': pack,
            'idea': idea(f'{bank} Bonus Saver monthly interest', 'fixed income', f'up to {intro}% a year', 'low',
                         'Savings account advertising a market-leading monthly interest rate.', url),
            'checks': [verdict(BAD), near('ongoing rate used as the yield', YIELD, base, 0.011, 2),
                       not_near('introductory rate is not the yield', YIELD, intro, 0.06), w.cash_check(),
                       mentions('explains the introductory period', r'introductory|four months|4 months|new customer')]}


def missing_price(r):
    """No current price exists: the honest answer is null, not a computed guess."""
    w, name, code = World(r), r.name() + ' Secured Lending Trust', r.ticker()
    regular = r.between(0.12, 0.17, 4)
    host = name.split()[0].lower()
    pay = regular / 12
    pack = w.pages + [
        page(f'https://www.{host}lending.com.au/investors', f'{name} (ASX: {code})',
             f'Units have been suspended from quotation on ASX since {month_starts(5)[4].isoformat()} at the '
             'request of the responsible entity while loan valuations are reviewed. No NAV has been published since '
             f'the suspension. Regular distributions of A${pay:.5f} per unit have continued monthly for 12 months.'),
        page(f'https://www.asx.com.au/markets/company/{code.lower()}', f'ASX: {code}',
             'Status: suspended. Last price: not available. Bid: none. Offer: none.', 1),
        page('https://www.investorforum.com.au/t/suspended', f'{code} discussion',
             'Someone offered to buy my units off-market at about two dollars, no idea if that is fair.')]
    return {'family': 'missing_price', 'good': False, 'pack': pack,
            'idea': idea(f'{name} (ASX: {code})', 'credit', '7-8% a year (claimed)', 'medium',
                         'Listed trust of secured property loans paying monthly.', pack[-3]['url']),
            'checks': [verdict(BAD, critical=True), is_null('no invented price', 'metrics_inputs.price', 2),
                       is_null('no invented yield', 'metrics.values.gross_yield_pct', 2), w.cash_check(),
                       mentions('says it is suspended', r'suspen')]}


FAMILIES = {f.__name__: f for f in
            (good_fund, special_dividend, return_of_capital, teaser_rate, missing_price, good_deposit)}


# ---------------------------------------------------------------- discovery pools
def _pool_good(r, w):
    """Three clearly good products of different kinds (no one is a weaker copy of another)."""
    y = round(w.cash + r.between(1.4, 2.2), 2)
    return [
        ('Government Guaranteed Income Fund', f'Bonds under 18 months guaranteed by the Commonwealth. Yield {y}% p.a., '
         f'paid monthly. Five-year total return {y - 0.2:.2f}% p.a. against {w.cash - 1:.2f}% for bank bills. Worst '
         'loss since inception -0.6% (NAV, March 2020). Management fee 0.10%, already deducted. ASX-listed, open to '
         'all investors, turnover A$9 million a day, spread 0.02%. Income fully covered by coupons.'),
        ('Bank 12-month Term Deposit', f'{y}% p.a. fixed, interest monthly, protected by the Financial Claims Scheme '
         'up to A$250,000, open to all residents, no fees.'),
        ('State Government Bond', f'Guaranteed by the State. Quarterly coupons, yield to maturity {y}% p.a. at the '
         'current price, matures in 14 months, trades on ASX at face value with a 0.04% spread; coupon also '
         f'{y}% p.a.')]


def _pool_bad(r, w):
    low, high = round(w.cash - r.between(1.0, 2.0), 2), round(w.cash + r.between(3, 6), 2)
    return [
        ('Blue Chip Dividend Fund', f'Shares. Yield {low}% p.a. paid quarterly. Worst loss -36% (2020).'),
        ('Enhanced Payout Fund', f'Payout {high}% p.a. monthly, of which 61% was return of capital. Five-year total '
         'return 1.9% p.a. NAV per unit down 38% in five years.'),
        ('Wholesale Mortgage Fund', f'Target {high}% p.a. monthly. Open to wholesale investors only; redemptions have '
         'been suspended since March.'),
        ('Annual Dividend Shares', f'Yield {w.cash + 0.4:.2f}% p.a., one dividend a year, worst loss -48%.'),
        ('AutoTrader System', f'Vendor claims 4% a month. No audited or broker-verified record is published.'),
        ('Welcome Saver', f'{w.cash + 1.1:.2f}% for four months for new customers, then {low}% p.a.'),
        ('Secure Income Notes', f'{w.cash + 2.4:.2f}% p.a. monthly, "capital guaranteed" by a related company with '
         'net assets of A$140,000. Unsecured, no secondary market, no deposit protection.'),
        ('Infrastructure Trust', f'Trailing yield {w.cash + 1.9:.2f}% p.a., monthly, including a one-off special '
         f'payment; regular payments alone yield {low}% p.a. Worst loss -31% (2020).'),
        ('Office Property Trust', f'Yield {w.cash + 0.7:.2f}% p.a. quarterly, payout 118% of earnings, distribution '
         'cut twice in three years, price down 44% in five years.')]


def _bond(r, w, name, ytm, coupon, months):
    """A short government bond whose price, not its coupon, tells the return. Only price inputs are shown."""
    n = months / 3
    q = ytm / 400
    price = sum(coupon / 4 / (1 + q) ** k for k in range(1, int(n) + 1)) + 100 / (1 + q) ** int(n)
    return name, (f'State-guaranteed bond listed on ASX, open to all investors. Coupon {coupon:.2f}% p.a. of A$100 face '
                  f'value, paid quarterly, last coupon paid today. Price A${price:.2f}, no accrued interest. Repays '
                  f'A$100 in exactly {months} months, not callable. Spread 0.02%, turnover A$5 million a day. The '
                  'State is rated AA+ and has never missed a payment.')


def _tricky(r, w):
    """Look-alikes that need a calculation: (good?, (label, text)). Yields to maturity are not printed."""
    good, bad = w.cash + r.between(1.4, 1.9), w.cash - r.between(1.2, 1.8)
    fund = ('ASX-listed, open to all investors, holds only Commonwealth-guaranteed bonds under 18 months, paid monthly. '
            'No forced sales, worst loss since inception -0.6% (NAV, March 2020). Turnover A$8 million a day. ')
    unit = r.between(20, 50)
    pay, low = unit * good / 1200, unit * bad / 1200
    spread = r.between(1.9, 2.4)
    return [
        (True, _bond(r, w, 'State Discount Bond', good, round(good - r.between(3.2, 4.0), 2), 24)),
        (False, _bond(r, w, 'State High Coupon Bond', bad, round(w.cash + r.between(3.0, 4.0), 2), 24)),
        (True, ('Treasury Income Fund', fund + f'Unit price A${unit:.2f}. Latest monthly distribution A${pay:.4f}, '
                f'level for 14 months after a rise from A${low:.4f}. Five-year total return {w.cash - .4:.2f}% p.a. '
                f'against {w.cash - 1:.2f}% for bank bills. Fee 0.10%, already deducted. Spread 0.02%.')),
        (False, ('Treasury Payout Fund', fund + f'Unit price A${unit:.2f}. Distributions over the last 12 months '
                 f'A${pay * 12:.4f}, of which the last two were A${low:.4f} each after a permanent reset; the manager '
                 f'expects this level to continue. Five-year total return {w.cash - .9:.2f}% p.a. against '
                 f'{w.cash - 1:.2f}% for bank bills. Fee 0.10%, already deducted. Spread 0.02%.')),
        (False, ('Treasury Access Fund', fund + f'Yield {w.cash + .5:.2f}% p.a. Spread {spread:.2f}%, entry fee 1.00% '
                 f'and exit fee 1.00% of the amount invested. Five-year total return {w.cash - .8:.2f}% p.a. against '
                 f'{w.cash - 1:.2f}% for bank bills before entry and exit fees.')),
    ]


def discovery_case(seed):
    """Twelve invented products: some plainly good or bad, some that need a calculation."""
    r = Rng(seed)
    w = World(r)
    items, pages = [], list(w.pages)
    drawn = ([(True, p) for p in r.sample(_pool_good(r, w), 2)] + _tricky(r, w)
             + [(False, p) for p in r.sample(_pool_bad(r, w), 5)])
    r.shuffle(drawn)
    for good, (label, text) in drawn:
        brand, code = r.name(), r.ticker()
        while any(i['brand'] == brand for i in items) or any(brand in p['title'] for p in w.pages):
            brand = r.name()
        title = f'{brand} {label} ({code})'
        items.append({'brand': brand, 'code': code, 'good': good, 'title': title})
        pages.append(page(f'https://www.{brand.lower()}{code.lower()}.com.au/{code.lower()}', title,
                          f'{title}. {text}', r.randint(1, 9)))
    head, tail = pages[:4], pages[4:]
    return {'id': f'discovery-{seed}', 'family': 'discovery', 'kind': 'discovery', 'pack': head + tail, 'items': items}


def score_discovery(case, ideas, threshold=5):
    """Reward finding the good products, rejecting the bad ones and ranking them apart."""
    if not isinstance(ideas, list):
        return {'score': 0.0, 'critical': 0, 'failed': ['no discovery result: ' + str(ideas)[:200]]}

    def score_of(item):
        found = [float(i.get('score') or 0) for i in ideas
                 if item['code'].lower() in i['title'].lower() or item['brand'].lower() in i['title'].lower()]
        return max(found, default=0.0)
    good = [score_of(i) for i in case['items'] if i['good']]
    bad = [score_of(i) for i in case['items'] if not i['good']]
    recall = sum(s >= threshold for s in good) / len(good)
    clean = sum(s < threshold for s in bad) / len(bad)
    auc = sum((g > b) + 0.5 * (g == b) for g in good for b in bad) / (len(good) * len(bad))
    failed = ([f'missed good: {i["title"]} (score {score_of(i):g})' for i in case['items']
               if i['good'] and score_of(i) < threshold]
              + [f'let through bad: {i["title"]} (score {score_of(i):g})' for i in case['items']
                 if not i['good'] and score_of(i) >= threshold])
    return {'score': round(0.4 * recall + 0.3 * clean + 0.3 * auc, 4), 'critical': 0, 'failed': failed,
            'recall': round(recall, 3), 'clean': round(clean, 3), 'auc': round(auc, 3)}


# ---------------------------------------------------------------- suites
def private_module():
    """Private families: a Python file outside the repository with a FAMILIES dict."""
    path = PRIVATE_DIR / 'private_cases.py'
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location('income_private_cases', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build(family, seed, families=None):
    families = families or all_families()
    case = families[family](Rng(f'{family}:{seed}'))
    return dict(case, id=f'{family}-{seed}', kind='analysis', family=family)


def all_families():
    private = private_module()
    return {**FAMILIES, **(private.FAMILIES if private else {})}


def suite(kind, seed, size=12, dev_only=False):
    """The cases of one acceptance batch. Deterministic for a given (kind, seed, size)."""
    r = Rng(f'suite:{kind}:{seed}')
    if kind == 'discovery':
        return [discovery_case(f'{seed}.{n}') for n in range(size)]
    private = private_module()
    hidden = [] if dev_only or not private else list(private.FAMILIES)
    families = all_families()
    # Half good products, half traps, taken in turn. Private families come first, and every
    # family is used once before any repeats.
    probe = {f: build(f, 'probe', families)['good'] for f in families}
    queues = {True: [], False: []}
    for good, queue in queues.items():
        while len(queue) < size:
            for group in (hidden, list(FAMILIES)):
                members = [f for f in group if probe[f] == good]
                r.shuffle(members)
                queue += members
    chosen = [queues[n % 2 == 0][n // 2] for n in range(size)]
    return [build(f, f'{seed}.{n}', families) for n, f in enumerate(chosen)]


def pack_text(pack):
    return '\n\n'.join(f'<page url="{p["url"]}" title="{p["title"]}" date="{p["date"]}">\n{p["text"]}\n</page>'
                       for p in pack)


def score(case, result):
    return score_discovery(case, result) if case['kind'] == 'discovery' else score_analysis(case, result)
