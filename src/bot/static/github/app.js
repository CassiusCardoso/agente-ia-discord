'use strict';

// ---------- estado ----------
const TZ = 'America/Sao_Paulo';
let day = todayStr();       // YYYY-MM-DD no fuso de São Paulo
let data = null;            // resposta de /api/github/day
let events = [];            // linha do tempo, mais novo primeiro
let typeFilter = null;      // chave de COUNTERS
let personFilter = null;    // login
const seenIds = new Set();
let lastId = 0;
let loadSeq = 0;
let refreshTimer = null;
let stream = null;
let backoff = 1000;
let failures = 0;
let dayInterval;

const $ = (id) => document.getElementById(id);

// ---------- DOM sem innerHTML: dados da API entram só via textContent/setAttribute ----------
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (name === 'class') node.className = value;
    else if (name.startsWith('on')) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value);
  }
  node.append(...children.flat().filter((c) => c != null && c !== false));
  return node;
}

const githubUrl = (url) => (typeof url === 'string' && url.startsWith('https://github.com/') ? url : null);

// ---------- datas e textos ----------
function todayStr() {
  return new Date().toLocaleDateString('en-CA', { timeZone: TZ });
}

const dayOf = (ts) => new Date(ts).toLocaleDateString('en-CA', { timeZone: TZ });

function shiftDay(dateStr, delta) {
  const d = new Date(`${dateStr}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() + delta);
  return d.toISOString().slice(0, 10);
}

const clock = (ts) => new Date(ts).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit', timeZone: TZ });

function timeAgo(date) {
  const s = Math.max(0, (Date.now() - date.getTime()) / 1000);
  if (s < 60) return 'agora';
  if (s < 3600) return `há ${Math.floor(s / 60)} min`;
  if (s < 86400) return `há ${Math.floor(s / 3600)} h`;
  return `há ${Math.floor(s / 86400)} d`;
}

// ---------- eventos: etiqueta, texto e filtros ----------
function tagOf(e) {
  switch (e.type) {
    case 'push': return ['PUSH', 'push'];
    case 'create': case 'delete': return [e.meta?.ref_type === 'tag' ? 'TAG' : 'BRANCH', 'branch'];
    case 'pull_request': return e.action === 'merged' ? ['MERGE', 'merge'] : ['PR', 'pr'];
    case 'pull_request_review': return ['REVIEW', 'review'];
    case 'issues': return ['ISSUE', 'issue'];
    case 'issue_comment': return ['COMENTÁRIO', 'comment'];
    case 'workflow_run': return e.meta?.conclusion === 'failure' ? ['CI', 'fail'] : ['CI', 'ok'];
    case 'release': return ['RELEASE', 'release'];
    default: return [e.type.toUpperCase(), 'other'];
  }
}

function describe(e) {
  const m = e.meta || {};
  const repo = e.repo ? ` em ${e.repo}` : '';
  const title = e.title ? ` ${e.title}` : '';
  switch (e.type) {
    case 'push': {
      const n = Number(m.commits) || 1;
      return `push de ${n} commit${n > 1 ? 's' : ''}${repo}${m.branch ? ` (${m.branch})` : ''}`;
    }
    case 'create': return `criou ${m.ref_type || 'ref'} ${m.ref}${repo}`;
    case 'delete': return `removeu ${m.ref_type || 'ref'} ${m.ref}${repo}`;
    case 'pull_request': {
      const verbs = { opened: 'abriu', merged: 'fez merge de', closed: 'fechou', reopened: 'reabriu', ready_for_review: 'marcou como pronto' };
      const verb = verbs[e.action] || 'atualizou';
      return `${verb} PR #${m.number}${title}${repo}`;
    }
    case 'pull_request_review': {
      const verbs = { approved: 'aprovou', changes_requested: 'pediu mudanças em', commented: 'comentou em' };
      return `${verbs[m.state] || 'revisou'} PR #${m.number}${title}${repo}`;
    }
    case 'issues': {
      const verbs = { opened: 'abriu', closed: 'fechou', reopened: 'reabriu' };
      return `${verbs[e.action] || 'atualizou'} issue #${m.number}${title}${repo}`;
    }
    case 'issue_comment': return `comentou em #${m.number}${title}${repo}`;
    case 'release': return `publicou ${m.tag || e.title}${repo}`;
    case 'workflow_run': {
      const outcome = { success: 'passou', failure: 'falhou', cancelled: 'foi cancelado' }[m.conclusion] || `terminou (${m.conclusion})`;
      return `${m.name || 'workflow'} ${outcome}${repo}`;
    }
    case 'star': return `deu uma estrela${repo}`;
    case 'fork': return `fez fork${repo}`;
    default: return `${e.type}${repo}`;
  }
}

const COUNTERS = [
  { key: 'commits', label: 'Commits', match: (e) => e.type === 'push' },
  { key: 'pushes', label: 'Pushes', match: (e) => e.type === 'push' },
  { key: 'prs', label: 'PRs abertos', match: (e) => e.type === 'pull_request' && e.action === 'opened' },
  { key: 'merges', label: 'Merges', match: (e) => e.type === 'pull_request' && e.action === 'merged' },
  { key: 'reviews', label: 'Reviews', match: (e) => e.type === 'pull_request_review' },
  { key: 'ci', label: 'CI ok / falhas', match: (e) => e.type === 'workflow_run' },
];

// comentários automáticos (ex.: SonarCloud em todo PR) só poluem a linha do tempo
const isBotComment = (e) => e.type === 'issue_comment' && (e.actor || '').endsWith('[bot]');

function matchesFilters(e) {
  if (isBotComment(e)) return false;
  if (personFilter && e.actor !== personFilter) return false;
  return !typeFilter || COUNTERS.find((c) => c.key === typeFilter).match(e);
}

// ---------- cabeçalho ----------
function renderHeader() {
  const owner = data.owner_type === 'org' ? `da org ${data.owner}` : `de ${data.owner}`;
  setTitle(`ACME · GitHub ${owner}`);
  const label = new Date(`${data.date}T12:00:00Z`).toLocaleDateString('pt-BR', { weekday: 'short', day: '2-digit', month: 'short', timeZone: 'UTC' });
  $('day-label').textContent = label;
  $('day-next').disabled = data.is_today;
  $('day-today').hidden = data.is_today;
}

function setTitle(text) {
  $('title').textContent = text;
  document.title = text;
}

function setConnection(state) {
  $('conn').className = `conn ${state}`;
  $('conn-label').textContent = { live: 'ao vivo', reconnecting: 'reconectando', offline: 'offline' }[state];
}

// ---------- resumo do dia ----------
function counterValue(key) {
  const t = data.totals;
  if (key === 'ci') {
    return [String(t.ci_ok), ' / ', el('span', { class: t.ci_fail ? 'fail' : '' }, String(t.ci_fail))];
  }
  return String({ commits: t.commits, pushes: t.pushes, prs: t.prs_opened, merges: t.merges, reviews: t.reviews }[key]);
}

function renderCounters() {
  $('counters').replaceChildren(...COUNTERS.map((c) => el('button', {
    type: 'button', class: 'counter', 'aria-pressed': String(typeFilter === c.key),
    onclick: () => { typeFilter = typeFilter === c.key ? null : c.key; renderCounters(); renderFilters(); renderTimeline(); },
  }, el('span', { class: 'label' }, c.label), el('span', { class: 'value' }, counterValue(c.key)))));
}

// ---------- time ----------
// [chave, singular, plural, classe]
const CHIPS = [
  ['commits', 'commit', 'commits', ''], ['prs_opened', 'PR', 'PRs', ''], ['merges', 'merge', 'merges', ''],
  ['reviews', 'review', 'reviews', ''], ['issues', 'issue', 'issues', ''], ['ci_ok', 'CI ok', 'CI ok', 'ok'],
  ['ci_fail', 'CI falhou', 'CI falharam', 'fail'], ['releases', 'release', 'releases', ''],
];

function avatar(name, url) {
  const initials = (name || '?').slice(0, 2).toUpperCase();
  const fallback = () => el('span', { class: 'pic' }, initials);
  if (typeof url !== 'string' || !url.startsWith('https://')) return fallback();
  const img = el('img', { class: 'pic', src: url, alt: '', loading: 'lazy' });
  img.addEventListener('error', () => img.replaceWith(fallback()));
  return img;
}

function recentText(e) {
  if (e.type === 'workflow_run') return `${e.meta?.name || 'CI'} ${e.meta?.conclusion === 'failure' ? 'falhou' : 'passou'}`;
  if (e.type === 'release') return `release ${e.meta?.tag || e.title || ''}`.trim();
  return e.title || describe(e);
}

function personCard(m) {
  const chips = CHIPS.filter(([key]) => m.counts[key] > 0)
    .map(([key, one, many, cls]) => el('span', { class: `chip ${cls}` }, `${m.counts[key]} ${m.counts[key] === 1 ? one : many}`));
  const recent = m.recent.map((e) => el('li', {}, `${e.repo || '—'} · ${recentText(e)}`));
  return el('button', {
    type: 'button', class: 'person', 'aria-pressed': String(personFilter === m.actor),
    onclick: () => { personFilter = personFilter === m.actor ? null : m.actor; renderPeople(); renderFilters(); renderTimeline(); },
  },
  el('span', { class: 'who' }, avatar(m.actor, m.avatar), el('b', {}, m.actor),
    el('time', { class: 'ago', 'data-ts': m.last_ts }, timeAgo(new Date(m.last_ts)))),
  el('span', { class: 'chips' }, chips),
  el('ul', { class: 'recent' }, recent));
}

function renderPeople() {
  const active = data.members.length;
  const heading = data.is_today ? 'Time hoje' : 'Time no dia';
  const total = active + data.inactive.length;
  $('team-h').textContent = data.owner_type === 'org' ? `${heading} · ${active} de ${total} ativos` : `${heading} · ${active} ativo${active === 1 ? '' : 's'}`;
  $('people').replaceChildren(...data.members.map(personCard));

  const idle = $('inactive');
  idle.hidden = data.inactive.length === 0;
  idle.replaceChildren('Sem atividade ' + (data.is_today ? 'hoje' : 'no dia') + ': ', ...data.inactive.flatMap((login, i) => [i ? ' · ' : '', el('span', {}, login)]));
}

// ---------- linha do tempo ----------
function renderFilters() {
  const chips = [];
  if (typeFilter) {
    chips.push(el('button', { type: 'button', class: 'filter', onclick: () => { typeFilter = null; renderCounters(); renderFilters(); renderTimeline(); } },
      `${COUNTERS.find((c) => c.key === typeFilter).label} ✕`));
  }
  if (personFilter) {
    chips.push(el('button', { type: 'button', class: 'filter', onclick: () => { personFilter = null; renderPeople(); renderFilters(); renderTimeline(); } },
      `${personFilter} ✕`));
  }
  $('filters').replaceChildren(...chips);
}

function timelineRow(e, isNew) {
  const [tag, cls] = tagOf(e);
  const href = githubUrl(e.url);
  const attrs = { class: `row${isNew ? ' new' : ''}${cls === 'fail' ? ' bad' : ''}`, href, target: href && '_blank', rel: href && 'noopener' };
  return el('li', {}, el(href ? 'a' : 'div', attrs,
    el('time', { datetime: e.ts }, clock(e.ts)),
    el('span', { class: `tag ${cls}` }, tag),
    el('span', { class: 'what' }, el('b', {}, e.actor || 'sistema'), ` · ${describe(e)}`)));
}

function renderTimeline(freshId = null) {
  const visible = events.filter(matchesFilters);
  $('timeline').replaceChildren(...visible.map((e) => timelineRow(e, e.id === freshId)));
  const empty = $('tl-empty');
  empty.hidden = visible.length > 0;
  empty.textContent = events.some((e) => !isBotComment(e)) ? 'Nenhum evento para esse filtro.' : 'Nenhum evento neste dia.';
}

function renderAll() {
  renderHeader();
  renderCounters();
  renderPeople();
  renderFilters();
  renderTimeline();
}

// ---------- dados ----------
function showExpired() {
  stream?.close();
  clearInterval(dayInterval);
  $('app').hidden = true;
  $('top').hidden = true;
  $('expired').hidden = false;
}

function showBanner(text) {
  const b = $('err-banner');
  b.textContent = text;
  b.hidden = !text;
}

async function loadDay() {
  const seq = ++loadSeq;
  try {
    const res = await fetch(`/api/github/day?date=${day}`, { credentials: 'same-origin' });
    if (res.status === 401) return showExpired();
    if (!res.ok) throw new Error(res.status);
    const body = await res.json();
    if (seq !== loadSeq) return; // chegou uma resposta mais nova
    data = body;
    events = body.events;
    events.forEach((e) => seenIds.add(e.id));
    lastId = Math.max(lastId, ...events.map((e) => e.id), 0);
    showBanner('');
    renderAll();
  } catch {
    showBanner('Não foi possível atualizar os dados. Tentando novamente…');
  }
}

function goToDay(date) {
  day = date;
  typeFilter = null;
  personFilter = null;
  void loadDay();
}

// atualiza contadores e cartões no máximo a cada 3s depois de eventos ao vivo
function scheduleRefresh() {
  if (refreshTimer) return;
  refreshTimer = setTimeout(() => { refreshTimer = null; void loadDay(); }, 3000);
}

function onLiveEvent(e) {
  if (seenIds.has(e.id)) return;
  seenIds.add(e.id);
  lastId = Math.max(lastId, e.id);
  if (day !== todayStr() || dayOf(e.ts) !== day) return;
  events.unshift(e);
  events.sort((a, b) => b.id - a.id);
  renderTimeline(e.id);
  scheduleRefresh();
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

// ---------- início ----------
function refreshAgo() {
  document.querySelectorAll('time[data-ts]').forEach((t) => { t.textContent = timeAgo(new Date(t.dataset.ts)); });
}

function init() {
  $('day-prev').addEventListener('click', () => goToDay(shiftDay(day, -1)));
  $('day-next').addEventListener('click', () => goToDay(shiftDay(day, 1)));
  $('day-today').addEventListener('click', () => goToDay(todayStr()));
  void loadDay();
  connect();
  dayInterval = setInterval(() => { if (day === todayStr()) void loadDay(); }, 60000);
  setInterval(refreshAgo, 30000);
}

init();
