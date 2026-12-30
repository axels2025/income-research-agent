"""Validated, non-secret configuration. Secrets come from the environment only."""

from pathlib import Path
import re
import tomllib

RUNTIME_DEFAULTS = dict(
    interval_seconds=300,
    discovery_hours=8,
    max_model_calls_per_day=0,  # 0 = no daily cap (calls are still counted)
    max_attempts=3,
    lease_seconds=900,
    max_ideas_per_discovery=8,
    feed_items_per_query=6,
    max_output_tokens=8000,
    model_timeout_seconds=600,       # one research stage
    discovery_timeout_seconds=1500,  # discovery searches far wider and takes longer
)


def load_settings(path):
    config = tomllib.loads(Path(path).read_text())
    runtime = config.setdefault('runtime', {})
    for key, value in RUNTIME_DEFAULTS.items():
        runtime.setdefault(key, value)
        minimum = 0 if key == 'max_model_calls_per_day' else 1
        if not isinstance(runtime[key], int) or runtime[key] < minimum:
            raise ValueError(f'runtime.{key} must be a positive integer')
    if runtime['lease_seconds'] < 300:
        raise ValueError('runtime.lease_seconds must be at least 300')
    if runtime['lease_seconds'] <= max(runtime['model_timeout_seconds'], runtime['discovery_timeout_seconds']):
        raise ValueError('runtime.lease_seconds must exceed the model and discovery timeouts')
    runtime.setdefault('backend', 'codex')
    if runtime['backend'] not in {'codex', 'none'}:
        raise ValueError('runtime.backend must be codex or none')
    # Empty means the Codex CLI's built-in default, which can change with a CLI update.
    for key, pattern in (('model', r'[\w.:-]*'), ('reasoning_effort', r'(minimal|low|medium|high|xhigh)?')):
        value = runtime.setdefault(key, '')
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise ValueError(f'runtime.{key} is not valid')
    runtime.setdefault('web_search', True)
    if not isinstance(runtime['web_search'], bool):
        raise ValueError('runtime.web_search must be a boolean')

    profile = config.setdefault('profile', {})
    profile.setdefault('jurisdiction', 'Not specified')
    profile.setdefault('currency', 'USD')
    profile.setdefault('risk_tolerance', 'conservative')
    profile.setdefault('goal', 'Reliable monthly or quarterly income with capital preservation')
    profile.setdefault('capital', 'Not specified')
    constraints = profile.setdefault('constraints', [])
    if not isinstance(constraints, list) or any(
        not (isinstance(c, str) or (isinstance(c, dict) and set(c) == {'owner_work'}
                                    and isinstance(c['owner_work'], str)))
        for c in constraints
    ):
        raise ValueError('profile.constraints must list strings or owner_work text')
    profile.setdefault('marginal_tax_rate', 0.32)
    profile.setdefault('tax_rates_for_sensitivity', [0.0, 0.32, 0.47])
    assets = profile.setdefault('owned_assets', [])
    if not isinstance(assets, list) or any(not isinstance(a, str) or not a.strip() for a in assets):
        raise ValueError('profile.owned_assets must list nonempty asset names')
    rates = profile['tax_rates_for_sensitivity']
    if not isinstance(rates, list) or not rates:
        raise ValueError('profile.tax_rates_for_sensitivity must be a nonempty list')
    for name, rate in [('marginal_tax_rate', profile['marginal_tax_rate'])] + [
            ('tax_rates_for_sensitivity', r) for r in rates]:
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not 0 <= rate <= 0.6:
            raise ValueError(f'profile.{name} must be a fraction between 0 and 0.6 (e.g. 0.32)')

    discovery = config.setdefault('discovery', {})
    venues = discovery.setdefault('venues', [])
    if not isinstance(venues, list) or any(
        not isinstance(v, dict) or any(
            not isinstance(v.get(key), str) or not v[key].strip()
            for key in ('name', 'instruction')
        ) for v in venues
    ):
        raise ValueError('discovery.venues requires a list of named venues with search instructions')
    floor = discovery.setdefault('min_research_score', 5)
    if type(floor) not in (int, float) or not 0 <= floor <= 10:
        raise ValueError('discovery.min_research_score must be a number from 0 to 10')
    exploration = discovery.setdefault("min_exploration_score", min(3, floor))
    if type(exploration) not in (int, float) or not 0 <= exploration <= floor:
        raise ValueError("discovery.min_exploration_score must be between 0 and min_research_score")
    discovery.setdefault('queries', [])
    discovery.setdefault('feeds', [])
    discovery.setdefault('seed_ideas', [])
    discovery.setdefault('themes', [])
    discovery.setdefault('baseline_ideas', [])
    for key in ('queries', 'feeds', 'seed_ideas', 'themes', 'baseline_ideas'):
        if not isinstance(discovery[key], list) or not all(
            isinstance(v, str) and v.strip() for v in discovery[key]
        ):
            raise ValueError(f'discovery.{key} must be a list of nonempty strings')
    for feed in discovery['feeds']:
        if not feed.startswith('https://'):
            raise ValueError('discovery.feeds must be https URLs')

    notify = config.setdefault('notify', {})
    notify.setdefault('per_idea', True)
    notify.setdefault('daily_digest', True)
    notify.setdefault('daily_digest_hour', 8)  # local time on this Mac
    notify.setdefault('per_idea_verdicts', ['pursue', 'pilot'])
    verdicts = notify['per_idea_verdicts']
    if not isinstance(verdicts, list) or not set(verdicts) <= {'pursue', 'pilot', 'watch', 'avoid'}:
        raise ValueError('notify.per_idea_verdicts must list verdicts from pursue, pilot, watch, avoid')
    for key in ('per_idea', 'daily_digest'):
        if not isinstance(notify[key], bool):
            raise ValueError(f'notify.{key} must be true or false')
    hour = notify['daily_digest_hour']
    if isinstance(hour, bool) or not isinstance(hour, int) or not 0 <= hour <= 23:
        raise ValueError('notify.daily_digest_hour must be an hour 0-23')
    return config
