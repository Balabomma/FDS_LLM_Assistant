/* Assistant page. Model text is untrusted: it is only ever added as text nodes, never as HTML. */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const log = $('agentLog'), input = $('agentInput'), send = $('agentSend'), stop = $('agentStop');
  const KEY = 'fds_agent_chat';
  let state = restore(), running = null;

  function restore() {
    try {
      const s = JSON.parse(sessionStorage.getItem(KEY));
      if (s && s.id && Array.isArray(s.items)) return s;
    } catch (e) { /* start afresh */ }
    return { id: newId(), items: [] };
  }
  function newId() {
    return Array.from(crypto.getRandomValues(new Uint8Array(12)), b => b.toString(16).padStart(2, '0')).join('');
  }
  function save() {
    try { sessionStorage.setItem(KEY, JSON.stringify(state)); } catch (e) { /* storage full: the page still works */ }
  }
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  // ── a small Markdown subset ──
  function inline(parent, text) {
    const re = /\*\*(.+?)\*\*|`([^`]+)`|((?:\[(?:tool|doc):\w+\])+)/g;
    let at = 0, m;
    while ((m = re.exec(text))) {
      parent.append(text.slice(at, m.index));
      if (m[1] != null) { const b = el('strong'); inline(b, m[1]); parent.append(b); }
      else if (m[2] != null) parent.append(el('code', '', m[2]));
      else parent.append(el('span', 'agent-cite', m[3]));
      at = m.index + m[0].length;
    }
    parent.append(text.slice(at));
  }
  function codeBlock(text) {
    const box = el('div', 'agent-code'), copy = el('button', 'btn btn-sm btn-outline-secondary', 'Copy');
    copy.type = 'button';
    copy.onclick = () => navigator.clipboard.writeText(text).then(() => {
      copy.textContent = 'Copied';
      setTimeout(() => { copy.textContent = 'Copy'; }, 1500);
    });
    const tools = el('div', 'agent-code-tools');
    if (/^\s*&(HEAD|MESH)\b/im.test(text)) {
      const open = el('button', 'btn btn-sm btn-outline-secondary', 'Open in 3D editor');
      open.type = 'button';
      open.onclick = () => {
        let last = {};
        try { last = JSON.parse(sessionStorage.getItem('fds_editor')) || {}; } catch (e) { /* none */ }
        const id = /\bCHID\s*=\s*['"]([\w.-]+)/i.exec(text);
        // the text that was in the editor stays the version to compare with
        sessionStorage.setItem('fds_editor', JSON.stringify({ name: last.name || (id ? id[1] : 'input') + '.fds', text, base: last.text || text, caseId: last.caseId || '' }));
        location.href = '/editor';
      };
      tools.append(open);
    }
    tools.append(copy);
    box.append(el('pre', '', text), tools);
    return box;
  }
  function table(rows) {
    const t = el('table');
    rows.filter(r => !/^\s*\|?[\s:|-]+\|?\s*$/.test(r)).forEach((r, i) => {
      const tr = el('tr');
      r.trim().replace(/^\||\|$/g, '').split('|').forEach(c => { const d = el(i ? 'td' : 'th'); inline(d, c.trim()); tr.append(d); });
      t.append(tr);
    });
    return t;
  }
  function markdown(parent, text) {
    const lines = text.split('\n');
    const list = /^\s*(?:[-*]|\d+[.)])\s+/;
    for (let i = 0; i < lines.length;) {
      const ln = lines[i];
      if (/^\s*```/.test(ln)) {
        const code = [];
        for (i++; i < lines.length && !/^\s*```/.test(lines[i]); i++) code.push(lines[i]);
        i++;
        parent.append(codeBlock(code.join('\n')));
      } else if (/^ {4}\S/.test(ln)) {
        const code = [];
        for (; i < lines.length && /^ {4}/.test(lines[i]); i++) code.push(lines[i].slice(4));
        parent.append(el('pre', 'mb-2', code.join('\n')));
      } else if (/^\s*\|.*\|/.test(ln)) {
        const rows = [];
        for (; i < lines.length && /^\s*\|/.test(lines[i]); i++) rows.push(lines[i]);
        parent.append(table(rows));
      } else if (list.test(ln)) {
        const u = el(/^\s*\d/.test(ln) ? 'ol' : 'ul');
        for (; i < lines.length && list.test(lines[i]); i++) { const li = el('li'); inline(li, lines[i].replace(list, '')); u.append(li); }
        parent.append(u);
      } else if (/^#{1,6}\s/.test(ln)) {
        const h = el('h4'); inline(h, ln.replace(/^#+\s*/, '')); parent.append(h); i++;
      } else if (!ln.trim()) {
        i++;
      } else {
        const p = el('p');
        if (/^\*\*(FDS accepted|FAILING|UNCHECKED|DOES NOT MATCH|Not verified|Warning)/.test(ln)) {
          p.className = 'agent-verdict' + (/^\*\*FDS accepted/.test(ln) ? '' : ' bad');
        }
        const para = [];
        do { para.push(lines[i++]); } while (i < lines.length && lines[i].trim() && !/^\s*(```|\||#{1,6}\s)/.test(lines[i]) && !list.test(lines[i]));
        para.forEach((s, k) => { if (k) p.append(el('br')); inline(p, s); });
        parent.append(p);
      }
    }
  }

  // ── messages ──
  function show(item) {
    $('agentHint').classList.add('d-none');
    const box = el('div', 'agent-msg ' + item.kind);
    if (item.kind === 'answer') {
      markdown(box, item.text);
      (item.plots || []).forEach(name => {
        const img = el('img');
        img.src = '/api/agent/plots/' + encodeURIComponent(name);
        img.alt = 'Plot ' + name;
        img.onload = bottom;
        box.append(img);
      });
      const chid = (item.case || '').split(/[\\/]/).pop().replace(/\.smv$/i, '');
      box.append(el('div', 'agent-meta', [item.seconds.toFixed(0) + ' s', item.model, chid && 'case ' + chid, item.notice].filter(Boolean).join(' · ')));
    } else {
      box.textContent = item.text;
    }
    log.append(box);
    bottom();
  }
  function add(item) { state.items.push(item); save(); show(item); }
  function bottom() { log.scrollTop = log.scrollHeight; }

  function askApproval(data) {
    const box = el('div', 'agent-ask'), yes = el('button', 'btn btn-sm btn-warning me-2', 'Run the check'), no = el('button', 'btn btn-sm btn-outline-secondary', 'Do not run');
    box.append(el('p', '', data.question + '. Run it?'), yes, no);
    const answer = v => {
      yes.disabled = no.disabled = true;
      post('/api/agent/approve', { id: data.id, yes: v }).then(r => {
        box.replaceChildren(el('span', '', r.ok ? (v ? 'Check approved.' : 'Check declined.') : 'This question is no longer open.'));
      });
    };
    yes.onclick = () => answer(true);
    no.onclick = () => answer(false);
    log.append(box);
    bottom();
    no.focus();
  }

  function post(url, data, signal) {
    return fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ chat: state.id, ...data }), signal });
  }

  async function ask(text) {
    if (running) return;
    running = new AbortController();
    add({ kind: 'user', text });
    send.classList.add('d-none');
    stop.classList.remove('d-none');
    const steps = el('div', 'agent-steps', 'Working…');
    log.append(steps);
    bottom();
    let finished = false;
    const on = {
      mode: d => { steps.textContent = { doc_qa: 'Reading the documentation…', generate: 'Preparing an input file…', analyse: 'Looking at the results…', pyrolysis: 'Working on the laboratory data…', run: 'Looking at the runs…', diagnose: 'Reading the files of the run…', tool: 'Running the FDS tool…', versions: 'Looking at the FDS releases…' }[d.mode] || 'Working…'; },
      tool: d => { const s = el('div'); s.append(d.id + ' ', el('code', '', d.name)); steps.append(s); bottom(); },
      result: d => { if (!d.ok) steps.append(el('div', '', d.id + ': ' + d.error)); },
      approve: askApproval,
      answer: d => { finished = true; add({ kind: 'answer', ...d }); },
      error: d => { finished = true; add({ kind: 'error', text: d.error }); },
      end: () => {}
    };
    try {
      const r = await post('/api/agent/chat', { message: text, path: typeof SIM_PATH === 'string' ? SIM_PATH : '' }, running.signal);
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'HTTP ' + r.status);
      const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = '';
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += value;
        let cut;
        while ((cut = buffer.indexOf('\n\n')) >= 0) {
          const part = buffer.slice(0, cut);
          buffer = buffer.slice(cut + 2);
          const m = /^event: (\w+)\ndata: (.*)$/s.exec(part);
          if (m && on[m[1]]) on[m[1]](JSON.parse(m[2]));
        }
      }
      if (!finished) throw new Error('The connection was closed before the answer was complete.');
    } catch (e) {
      add({ kind: 'error', text: e.name === 'AbortError' ? 'Stopped.' : e.message });
    }
    steps.remove();
    log.querySelectorAll('.agent-ask button').forEach(b => { b.disabled = true; });
    running = null;
    stop.classList.add('d-none');
    send.classList.remove('d-none');
    input.focus();
  }

  // ── controls ──
  $('agentForm').addEventListener('submit', e => {
    e.preventDefault();
    const text = input.value.trim();
    if ((!text && !file) || running) return;
    input.value = '';
    ask(withFile(text));
    attach(null);
  });
  function withFile(text) {
    return file ? (text || 'Check this FDS input file and correct what FDS rejects. Keep everything else unchanged.') + '\n\n```\n' + file.text.replace(/\s+$/, '') + '\n```' : text;
  }

  // ── attached input file ──
  const LONG = 10000;           // longer files do not leave room for an answer in the model's context
  let file = null;
  function attach(f) {
    file = f;
    const note = $('agentFileNote');
    note.classList.toggle('d-none', !f);
    note.replaceChildren();
    if (!f) return;
    const drop = el('button', 'btn btn-sm btn-link p-0 ms-2', 'Remove');
    drop.type = 'button';
    drop.onclick = () => attach(null);
    note.append('Attached: ' + f.name, drop);
  }
  $('agentAttach').addEventListener('click', () => $('agentFile').click());
  $('agentFile').addEventListener('change', async e => {
    const f = e.target.files[0];
    e.target.value = '';
    if (!f) return;
    const text = (await f.text()).replace(/\r\n/g, '\n');
    if (!/^\s*&\w+/m.test(text)) { attach(null); add({ kind: 'error', text: f.name + ' has no FDS records.' }); return; }
    sessionStorage.setItem('fds_editor', JSON.stringify({ name: f.name, text, base: text }));
    if (text.length > LONG) { location.href = '/editor'; return; }      // it checks the file and asks about the errors only
    attach({ name: f.name, text });
    input.focus();
  });
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); $('agentForm').requestSubmit(); }
  });
  stop.addEventListener('click', () => running && running.abort());
  $('agentNew').addEventListener('click', () => {
    if (running) return;
    state = { id: newId(), items: [] };
    save();
    log.querySelectorAll('.agent-msg, .agent-ask').forEach(n => n.remove());
    $('agentHint').classList.remove('d-none');
    input.focus();
  });
  // the choice of model: automatic, the powerful one or the small one
  const pick = $('agentModel');
  function models(d) {
    pick.replaceChildren(...d.options.map(o => {
      const opt = el('option', '', o.model ? o.label + ': ' + o.model + (o.installed === false ? ' (not downloaded)' : '') : o.label);
      opt.value = o.key; opt.title = o.note; opt.disabled = o.installed === false; opt.selected = o.key === d.choice;
      return opt;
    }));
    pick.title = 'Now: ' + d.running;
  }
  fetch('/api/agent/models').then(r => r.json()).then(models).catch(() => pick.closest('label').classList.add('d-none'));
  pick.addEventListener('change', () => {
    if (running) return;
    post('/api/agent/models', { choice: pick.value }).then(r => r.json()).then(d => d.options ? models(d) : null);
  });
  $('agentExamples').addEventListener('click', e => { if (e.target.tagName === 'BUTTON') { input.value = e.target.textContent; input.focus(); } });

  const chid = localStorage.getItem('fds_sim_chid');
  $('agentCase').textContent = typeof SIM_PATH === 'string' && SIM_PATH ? 'Case: ' + (chid || SIM_PATH) : 'No case loaded in the viewer';
  state.items.forEach(show);

  // A question typed on the home page
  const asked = sessionStorage.getItem('fds_agent_ask'), sent = sessionStorage.getItem('fds_agent_file');
  sessionStorage.removeItem('fds_agent_ask');
  sessionStorage.removeItem('fds_agent_file');
  if (asked) {          // it starts a conversation of its own: what was asked before is not shown under it
    state = { id: newId(), items: [] };
    save();
    log.querySelectorAll('.agent-msg, .agent-ask').forEach(n => n.remove());
    if (sent) { try { attach(JSON.parse(sent)); } catch (e) { /* no file then */ } }
  }
  if (asked) { ask(withFile(asked)); attach(null); }
})();
