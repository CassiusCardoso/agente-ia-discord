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
const charts = {};

const $ = (id) => document.getElementById(id);
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;

// ---------- ícones (estilo lucide) ----------
const ICONS = {
  commit: '<circle cx="12" cy="12" r="3"/><path d="M3 12h6M15 12h6"/>',
  pr: '<circle cx="18" cy="18" r="3"/><circle cx="6" cy="6" r="3"/><path d="M13 6h3a2 2 0 0 1 2 2v7M6 9v12"/>',
  merge: '<circle cx="18" cy="18" r="3"/><circle cx="6" cy="6" r="3"/><path d="M6 21V9a9 9 0 0 0 9 9"/>',
  issue: '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="1"/>',
  ok: '<path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><path d="m9 11 3 3L22 4"/>',
  fail: '<circle cx="12" cy="12" r="10"/><path d="m15 9-6 6M9 9l6 6"/>',
  tag: '<path d="M12.6 2.6A2 2 0 0 0 11.2 2H4a2 2 0 0 0-2 2v7.2a2 2 0 0 0 .6 1.4l8.7 8.7a2.4 2.4 0 0 0 3.4 0l6.6-6.6a2.4 2.4 0 0 0 0-3.4z"/><circle cx="7.5" cy="7.5" r=".5"/>',
  star: '<path d="m12 2 3.1 6.3 6.9 1-5 4.9 1.2 6.8-6.2-3.2-6.2 3.2L7 14.2 2 9.3l6.9-1z"/>',
  fork: '<circle cx="12" cy="18" r="3"/><circle cx="6" cy="6" r="3"/><circle cx="18" cy="6" r="3"/><path d="M18 9v2a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V9M12 12v3"/>',
  other: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  users: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.9M16 3.1a4 4 0 0 1 0 7.8"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  moon: '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9z"/>',
  pause: '<rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/>',
  play: '<path d="m6 3 14 9-14 9z"/>',
};
const icon = (name) =>
  `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;

// ---------- helpers ----------
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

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

function setText(id, text) { $(id).textContent = text; }

// ---------- eventos: classificação e texto ----------
function kindOf(e) {
  const a = e.action;
  switch (e.type) {
    case 'push': case 'create': case 'delete': return 'push';
    case 'pull_request': return a === 'merged' ? 'merged' : 'pr';
    case 'pull_request_review': return 'pr';
    case 'issues': case 'issue_comment': return 'issue';
    case 'workflow_run': return e.meta?.conclusion === 'success' ? 'ok' : 'fail';
    case 'release': return 'release';
    case 'star': return 'star';
    case 'fork': return 'fork';
    default: return 'other';
  }
}

const KIND_ICON = { push: 'commit', pr: 'pr', merged: 'merge', issue: 'issue', ok: 'ok', fail: 'fail', release: 'tag', star: 'star', fork: 'fork', other: 'other' };

const CHIPS = [
  { id: 'all', label: 'Todos', types: null },
  { id: 'code', label: 'Código', types: ['push', 'create', 'delete'] },
  { id: 'pr', label: 'PRs', types: ['pull_request', 'pull_request_review'] },
  { id: 'issues', label: 'Issues', types: ['issues', 'issue_comment'] },
  { id: 'ci', label: 'CI', types: ['workflow_run'] },
  { id: 'release', label: 'Releases', types: ['release'] },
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
  const hue = [...(name || '?')].reduce((h, c) => (h * 31 + c.codePointAt(0)) % 360, 0);
  const fallback = `<span class="pic" style="background:hsl(${hue} 55% 42%)">${initials}</span>`;
  if (!url) return fallback;
  return `<img class="pic" src="${esc(url)}" alt="" loading="lazy" data-initials="${initials}" data-hue="${hue}">`;
}

// imagem quebrada vira iniciais
document.addEventListener('error', (ev) => {
  const img = ev.target;
  if (img.tagName !== 'IMG' || !img.dataset.initials) return;
  const span = document.createElement('span');
  span.className = 'pic';
  span.style.background = `hsl(${img.dataset.hue} 55% 42%)`;
  span.textContent = img.dataset.initials;
  img.replaceWith(span);
}, true);

// ---------- header ----------
function renderHeader() {
  if (!summary) return;
  const label = summary.owner_type === 'org' ? `Org ${summary.owner}` : `GitHub de ${summary.owner}`;
  setText('title', `ACME · ${label}`);
  document.title = `ACME · ${label}`;

  const select = $('repo-select');
  const repos = summary.repos || [];
  select.replaceChildren(new Option('Todos os repositórios', ''), ...repos.map((r) => new Option(r, r)));
  select.value = repos.includes(repoFilter) ? repoFilter : '';
  setText('gen-at', summary.generated_at ? new Date(summary.generated_at).toLocaleTimeString('pt-BR') : '—');
}

function renderLastActivity() {
  setText('last-activity', lastActivity ? `última atividade ${timeAgo(lastActivity)}` : 'sem atividade ainda');
  document.querySelectorAll('time[data-ts]').forEach((t) => { t.textContent = timeAgo(new Date(t.dataset.ts)); });
}

function setConnection(state) {
  const labels = { live: 'Ao vivo', reconnecting: 'Reconectando…', offline: 'Offline' };
  $('live-pill').className = `pill ${state}`;
  setText('live-label', labels[state]);
}

// ---------- KPIs ----------
const KPI_DEFS = [
  { key: 'commits', label: 'Commits', icon: 'commit', color: '#3B82F6' },
  { key: 'prs_opened', label: 'PRs abertos', icon: 'pr', color: '#8B5CF6' },
  { key: 'prs_merged', label: 'PRs merged', icon: 'merge', color: '#10B981' },
  { key: 'issues_opened', label: 'Issues', icon: 'issue', color: '#F59E0B' },
  { key: 'ci_success_rate', label: 'Sucesso de CI', icon: 'ok', color: '#10B981' },
  { key: 'contributors', label: 'Contribuidores', icon: 'users', color: '#06B6D4' },
];

function buildKpiTiles() {
  $('kpis').innerHTML = KPI_DEFS.map((d) => `
    <article class="card kpi">
      <div class="kpi-top"><span>${d.label}</span>${icon(d.icon)}</div>
      <div class="kpi-val" id="kpi-${d.key}">0</div>
      <div class="kpi-row"><span class="delta flat" id="kpi-${d.key}-delta">—</span><span class="muted" id="kpi-${d.key}-extra"></span></div>
      <div class="kpi-spark" id="kpi-${d.key}-spark"></div>
    </article>`).join('');

  KPI_DEFS.forEach((d) => {
    charts[`spark-${d.key}`] = renderChart($(`kpi-${d.key}-spark`), {
      chart: { type: 'area', height: 44, sparkline: { enabled: true }, animations: { enabled: !reducedMotion } },
      series: [{ name: d.label, data: [] }],
      colors: [d.color],
      stroke: { curve: 'smooth', width: 2 },
      fill: { type: 'gradient', gradient: { opacityFrom: 0.35, opacityTo: 0 } },
      tooltip: { enabled: false },
    });
  });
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
    if (d.key === 'issues_opened') setText('kpi-issues_opened-extra', `${summary.kpis.issues_closed.value} fechadas`);
    const spark = k.spark;
    charts[`spark-${d.key}`]?.updateSeries([{ name: d.label, data: spark }]);
  });
}

// ---------- gráficos ----------
function renderChart(el, options) {
  if (typeof ApexCharts === 'undefined') return null;
  const chart = new ApexCharts(el, options);
  chart.render();
  return chart;
}

function chartTheme() {
  return {
    chart: { foreColor: cssVar('--muted') },
    grid: { borderColor: cssVar('--border') },
    tooltip: { theme: document.documentElement.dataset.theme },
  };
}

const ACTIVITY_SERIES = [
  { key: 'push', name: 'Push', color: '#3B82F6' },
  { key: 'pull_request', name: 'Pull requests', color: '#8B5CF6' },
  { key: 'issues', name: 'Issues', color: '#F59E0B' },
  { key: 'workflow_run', name: 'CI', color: '#10B981' },
  { key: 'release', name: 'Releases', color: '#EAB308' },
  { key: 'other', name: 'Outros', color: '#94A3B8' },
];

function buildActivityChart() {
  charts.activity = renderChart($('chart-activity'), {
    ...chartTheme(),
    chart: { type: 'area', stacked: true, height: 300, width: '100%', toolbar: { show: false }, background: 'transparent', foreColor: cssVar('--muted'), animations: { enabled: !reducedMotion } },
    series: [],
    colors: ACTIVITY_SERIES.map((s) => s.color),
    stroke: { curve: 'smooth', width: 2 },
    fill: { type: 'gradient', gradient: { opacityFrom: 0.5, opacityTo: 0.05 } },
    dataLabels: { enabled: false },
    xaxis: { type: 'datetime', labels: { datetimeUTC: false }, axisBorder: { show: false }, axisTicks: { show: false } },
    yaxis: { labels: { formatter: (v) => Math.round(v) } },
    legend: { position: 'top', horizontalAlign: 'left', markers: { radius: 12 } },
    noData: { text: '' },
  });
}

function renderActivity() {
  const { buckets, series } = summary.timeline;
  const total = Object.values(series).flat().reduce((a, b) => a + b, 0);
  $('act-empty').hidden = total > 0;
  const times = buckets.map((b) => new Date(b).getTime());
  const data = ACTIVITY_SERIES.map((s) => ({
    name: s.name,
    data: (series[s.key] || []).map((v, i) => [times[i], v]),
  }));
  charts.activity?.updateOptions({ series: data, tooltip: { x: { format: 'dd MMM HH:mm' } } }, false, false);
}

function buildCiChart() {
  charts.ci = renderChart($('chart-ci'), {
    ...chartTheme(),
    chart: { type: 'donut', height: 130, background: 'transparent', sparkline: { enabled: true }, animations: { enabled: !reducedMotion } },
    series: [0, 0],
    labels: ['Sucesso', 'Falha'],
    colors: ['#10B981', '#EF4444'],
    stroke: { width: 0 },
    dataLabels: { enabled: false },
    legend: { show: false },
    plotOptions: {
      pie: {
        donut: {
          size: '74%',
          labels: {
            show: true,
            name: { show: false },
            value: { show: false },
            total: {
              show: true,
              label: '',
              color: cssVar('--text'),
              formatter: () => (summary?.ci.rate == null ? '—' : `${Math.round(summary.ci.rate)}%`),
            },
          },
        },
      },
    },
  });
}

function applyChartTheme() {
  const theme = chartTheme();
  Object.entries(charts).forEach(([name, chart]) => {
    if (!chart || name.startsWith('spark-')) return;
    chart.updateOptions(theme, false, false);
  });
  charts.ci?.updateOptions({ plotOptions: { pie: { donut: { labels: { total: { color: cssVar('--text') } } } } } }, false, false);
}

// ---------- cards de PR, CI, heatmap, rankings ----------
function renderPrs() {
  const p = summary.pr_stats;
  const open = Number(p.open), inReview = Number(p.in_review), merged = Number(p.merged);
  const max = Math.max(open, inReview, merged, 1);
  const rows = [
    ['Aberto', open, '#8B5CF6'],
    ['Em review', inReview, '#F59E0B'],
    ['Merged', merged, '#10B981'],
  ];
  $('pr-funnel').innerHTML = rows.map(([label, n, color]) => `
    <div class="fn-row"><span>${label}</span>
      <div class="fn-bar"><span style="width:${(n / max) * 100}%;background:${color}"></span></div>
      <b>${n}</b></div>`).join('');
  $('pr-avg').innerHTML = 'Tempo médio até merge: <b id="pr-avg-value"></b>';
  setText('pr-avg-value', formatHours(p.avg_merge_hours));
}

function renderCi() {
  const ci = summary.ci;
  charts.ci?.updateSeries([ci.success, ci.failure]);

  $('ci-stats').innerHTML = `
    <div><span class="muted">Sucesso</span> <b style="color:var(--up)">${Number(ci.success)}</b></div>
    <div><span class="muted">Falha</span> <b style="color:var(--down)">${Number(ci.failure)}</b></div>
    <div><span class="muted">Duração p50</span> <b id="ci-p50"></b></div>`;
  setText('ci-p50', formatDuration(ci.p50_duration_s));

  $('ci-wf').innerHTML = ci.workflows.length
    ? ci.workflows.map((w) => {
        const total = w.success + w.failure || 1;
        return `<div class="wf-row"><div class="name"><span>${esc(w.name)}</span><span class="muted">${w.success}/${w.success + w.failure}</span></div>
          <div class="wf-bar"><span class="ok" style="width:${(w.success / total) * 100}%"></span><span class="bad" style="width:${(w.failure / total) * 100}%"></span></div></div>`;
      }).join('')
    : '<div class="empty">Nenhum workflow executado na janela</div>';

  $('ci-runs').innerHTML = ci.recent.length
    ? `<span>Últimos runs</span>` + ci.recent.map((r) => {
        const color = r.conclusion === 'success' ? 'var(--merged)' : r.conclusion === 'failure' ? 'var(--fail)' : 'var(--other)';
        const tip = `${r.name} · ${r.repo} · ${r.conclusion} · ${timeAgo(new Date(r.ts))}`;
        return `<a class="run" href="${esc(r.url || '#')}" target="_blank" rel="noopener" style="background:${color}" data-tip="${esc(tip)}" aria-label="${esc(tip)}"></a>`;
      }).join('')
    : '';
}

const WEEKDAYS = ['dom', 'seg', 'ter', 'qua', 'qui', 'sex', 'sáb'];

function renderHeatmap() {
  const rows = summary.heatmap;
  const max = Math.max(1, ...rows.flatMap((r) => r.hours));
  let html = '<span></span>';
  for (let h = 0; h < 24; h++) html += `<span class="hm-hour">${h % 6 === 0 ? h : ''}</span>`;
  rows.forEach((row) => {
    const d = new Date(`${row.date}T00:00:00Z`);
    const label = `${WEEKDAYS[d.getUTCDay()]} ${String(d.getUTCDate()).padStart(2, '0')}`;
    html += `<span class="hm-label">${label}</span>`;
    row.hours.forEach((n, h) => {
      const level = n === 0 ? 0 : Math.max(1, Math.ceil((n / max) * 4));
      const tip = `${label}, ${String(h).padStart(2, '0')}h UTC: ${n} evento${n === 1 ? '' : 's'}`;
      html += `<span class="hm-cell l${level}" data-tip="${tip}"></span>`;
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
          <div class="name"><span class="mono">${esc(r.repo)}</span><b>${r.count}</b></div>
          <div class="bar-track"><span style="width:${(r.count / max) * 100}%"></span></div>
        </button>`).join('')
    : '<div class="empty">Nenhum repositório com atividade</div>';
}

function renderTopContributors() {
  const list = summary.top_contributors;
  $('top-contrib').innerHTML = list.length
    ? list.map((c) => `<li><span class="av">${avatarHtml(c.actor, c.avatar)}</span><span>${esc(c.actor)}</span><b>${c.count}</b></li>`).join('')
    : '<li class="empty">Nenhum contribuidor na janela</li>';
}

function renderReleases() {
  const list = summary.releases;
  $('releases').innerHTML = list.length
    ? list.map((r) => `
        <li><a href="${esc(r.url || '#')}" target="_blank" rel="noopener">
          <span class="tag">${esc(r.tag)}</span> <span class="muted">${esc(r.name && r.name !== r.tag ? r.name : '')}</span><br>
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
    <span class="av">${avatarHtml(e.actor, e.actor_avatar)}<span class="ty k-${kind}">${icon(KIND_ICON[kind])}</span></span>
    <span class="ev-body">${describe(e)}<time class="ev-time" data-ts="${esc(e.ts)}">${timeAgo(new Date(e.ts))}</time></span>`;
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
      ? 'Nenhum evento para esse filtro'
      : 'Nenhum evento ainda — configure o webhook<small>No GitHub: Settings → Webhooks → aponte para <code>/webhooks/github</code></small>';
  }
  $('more-btn').hidden = nextBefore == null;
}

function renderPauseState() {
  $('pause-btn').innerHTML = paused ? `${icon('play')} Retomar` : `${icon('pause')} Pausar`;
  $('pause-btn').setAttribute('aria-pressed', paused);
  const resume = $('resume');
  resume.hidden = !paused || buffered.length === 0;
  resume.textContent = `+${buffered.length} novos — clique para ver`;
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
  document.querySelector('.hdr').hidden = true;
  $('expired').hidden = false;
}

function showBanner(text) {
  const b = $('err-banner');
  b.textContent = text;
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
  renderKpis();
  renderActivity();
  renderPrs();
  renderCi();
  renderHeatmap();
  renderTopRepos();
  renderTopContributors();
  renderReleases();

  // o feed só é recarregado quando não há pausa e (primeira carga ou filtro mudou)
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

let feedStale = false;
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
function renderThemeButton() {
  const dark = document.documentElement.dataset.theme === 'dark';
  $('theme-btn').innerHTML = icon(dark ? 'sun' : 'moon');
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('acme-gh-theme', next); } catch { /* sem storage */ }
  renderThemeButton();
  applyChartTheme();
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
let summaryInterval;

function init() {
  renderThemeButton();
  buildChips();
  renderPauseState();
  buildKpiTiles();
  buildActivityChart();
  buildCiChart();
  setupEvents();
  void loadSummary();
  connect();
  summaryInterval = setInterval(loadSummary, 60000);
  setInterval(renderLastActivity, 1000);
}

init();
