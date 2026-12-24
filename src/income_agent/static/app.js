'use strict';
// All model and web text is rendered with textContent; never innerHTML.
const $ = (id) => document.getElementById(id);
let token = sessionStorage.getItem('income-token') || '';
let state = null;
let filter = 'all';
let selectedId = null;
let detail = null;
let detailFetchedAt = 0;
let refreshing = false;

const node = (tag, text, cls) => { const el = document.createElement(tag); if (text !== undefined && text !== null) el.textContent = String(text); if (cls) el.className = cls; return el; };
const stamp = (s) => new Date(s * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'});
const STATUS_LABELS = {researching: 'Researching', queued: 'Up next', discovered: 'Waiting', complete: 'Researched', dismissed: 'Dismissed'};

async function api(path, options = {}) {
  const response = await fetch(path, {...options, headers: {'Authorization': 'Bearer ' + token, ...(options.headers || {})}});
  if (response.status === 401 || response.status === 403) { $('login').hidden = false; throw new Error('Connect with your dashboard token to see live research.'); }
  if (!response.ok) { const p = await response.json().catch(() => ({})); throw new Error(p.error || 'The agent could not complete this request.'); }
  return response;
}
const post = (path, body) => api(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
function showError(e) { $('error').hidden = false; $('error').textContent = e.message; }

function safeLink(url, text) {
  try {
    const u = new URL(url);
    if (u.protocol !== 'https:' && u.protocol !== 'http:') return node('span', text || url);
    const a = node('a', text || u.hostname + u.pathname);
    a.href = u.href; a.target = '_blank'; a.rel = 'noopener noreferrer';
    return a;
  } catch (_) { return node('span', text || url); }
}

// Minimal Markdown → DOM (headings, bullets, numbered lists, bold, links). Text only.
function inline(target, text) {
  const pattern = /\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)|(https?:\/\/[^\s)<>\]]+)/g;
  let last = 0, m;
  while ((m = pattern.exec(text))) {
    if (m.index > last) target.append(document.createTextNode(text.slice(last, m.index)));
    if (m[1]) target.append(node('strong', m[1]));
    else if (m[2]) target.append(safeLink(m[3], m[2]));
    else target.append(safeLink(m[4].replace(/[.,;:]+$/, ''), null));
    last = pattern.lastIndex;
  }
  if (last < text.length) target.append(document.createTextNode(text.slice(last)));
  return target;
}
function markdown(text) {
  const root = node('div', undefined, 'md');
  let list = null;
  for (const raw of String(text || '').split('\n')) {
    const line = raw.trimEnd();
    const bullet = line.match(/^\s*[-*•]\s+(.*)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    const heading = line.match(/^#{1,6}\s+(.*)$/);
    if (bullet || numbered) {
      const tag = bullet ? 'UL' : 'OL';
      if (!list || list.tagName !== tag) { list = document.createElement(tag); root.append(list); }
      list.append(inline(node('li'), (bullet || numbered)[1]));
      continue;
    }
    list = null;
    if (!line.trim() || /^[-*_]{3,}$/.test(line.trim())) continue;
    if (heading) root.append(inline(node('h4'), heading[1].replace(/\*\*/g, '')));
    else if (line.startsWith('|')) root.append(node('p', line, 'mono'));
    else root.append(inline(node('p'), line));
  }
  return root;
}

function renderProfile(p) {
  const root = $('profile'); root.replaceChildren();
  for (const [label, value] of [['Jurisdiction', p.jurisdiction], ['Currency', p.currency], ['Risk tolerance', p.risk_tolerance], ['Goal', p.goal], ['Capital', p.capital]]) {
    const row = node('div'); row.append(node('dt', label), node('dd', value)); root.append(row);
  }
}

function renderNotices(s) {
  const root = $('notices'); root.replaceChildren();
  if (s.config_problems.length) root.append(node('div', 'Codex is not configured: ' + s.config_problems.join('; ') + '. Export OPENAI_API_KEY (or use scripts/with-keychain.sh) and restart the worker.', 'notice'));
  if (s.web_search_problem) {
    const n = node('div', undefined, 'notice');
    n.append(node('span', 'Codex web search is unavailable, so research is using news/RSS headlines only (shallower). Detail: ' + s.web_search_problem));
    const b = node('button', 'Try web search again'); b.onclick = () => control('clear_web_search_problem'); n.append(b);
    root.append(n);
  }
}

function renderCurrent(s) {
  const cur = s.current;
  $('current-heading').textContent = cur ? cur.title : 'No idea in research';
  const pipeline = $('pipeline'); pipeline.replaceChildren();
  let stage = -1, blocked = false;
  if (cur) {
    stage = 1 + cur.steps_done.length;
    blocked = Boolean(cur.task && ['blocked', 'failed'].includes(cur.task.status));
  }
  s.stages.forEach((label, i) => {
    const cls = i < stage ? 'passed' : i === stage ? (blocked ? 'blocked' : 'current') : 'pending';
    const li = node('li', undefined, cls);
    li.append(node('span', i < stage ? '✓' : String(i + 1), 'stage-mark'), node('span', label), node('small', i < stage ? 'Done' : i === stage ? (blocked ? 'Needs attention' : cur.task?.status === 'running' ? 'Working now' : 'Next') : ''));
    if (i === stage) li.setAttribute('aria-current', 'step');
    pipeline.append(li);
  });
  let context = 'The next idea is picked automatically: your own ideas first, then the highest-scoring discovery.';
  if (cur?.task) {
    const t = cur.task;
    if (t.status === 'running') context = 'Working on: ' + t.title + (s.web_search ? ' · searching the web' : ' · using news feeds');
    else if (t.status === 'ready') context = (t.error ? t.error + ' · ' : '') + (t.available_at > s.now ? 'Resumes ' + stamp(t.available_at) : 'Starts on the next worker tick');
    else context = t.title + ': ' + (t.error || t.status);
  }
  $('current-context').textContent = context;
  const remaining = Math.max(0, Math.ceil((s.heartbeat + s.interval_seconds - s.now) / 60));
  $('clock').textContent = s.paused ? 'Paused' : !s.worker_online ? 'Worker offline — run ./agent worker' : cur?.task?.status === 'running' ? 'Executing now' : 'Next check in ~' + remaining + ' min';
}

function visibleIdeas() {
  return state.ideas.filter(i => filter === 'all' ? i.status !== 'dismissed' : filter === 'waiting' ? ['queued', 'discovered', 'researching'].includes(i.status) : i.status === filter);
}

function renderIdeas() {
  const root = $('ideas'); root.replaceChildren();
  const ideas = visibleIdeas();
  const counts = state.ideas.reduce((a, i) => (a[i.status] = (a[i.status] || 0) + 1, a), {});
  $('idea-count').textContent = `${state.ideas.length} found · ${counts.complete || 0} researched`;
  if (!ideas.length) root.append(node('p', state.ideas.length ? 'No ideas in this view.' : 'No ideas yet. The first discovery run starts when the worker runs.', 'empty'));
  for (const idea of ideas) {
    const row = node('button', undefined, 'idea' + (idea.id === selectedId ? ' selected' : ''));
    row.type = 'button';
    const top = node('div', undefined, 'idea-top');
    top.append(node('strong', idea.title));
    top.append(idea.verdict ? node('span', idea.verdict.toUpperCase(), 'verdict ' + idea.verdict) : node('span', STATUS_LABELS[idea.status] || idea.status, 'status ' + idea.status));
    row.append(top);
    if (idea.summary) row.append(node('p', idea.summary.length > 170 ? idea.summary.slice(0, 167) + '…' : idea.summary));
    const chips = node('div', undefined, 'chips');
    for (const c of [idea.category, idea.frequency, idea.expected_range || idea.estimated_yield, idea.risk && 'risk: ' + idea.risk, idea.origin === 'baseline' ? 'low-risk baseline' : idea.origin === 'owner' ? 'your idea' : 'score ' + Number(idea.score).toFixed(0) + '/10']) if (c) chips.append(node('span', c, 'chip'));
    row.append(chips);
    row.onclick = () => select(idea.id);
    root.append(row);
  }
}

async function select(id) {
  selectedId = id; detail = null; renderIdeas();
  await loadDetail(true);
}

async function loadDetail(force) {
  if (!selectedId) return;
  const idea = state?.ideas.find(i => i.id === selectedId);
  const stale = Date.now() - detailFetchedAt > (idea?.status === 'researching' ? 8000 : 60000);
  if (!force && detail && detail.id === selectedId && detail.status === idea?.status && !stale) return;
  try {
    detail = await (await api('/api/ideas/' + selectedId)).json();
    detailFetchedAt = Date.now();
    renderReport();
  } catch (e) { showError(e); }
}

function section(root, title, items, ordered) {
  if (!items || !items.length) return;
  root.append(node('h3', title));
  const list = document.createElement(ordered ? 'ol' : 'ul');
  for (const item of items) list.append(inline(node('li'), item));
  root.append(list);
}
function para(root, title, text) {
  if (!text || text === 'Not stated') return;
  root.append(node('h3', title)); root.append(inline(node('p', undefined, 'body'), text));
}

function dataTable(columns, rows) {
  const table = node('table', undefined, 'metrics');
  const head = node('tr');
  for (const c of columns) head.append(node('th', c));
  const thead = node('thead'); thead.append(head); table.append(thead);
  const body = node('tbody');
  for (const row of rows) { const tr = node('tr'); for (const c of row) tr.append(node('td', c)); body.append(tr); }
  table.append(body);
  return table;
}
// Computed key numbers (reports from v0.2.0 on); older reports have no metrics.
function renderMetrics(root, m) {
  if (!m || typeof m !== 'object') return;
  root.append(node('h3', 'Key numbers (computed)'));
  const rows = Array.isArray(m.rows) ? m.rows : [];
  if (rows.length) root.append(dataTable(['Measure', 'Value', 'Basis'], rows.map((r) => [r.label, r.value, r.basis])));
  else if (!m.tables?.length) root.append(node('p', 'No figures could be computed from the extracted inputs.', 'muted'));
  for (const t of Array.isArray(m.tables) ? m.tables : []) {
    root.append(node('h3', t.title, 'sub'));
    root.append(dataTable(t.columns || [], t.rows || []));
    if (t.note) root.append(node("p", t.note, "muted"));
  }
  if (m.assumptions?.length) {
    const ul = node('ul', undefined, 'muted');
    for (const a of m.assumptions) ul.append(node('li', a));
    root.append(node('h3', 'Assumptions', 'sub'), ul);
  }
  if (m.warnings?.length) {
    const box = node('div', undefined, 'callout warn');
    box.append(node('strong', `Checks (${m.warnings.length})`));
    const ul = node('ul');
    for (const w of m.warnings) ul.append(node('li', w));
    box.append(ul); root.append(box);
  }
  // Figure sources (v0.4.0 key-figures check): field, value, link (https only), as-of date.
  const prov = m.inputs && typeof m.inputs === 'object' ? m.inputs._provenance : null;
  if (prov && typeof prov === 'object' && Object.keys(prov).length) {
    root.append(node('h3', 'Figure sources', 'sub'));
    const ul = node('ul', undefined, 'figure-sources');
    for (const [field, p] of Object.entries(prov)) {
      if (!p || typeof p !== 'object') continue;
      const li = node('li');
      li.append(node('code', field), document.createTextNode(' = ' + String(p.value ?? '?') + ' · '));
      const src = typeof p.source === 'string' ? p.source : '';
      if (src.startsWith('https://')) {
        const a = node('a', src.replace(/^https:\/\//, '').slice(0, 80));
        a.href = src; a.target = '_blank'; a.rel = 'noopener noreferrer';
        li.append(a);
      } else li.append(document.createTextNode(src || 'no source'));
      li.append(document.createTextNode(' · as of ' + String(p.as_of || '?')));
      ul.append(li);
    }
    root.append(ul);
  }
  const inputs = m.inputs && typeof m.inputs === 'object' ? Object.entries(m.inputs).filter(([k]) => !k.startsWith('_')) : [];
  if (inputs.length) {
    const det = node('details', undefined, 'metric-inputs');
    det.append(node('summary', 'Extracted inputs (recompute by hand)'));
    det.append(dataTable(['Input', 'Value'], inputs.map(([k, v]) => [k, typeof v === 'object' && v !== null ? JSON.stringify(v) : String(v)])));
    root.append(det);
  }
}

function renderReport() {
  const root = $('report'); root.replaceChildren();
  const d = detail;
  if (!d) { $('report-heading').textContent = 'Select an idea'; return; }
  $('report-heading').textContent = d.title;
  $('report-meta').textContent = [d.category, d.frequency, d.completed_at ? 'Completed ' + stamp(d.completed_at) : STATUS_LABELS[d.status]].filter(Boolean).join(' · ');
  const actions = node('div', undefined, 'report-actions');
  if (['discovered', 'dismissed', 'queued'].includes(d.status)) {
    const b = node('button', d.status === 'queued' ? 'Move to front of queue' : 'Research next', 'primary');
    b.onclick = () => ideaAction('prioritize', d.id); actions.append(b);
  }
  if (!['complete', 'dismissed'].includes(d.status)) {
    const b = node('button', d.status === 'researching' ? 'Stop & dismiss' : 'Dismiss'); b.onclick = () => ideaAction('dismiss', d.id); actions.append(b);
  }
  if (d.report) {
    const b = node('button', 'Download Markdown report');
    b.onclick = async () => { try { const text = await (await api('/api/ideas/' + d.id + '/report.md')).text(); const url = URL.createObjectURL(new Blob([text], {type: 'text/markdown'})); const a = node('a'); a.href = url; a.download = 'income-idea-' + d.id + '.md'; a.click(); URL.revokeObjectURL(url); } catch (e) { showError(e); } };
    actions.append(b);
  }
  root.append(actions);

  const r = d.report;
  if (!r) {
    root.append(node('p', d.status === 'researching' ? `Research in progress: ${d.notes.length} of ${state.steps.length} stages done. The executive summary appears when all stages are complete.` : d.status === 'dismissed' ? 'Dismissed. Use "Research next" to bring it back.' : 'Not researched yet. Discovery notes below.', 'callout'));
    if (d.summary) para(root, 'Discovery summary', d.summary);
    if (d.why_now) para(root, 'Why now', d.why_now);
    if (d.estimated_yield) para(root, 'Claimed yield (unverified)', d.estimated_yield);
  } else {
    const head = node('div', undefined, 'idea-top');
    head.append(inline(node('p', undefined, 'report-lead'), r.one_liner), node('span', r.verdict.toUpperCase(), 'verdict ' + r.verdict));
    root.append(head);
    root.append(inline(node('div', undefined, 'callout'), r.verdict_reason));
    const inc = r.income || {};
    const figs = node('dl', undefined, 'figures');
    for (const [label, value] of [['EXPECTED INCOME', inc.expected_range || '—'], ['FREQUENCY', inc.frequency || d.frequency || '—'], ['RISK', '●'.repeat(r.risk_rating) + '○'.repeat(5 - r.risk_rating) + ' ' + r.risk_rating + '/5'], ['CONFIDENCE', r.confidence || '—'], ['ANNUALISED', inc.annualised || '—'], ['CAPITAL', r.capital_required || '—'], ['TIME', r.time_commitment || '—'], ['COMPLEXITY', r.complexity || '—']]) {
      const f = node('div'); f.append(node('dt', label), node('dd', value, label === 'RISK' ? 'risk-dots' : undefined)); figs.append(f);
    }
    root.append(figs);
    renderMetrics(root, r.metrics);
    if (inc.example) para(root, 'Worked example', inc.example);
    if (inc.reliability) para(root, 'How reliable is the income?', inc.reliability);
    root.append(node('h3', 'Worst case'));
    root.append(inline(node('div', undefined, 'callout warn'), r.worst_case));
    para(root, 'Risk summary', r.risk_summary);
    section(root, 'How it works', r.how_it_works);
    section(root, 'Evidence', r.evidence_highlights);
    section(root, 'Key risks', r.key_risks);
    section(root, 'Getting started', r.getting_started, true);
    section(root, 'Kill criteria — stop if…', r.kill_criteria);
    para(root, 'Tax notes', r.tax_notes);
    para(root, 'Suitable for', r.suitable_for);
    section(root, 'Open questions', r.open_questions);
    if (r.sources?.length) {
      root.append(node('h3', `Sources (${r.sources.length})`));
      const ul = node('ul', undefined, 'sources');
      for (const s of r.sources) { const li = node('li'); li.append(safeLink(s.url, s.title)); ul.append(li); }
      root.append(ul);
    }
  }
  if (d.notes?.length) {
    root.append(node('h3', 'In-depth research notes'));
    const wrap = node('div', undefined, 'notes');
    const labels = Object.fromEntries(state.steps.map(s => [s.key, s.label]));
    for (const n of d.notes) {
      const det = node('details'); const sum = node('summary', labels[n.step] || n.step); sum.append(node('small', n.mode + ' · ' + n.sources.length + ' sources · ' + stamp(n.created_at)));
      det.append(sum, markdown(n.body)); wrap.append(det);
    }
    root.append(wrap);
  }
  if (!r && d.sources?.length) {
    root.append(node('h3', 'Where it was found'));
    const ul = node('ul', undefined, 'sources');
    for (const s of d.sources) { const li = node('li'); li.append(safeLink(s.url, s.title)); ul.append(li); }
    root.append(ul);
  }
  root.append(node('p', 'Research output, not personal financial advice. Verify figures and consider professional advice before investing.', 'muted'));
}

function renderSide(s) {
  $('usage').textContent = s.call_limit ? `${s.calls_today} / ${s.call_limit}` : `${s.calls_today} (no daily limit)`;
  $('backend').textContent = s.backend;
  $('websearch').textContent = s.web_search ? 'On (model tool)' : 'Off · news/RSS fallback';
  $('heartbeat').textContent = s.heartbeat ? stamp(s.heartbeat) : 'Never';
  const att = $('attention'); att.replaceChildren();
  const bad = s.tasks.filter(t => ['blocked', 'failed'].includes(t.status));
  if (!bad.length) att.append(node('p', 'Nothing blocked.', 'muted'));
  for (const t of bad) {
    const row = node('div', undefined, 'attention-row'); const info = node('div');
    info.append(node('strong', t.title), node('div', t.error || t.status, 'muted'));
    const b = node('button', 'Retry'); b.onclick = () => control('retry', t.id);
    row.append(info, b); att.append(row);
  }
  const ev = $('events'); ev.replaceChildren();
  if (!s.events.length) ev.append(node('li', 'No activity yet. Start the worker with ./agent worker.'));
  for (const e of s.events) { const li = node('li'); const det = node('div'); det.append(node('p', e.message), node('small', e.kind)); li.append(node('time', stamp(e.at)), det); ev.append(li); }
}

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    state = await (await api('/api/state')).json();
    $('login').hidden = true; $('error').hidden = true;
    $('connection').textContent = state.paused ? 'Worker paused' : state.worker_online ? 'Worker online' : 'Worker offline';
    $('pause').disabled = false; renderDiscovery(state);
    $('pause').textContent = state.paused ? 'Resume worker' : 'Pause worker';
    $('version').textContent = 'v' + state.version;
    renderImprovements(state);
    renderProfile(state.profile); renderNotices(state); renderCurrent(state); renderSide(state);
    if (!selectedId) { const pick = state.current?.id || state.ideas.find(i => i.status === 'complete')?.id; if (pick) { selectedId = pick; } }
    renderIdeas();
    await loadDetail(false);
  } catch (e) { $('connection').textContent = 'Disconnected'; showError(e); }
  finally { refreshing = false; }
}

async function control(action, task_id) { try { await post('/api/control', {action, task_id}); await refresh(); } catch (e) { showError(e); } }
async function ideaAction(action, id) { try { await post('/api/ideas', {action, id}); await refresh(); await loadDetail(true); } catch (e) { showError(e); } }

$('login-form').onsubmit = (e) => { e.preventDefault(); token = $('token').value.trim(); sessionStorage.setItem('income-token', token); $('token').value = ''; refresh(); };
$('pause').onclick = () => control(state.paused ? 'resume' : 'pause');
$('discover').onclick = async () => {
  $('discover').disabled = true; $('discover').textContent = 'Discovery requested…';
  $('discovery-status').textContent = 'Starts after the current research step (usually 1–2 min)';
  await control('discover');
};
function renderDiscovery(s) {
  const d = s.discovery || {state: 'idle'};
  const btn = $('discover'); const note = $('discovery-status');
  btn.disabled = d.state !== 'idle';
  btn.textContent = d.state === 'running' ? 'Discovering…' : d.state === 'requested' ? 'Discovery requested…' : 'Discover new ideas';
  const last = d.last_at ? `Last run ${stamp(d.last_at)}` + (d.last_added != null ? `: +${d.last_added} ideas` : '') : 'No discovery run yet';
  note.textContent = d.state === 'running' ? 'Searching the web for new income ideas…'
    : d.state === 'requested' ? 'Starts after the current research step (usually 1–2 min)'
    : `${last} · next automatic run ${stamp(d.next_at)} (${d.per_day}× a day)`;
}
$('add-form').onsubmit = async (e) => { e.preventDefault(); try { await post('/api/ideas', {action: 'add', title: $('add-title').value}); $('add-title').value = ''; await refresh(); } catch (err) { showError(err); } };
document.querySelectorAll('[data-filter]').forEach(b => { b.onclick = () => { filter = b.dataset.filter; document.querySelectorAll('[data-filter]').forEach(x => { x.classList.toggle('selected', x === b); x.setAttribute('aria-pressed', String(x === b)); }); if (state) renderIdeas(); }; });
refresh(); setInterval(refresh, 4000);

const IMP_LABELS = {running: 'In progress', resume: 'Resuming', deployed: 'Live · awaiting review', kept: 'Live · review passed', rolled_back: 'Rolled back', failed: 'Cycle failed', rejected: 'Rejected by critic', resolved: 'Checked · nothing to fix', needs_attention: 'Needs your attention'};
let openText = null; // {id, field, text}: survives the 4-second re-render
function renderImprovements(s) {
  const imps = s.improvements || [];
  const running = imps.find(i => ['running', 'resume'].includes(i.status) || (i.status === 'deployed' && i.step === 'reviewing'));
  const pending = imps.find(i => i.status === 'deployed');
  const attention = imps.find(i => i.status === 'needs_attention');
  const waitNote = running && running.status === 'resume' && running.retry_after > s.now ? ` (paused: ${running.error.slice(0, 80)} · resumes ${stamp(running.retry_after)})` : '';
  $('cycle-status').textContent = attention && imps[0] === attention ? `Needs your attention: ${attention.error.slice(0, 160)}` : running ? `${running.kind === 'repair' ? 'Repair cycle' : 'Cycle'} ${running.id}: ${running.step || 'waiting'}${waitNote}` : pending ? `v${pending.version} live, waiting for its first full research run` : imps.length ? 'Waiting for the next finished research run' : 'No improvement cycles yet';
  const shipped = imps.filter(i => i.version && ['deployed', 'kept', 'rolled_back'].includes(i.status));
  const key = shipped.filter(i => i.status !== 'rolled_back');
  $('key-improvements').hidden = !key.length;
  const list = $('key-list'); list.replaceChildren();
  for (const imp of key.slice(0, 5)) {
    const li = node('li'); const a = node('a'); a.href = '#v' + imp.version;
    a.append(node('span', 'v' + imp.version, 'ver'), document.createTextNode(imp.headline));
    li.append(a); list.append(li);
  }
  const root = $('improvements');
  root.replaceChildren();
  if (!imps.length) { root.append(node('p', 'The first cycle starts after the first idea is fully researched (at most one cycle per hour, 10 per day).', 'muted')); return; }
  for (const imp of shipped) root.append(versionCard(imp));
  const other = imps.filter(i => !shipped.includes(i));
  if (other.length) {
    const det = node('details', undefined, 'unshipped'); det.open = other.some(i => i.status === 'running');
    det.append(node('summary', `Cycles that did not ship a version (${other.length})`));
    for (const imp of other) det.append(versionCard(imp));
    root.append(det);
  }
  if (location.hash && !root.dataset.scrolled) { const t = document.getElementById(location.hash.slice(1)); if (t) { t.scrollIntoView(); root.dataset.scrolled = '1'; } }
}
function versionCard(imp) {
  const card = node('article', undefined, 'version'); if (imp.version) card.id = 'v' + imp.version;
  const head = node('div', undefined, 'version-head');
  head.append(node('h3', (imp.version ? 'v' + imp.version : (imp.kind === 'repair' ? 'Repair ' : 'Cycle ') + imp.id) + (imp.headline ? ' — ' + imp.headline : '')), node('span', IMP_LABELS[imp.status] || imp.status, 'status ' + imp.status));
  card.append(head);
  card.append(node('p', [`Cycle ${imp.id}`, imp.base_version && 'from v' + imp.base_version, 'started ' + stamp(imp.started_at), imp.deployed_at && 'deployed ' + stamp(imp.deployed_at), imp.reviewed_at && 'reviewed ' + stamp(imp.reviewed_at), imp.kind === 'repair' && imp.trigger && 'fixing ' + imp.trigger, imp.evaluated_idea_id && 'evaluated idea #' + imp.evaluated_idea_id, imp.review_idea_id && 'reviewed on idea #' + imp.review_idea_id, imp.step && 'step: ' + imp.step].filter(Boolean).join(' · '), 'meta'));
  if (imp.summary) card.append(node('p', imp.summary));
  if (imp.changes?.length) { const ul = node('ul'); imp.changes.forEach(c => ul.append(node('li', c))); card.append(node('strong', 'Changes')); card.append(ul); }
  if (imp.expected_effect) { const p = node('p'); p.append(node('strong', 'Expected effect: '), document.createTextNode(imp.expected_effect)); card.append(p); }
  if (imp.quality) { const p = node('p'); p.append(node('strong', 'Quality check: '), document.createTextNode(`${imp.quality.live ?? '?'} → ${imp.quality.candidate} on ${imp.quality.ideas} reference ideas (0–100)`)); card.append(p); }
  if (imp.decision) { const p = node('p'); p.append(node('strong', 'Release review: '), document.createTextNode(imp.decision === 'keep' ? 'kept' : 'rolled back')); card.append(p); }
  if (imp.error) card.append(node('p', imp.error, 'error'));
  const texts = node('div', undefined, 'texts');
  const holder = node('div');
  const show = () => { holder.replaceChildren(); if (openText && openText.id === imp.id) { const box = node('div', undefined, 'version-text'); box.append(markdown(openText.text || 'Not available yet.')); holder.append(box); } };
  for (const [field, label] of [['plan', 'Evaluation & plan'], ['critique', 'Critique'], ['final_plan', 'Final plan & changes'], ['review', 'Release review']]) {
    const b = node('button', label);
    b.setAttribute('aria-pressed', String(Boolean(openText && openText.id === imp.id && openText.field === field)));
    b.onclick = async () => {
      if (openText && openText.id === imp.id && openText.field === field) { openText = null; renderImprovements(state); return; }
      try { const d = await (await api('/api/improvements/' + imp.id)).json(); openText = {id: imp.id, field, text: d[field]}; renderImprovements(state); } catch (e) { showError(e); }
    };
    texts.append(b);
  }
  show();
  card.append(texts, holder);
  return card;
}
