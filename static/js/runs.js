/* Runs: progress of FDS runs and what their files say. Everything FDS wrote is added as text nodes only. */
(function () {
  'use strict';
  const $ = id => document.getElementById(id), POLL = 5000, WATCH = 'fds_runs_watch';
  const cards = {}, reports = {};
  let other = null, outside = [];       // FDS that runs on this computer but was not started here
  // ── the watcher: reads the files of every running simulation by itself ──
  const GUARD = 60000, STALL_S = 900, guard = {};       // per run: what was already said, the last time step and when it changed
  const guardOn = () => $('runGuard').checked;
  const alike = s => s.replace(/[-+]?\d[\d.,eE+-]*/g, '#');     // the same finding with other numbers is not new
  function notify(title, text) {
    document.title = '(!) Runs — FDS LLM Assistant';
    try { if (window.Notification && Notification.permission === 'granted') new Notification(title, { body: text.slice(0, 300), tag: title }); } catch (e) { /* the page shows it */ }
  }
  function alertBox(box, title, lines, path) {
    const a = el('div', 'run-alert');
    a.setAttribute('role', 'alert');
    a.append(el('strong', '', `${new Date().toLocaleTimeString()} — ${title}`));
    const u = el('ul');
    lines.forEach(x => u.append(el('li', '', x)));
    a.append(u, button('Ask the assistant', () => explain(path)), button('Dismiss', () => { a.remove(); if (!document.querySelector('.run-alert')) document.title = 'Runs — FDS LLM Assistant'; }));
    box.prepend(a);
  }
  // What is new in a report, and whether the run stands still. `key` names the run, `r` is its report, `time` its last time step.
  function newsOf(key, r, time) {
    const g = guard[key] = guard[key] || { said: new Set(), time: null, at: Date.now(), stalled: false };
    const fresh = r.findings.filter(f => !g.said.has(alike(f.text)));
    fresh.forEach(f => g.said.add(alike(f.text)));
    const out = fresh.map(f => f.text + (f.certain ? '' : ' (likely)'));
    if (time != null && time !== g.time) { g.time = time; g.at = Date.now(); g.stalled = false; }
    else if (time != null && !g.stalled && Date.now() - g.at > STALL_S * 1000) {
      g.stalled = true;
      out.push(`no new time step for ${Math.round((Date.now() - g.at) / 60000)} minutes (still at ${time} s): the run may hang, or one step takes very long`);
    }
    return out;
  }
  async function guardRound() {
    if (!guardOn()) return;
    let seen = 0;
    for (const [name, c] of Object.entries(cards)) {
      const r = c.run;
      if (!r) continue;
      const g = guard[name] = guard[name] || { said: new Set(), time: null, at: Date.now(), stalled: false };
      if (r.state !== 'running') {
        if (g.was === 'running') {          // it ended while being watched
          const good = r.state === 'finished';
          alertBox(c.box, `${r.chid} is no longer running: ${r.state}`, r.error ? ['FDS says: ' + r.error] : [], r.folder);
          notify(`${r.chid}: ${r.state}`, r.error || (good ? 'The run has ended.' : 'Open the Runs page for what the files show.'));
          if (!good) read(name);
        }
        g.was = r.state;
        continue;
      }
      g.was = 'running';
      seen++;
      try {
        const rep = await call('/api/agent/diagnose', { name }), news = newsOf(name, rep, r.time_s);
        if (news.length) {
          alertBox(c.box, `The watcher found something in ${r.chid}`, news, r.folder);
          showReport(c.report, rep);
          reports[name] = true;
          notify(`${r.chid}: something to look at`, news.join('; '));
        }
      } catch (e) { /* the next round tries again */ }
    }
    const p = sessionStorage.getItem(WATCH);
    if (p && other && other.state === 'running') seen++;
    $('runGuardNote').textContent = seen ? `Watching ${seen} running simulation${seen > 1 ? 's' : ''}; last read at ${new Date().toLocaleTimeString()}.` : outside.length ? 'No simulation started here is running.' : 'No simulation is running at the moment.';
  }

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  async function call(url, data) {
    const r = await fetch(url, data ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) } : {});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || 'HTTP ' + r.status);
    return d;
  }
  const button = (text, act, cls = 'btn-outline-secondary') => { const b = el('button', 'btn btn-sm ' + cls, text); b.type = 'button'; b.onclick = act; return b; };
  const span = s => s > 172800 ? (s / 86400).toFixed(1) + ' days' : s > 5400 ? (s / 3600).toFixed(1) + ' h' : s > 90 ? Math.round(s / 60) + ' min' : Math.round(s) + ' s';

  function list(box, title, items, make) {
    if (!items.length) return;
    box.append(el('h3', '', title));
    const u = el('ul');
    items.forEach(x => u.append(make(x)));
    box.append(u);
  }
  function showReport(box, r) {
    box.replaceChildren();
    list(box, 'What the files show', r.findings, f => el('li', f.certain ? '' : 'likely', f.text + (f.certain ? '' : ' (likely)')));
    if (!r.findings.length) box.append(el('p', '', 'The files show no fault.'));
    list(box, 'Facts', r.facts, f => el('li', '', f));
    if (r.records.length) { box.append(el('h3', '', 'Script lines concerned')); r.records.forEach(x => box.append(el('pre', '', x.line + ': ' + x.text))); }
    r.errors.forEach(e => e.source.slice(0, 1).forEach(s => {
      box.append(el('h3', '', `Error ${e.number} in the FDS source, ${s.at}` + (e.section ? `; User's Guide: ${e.section}` : '')), el('pre', '', s.code));
    }));
  }
  function explain(path) {
    sessionStorage.setItem('fds_agent_ask', `Debug the run "${path}"`);
    location.href = '/agent';
  }
  async function results(path, say) {
    try {
      const d = await call('/api/load', { path });
      if (d.success === false) throw new Error(d.error || 'the case could not be read');
      localStorage.setItem('fds_sim_path', d.path);
      location.href = '/overview';
    } catch (e) { say(e.message); }
  }

  function card(r) {
    let c = cards[r.name];
    if (!c) {
      c = cards[r.name] = { box: el('section', 'run'), head: el('div', 'run-head'), body: el('div'), report: el('div') };
      c.box.append(c.head, c.body, c.report);
      c.say = t => c.body.append(el('p', '', t));
    }
    c.run = r;
    const key = JSON.stringify(r);
    if (c.key === key) return c;
    c.key = key;
    const going = r.state === 'running', tools = el('div', 'run-tools');
    if (going) tools.append(button('Stop', async e => { e.target.disabled = true; try { await call('/api/agent/runs/stop', { name: r.name }); refresh(); } catch (x) { c.say(x.message); } }));
    if (r.smv) tools.append(button('Open results', () => results(r.smv, c.say)));
    tools.append(button('Read the files', () => read(r.name)), button('Ask the assistant', () => explain(r.folder)));
    c.head.replaceChildren(el('h2', '', r.chid), el('span', 'state ' + r.state, r.state), tools);
    const bar = el('progress'), done = r.time_s == null ? 0 : (r.time_s - r.t_begin) / (r.t_end - r.t_begin);
    bar.max = 1; bar.value = done; bar.setAttribute('aria-label', 'Progress');
    c.body.replaceChildren(bar, el('p', '', (r.time_s == null ? 'No time step yet' : `${r.time_s} of ${r.t_end} s (${Math.round(100 * done)} %)`)
      + (r.left_s ? `, about ${span(r.left_s)} left` : '') + `, ${r.processes} MPI process${r.processes > 1 ? 'es' : ''}`));
    if (r.error) c.body.append(el('p', '', 'FDS says: ' + r.error));
    c.body.append(el('p', 'path', r.folder));
    if (r.state === 'failed' && !reports[r.name]) read(r.name);      // a failed run is debugged at once
    return c;
  }
  async function read(name) {
    reports[name] = true;
    const c = cards[name];
    try { showReport(c.report, await call('/api/agent/diagnose', { name })); } catch (e) { c.report.replaceChildren(el('p', '', e.message)); }
  }
  async function refresh() {
    try {
      const d = await call('/api/agent/runs');
      const want = d.runs.map(r => card(r).box), have = [...$('runList').children];
      if (want.length !== have.length || want.some((b, i) => b !== have[i])) $('runList').replaceChildren(...want);
      if (!want.length) $('runList').replaceChildren(el('p', 'lead-in mt-3', 'No run was started here yet.'));
      outside = d.outside || [];
      $('runOutside').replaceChildren(...outside.map(o => {
        const p = el('p', 'small mb-1', `FDS is running on this computer, started elsewhere: ${o.input || 'a case'}, ${o.processes} process${o.processes > 1 ? 'es' : ''}`
          + (o.folder ? ` in ${o.folder}. ` : '; its folder cannot be read from here. '));
        if (o.folder && sessionStorage.getItem(WATCH) !== o.folder) p.append(button('Read and watch it', () => { $('runPath').value = o.folder; watch(o.folder); }));
        return p;
      }));
    } catch (e) { $('runList').replaceChildren(el('p', 'lead-in mt-3', e.message)); }
  }
  async function watch(path) {
    try {
      const r = await call('/api/agent/diagnose', { path });
      if (!other) {
        other = { box: el('section', 'run'), head: el('div', 'run-head'), report: el('div') };
        other.box.append(other.head, other.report);
      }
      const tools = el('div', 'run-tools');
      tools.append(button('Ask the assistant', () => explain(path)), button('Close', () => { sessionStorage.removeItem(WATCH); $('runOther').replaceChildren(); other = null; }));
      other.head.replaceChildren(el('h2', '', r.run.split(/[\\/]/).pop()), el('span', 'state', r.state), tools);
      showReport(other.report, r);
      if (![...$('runOther').children].includes(other.box)) $('runOther').replaceChildren(other.box);
      // the same watch for a run started elsewhere: what is new, a standstill, and its end
      const name = r.run.split(/[\\/]/).pop(), step = (r.facts.find(f => /last simulated time/i.test(f)) || '');
      if (guardOn()) {
        const news = newsOf('path:' + path, r, step || null);
        if (other.state === 'running' && r.state !== 'running') news.unshift(`the run is no longer running: ${r.state}`);
        if (r.state !== 'running' && other.state !== 'running') news.length = 0;        // a run that was not running when read: its report says it all
        if (news.length) { alertBox(other.box, `The watcher found something in ${name}`, news, path); notify(`${name}: something to look at`, news.join('; ')); }
      }
      other.state = r.state;
      sessionStorage.setItem(WATCH, path);
    } catch (e) { $('runOther').replaceChildren(el('p', 'mt-3', e.message)); other = null; }
  }

  $('runWatch').onsubmit = e => { e.preventDefault(); const p = $('runPath').value.trim(); if (p) watch(p); };
  const kept = sessionStorage.getItem(WATCH);
  if (kept) { $('runPath').value = kept; watch(kept); }
  try { $('runGuard').checked = localStorage.getItem('fds_runs_guard') !== '0'; } catch (e) { /* on by default */ }
  $('runGuard').addEventListener('change', () => {
    try { localStorage.setItem('fds_runs_guard', guardOn() ? '1' : '0'); } catch (e) { /* not kept */ }
    // the browser asks once whether this page may show notifications; without them the page alone tells
    if (guardOn() && window.Notification && Notification.permission === 'default') Notification.requestPermission();
    guardRound();
  });
  window.addEventListener('focus', () => { if (!document.querySelector('.run-alert')) document.title = 'Runs — FDS LLM Assistant'; });
  refresh().then(guardRound);
  setInterval(() => { if (!document.hidden) refresh(); }, POLL);
  setInterval(() => { const p = sessionStorage.getItem(WATCH); if (!document.hidden && p && other) watch(p); }, 6 * POLL);
  // the watcher also works while the tab is in the background: it then refreshes the list and the other run itself
  setInterval(async () => {
    if (!guardOn()) return;
    const p = sessionStorage.getItem(WATCH);
    if (document.hidden) { await refresh(); if (p && other) await watch(p); }
    guardRound();
  }, GUARD);
})();
