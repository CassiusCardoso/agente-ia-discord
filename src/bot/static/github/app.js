'use strict';

// ---------- estado ----------
let windowSize = '24h';
let repoFilter = '';
let typeFilter = 'all';
let summary = null;
let events = [];            // feed, mais novo primeiro
const seenIds = new Set();
let nextBefore = null;      // cursor do "Carregar mais"
let paused = false;
let buffered = [];          // eventos recebidos durante a pausa
let lastActivity = null;    // Date do evento mais recente
let lastId = 0;
let summarySeq = 0;
let refreshTimer = null;
let stream = null;
let backoff = 1000;
let failures = 0;
let feedStale = false;
let summaryInterval;

const $ = (id) => document.getElementById(id);
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;

// ---------- helpers ----------
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function setText(id, text) { $(id).textContent = text; }

const pad = (n) => String(n).padStart(2, '0');
const clockOf = (date) => date.toISOString().slice(11, 19);

function timeAgo(date) {
  const s = Math.max(0, (Date.now() - date.getTime()) / 1000);
  if (s < 10) return 'agora';
  if (s < 60) return `há ${Math.floor(s)} s`;
  if (s < 3600) return `há ${Math.floor(s / 60)} min`;
  if (s < 86400) return `há ${Math.floor(s / 3600)} h`;
  return `há ${Math.floor(s / 86400)} d`;
}

function formatDuration(seconds) {
  if (seconds == null) return '—';
  const m = Math.round(seconds / 60);
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (m < 60) return `${m}m ${Math.round(seconds % 60)}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

function formatHours(hours) {
  if (hours == null) return '—';
  if (hours >= 48) return `${Math.floor(hours / 24)}d ${Math.round(hours % 24)}h`;
  const h = Math.floor(hours);
  const m = Math.round((hours - h) * 60);
  return h ? `${h}h ${m}m` : `${m}m`;
}

// barra segmentada: `on` blocos acesos de `total`; classes opcionais por bloco
function meter(on, total, cls = 'on', segs = 20) {
  on = Number(on) || 0;
  total = Number(total) || 0;
  const filled = on > 0 ? Math.max(1, Math.round((on / Math.max(total, 1)) * segs)) : 0;
  return `<span class="meter">${Array.from({ length: segs }, (_, i) => `<i${i < filled ? ` class="${cls}"` : ''}></i>`).join('')}</span>`;
}

// ---------- eventos: classificação e texto ----------
function kindOf(e) {
  switch (e.type) {
    case 'push': case 'create': case 'delete': return 'push';
    case 'pull_request': return e.action === 'merged' ? 'merged' : 'pr';
    case 'pull_request_review': return 'pr';
    case 'issues': case 'issue_comment': return 'issue';
    case 'workflow_run': return e.meta?.conclusion === 'success' ? 'ok' : 'fail';
    case 'release': return 'release';
    case 'star': return 'star';
    case 'fork': return 'fork';
    default: return 'other';
  }
}

const KIND_TAG = { push: 'PUSH', pr: 'PR', merged: 'MERGE', issue: 'ISSUE', ok: 'CI_OK', fail: 'CI_FAIL', release: 'REL', star: 'STAR', fork: 'FORK', other: 'EVT' };

const CHIPS = [
  { id: 'all', label: 'TODOS', types: null },
  { id: 'code', label: 'CÓDIGO', types: ['push', 'create', 'delete'] },
  { id: 'pr', label: 'PRS', types: ['pull_request', 'pull_request_review'] },
  { id: 'issues', label: 'ISSUES', types: ['issues', 'issue_comment'] },
  { id: 'ci', label: 'CI', types: ['workflow_run'] },
  { id: 'release', label: 'RELEASES', types: ['release'] },
];

function describe(e) {
  const who = `<b>${esc(e.actor || 'alguém')}</b>`;
  const repo = e.repo ? ` em <code>${esc(e.repo)}</code>` : '';
  const m = e.meta || {};
  const title = e.title ? ` <i>${esc(e.title)}</i>` : '';
  const pr = `PR #${esc(m.number)}${title}`;

  switch (e.type) {
    case 'push': {
      const n = Number(m.commits) || 1;
      return `${who} fez push de ${n} commit${n > 1 ? 's' : ''}${repo}${m.branch ? ` (${esc(m.branch)})` : ''}`;
    }
    case 'create': return `${who} criou ${esc(m.ref_type || 'ref')} <code>${esc(m.ref)}</code>${repo}`;
    case 'delete': return `${who} removeu ${esc(m.ref_type || 'ref')} <code>${esc(m.ref)}</code>${repo}`;
    case 'pull_request': {
      const verbs = { opened: 'abriu o', merged: 'fez merge do', closed: 'fechou o', reopened: 'reabriu o', ready_for_review: 'marcou como pronto para review o' };
      return `${who} ${verbs[e.action] || 'atualizou o'} ${pr}${repo}`;
    }
    case 'pull_request_review': {
      const verbs = { approved: 'aprovou o', changes_requested: 'pediu mudanças no', commented: 'comentou no' };
      return `${who} ${verbs[m.state] || 'revisou o'} ${pr}${repo}`;
    }
    case 'issues': {
      const verbs = { opened: 'abriu a', closed: 'fechou a', reopened: 'reabriu a' };
      return `${who} ${verbs[e.action] || 'atualizou a'} issue #${esc(m.number)}${title}${repo}`;
    }
    case 'issue_comment': return `${who} comentou em #${esc(m.number)}${title}${repo}`;
    case 'release': return `${who} publicou a release <b>${esc(m.tag || e.title)}</b>${repo}`;
    case 'workflow_run': {
      const outcome = { success: 'passou', failure: 'falhou', cancelled: 'foi cancelado' }[m.conclusion] || `terminou (${esc(m.conclusion)})`;
      return `CI <i>${esc(m.name || 'workflow')}</i> ${outcome}${repo}`;
    }
    case 'repository': return `${who} ${e.action === 'deleted' ? 'removeu' : 'criou'} o repositório <code>${esc(e.repo)}</code>`;
    case 'member': return `${who} entrou na equipe${repo}`;
    case 'fork': return `${who} fez fork de <code>${esc(e.repo)}</code>`;
    case 'star': return `${who} deu uma estrela${repo}`;
    default: return `${who} · ${esc(e.type)}${repo}`;
  }
}

function avatarHtml(name, url) {
  const initials = esc((name || '?').slice(0, 2).toUpperCase());
  if (!url) return `<span class="pic">${initials}</span>`;
  return `<img class="pic" src="${esc(url)}" alt="" loading="lazy" data-initials="${initials}">`;
}

// imagem quebrada vira iniciais
document.addEventListener('error', (ev) => {
  const img = ev.target;
  if (img.tagName !== 'IMG' || !img.dataset.initials) return;
  const span = document.createElement('span');
  span.className = 'pic';
  span.textContent = img.dataset.initials;
  img.replaceWith(span);
}, true);

// ---------- header e hero ----------
function renderHeader() {
  const label = summary.owner_type === 'org' ? `Org ${summary.owner}` : `GitHub de ${summary.owner}`;
  setText('title', summary.owner.toUpperCase());
  document.title = `ACME · ${label}`;

  const select = $('repo-select');
  const repos = summary.repos || [];
  select.replaceChildren(new Option('Todos os repositórios', ''), ...repos.map((r) => new Option(r, r)));
  select.value = repos.includes(repoFilter) ? repoFilter : '';
  setText('gen-at', summary.generated_at ? new Date(summary.generated_at).toLocaleTimeString('pt-BR') : '—');
}

function renderLastActivity() {
  setText('last-activity', lastActivity ? `> última atividade ${timeAgo(lastActivity)}` : '> sem atividade ainda');
  document.querySelectorAll('time[data-ts]').forEach((t) => { t.textContent = timeAgo(new Date(t.dataset.ts)); });
}

function renderClock() {
  setText('clock', clockOf(new Date()));
}

function setConnection(state) {
  const labels = { live: 'AO VIVO', reconnecting: 'RECONECTANDO…', offline: 'OFFLINE' };
  $('live-pill').className = `hud-cell status ${state}`;
  setText('live-label', labels[state]);
}

function bucketTotals() {
  const { buckets, series } = summary.timeline;
  return buckets.map((_, i) => ACTIVITY_SERIES.reduce((sum, s) => sum + (Number(series[s.key]?.[i]) || 0), 0));
}

// prismas isométricos em wireframe: um por bucket da linha do tempo (6 x 4)
function renderWireframe(totals) {
  const cols = 6, rows = 4, tw = 30, th = 15, ox = 120, oy = 150;
  const cells = totals.slice(-cols * rows);
  while (cells.length < cols * rows) cells.unshift(0);
  const max = Math.max(...cells, 1);
  const p = (c, r, z = 0) => [ox + (c - r) * tw, oy + (c + r) * th - z];
  const poly = (points, cls) => `<polygon class="${cls}" points="${points.join(' ')}"/>`;
  const line = ([x1, y1], [x2, y2]) => `<line class="floor" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}"/>`;

  let svg = '';
  for (let i = 0; i <= cols; i++) svg += line(p(i, 0), p(i, rows));
  for (let i = 0; i <= rows; i++) svg += line(p(0, i), p(cols, i));

  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const n = cells[r * cols + c];
      const z = 2 + (n / max) * 95;
      const [a, b, d, e] = [[c + 0.12, r + 0.12], [c + 0.88, r + 0.12], [c + 0.88, r + 0.88], [c + 0.12, r + 0.88]];
      const hot = n === max && n > 0 ? 'hot' : '';
      svg += poly([p(...e), p(...d), p(d[0], d[1], z), p(e[0], e[1], z)], `face ${hot}`);
      svg += poly([p(...b), p(...d), p(d[0], d[1], z), p(b[0], b[1], z)], `face ${hot}`);
      svg += poly([p(a[0], a[1], z), p(b[0], b[1], z), p(d[0], d[1], z), p(e[0], e[1], z)], `face top ${hot}`);
    }
  }
  $('wire').innerHTML = svg;
}

function renderHero() {
  const totals = bucketTotals();
  renderWireframe(totals);
  const rows = [
    ['EVENTOS_', totals.reduce((a, b) => a + b, 0).toLocaleString('pt-BR')],
    ['REPOS_', (summary.repos || []).length],
    ['JANELA_', windowSize.toUpperCase()],
  ];
  $('readout').replaceChildren(...rows.map(([k, v]) => {
    const div = document.createElement('div');
    div.append(Object.assign(document.createElement('dt'), { textContent: k }), Object.assign(document.createElement('dd'), { textContent: String(v) }));
    return div;
  }));
}

// ---------- KPIs ----------
const KPI_DEFS = [
  { key: 'commits', label: 'COMMITS' },
  { key: 'prs_opened', label: 'PRS ABERTOS' },
  { key: 'prs_merged', label: 'PRS MERGED' },
  { key: 'issues_opened', label: 'ISSUES' },
  { key: 'ci_success_rate', label: 'SUCESSO DE CI' },
  { key: 'contributors', label: 'CONTRIBUIDORES' },
];

function buildKpiTiles() {
  $('kpis').innerHTML = KPI_DEFS.map((d, i) => `
    <article class="kpi">
      <div class="kpi-top"><span>${pad(i + 1)} ${d.label}</span><span class="delta flat" id="kpi-${d.key}-delta">—</span></div>
      <div class="kpi-val" id="kpi-${d.key}">0</div>
      <div class="kpi-extra" id="kpi-${d.key}-extra"></div>
      <div class="spark" id="kpi-${d.key}-spark" aria-hidden="true"></div>
    </article>`).join('');
}

function countUp(el, to, format) {
  const from = Number(el.dataset.value ?? 0);
  el.dataset.value = to;
  if (reducedMotion || from === to) { el.textContent = format(to); return; }
  const start = performance.now();
  function frame(now) {
    const t = Math.min(1, (now - start) / 700);
    el.textContent = format(from + (to - from) * (1 - Math.pow(1 - t, 3)));
    if (t < 1) requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
}

function setDelta(id, value, prev, isPercentagePoints) {
  const el = $(id);
  let diff;
  let text;
  if (value == null || prev == null) { diff = 0; text = '—'; }
  else if (isPercentagePoints) {
    diff = value - prev;
    text = `${Math.abs(diff).toFixed(1).replace('.', ',')} pp`;
  } else if (prev === 0) {
    diff = value; text = value ? 'novo' : '';
  } else {
    diff = value - prev;
    text = `${Math.abs(Math.round((diff / prev) * 100))}%`;
  }
  const dir = Math.abs(diff) < 0.05 ? 'flat' : diff > 0 ? 'up' : 'down';
  el.className = `delta ${dir}`;
  el.textContent = `${{ up: '↑', down: '↓', flat: '=' }[dir]} ${dir === 'flat' ? '' : text}`.trim();
}

function sparkHtml(values) {
  const nums = values.map((v) => Number(v) || 0);
  const max = Math.max(...nums, 1);
  return nums.map((v) => `<i style="height:${Math.max(6, (v / max) * 100)}%"></i>`).join('');
}

function renderKpis() {
  KPI_DEFS.forEach((d) => {
    const k = summary.kpis[d.key];
    const isCi = d.key === 'ci_success_rate';
    const val = $(`kpi-${d.key}`);
    if (isCi) {
      if (k.value == null) { val.textContent = '—'; val.dataset.value = 0; }
      else countUp(val, k.value, (n) => `${Math.round(n)}%`);
    } else {
      countUp(val, k.value, (n) => Math.round(n).toLocaleString('pt-BR'));
    }
    setDelta(`kpi-${d.key}-delta`, k.value, k.prev, isCi);
    if (d.key === 'issues_opened') setText('kpi-issues_opened-extra', `${Number(summary.kpis.issues_closed.value)} fechadas`);
    $(`kpi-${d.key}-spark`).innerHTML = sparkHtml(k.spark);
  });
}

// ---------- atividade (barras empilhadas) ----------
const ACTIVITY_SERIES = [
  { key: 'push', name: 'Push', cls: 's1' },
  { key: 'pull_request', name: 'Pull requests', cls: 's2' },
  { key: 'issues', name: 'Issues', cls: 's3' },
  { key: 'workflow_run', name: 'CI', cls: 's4' },
  { key: 'release', name: 'Releases', cls: 's5' },
  { key: 'other', name: 'Outros', cls: 's6' },
];

function buildActivityLegend() {
  $('act-legend').innerHTML = ACTIVITY_SERIES.map((s) => `<span><i class="${s.cls}"></i>${s.name}</span>`).join('');
}

function bucketLabel(date, withDate) {
  const time = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  return withDate ? `${pad(date.getDate())}/${pad(date.getMonth() + 1)}` : time;
}

function renderActivity() {
  const { buckets, series } = summary.timeline;
  const totals = bucketTotals();
  const max = Math.max(...totals, 1);
  const dates = buckets.map((b) => new Date(b));
  const withDate = dates.length > 1 && dates.at(-1) - dates[0] > 2 * 86400000;

  $('act-empty').hidden = totals.some((n) => n > 0);
  $('act-plot').innerHTML = `
    <span class="y-label" style="bottom:100%">${max}</span>
    <span class="y-label" style="bottom:50%">${Math.round(max / 2)}</span>
    <span class="y-label" style="bottom:0">0</span>
    ${dates.map((date, i) => {
      const parts = ACTIVITY_SERIES.filter((s) => Number(series[s.key]?.[i]) > 0);
      const tip = `${bucketLabel(date, withDate)} · ${totals[i]} evento${totals[i] === 1 ? '' : 's'}${parts.map((s) => ` · ${s.name} ${Number(series[s.key][i])}`).join('')}`;
      const stack = parts.map((s) => `<i class="${s.cls}" style="height:${(Number(series[s.key][i]) / max) * 100}%"></i>`).join('');
      return `<div class="col" data-tip="${esc(tip)}"><div class="stack">${stack}</div></div>`;
    }).join('')}`;

  const ticks = 6;
  const picks = Array.from({ length: ticks }, (_, i) => dates[Math.round((i * (dates.length - 1)) / (ticks - 1))]).filter(Boolean);
  $('act-x').innerHTML = picks.map((d) => `<span>${bucketLabel(d, withDate)}</span>`).join('');
}

// ---------- PRs, CI, heatmap, rankings ----------
function renderPrs() {
  const p = summary.pr_stats;
  const open = Number(p.open), inReview = Number(p.in_review), merged = Number(p.merged);
  const max = Math.max(open, inReview, merged, 1);
  const rows = [['ABERTO', open, 'on'], ['EM REVIEW', inReview, 'warn'], ['MERGED', merged, 'on solid']];
  $('pr-funnel').innerHTML = rows.map(([label, n, cls]) => `
    <div class="fn-row"><span>${label}</span>${meter(n, max, cls)}<b>${n}</b></div>`).join('');
  setText('pr-avg-value', formatHours(p.avg_merge_hours));
}

function renderCi() {
  const ci = summary.ci;
  const box = $('ci-status');
  const rate = ci.rate;
  box.className = `status-box ${rate == null ? 'none' : rate >= 90 ? 'ok' : 'warn'}`;
  setText('ci-rate', rate == null ? '—' : `${Math.round(rate)}%`);
  setText('ci-state', rate == null ? 'SEM DADOS' : rate >= 90 ? 'TODOS OS SISTEMAS OPERACIONAIS' : 'DEGRADADO');
  setText('ci-ok', Number(ci.success));
  setText('ci-fail', Number(ci.failure));
  setText('ci-p50', formatDuration(ci.p50_duration_s));

  $('ci-wf').innerHTML = ci.workflows.length
    ? ci.workflows.map((w) => {
        const total = w.success + w.failure || 1;
        const segs = 20;
        const okSegs = Math.round((w.success / total) * segs);
        const blocks = Array.from({ length: segs }, (_, i) => `<i class="${i < okSegs ? 'on' : 'bad'}"></i>`).join('');
        return `<div class="wf-row"><div class="name"><span>${esc(w.name)}</span><span class="muted">${Number(w.success)}/${Number(w.success + w.failure)}</span></div><span class="meter">${blocks}</span></div>`;
      }).join('')
    : '<div class="empty">Nenhum workflow executado na janela</div>';

  $('ci-runs').innerHTML = ci.recent.length
    ? `<span class="runs-k">ÚLTIMOS_RUNS</span>` + ci.recent.map((r) => {
        const cls = r.conclusion === 'success' ? 'ok' : r.conclusion === 'failure' ? 'bad' : 'other';
        const tip = `${r.name} · ${r.repo} · ${r.conclusion} · ${timeAgo(new Date(r.ts))}`;
        return `<a class="run ${cls}" href="${esc(r.url || '#')}" target="_blank" rel="noopener" data-tip="${esc(tip)}" aria-label="${esc(tip)}"></a>`;
      }).join('')
    : '';
}

const WEEKDAYS = ['dom', 'seg', 'ter', 'qua', 'qui', 'sex', 'sáb'];

function renderHeatmap() {
  const rows = summary.heatmap;
  const max = Math.max(1, ...rows.flatMap((r) => r.hours.map(Number)));
  let html = '<span></span>';
  for (let h = 0; h < 24; h++) html += `<span class="hm-hour">${h % 6 === 0 ? pad(h) : ''}</span>`;
  rows.forEach((row) => {
    const d = new Date(`${row.date}T00:00:00Z`);
    const label = `${WEEKDAYS[d.getUTCDay()]} ${pad(d.getUTCDate())}`;
    html += `<span class="hm-label">${esc(label)}</span>`;
    row.hours.forEach((value, h) => {
      const n = Number(value) || 0;
      const level = n === 0 ? 0 : Math.max(1, Math.ceil((n / max) * 4));
      const tip = `${label}, ${pad(h)}h UTC: ${n} evento${n === 1 ? '' : 's'}`;
      html += `<span class="hm-cell l${level}" data-tip="${esc(tip)}"></span>`;
    });
  });
  $('heatmap').innerHTML = html;
}

function renderTopRepos() {
  const list = summary.top_repos;
  const max = Math.max(1, ...list.map((r) => r.count));
  $('top-repos').innerHTML = list.length
    ? list.map((r) => `
        <button type="button" class="bar-row" data-repo="${esc(r.repo)}">
          <span class="name"><span>${esc(r.repo)}</span><b>${Number(r.count)}</b></span>
          ${meter(r.count, max)}
        </button>`).join('')
    : '<div class="empty">Nenhum repositório com atividade</div>';
}

function renderTopContributors() {
  const list = summary.top_contributors;
  $('top-contrib').innerHTML = list.length
    ? list.map((c, i) => `<li><span class="idx">${pad(i + 1)}</span><span class="av">${avatarHtml(c.actor, c.avatar)}</span><span class="who">${esc(c.actor)}</span><b>${Number(c.count)}</b></li>`).join('')
    : '<li class="empty">Nenhum contribuidor na janela</li>';
}

function renderReleases() {
  const list = summary.releases;
  $('releases').innerHTML = list.length
    ? list.map((r) => `
        <li><a href="${esc(r.url || '#')}" target="_blank" rel="noopener">
          <span class="tagname">${esc(r.tag)}</span><span class="muted">${esc(r.name && r.name !== r.tag ? r.name : '')}</span>
          <span class="muted small"><code>${esc(r.repo)}</code> · ${timeAgo(new Date(r.ts))}</span></a></li>`).join('')
    : '<li class="empty">Nenhuma release recente</li>';
}

// ---------- feed ----------
function buildChips() {
  $('chips').innerHTML = CHIPS.map((c) => `<button type="button" class="chip" data-chip="${c.id}" aria-pressed="${c.id === typeFilter}">${c.label}</button>`).join('');
}

function matchesFilters(e) {
  if (repoFilter && e.repo !== repoFilter) return false;
  const chip = CHIPS.find((c) => c.id === typeFilter);
  return !chip.types || chip.types.includes(e.type);
}

function feedItemHtml(e, isNew) {
  const kind = kindOf(e);
  const inner = `
    <span class="ev-t">${clockOf(new Date(e.ts))}</span>
    <span class="tag k-${kind}">${KIND_TAG[kind]}</span>
    <span class="ev-body">${describe(e)} <time class="ev-time" data-ts="${esc(e.ts)}">${timeAgo(new Date(e.ts))}</time></span>`;
  const cls = `ev${isNew ? ' new' : ''}`;
  return e.url
    ? `<li><a class="${cls}" href="${esc(e.url)}" target="_blank" rel="noopener">${inner}</a></li>`
    : `<li><div class="${cls}">${inner}</div></li>`;
}

function renderFeed() {
  const visible = events.filter(matchesFilters);
  $('feed').innerHTML = visible.map((e) => feedItemHtml(e, false)).join('');
  $('feed-sk').hidden = true;
  const empty = $('feed-empty');
  empty.hidden = visible.length > 0;
  if (!visible.length) {
    empty.innerHTML = events.length
      ? '> NENHUM EVENTO PARA ESSE FILTRO'
      : '> NENHUM EVENTO AINDA<small>No GitHub: Settings → Webhooks → aponte para <code>/webhooks/github</code></small>';
  }
  $('more-btn').hidden = nextBefore == null;
}

function renderPauseState() {
  setText('pause-btn', paused ? '▶ RETOMAR' : '❚❚ PAUSAR');
  $('pause-btn').setAttribute('aria-pressed', paused);
  const resume = $('resume');
  resume.hidden = !paused || buffered.length === 0;
  resume.textContent = `+${buffered.length} NOVOS — CLIQUE PARA VER`;
}

function insertLiveEvents(list) {
  const scroller = $('feed-scroll');
  const before = scroller.scrollHeight;
  list.forEach((e) => events.unshift(e));
  events.sort((a, b) => b.id - a.id);
  const html = list.filter(matchesFilters).sort((a, b) => b.id - a.id).map((e) => feedItemHtml(e, true)).join('');
  $('feed').insertAdjacentHTML('afterbegin', html);
  $('feed-empty').hidden = $('feed').children.length > 0;
  // se o usuário já rolou, mantém a posição
  if (scroller.scrollTop > 8) scroller.scrollTop += scroller.scrollHeight - before;
}

function onLiveEvent(e) {
  if (seenIds.has(e.id)) return;
  seenIds.add(e.id);
  lastId = Math.max(lastId, e.id);
  lastActivity = new Date(e.ts);
  renderLastActivity();
  if (repoFilter && e.repo !== repoFilter) { scheduleRefresh(); return; }
  if (paused) { buffered.push(e); renderPauseState(); }
  else insertLiveEvents([e]);
  scheduleRefresh();
}

async function loadMore() {
  const btn = $('more-btn');
  btn.disabled = true;
  try {
    const params = new URLSearchParams({ before: nextBefore, limit: 50 });
    if (repoFilter) params.set('repo', repoFilter);
    const res = await fetch(`/api/github/events?${params}`, { credentials: 'same-origin' });
    if (res.status === 401) return showExpired();
    const data = await res.json();
    events = events.concat(data.events.filter((e) => !events.some((x) => x.id === e.id)));
    data.events.forEach((e) => seenIds.add(e.id));
    nextBefore = data.next_before;
    renderFeed();
  } catch {
    showBanner('Não foi possível carregar mais eventos.');
  } finally {
    btn.disabled = false;
  }
}

// ---------- dados ----------
function showExpired() {
  stream?.close();
  clearInterval(summaryInterval);
  $('app').hidden = true;
  $('hud').hidden = true;
  $('expired').hidden = false;
}

function showBanner(text) {
  const b = $('err-banner');
  b.textContent = text ? `! ${text}` : '';
  b.hidden = !text;
}

async function loadSummary() {
  const seq = ++summarySeq;
  const params = new URLSearchParams({ window: windowSize });
  if (repoFilter) params.set('repo', repoFilter);
  try {
    const res = await fetch(`/api/github/summary?${params}`, { credentials: 'same-origin' });
    if (res.status === 401) return showExpired();
    if (!res.ok) throw new Error(res.status);
    const data = await res.json();
    if (seq !== summarySeq) return; // chegou uma resposta mais nova
    summary = data;
    showBanner('');
    renderSummary();
  } catch {
    showBanner('Não foi possível atualizar os dados. Tentando novamente…');
  }
}

function renderSummary() {
  const firstLoad = document.body.classList.contains('loading');
  document.body.classList.remove('loading');
  renderHeader();
  renderHero();
  renderKpis();
  renderActivity();
  renderPrs();
  renderCi();
  renderHeatmap();
  renderTopRepos();
  renderTopContributors();
  renderReleases();

  // o feed só é recarregado quando (primeira carga ou filtro mudou)
  if (firstLoad || feedStale) {
    events = [...summary.recent];
    events.forEach((e) => seenIds.add(e.id));
    lastId = Math.max(lastId, ...events.map((e) => e.id), 0);
    nextBefore = summary.recent.length >= 50 ? Math.min(...events.map((e) => e.id)) : null;
    buffered = [];
    feedStale = false;
    renderFeed();
    renderPauseState();
  }
  if (events[0]) lastActivity = new Date(events[0].ts);
  renderLastActivity();
}

function reload() {
  feedStale = true;
  void loadSummary();
}

// atualiza KPIs e gráficos no máximo a cada 3s depois de eventos ao vivo
function scheduleRefresh() {
  if (refreshTimer) return;
  refreshTimer = setTimeout(() => { refreshTimer = null; void loadSummary(); }, 3000);
}

// ---------- stream (SSE) ----------
function connect() {
  stream?.close();
  stream = new EventSource(lastId ? `/github/stream?last_id=${lastId}` : '/github/stream');
  stream.onopen = () => { failures = 0; backoff = 1000; setConnection('live'); };
  stream.addEventListener('gh', (msg) => {
    try { onLiveEvent(JSON.parse(msg.data)); } catch { /* evento inválido */ }
  });
  stream.onerror = () => {
    failures++;
    setConnection(failures >= 3 || !navigator.onLine ? 'offline' : 'reconnecting');
    // o navegador reconecta sozinho; se desistiu, recriamos com backoff
    if (stream.readyState === EventSource.CLOSED) {
      setTimeout(connect, backoff);
      backoff = Math.min(backoff * 2, 30000);
    }
  };
}

// ---------- tema ----------
function toggleTheme() {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('acme-gh-theme', next); } catch { /* sem storage */ }
}

// ---------- eventos de UI ----------
function showTip(ev) {
  const target = ev.target.closest('[data-tip]');
  const tip = $('tip');
  if (!target) { tip.hidden = true; return; }
  tip.textContent = target.dataset.tip;
  tip.hidden = false;
  const x = Math.min(ev.clientX + 12, innerWidth - tip.offsetWidth - 8);
  tip.style.left = `${Math.max(8, x)}px`;
  tip.style.top = `${ev.clientY + 16}px`;
}

function setupEvents() {
  $('seg-window').addEventListener('click', (ev) => {
    const btn = ev.target.closest('button[data-w]');
    if (!btn) return;
    windowSize = btn.dataset.w;
    document.querySelectorAll('#seg-window button').forEach((b) => b.setAttribute('aria-pressed', b === btn));
    void loadSummary();
  });

  $('repo-select').addEventListener('change', (ev) => { repoFilter = ev.target.value; reload(); });
  $('theme-btn').addEventListener('click', toggleTheme);

  $('chips').addEventListener('click', (ev) => {
    const chip = ev.target.closest('[data-chip]');
    if (!chip) return;
    typeFilter = chip.dataset.chip;
    buildChips();
    renderFeed();
  });

  $('pause-btn').addEventListener('click', () => {
    paused = !paused;
    if (!paused && buffered.length) { insertLiveEvents(buffered); buffered = []; }
    renderPauseState();
  });
  $('resume').addEventListener('click', () => { paused = false; insertLiveEvents(buffered); buffered = []; renderPauseState(); });

  $('more-btn').addEventListener('click', loadMore);

  $('top-repos').addEventListener('click', (ev) => {
    const row = ev.target.closest('[data-repo]');
    if (!row) return;
    repoFilter = row.dataset.repo;
    $('repo-select').value = repoFilter;
    reload();
  });

  document.addEventListener('mousemove', showTip);
  document.addEventListener('scroll', () => { $('tip').hidden = true; }, true);
}

// ---------- início ----------
function init() {
  buildChips();
  renderPauseState();
  buildKpiTiles();
  buildActivityLegend();
  setupEvents();
  renderClock();
  void loadSummary();
  connect();
  summaryInterval = setInterval(loadSummary, 60000);
  setInterval(() => { renderClock(); renderLastActivity(); }, 1000);
}

init();
