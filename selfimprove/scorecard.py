"""PROTECTED: deterministic quality scorecard for an executive summary.

Scores what can be checked without a model: are the key figures filled in, are they
grounded in the research notes (a figure the notes do not contain earns nothing), how
many distinct and primary sources back the report, and is the summary complete and valid.
This only monitors live research; it does not decide releases (gate.py does), because it
measures form, not whether the analysis is right. "unknown" is counted but costs nothing:
penalising it would reward invented figures.
"""

import json
import re
import time
from urllib.parse import urlparse

TEXT_FIELDS = ('one_liner', 'verdict_reason', 'risk_summary', 'worst_case', 'tax_notes',
               'how_it_works', 'key_risks', 'evidence_highlights', 'getting_started', 'kill_criteria')
INCOME_FIELDS = ('expected_range', 'example')
# Secondary sites: useful as cross-checks, not as primary evidence.
AGGREGATORS = ('canstar', 'finder.com', 'mozo', 'ratecity', 'yahoo', 'investing.com', 'seekingalpha',
               'reddit', 'wikipedia', 'fool.com', 'stockanalysis', 'dividendmax', 'digrin', 'macrotrends',
               'simplywall.st', 'marketindex', 'marketscreener', 'tradingview', 'morningstar',
               'investopedia', 'youtube', 'medium.com', 'substack', 'quora', 'nerdwallet', 'bankrate')
WEIGHTS = {'completeness': 0.20, 'figures': 0.30, 'grounding': 0.20, 'sources': 0.10,
           'primary': 0.10, 'open_questions': 0.10}
TABLE = """CREATE TABLE IF NOT EXISTS quality_scores (
    id INTEGER PRIMARY KEY, idea_id INTEGER, version TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL, improvement_id INTEGER, run_tag TEXT NOT NULL DEFAULT '',
    composite REAL NOT NULL, scores TEXT NOT NULL, at REAL NOT NULL)"""


def _number_forms(value):
    v = abs(float(value))
    forms = {f'{v:g}', f'{v:.2f}', f'{v:,.2f}'}
    if round(v, 1) == v:
        forms.add(f'{v:.1f}')
    if v == int(v):
        forms |= {str(int(v)), f'{int(v):,}'}
    return {f for f in forms if f not in ('0', '0.0', '0.00')}


def grounded(value, notes_text):
    """True when the number appears in the research notes (in a common written form)."""
    try:
        forms = _number_forms(value)
    except (TypeError, ValueError):
        return False
    # Whole numbers only: 10.5 must not match "10.57", 10 must not match "10.5".
    return any(re.search(r'(?<![\d.])' + re.escape(f) + r'(?!\d|\.\d)', notes_text) for f in forms)


def _core_figures(report):
    m = report.get('metrics_inputs') or {}
    tr = m.get('track_record') or {}
    cb = m.get('cash_benchmark') or {}
    income = m.get('price') if m.get('price') is not None else m.get('gross_cash_yield_pct')
    return {'price_or_yield': income, 'payments_per_year': m.get('payments_per_year'),
            'round_trip_cost_pct': m.get('round_trip_cost_pct'),
            'cash_benchmark_rate': cb.get('rate_pct') if isinstance(cb, dict) else None,
            'track_record_return': tr.get('annualised_total_return_pct') if isinstance(tr, dict) else None,
            'track_record_drawdown': tr.get('max_drawdown_pct') if isinstance(tr, dict) else None}


def _filled(v):
    if isinstance(v, (list, tuple)):
        return any(str(x).strip() for x in v)
    return bool(str(v or '').strip())


def score_report(report, notes_text):
    """Return {'composite': 0-100, 'valid': bool, metric: 0-1 ..., 'detail': {...}}."""
    report = report or {}
    valid = (str(report.get('verdict', '')).lower() in {'pursue', 'pilot', 'watch', 'avoid'}
             and isinstance(report.get('risk_rating'), int) and 1 <= report['risk_rating'] <= 5)
    income = report.get('income') or {}
    text_ok = [_filled(report.get(f)) for f in TEXT_FIELDS] + [_filled(income.get(f)) for f in INCOME_FIELDS]
    figures = _core_figures(report)
    numeric = {k: v for k, v in figures.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    grounded_keys = [k for k, v in numeric.items() if grounded(v, notes_text)]
    urls = [s.get('url', '') for s in report.get('sources') or [] if isinstance(s, dict)]
    domains = {urlparse(u).netloc.lower().removeprefix('www.') for u in urls if u.startswith('http')}
    domains.discard('')
    primary = [d for d in domains if not any(a in d for a in AGGREGATORS)]
    summary_text = json.dumps({k: v for k, v in report.items()
                               if k not in ('metrics', 'metrics_inputs', 'key_figures', 'sources')})
    unknowns = len(re.findall(r'\bunknown\b', summary_text, re.I))
    open_q = len(report.get('open_questions') or [])
    scores = {
        'completeness': sum(text_ok) / len(text_ok),
        # Figures count only when the research notes contain them.
        'figures': len(grounded_keys) / len(figures),
        'grounding': (len(grounded_keys) / len(numeric)) if numeric else 0.0,
        'sources': min(len(domains), 10) / 10,
        'primary': (len(primary) / len(domains)) if domains else 0.0,
        'open_questions': 1.0 if open_q <= 4 else max(0.0, 1 - (open_q - 4) / 8),
    }
    composite = 100 * sum(WEIGHTS[k] * scores[k] for k in WEIGHTS) if valid else 0.0
    return dict(scores, composite=round(composite, 1), valid=valid,
                detail={'figures': figures, 'grounded': grounded_keys, 'domains': len(domains),
                        'primary_domains': len(primary), 'unknowns': unknowns, 'open_questions': open_q})


def notes_text(db, idea_id):
    return '\n\n'.join(r[0] for r in db.execute('SELECT body FROM notes WHERE idea_id=?', (idea_id,)))


def ensure_table(db):
    db.execute(TABLE)
    db.commit()


def record(db, idea_id, version, source, result, improvement_id=None, run_tag=''):
    ensure_table(db)
    db.execute("""INSERT INTO quality_scores(idea_id,version,source,improvement_id,run_tag,composite,scores,at)
               VALUES(?,?,?,?,?,?,?,?)""", (idea_id, version, source, improvement_id, run_tag,
                                            result['composite'], json.dumps(result), time.time()))
    db.commit()
