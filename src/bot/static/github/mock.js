// Dados falsos para pré-visualizar o dashboard sem backend (usado só por mock.html).
// Use ?expired=1 para ver o estado de link expirado.
(function () {
  const repos = ['api', 'web-app', 'infra', 'docs', 'bot-discord'];
  const people = ['cassius', 'marina', 'rafael', 'julia', 'dev-bot'];
  const types = ['push', 'push', 'pull_request', 'pull_request', 'issues', 'workflow_run', 'workflow_run', 'release', 'star', 'pull_request_review', 'issue_comment'];
  const rand = (n) => Math.floor(Math.random() * n);
  const pick = (list) => list[rand(list.length)];
  let nextId = 200;

  function fakeEvent(minutesAgo) {
    const type = pick(types);
    const n = rand(40) + 1;
    const actions = { pull_request: pick(['opened', 'merged', 'opened', 'closed']), issues: pick(['opened', 'closed']) };
    return {
      id: nextId--, type, action: actions[type] || null, repo: pick(repos), actor: pick(people),
      actor_avatar: Math.random() < 0.4 ? 'https://github.com/octocat.png' : null,
      title: pick(['feat: filtro por repositório', 'fix: timeout no webhook', 'chore: atualiza dependências', 'docs: guia de deploy']),
      url: 'https://github.com', ts: new Date(Date.now() - minutesAgo * 60000).toISOString(),
      meta: { commits: rand(5) + 1, branch: 'main', number: n, tag: 'v1.' + rand(9) + '.0', state: pick(['approved', 'commented']), name: pick(['Build', 'Testes', 'Deploy']), conclusion: pick(['success', 'success', 'failure']) },
    };
  }

  const recent = Array.from({ length: 50 }, (_, i) => fakeEvent(i * 17 + 1));
  let commits = 128;

  function kpi(value, ci) {
    const spark = Array.from({ length: 12 }, () => (ci ? 60 + Math.random() * 40 : rand(20)));
    return { value, prev: ci ? 78 : Math.round(value * 0.85), spark };
  }

  function summary(win) {
    const n = 24;
    const step = { '1h': 300000, '24h': 3600000, '7d': 6 * 3600000, '30d': 86400000 }[win];
    const series = {};
    ['push', 'pull_request', 'issues', 'workflow_run', 'release', 'other'].forEach((k) => {
      series[k] = Array.from({ length: n }, () => rand(k === 'push' ? 14 : 6));
    });
    return {
      owner: 'cassius', owner_type: 'user', window: win, generated_at: new Date().toISOString(),
      kpis: { commits: kpi(commits), prs_opened: kpi(14), prs_merged: kpi(9), issues_opened: kpi(7), issues_closed: kpi(5), ci_success_rate: kpi(87, true), contributors: kpi(5) },
      timeline: { buckets: Array.from({ length: n }, (_, i) => new Date(Date.now() - (n - i) * step).toISOString()), series },
      heatmap: Array.from({ length: 7 }, (_, d) => ({
        date: new Date(Date.now() - (6 - d) * 86400000).toISOString().slice(0, 10),
        hours: Array.from({ length: 24 }, (_, h) => (h >= 9 && h <= 19 ? rand(12) : rand(3))),
      })),
      pr_stats: { open: 6, in_review: 3, merged: 9, avg_merge_hours: 5.33 },
      ci: { success: 26, failure: 4, rate: 87, p50_duration_s: 134, workflows: [{ name: 'Build', success: 12, failure: 1 }, { name: 'Testes', success: 9, failure: 3 }, { name: 'Deploy', success: 5, failure: 0 }],
        recent: ['success', 'success', 'failure', 'success', 'success'].map((c, i) => ({ name: 'Build', repo: 'api', conclusion: c, url: 'https://github.com', ts: new Date(Date.now() - i * 3600000).toISOString() })) },
      top_repos: repos.map((repo, i) => ({ repo, count: 60 - i * 11 })),
      top_contributors: people.map((actor, i) => ({ actor, avatar: i % 2 ? 'https://github.com/octocat.png' : null, count: 40 - i * 7 })),
      releases: [{ repo: 'api', tag: 'v1.2.0', name: 'Filtros avançados', url: 'https://github.com', ts: new Date(Date.now() - 86400000).toISOString() }, { repo: 'web-app', tag: 'v0.9.1', name: 'v0.9.1', url: 'https://github.com', ts: new Date(Date.now() - 4 * 86400000).toISOString() }],
      repos, recent,
    };
  }

  const realFetch = window.fetch.bind(window);
  window.fetch = async (url, opts) => {
    const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
    if (!String(url).startsWith('/api/github')) return realFetch(url, opts);
    if (location.search.includes('expired=1')) return json({ error: 'unauthorized' }, 401);
    const q = new URL(url, location.origin).searchParams;
    if (url.includes('/summary')) return json(summary(q.get('window') || '24h'));
    const older = Array.from({ length: 50 }, (_, i) => fakeEvent(1000 + i * 20));
    older.forEach((e, i) => { e.id = Number(q.get('before')) - 1 - i; });
    return json({ events: older, next_before: older[49].id > 1 ? older[49].id : null });
  };

  window.EventSource = class {
    constructor() {
      this.readyState = 1;
      this.listeners = [];
      setTimeout(() => this.onopen && this.onopen(), 300);
      this.timer = setInterval(() => {
        const e = fakeEvent(0);
        e.id = ++window.__mockLastId;
        commits += e.type === 'push' ? 1 : 0;
        recent.unshift(e);
        this.listeners.forEach((fn) => fn({ data: JSON.stringify(e) }));
      }, 3000);
    }
    addEventListener(_name, fn) { this.listeners.push(fn); }
    close() { clearInterval(this.timer); }
  };
  EventSource.CLOSED = 2;
  window.__mockLastId = 1000;
})();
