/* Input editor: the script on the left, its geometry on the right. Script and FDS text are untrusted: text nodes only. */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const area = $('edText'), KEY = 'fds_editor', LONG = 10000;     // LONG as in agent_chat.js
  let name = 'input.fds', base = '', caseId = '', scene = null, baseline = null, selected = -1, timer = 0, request = null, checked = null, framed = false, view = null;

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  async function post(url, data, signal) {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data), signal });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(d.error || 'HTTP ' + r.status); e.status = r.status; throw e; }
    return d;
  }
  function save() {
    try { sessionStorage.setItem(KEY, JSON.stringify({ name, text: area.value, base, caseId })); } catch (e) { /* too large to keep: the page still works */ }
  }

  // ── script ──
  function lines() {
    const n = area.value.split('\n').length;
    if (+$('edLines').dataset.n !== n) { $('edLines').dataset.n = n; $('edLines').textContent = Array.from({ length: n }, (_, i) => i + 1).join('\n') + '\n\n'; }
    $('edLines').scrollTop = area.scrollTop;
  }
  const lineHeight = () => parseFloat(getComputedStyle(area).lineHeight);
  function range(first, last) {
    const all = area.value.split('\n'), start = all.slice(0, first - 1).reduce((s, l) => s + l.length + 1, 0);
    return [start, start + all.slice(first - 1, last).join('\n').length];
  }
  function goTo(first, last = first) {
    const [a, b] = range(first, last);
    area.focus({ preventScroll: true });
    area.setSelectionRange(a, b);
    const y = (first - 1) * lineHeight();
    if (y < area.scrollTop + 20 || y > area.scrollTop + area.clientHeight - 60) area.scrollTop = Math.max(0, y - area.clientHeight / 3);
    area.scrollLeft = 0;
  }
  function setText(text, asBase) {
    area.value = text.replace(/\r\n?/g, '\n');
    if (asBase != null) base = asBase.replace(/\r\n?/g, '\n');
    baseline = null; checked = null; framed = false; selected = -1;
    changed(0);
  }
  function changed(wait = 350) {
    lines(); save();
    $('edName').textContent = name + (area.value !== base ? ' (changed)' : '');
    $('edName').title = $('edName').textContent;
    clearTimeout(timer);
    timer = setTimeout(update, wait);
  }

  // ── geometry ──
  const keyOf = o => o.boxes.map(b => [o.kind, ...b.map(v => v.toFixed(4)), o.surf || '', (o.colours || []).join('/'), o.kind === 'DEVC' ? o.id + o.quantity : '', o.ijk || '', o.radius || ''].join('|'));

  async function update() {
    if (request) request.abort();
    request = new AbortController();
    const signal = request.signal, text = area.value;
    if (!text.trim()) { scene = null; show(); messages(); return; }
    try {
      const first = !baseline && base ? await post('/api/agent/geometry', { text: base, case: caseId }, signal).catch(e => { if (e.name === 'AbortError') throw e; return { objects: [] }; }) : null;
      if (first) baseline = first.objects;
      const line = selected >= 0 && scene ? scene.objects[selected].line : 0;
      scene = await post('/api/agent/geometry', { text, case: caseId }, signal);
      selected = line ? scene.objects.findIndex(o => o.line === line) : -1;
      show(); messages();
    } catch (e) {
      if (e.name !== 'AbortError') messages(e.message);       // keep the last geometry while a record is being typed
    }
  }

  const shown = k => document.querySelector(`[data-show="${k}"]`).checked;
  const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const rgb = v => { const h = css(v).replace('#', ''); return [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16)); };
  const fresh = () => ({ pos: [], nor: [], col: [], id: [] });

  function show() {
    if (!view) return;
    const objects = scene ? scene.objects : [], glass = shown('GLASS');
    const solid = fresh(), clear = fresh(), vents = fresh(), edges = fresh(), mesh = fresh(), cells = fresh(), points = fresh(), lines_ = fresh(), diff = fresh(), pick = fresh(), hole = fresh(), open_ = fresh();
    const soft = [...rgb('--text-secondary'), 255];
    const skin = Array.from({ length: 6 }, fresh);
    // the domain face that a thin wall or a vent lies on
    const outer = b => { if (shown('WALLS')) return -1; const v = view.box; for (let k = 0; k < 6; k++) { const a = k >> 1, size = v[2 * a + 1] - v[2 * a]; if (b[2 * a + 1] - b[2 * a] < 0.12 * size && Math.abs(b[k] - v[k]) < 1e-4 * size) return k; } return -1; };
    // the picture is framed by the meshes, or by everything if there are none
    const all = objects.filter(o => o.kind === 'MESH').flatMap(o => o.boxes), used = all.length ? all : objects.flatMap(o => o.boxes);
    if (used.length) {
      const b = [0, 1, 2, 3, 4, 5].map(k => used.reduce((m, x) => k % 2 ? Math.max(m, x[k]) : Math.min(m, x[k]), k % 2 ? -Infinity : Infinity));
      const same = view.box.every((v, i) => Math.abs(v - b[i]) < 1e-9);
      if (!same) { const old = view.centre; view.setBounds(b); view.target = view.target.map((t, a) => t + old[a] - view.centre[a]); }

    }
    const before = new Set((baseline || []).flatMap(keyOf)), after = new Set(objects.flatMap(keyOf)), mark = shown('DIFF') && baseline && area.value !== base;
    let added = 0, removed = 0;
    objects.forEach((o, i) => {
      const keys = mark ? keyOf(o) : [];
      const isNew = keys.map(k => !before.has(k));
      added += isNew.some(Boolean);
      if (o.kind === 'MESH') {
        if (shown('MESH')) o.boxes.forEach(b => GeometryView.edges(mesh, b, soft, i));
        if (shown('CELLS')) o.boxes.forEach(b => {
          const c = [...rgb('--border-color'), 255];
          for (const [a, d] of [[0, 2], [2, 0]]) for (let k = 1; k < Math.min(2000, o.ijk[a / 2]); k++) {
            const v = b[a] + (b[a + 1] - b[a]) * k / o.ijk[a / 2], p = [0, 0, b[4]], q = [0, 0, b[4]];
            p[a / 2] = q[a / 2] = v; p[d / 2] = b[d]; q[d / 2] = b[d + 1];
            cells.pos.push(...p, ...q); cells.col.push(...c, ...c); cells.id.push(i, i);
          }
        });
      } else if (o.kind === 'HOLE') {
        if (shown('HOLE')) o.boxes.forEach(b => { GeometryView.box(hole, b, [[90, 160, 230]], 60, i); GeometryView.edges(edges, b, [90, 160, 230, 255], i); });
      } else if (o.kind === 'DEVC') {
        if (shown('DEVC')) {
          const b = o.boxes[0], n = Math.max(1, Math.min(o.points, 1000)), c = [240, 165, 58, 255];
          for (let k = 0; k < n; k++) { const t = n > 1 ? k / (n - 1) : 0.5; points.pos.push(...[0, 2, 4].map(a => b[a] + (b[a + 1] - b[a]) * t)); points.col.push(...c); points.id.push(i); }
          if (n > 1) { lines_.pos.push(b[0], b[2], b[4], b[1], b[3], b[5]); lines_.col.push(...c, ...c); lines_.id.push(i, i); }
          else if (Math.max(b[1] - b[0], b[3] - b[2], b[5] - b[4]) > 1e-9) GeometryView.edges(lines_, b, c, i);
        }
      } else if (o.kind === 'GEOM') {
        if (shown('GEOM')) for (let k = 0; k < o.faces.length; k += 3) {
          const p = [0, 1, 2].map(j => o.verts.slice(3 * o.faces[k + j], 3 * o.faces[k + j] + 3)), u = [0, 1, 2].map(a => p[1][a] - p[0][a]), v = [0, 1, 2].map(a => p[2][a] - p[0][a]);
          const n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]], l = Math.hypot(...n) || 1;
          p.forEach(q => { solid.pos.push(...q); solid.nor.push(n[0] / l, n[1] / l, n[2] / l); solid.col.push(...(o.face_colours ? o.face_colours[k / 3] : o.colours[0]), 255); solid.id.push(i); });
        }
      } else if (shown(o.kind) && !o.hidden) {
        const vent = o.kind === 'VENT', a = Math.round(255 * Math.min(o.alpha, vent ? (o.surf === 'OPEN' ? 0.07 : 1) : glass ? 0.25 : 1));
        o.boxes.forEach(b => {
          const thin = vent && o.surf === 'OPEN' ? open_ : clear;
          if (o.radius) disc(a < 255 ? thin : vents, o, b, a, i);
          else { const k = a === 255 ? outer(b) : -1; GeometryView.box(a < 255 ? thin : k >= 0 ? skin[k] : vent ? vents : solid, b, o.colours, a, i); }
          const dark = vent ? o.colours[0].map(v => v * 0.8) : [40, 42, 45];
          if (!o.radius) GeometryView.edges(edges, b, [...dark, 255], i);
        });
      }
      if (o.kind !== 'MESH' || i === selected) o.boxes.forEach((b, k) => {
        if (i === selected) GeometryView.edges(pick, b, [255, 214, 64, 255], i);
        else if (isNew[k]) GeometryView.edges(diff, b, [64, 200, 110, 255], i);
      });
    });
    if (mark) baseline.forEach(o => {
      const gone = keyOf(o).map(k => !after.has(k));
      removed += gone.some(Boolean);
      if (o.kind !== 'MESH') o.boxes.forEach((b, k) => { if (gone[k]) GeometryView.edges(diff, b, [235, 70, 60, 255], 0); });
    });
    view.set('solid', 'TRIANGLES', solid, { back: 2 });
    skin.forEach((d, k) => view.set('skin' + k, 'TRIANGLES', d, { back: 1, face: k }));
    view.set('vents', 'TRIANGLES', vents, { back: 1 });
    view.set('edges', 'LINES', edges, { nopick: true });
    view.set('mesh', 'LINES', mesh, { nopick: true });
    view.set('cells', 'LINES', cells, { nopick: true });
    view.set('lines', 'LINES', lines_);
    view.set('points', 'POINTS', points, { size: 8 });
    view.set('clear', 'TRIANGLES', clear, { clear: true, back: 1 });
    view.set('open', 'TRIANGLES', open_, { clear: true, weak: true });     // faint, and picked only if nothing else is there
    view.set('hole', 'TRIANGLES', hole, { clear: true });
    view.set('diff', 'LINES', diff, { nopick: true, onTop: true });
    view.set('pick', 'LINES', pick, { nopick: true, onTop: true });
    view.background = rgb('--bg-primary');
    if (used.length && !framed) { framed = true; view.look('3d'); }
    cut(); info(added, removed); panel();
    view.draw();
  }
  function disc(d, o, b, alpha, id) {
    const a = [0, 1, 2].find(k => b[2 * k + 1] - b[2 * k] < 1e-9);
    if (a == null) return;
    const [p, q] = [0, 1, 2].filter(k => k !== a), n = [0, 0, 0]; n[a] = 1;
    const at = t => { const v = [...o.centre]; v[a] = b[2 * a]; if (t != null) { v[p] += o.radius * Math.cos(t); v[q] += o.radius * Math.sin(t); } return v.map((x, k) => Math.max(b[2 * k], Math.min(b[2 * k + 1], x))); };
    for (let k = 0; k < 32; k++) for (const v of [at(null), at(k * Math.PI / 16), at((k + 1) * Math.PI / 16)]) { d.pos.push(...v); d.nor.push(...n); d.col.push(...o.colours[0], alpha); d.id.push(id); }
  }
  function info(added, removed) {
    const b = view.box, c = scene && scene.counts;
    $('edInfo').textContent = !c ? '' : [
      added || removed ? `Changed or new (green): ${added}. Old position (red): ${removed}.` : '',
      `${[0, 2, 4].map(a => +(b[a + 1] - b[a]).toFixed(3)).join(' × ')} m, ${scene.cells.toLocaleString('en-GB')} cells`,
      `${c.OBST} OBST, ${c.VENT} VENT, ${c.HOLE} HOLE, ${c.DEVC} DEVC` + (c.GEOM ? `, ${c.GEOM} GEOM` : ''),
      'Drawn as written; FDS moves edges to the nearest cell face'].filter(Boolean).join('\n');
  }

  // ── selected object ──
  const XB = /\bXB\s*(?:\(\s*1\s*:\s*6\s*\))?\s*=\s*((?:[-+]?(?:\d+\.?\d*|\.\d+)(?:[eEdD][-+]?\d+)?(?:\s*,\s*|\s+|(?=\s*[/!]|$))){6})/i;
  function panel() {
    const f = $('edSelected'), o = scene && scene.objects[selected];
    f.classList.toggle('d-none', !o);
    f.replaceChildren();
    if (!o) return;
    const close = el('button', 'btn-close');
    close.type = 'button'; close.setAttribute('aria-label', 'Close'); close.onclick = () => { selected = -1; show(); };
    f.append(close, el('h2', '', `${o.kind} ${o.id}`), el('p', '', [`Line ${o.line}`, o.surf && 'surface ' + o.surf, o.quantity, o.boxes.length > 1 && `${o.boxes.length} pieces`].filter(Boolean).join(', ')));
    const [a, b] = range(o.line, o.end_line), m = XB.exec(area.value.slice(a, b));
    if (!m) return;
    const values = m[1].trim().split(/[\s,]+/).filter(Boolean), grid = el('div', 'xb'), boxes = [];
    values.forEach((v, i) => {
      if (i % 2 === 0) grid.append(el('span', '', 'xyz'[i / 2]));
      const x = el('input', 'form-control form-control-sm'); x.value = v; x.inputMode = 'decimal'; x.setAttribute('aria-label', 'xyz'[i >> 1] + (i % 2 ? ' maximum' : ' minimum'));
      boxes.push(x); grid.append(x);
    });
    const set = el('button', 'btn btn-sm btn-danger', 'Change XB in the script');
    set.type = 'submit';
    f.append(grid, set);
    f.onsubmit = e => {
      e.preventDefault();
      const bad = boxes.find(x => !/^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$/.test(x.value.trim()));
      if (bad) { bad.focus(); bad.select(); return; }
      const from = a + m.index + m[0].length - m[1].length, tail = /[\s,]*$/.exec(m[1])[0];
      area.focus({ preventScroll: true });
      area.setSelectionRange(from, from + m[1].length);
      const text = boxes.map(x => x.value.trim()).join(',') + tail;
      // execCommand keeps the browser's undo (Ctrl+Z)
      if (!document.execCommand('insertText', false, text)) { area.setRangeText(text); changed(0); }
    };
  }
  function select(i) {
    selected = i;
    show();
    if (i >= 0) { const o = scene.objects[i]; goTo(o.line, o.end_line); }
  }
  function cut() {
    const a = $('edCutAxis').value, s = $('edCut');
    s.disabled = a === '';
    view.cut = a === '' ? null : { axis: +a, at: view.box[2 * a] + (view.box[2 * a + 1] - view.box[2 * a]) * s.value / 1000 + 1e-6 };
    $('edCutAt').textContent = view.cut ? view.cut.at.toFixed(2) + ' m' : '';
    view.draw();
  }

  // ── messages ──
  function message(cls, text, line) {
    const p = el('p', cls);
    if (line) { const b = el('button', 'line', 'Line ' + line); b.type = 'button'; b.onclick = () => goTo(line); p.append(b); }
    p.append(text);
    $('edMessages').append(p);
    return p;
  }
  // a question stays until it is answered or the script changes
  let question = null;
  function askFirst(text, label, act, cls = 'btn-outline-secondary') {
    question = { text, label, act, cls, of: area.value };
    messages();
  }
  function showQuestion() {
    if (!question || question.of !== area.value) { question = null; return; }
    const q = question, p = message('bad', q.text + ' '), yes = el('button', 'btn btn-sm ' + q.cls, q.label), no = el('button', 'btn btn-sm btn-link', 'Cancel');
    yes.type = no.type = 'button';
    yes.onclick = () => { question = null; messages(); q.act(); };
    no.onclick = () => { question = null; messages(); };
    p.append(yes, no);
  }
  const lineOf = t => { const m = /\bline(?: number)?\s+(\d+)/i.exec(t); return m ? +m[1] : 0; };
  function messages(error) {
    $('edMessages').replaceChildren();
    showQuestion();
    if (error) message('bad', error, lineOf(error));
    if (checked) {
      const old = checked.text !== area.value ? ' (before the last change)' : '';
      message(checked.passed ? 'good' : 'bad', checked.passed ? `FDS accepts the script${old}. This covers syntax and set-up, not physical validity.` : `FDS does not accept the script${old}:`);
      checked.messages.forEach(t => message(checked.passed ? 'note' : 'bad', t, lineOf(t)));
      (checked.hints || []).concat(checked.warnings || []).forEach(t => message('note', t));
    }
    if (scene && !error) {
      scene.problems.forEach(p => message('bad', p.text, p.line));
      scene.notes.forEach(t => message('note', t, lineOf(t)));
    }
    if (!$('edMessages').childNodes.length) message('note', area.value.trim() ? 'No problem found while reading the geometry. Use "Check with FDS" for the full check.' : 'Drag turns the view, right-drag or Shift-drag moves it, the wheel zooms, a click selects.');
  }

  async function check(approved) {
    const text = area.value, b = $('edCheck');
    if (!text.trim() || b.disabled) return null;
    b.disabled = true; $('edAsk').disabled = true;
    checked = null; messages(); message('note', 'FDS is reading the script…');
    try {
      const r = await post('/api/agent/check', { text, approved: approved === true, case: caseId });
      if (r.approve) {
        askFirst(r.approve + '. Run it?', 'Run the check', () => check(true));
        return null;
      }
      checked = { text, ...r };
      messages();
    } catch (e) { messages(); message('bad', e.message); }
    finally { b.disabled = false; $('edAsk').disabled = false; }
    return checked;
  }

  async function askAssistant() {
    const text = area.value;
    if (!text.trim()) return;
    let q;
    if (text.length <= LONG) q = 'Check this FDS input file and correct what FDS rejects. Keep everything else unchanged.\n\n' + text;
    else {
      // too long for the model: ask about what FDS says and the records concerned
      const r = checked && checked.text === text ? checked : await check();
      if (!r) return;
      const found = [...(r.passed ? [] : r.messages.map(t => [t, lineOf(t)])), ...(scene ? scene.problems.map(p => [p.text, p.line]) : [])].slice(0, 6);
      if (!found.length) { message('note', 'FDS reports no error, so there is nothing to debug. Ask a question about the script on the Assistant page.'); return; }
      const all = text.split('\n');
      q = 'What is wrong in these FDS records, and how should they read?\n\n' + found.map(([t, n]) => {
        let e = n; while (n && e < all.length && e < n + 12 && !/\//.test(all[e - 1].replace(/'[^']*'/g, ''))) e++;
        return 'Message: ' + t + (n ? '\nLine ' + n + ': ' + all.slice(n - 1, e).join(' ').trim() : '');
      }).join('\n\n') + ((r.hints || []).length ? '\n\nHint: ' + r.hints.join('; ') : '');
    }
    save();
    sessionStorage.setItem('fds_agent_ask', q);
    location.href = '/agent';
  }

  // ── files ──
  async function open(f) {
    if (!f) return;
    if (f.size > 2e6) { message('bad', f.name + ' is too large (limit 2 MB).'); return; }
    if (area.value.trim() && area.value !== base) {
      askFirst(`Opening ${f.name} discards your changes to ${name}.`, 'Open it', () => { base = area.value; open(f); });
      return;
    }
    name = f.name; caseId = '';
    const t = await f.text();
    setText(t, t);
  }

  // ── cases: FDS examples and your own ──
  let looking = 0;
  async function findCases() {
    const mine = ++looking, list = $('edCaseList');
    list.replaceChildren(el('p', 'note', 'Searching…'));
    let d;
    try {
      const r = await fetch('/api/agent/cases?' + new URLSearchParams({ q: $('edCaseText').value, group: $('edCaseGroup').value }));
      d = await r.json();
      if (!r.ok) throw new Error(d.error || 'HTTP ' + r.status);
    } catch (e) { if (mine === looking) list.replaceChildren(el('p', 'note', e.message)); return; }
    if (mine !== looking) return;
    const g = $('edCaseGroup');
    if (g.options.length === 1) d.groups.forEach(x => { const o = el('option', '', x.name); o.value = x.id; g.append(o); });
    list.replaceChildren(el('p', 'note', d.total > d.cases.length ? `${d.total.toLocaleString('en-GB')} cases, the first ${d.cases.length} are shown` : `${d.total} case${d.total === 1 ? '' : 's'}`));
    d.cases.forEach(c => {
      const b = el('button', 'ed-case');
      b.type = 'button';
      b.append(el('strong', '', c.name), el('span', '', [c.group, c.folder !== '.' && c.folder].filter(Boolean).join(' / ')));
      if (c.title) b.append(el('span', '', c.title));
      b.onclick = () => { bootstrap.Modal.getInstance($('edCases')).hide(); openCase(c.id); };
      list.append(b);
    });
  }
  async function openCase(id, sure) {
    if (!sure && area.value.trim() && area.value !== base) {
      askFirst(`Opening ${id.split('/').pop()} discards your changes to ${name}.`, 'Open it', () => openCase(id, true));
      return;
    }
    try {
      const d = await post('/api/agent/case', { id });
      name = d.name; caseId = id;
      setText(d.text, d.text);
    } catch (e) { message('bad', e.message); }
  }

  // ── a full run ──
  async function run(approved) {
    const text = area.value, b = $('edRun');
    if (!text.trim() || b.disabled) return;
    b.disabled = true;
    try {
      const r = await post('/api/agent/runs', { text, approved: approved === true, case: caseId });
      if (r.approve) {
        askFirst(r.approve + '.', 'Start the run', () => run(true), 'btn-danger');
        return;
      }
      save();
      location.href = '/runs';
    } catch (e) { messages(); message('bad', 'Nothing was started: ' + e.message); }
    finally { b.disabled = false; }
  }

  $('edCases').addEventListener('shown.bs.modal', () => { $('edCaseText').focus(); findCases(); });
  $('edCaseForm').onsubmit = e => { e.preventDefault(); findCases(); };
  $('edCaseGroup').onchange = findCases;
  $('edRun').onclick = () => run();
  area.addEventListener('input', () => changed());
  area.addEventListener('scroll', () => { $('edLines').scrollTop = area.scrollTop; });
  area.addEventListener('click', () => {
    if (!scene || area.selectionStart !== area.selectionEnd) return;
    const line = area.value.slice(0, area.selectionStart).split('\n').length, i = scene.objects.findIndex(o => o.line <= line && line <= o.end_line);
    if (i !== selected) { selected = i; show(); }
  });
  $('edOpen').onclick = () => $('edFile').click();
  $('edFile').onchange = e => { open(e.target.files[0]); e.target.value = ''; };
  $('edSave').onclick = () => {
    const a = el('a'); a.href = URL.createObjectURL(new Blob([area.value.replace(/\n?$/, '\n')], { type: 'text/plain' })); a.download = name; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  $('edCheck').onclick = () => check();
  $('edAsk').onclick = askAssistant;
  document.querySelectorAll('[data-view]').forEach(b => { b.onclick = () => view && view.look(b.dataset.view); });
  document.querySelectorAll('[data-show]').forEach(b => { b.onchange = show; });
  $('edCutAxis').onchange = () => view && cut(); $('edCut').oninput = () => view && cut();
  const page = $('edPage');
  page.addEventListener('dragover', e => { e.preventDefault(); page.classList.add('drop'); });
  page.addEventListener('dragleave', () => page.classList.remove('drop'));
  page.addEventListener('drop', e => { e.preventDefault(); page.classList.remove('drop'); open(e.dataTransfer.files[0]); });

  try { view = new GeometryView($('edCanvas'), $('edAxes')); view.onpick = select; } catch (e) { $('edInfo').textContent = e.message; }
  new MutationObserver(show).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  let kept = null;
  try { kept = JSON.parse(sessionStorage.getItem(KEY)); } catch (e) { /* none */ }
  if (kept && typeof kept.text === 'string') { name = kept.name || name; caseId = kept.caseId || ''; setText(kept.text, kept.base || kept.text); } else { lines(); messages(); $('edName').textContent = name; }
  const wanted = new URLSearchParams(location.search).get('case');
  if (wanted) { history.replaceState(null, '', '/editor'); openCase(wanted); }
  if (location.search === '?open') { history.replaceState(null, '', '/editor'); if (!area.value.trim()) message('note', 'Choose Open, or drop an .fds file here.'); $('edOpen').focus(); }
})();
