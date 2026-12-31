/* Two tools of the Model workspace that work on the whole input:
   Import – obstructions and holes from a 2-D drawing (DXF) or a building model (IFC);
   Scenarios – copies of the input in which a few named parameters differ, made by the program. */
(function () {
  'use strict';
  const M = window.FdsModel, D = typeof FdsDoc !== 'undefined' ? FdsDoc : null, $ = id => document.getElementById(id);
  if (!M || !D) return;
  const { el, button, post } = M.ui;
  const text = () => M.state().text, recs = () => M.state().recs;
  const ids = group => recs().filter(r => r.group === group && !r.disabled).map(r => D.string(D.get(text(), r, 'ID') || '')).filter(Boolean);
  const select = (options, value) => {
    const s = el('select', 'form-select form-select-sm');
    for (const o of options) { const pair = Array.isArray(o) ? o : [o, o], op = el('option', '', pair[1]); op.value = pair[0]; s.append(op); }
    if (value != null) s.value = value;
    return s;
  };
  const number = (value, title) => { const i = el('input', 'form-control form-control-sm'); i.type = 'number'; i.step = 'any'; i.value = value; if (title) i.title = title; return i; };
  const field = (label, input) => { const row = el('label', 'mo-field'); row.append(el('span', 'mo-label', label), input); return row; };
  const safe = s => String(s).replace(/['&/!\n\r]/g, ' ').replace(/\s+/g, ' ').trim();
  const save = (name, body) => { const a = el('a'), url = URL.createObjectURL(new Blob([body], { type: 'text/plain' })); a.href = url; a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); };

  // ── Import of a drawing or a building model ──
  const VIEWS = [['plan', 'Plan: the drawing is x–y, extruded in z'], ['front', 'Front elevation: the drawing is x–z, extruded in y'], ['side', 'Side elevation: the drawing is y–z, extruded in x']];
  let drawing = null, opt = null;

  /* The boxes of the drawing as the options stand: [{ use, layer, name, box, surf, note }]. */
  function boxes() {
    const out = [];
    if (drawing.kind === '3d') {
      const [dx, dy, dz] = [opt.dx, opt.dy, opt.dz].map(i => +i.value || 0);
      for (const layer of drawing.layers) {
        const use = opt.use[layer.name].value;
        if (use === 'skip') continue;
        for (const item of layer.items) item.boxes.forEach((b, k) => out.push({ use, layer: layer.name, surf: opt.surf[layer.name].value, note: item.material,
          name: (item.name || layer.name) + (item.boxes.length > 1 ? ' ' + (k + 1) : ''), box: [b[0] + dx, b[1] + dx, b[2] + dy, b[3] + dy, b[4] + dz, b[5] + dz] }));
      }
      return out;
    }
    const scale = +opt.scale.value, lo = +opt.from.value, hi = +opt.to.value, thick = +opt.thick.value || 0, view = opt.view.value;
    if (!(scale > 0)) throw new Error('Give the length of one drawing unit in metres.');
    if (!(hi > lo)) throw new Error('The extrusion must end above where it begins.');
    const u0 = opt.corner.checked ? drawing.bounds[0] : 0, v0 = opt.corner.checked ? drawing.bounds[2] : 0;
    const [dx, dy, dz] = [opt.dx, opt.dy, opt.dz].map(i => +i.value || 0);
    const place = (a, b, c, d) => {         // a rectangle of the drawing, in metres, as XB
      const U = [(a - u0) * scale, (b - u0) * scale], V = [(c - v0) * scale, (d - v0) * scale];
      const xb = view === 'plan' ? [...U, ...V, lo, hi] : view === 'front' ? [...U, lo, hi, ...V] : [lo, hi, ...U, ...V];
      return [xb[0] + dx, xb[1] + dx, xb[2] + dy, xb[3] + dy, xb[4] + dz, xb[5] + dz];
    };
    for (const layer of drawing.layers) {
      const use = opt.use[layer.name].value;
      if (use === 'skip') continue;
      let n = 0;
      const add = box => out.push({ use, layer: layer.name, surf: opt.surf[layer.name].value, name: layer.name + ' ' + (++n), box });
      for (const r of layer.rects) add(place(r[0], r[1], r[2], r[3]));
      if (thick > 0) {
        const h = thick / scale / 2;
        for (const [a, b, c, d] of layer.lines) add(Math.abs(a - c) < Math.abs(b - d) ? place(a - h, a + h, Math.min(b, d), Math.max(b, d)) : place(Math.min(a, c), Math.max(a, c), b - h, b + h));
      }
    }
    return out;
  }
  function records(list) {
    const line = b => `&${b.use === 'hole' ? 'HOLE' : 'OBST'} ID='${safe(b.name).slice(0, 50)}', XB=${D.list(b.box.map(v => +v.toFixed(4)))}${b.use !== 'hole' && b.surf ? `, SURF_ID='${b.surf}'` : ''} /${b.note ? ' ' + safe(b.note) : ''}`;
    const obst = list.filter(b => b.use !== 'hole').map(line), hole = list.filter(b => b.use === 'hole').map(line);
    let mesh = '';
    if (opt.mesh.checked && list.length) {
      const d = +opt.cell.value;
      if (!(d > 0)) throw new Error('Give the cell size of the mesh.');
      const lo = [0, 2, 4].map(k => Math.min(...list.map(b => b.box[k]))), hi = [1, 3, 5].map(k => Math.max(...list.map(b => b.box[k])));
      const pad = +opt.pad.value || 0, xb = [], ijk = [];
      for (let k = 0; k < 3; k++) {
        const a = Math.floor((lo[k] - (k < 2 ? pad : 0)) / d + 1e-9) * d, n = D.nearGood ? D.nearGood(Math.max(1, Math.ceil((hi[k] + pad - a) / d - 1e-9))) : Math.max(1, Math.ceil((hi[k] + pad - a) / d - 1e-9));
        xb.push(+a.toFixed(6), +(a + n * d).toFixed(6)); ijk.push(n);
      }
      if (ijk[0] * ijk[1] * ijk[2] > 5e7) throw new Error('The mesh around the drawing would have ' + (ijk[0] * ijk[1] * ijk[2]).toLocaleString() + ' cells: choose larger cells.');
      mesh = `&MESH ID='${D.freeName ? D.freeName(text(), 'Mesh') : 'Mesh'}', IJK=${ijk.join(',')}, XB=${D.list(xb)} /`;
    }
    return { mesh, obst, hole };
  }
  function preview() {
    const p = $('moImportPreview');
    try {
      const list = boxes(), r = records(list);
      if (!list.length) throw new Error('Nothing is chosen: set a layer to Obstruction or Hole' + (drawing.kind === '2d' ? ', or give loose lines a thickness.' : '.'));
      const lo = [0, 2, 4].map(k => Math.min(...list.map(b => b.box[k]))), hi = [1, 3, 5].map(k => Math.max(...list.map(b => b.box[k])));
      p.textContent = `${r.obst.length} obstructions, ${r.hole.length} holes${r.mesh ? ', 1 mesh' : ''}; they span ${lo.map((v, k) => `${'xyz'[k]} ${+v.toFixed(3)} to ${+hi[k].toFixed(3)} m`).join(', ')}\n`
        + [r.mesh, ...r.obst.slice(0, 4), ...r.hole.slice(0, 2)].filter(Boolean).join('\n') + (r.obst.length + r.hole.length > 6 ? '\n…' : '');
      p.classList.remove('mo-error');
      return r;
    } catch (e) { p.textContent = e.message; p.classList.add('mo-error'); return null; }
  }
  function showDrawing(name) {
    const body = $('moImportBody'), flat = drawing.kind === '2d';
    body.replaceChildren();
    $('moImportTitle').textContent = 'Import ' + name;
    const b = drawing.bounds, count = l => flat ? l.rects.length + l.lines.length : l.items.reduce((s, i) => s + i.boxes.length, 0);
    body.append(el('p', 'mo-hint', flat
      ? `A 2-D drawing of ${drawing.layers.length} layers, ${+(b[1] - b[0]).toFixed(3)} by ${+(b[3] - b[2]).toFixed(3)} drawing units${drawing.unit ? ' (' + drawing.unit + ')' : ''}. Closed outlines with right angles become boxes; you choose how far they are extruded.`
      : `A building model of ${drawing.layers.length} classes of element, ${+(b[1] - b[0]).toFixed(2)} by ${+(b[3] - b[2]).toFixed(2)} by ${+(b[5] - b[4]).toFixed(2)} m. Openings are written as holes; doors and windows are left out unless you choose otherwise.`));
    for (const n of drawing.notes) body.append(el('p', 'mo-hint mo-warning', n[0].toUpperCase() + n.slice(1) + '.'));
    opt = { use: {}, surf: {} };
    const grid = el('div', 'mo-import-grid');
    if (flat) {
      const span = Math.max(b[1] - b[0], b[3] - b[2]), guess = drawing.metres_per_unit || (span > 200 ? 0.001 : 1);
      opt.view = select(VIEWS, 'plan'); opt.scale = number(guess, 'Metres per drawing unit: 0.001 for millimetres, 1 for metres');
      opt.from = number(0); opt.to = number(2.4); opt.thick = number(0, 'Single lines that do not close to an outline become walls of this thickness; 0 leaves them out');
      opt.corner = el('input', 'form-check-input'); opt.corner.type = 'checkbox'; opt.corner.checked = true;
      grid.append(field('View', opt.view), field('One drawing unit in metres' + (drawing.metres_per_unit ? '' : ' (not stated in the file)'), opt.scale),
        field('Extruded from (m)', opt.from), field('to (m)', opt.to), field('Loose lines as walls of thickness (m)', opt.thick));
      const c = el('label', 'mo-field mo-check'); c.append(opt.corner, el('span', 'mo-label', 'Lower left corner of the drawing at the origin')); grid.append(c);
    }
    opt.dx = number(0); opt.dy = number(0); opt.dz = number(0);
    grid.append(field('Shift x (m)', opt.dx), field('Shift y (m)', opt.dy), field('Shift z (m)', opt.dz));
    const has = recs().some(r => r.group === 'MESH' && !r.disabled);
    opt.mesh = el('input', 'form-check-input'); opt.mesh.type = 'checkbox'; opt.mesh.checked = !has;
    opt.cell = number(flat ? 0.1 : (drawing.cell || 0.1)); opt.pad = number(0.5, 'Free space between the geometry and the sides of the mesh');
    const m = el('label', 'mo-field mo-check'); m.append(opt.mesh, el('span', 'mo-label', has ? 'Add a mesh around it (the model has one already)' : 'Add a mesh around it')); grid.append(m);
    grid.append(field('Cell size of that mesh (m)', opt.cell), field('Space around (m)', opt.pad));
    body.append(grid);
    const surfs = [['', '— default (INERT) —'], ...ids('SURF')], table = el('table', 'table table-sm mo-import-layers');
    const head = el('tr'); head.append(...[flat ? 'Layer' : 'Class', flat ? 'Outlines + lines' : 'Boxes', 'Becomes', 'Surface'].map(h => el('th', '', h)));
    table.append(el('thead', '', head));
    const tb = el('tbody');
    for (const layer of drawing.layers) {
      const tr = el('tr'), first = flat ? (/open|door|window|hole|void/i.test(layer.name) ? 'hole' : 'obstruction') : layer.use;
      opt.use[layer.name] = select([['obstruction', 'Obstruction'], ['hole', 'Hole'], ['skip', 'Leave out']], first);
      opt.surf[layer.name] = select(surfs, '');
      const cells = [el('td', '', layer.name), el('td', '', flat ? `${layer.rects.length} + ${layer.lines.length}` : String(count(layer))), el('td'), el('td')];
      if (!flat) {        // what the file says these elements are made of, most frequent first
        const seen = new Map();
        for (const i of layer.items) {
          const say = i.build_up && i.build_up.length ? i.material + ': ' + i.build_up.map(x => `${x.material.trim()} ${+(x.thickness_m * 1000).toFixed(1)} mm`).join(' | ') : i.material;
          if (say) seen.set(say, (seen.get(say) || 0) + 1);
        }
        const top = [...seen].sort((a, b) => b[1] - a[1]);
        for (const [say, n] of top.slice(0, 3)) cells[0].append(el('div', 'mo-hint', `${n} × ${say}`));
        if (top.length > 3) cells[0].append(el('div', 'mo-hint', `and ${top.length - 3} more`));
      }
      cells[2].append(opt.use[layer.name]); cells[3].append(opt.surf[layer.name]);
      tr.append(...cells); tb.append(tr);
    }
    table.append(tb); body.append(table);
    body.oninput = preview; body.onchange = preview;
    preview();
    bootstrap.Modal.getOrCreateInstance($('moImport')).show();
  }
  async function readDrawing(file) {
    const ending = file.name.toLowerCase().split('.').pop();
    if (file.size > 40e6) { M.say(`${file.name} is larger than 40 MB: export fewer layers or storeys.`, 'error'); return; }
    let cell = 0.1;
    if (ending === 'ifc') {
      const mesh = recs().find(r => r.group === 'MESH' && !r.disabled), xb = mesh && D.numbers(D.get(text(), mesh, 'XB')), ijk = mesh && D.numbers(D.get(text(), mesh, 'IJK'));
      if (xb && xb.length === 6 && ijk && ijk.length === 3 && ijk[0] > 0) cell = Math.max(0.02, +((xb[1] - xb[0]) / ijk[0]).toFixed(4));       // the grid of the model, if it has one
    }
    M.say(`Reading ${file.name}…`, 'note', true);
    try {
      drawing = await post('/api/agent/model/drawing', { name: file.name, content: await file.text(), cell });
      drawing.cell = cell;
      showDrawing(file.name);
    } catch (e) { M.say(`${file.name} was not imported: ${e.message}`, 'error'); }
    finally { [...$('moChecks').querySelectorAll('.mo-finding')].filter(x => x.textContent.startsWith(`Reading ${file.name}`)).forEach(x => x.remove()); }
  }
  if ($('moDraw')) {
    document.querySelectorAll('[data-act="import"]').forEach(b => b.addEventListener('click', () => $('moDraw').click()));
    $('moDraw').addEventListener('change', e => { const f = e.target.files[0]; e.target.value = ''; if (f) readDrawing(f); });
    $('moImportForm').addEventListener('submit', e => {
      e.preventDefault();
      const r = preview();
      if (!r) return;
      let next = text();
      if (!next.trim()) next = "&HEAD CHID='imported', TITLE='Geometry from a drawing' /\n&TIME T_END=0. /\n&TAIL /\n";
      for (const block of [r.mesh, r.obst.join('\n'), r.hole.join('\n')]) if (block) next = D.insert(next, block).text;
      bootstrap.Modal.getOrCreateInstance($('moImport')).hide();
      M.setText(next);
      M.say(`${r.obst.length} obstructions and ${r.hole.length} holes were added from the drawing${r.mesh ? ', with a mesh around them' : ''}. Undo takes them out again.`, 'note');
      setTimeout(() => document.querySelector('[data-act="fit"]')?.click(), 300);     // the imported geometry may lie far from the old view
    });
  }

  // ── Scenarios ──
  const pane = $('moScen');
  if (!pane) return;
  const KINDS = [
    ['adiabatic', 'Surface: no heat loss (ADIABATIC)'], ['ambient', 'Surface: fixed at ambient temperature, no solid'],
    ['backing', 'Surface: 1-D conduction, choose the back side (BACKING)'], ['inert', 'Material: no reaction (no pyrolysis)'],
    ['swapm', 'Use another material in the surfaces'], ['swaps', 'Use another surface on the objects'],
    ['set', 'Set a parameter of a record'], ['remove', 'Remove a parameter of a record']];
  const GROUPS = ['SURF', 'MATL', 'REAC', 'OBST', 'VENT', 'DEVC', 'RAMP', 'PART', 'PROP', 'SPEC', 'CTRL', 'INIT', 'HVAC'];
  let list = [], draft = [], built = null, runsOf = {};
  try { list = JSON.parse(sessionStorage.getItem('fds_model_scen') || '[]'); } catch (e) { list = []; }
  const keep = () => { try { sessionStorage.setItem('fds_model_scen', JSON.stringify(list)); } catch (e) { /* not kept */ } };
  const words = e => ({
    adiabatic: () => `SURF '${e.surf}' adiabatic`, ambient: () => `SURF '${e.surf}' at ambient temperature`, backing: () => `SURF '${e.surf}' BACKING='${e.value}'`,
    inert: () => `MATL '${e.matl}' without reaction`, set: () => `${e.group} '${e.id}': ${e.name}=${e.value}`, remove: () => `${e.group} '${e.id}': no ${e.name}`,
    swap: () => `${e.what} '${e.old}' → '${e.new}'` }[e.do] || (() => e.do))();

  function form() {
    const box = $('moScenForm'), kind = select(KINDS, box.dataset.kind || 'adiabatic'), fields = el('span', 'mo-scen-fields');
    const name = el('input', 'form-control form-control-sm'); name.placeholder = 'Name, e.g. adiabatic'; name.value = box.dataset.name || ''; name.maxLength = 24;
    let read = () => null;
    const fill = () => {
      fields.replaceChildren();
      const k = kind.value, surfs = ids('SURF'), matls = ids('MATL'), none = what => { fields.append(el('span', 'mo-hint', `The model has no ${what}.`)); read = () => null; };
      if (['adiabatic', 'ambient', 'backing'].includes(k)) {
        if (!surfs.length) return none('surface');
        const s = select(surfs), b = k === 'backing' ? select(['VOID', 'INSULATED', 'EXPOSED']) : null;
        fields.append(s); if (b) fields.append(b);
        read = () => (b ? { do: k, surf: s.value, value: b.value } : { do: k, surf: s.value });
      } else if (k === 'inert') {
        if (!matls.length) return none('material');
        const s = select(matls); fields.append(s); read = () => ({ do: 'inert', matl: s.value });
      } else if (k === 'swapm' || k === 'swaps') {
        const all = k === 'swapm' ? matls : surfs;
        if (all.length < 2) return none(k === 'swapm' ? 'second material to swap in: add it with New ▸ Material first' : 'second surface to swap in: add it with New ▸ Surface first');
        const a = select(all), b = select(all, all[1]); fields.append(a, el('span', 'mo-hint', ' → '), b);
        read = () => ({ do: 'swap', what: k === 'swapm' ? 'MATL_ID' : 'SURF_ID', old: a.value, new: b.value });
      } else {
        const g = select(GROUPS.filter(x => ids(x).length)), id = select([]), p = el('input', 'form-control form-control-sm'), v = el('input', 'form-control form-control-sm');
        if (!g.options.length) return none('record with an ID');
        const names = () => { id.replaceChildren(); for (const n of ids(g.value)) { const o = el('option', '', n); o.value = n; id.append(o); } };
        g.onchange = names; names();
        p.placeholder = 'PARAMETER'; v.placeholder = "value, e.g. 0.05 or 'VOID'";
        fields.append(g, id, p); if (k === 'set') fields.append(v);
        read = () => (p.value.trim() && (k === 'remove' || v.value.trim()) ? { do: k, group: g.value, id: id.value, name: p.value.trim().toUpperCase(), value: v.value.trim() } : null);
      }
    };
    kind.onchange = () => { box.dataset.kind = kind.value; fill(); };
    name.oninput = () => { box.dataset.name = name.value; };
    fill();
    const chips = el('div', 'mo-scen-draft');
    draft.forEach((e, k) => { const c = el('span', 'badge text-bg-secondary', words(e) + ' '); c.append(button('×', () => { draft.splice(k, 1); form(); }, 'btn-link btn-sm p-0 text-white')); chips.append(c, ' '); });
    const addChange = button('Add this change', () => { const e = read(); if (!e) { note('Fill in the change first.', true); return; } draft.push(e); form(); });
    const addScen = button('Add the scenario', () => {
      const e = read(), edits = draft.length ? draft : (e ? [e] : []), n = name.value.trim() || (edits[0] && (edits[0].value || edits[0].do)) || '';
      if (!edits.length) { note('Choose at least one change.', true); return; }
      if (!n) { note('Give the scenario a name.', true); return; }
      list.push({ name: n, edits: edits.slice() }); draft = []; box.dataset.name = ''; built = null; keep(); note(''); form(); table();
    }, 'btn-danger');
    box.replaceChildren(el('div', 'mo-scen-row'), chips);
    box.firstChild.append(name, kind, fields, addChange, addScen);
  }
  const note = (message, bad) => { const n = $('moScenNote'); n.textContent = message; n.classList.toggle('mo-error', !!bad); };

  function table() {
    const box = $('moScenList');
    box.replaceChildren();
    if (!list.length) { box.append(el('p', 'mo-hint', 'No scenario yet. A scenario is a copy of this model in which only the changes you name differ, for example the same room with adiabatic walls, with VOID backing, or with a material that does not pyrolyse. Each copy gets its own CHID.')); $('moScenAll').classList.add('d-none'); return; }
    $('moScenAll').classList.remove('d-none');
    list.forEach((s, k) => {
      const made = built && built.scenarios[k], row = el('div', 'mo-finding mo-scen-item');
      const head = el('div', 'mo-scen-head');
      head.append(el('strong', '', made ? made.chid : s.name), el('span', 'mo-hint', ' ' + s.edits.map(words).join('; ') + ' '));
      const tools = el('span', 'mo-scen-tools');
      if (made && made.text) {
        tools.append(button('Open', () => M.open(made.text, made.chid + '.fds')), button('Save', () => save(made.chid + '.fds', made.text)),
          button('Check with FDS', e => check(k, e.target)), button('Run…', () => confirmRun([k])));
      }
      tools.append(button('Remove', () => { list.splice(k, 1); built = null; keep(); table(); }));
      head.append(tools); row.append(head);
      if (made && made.error) row.append(el('div', 'mo-hint mo-error', 'Not made: ' + made.error));
      if (made && made.text) {
        for (const r of made.remarks) row.append(el('div', 'mo-hint', r[0].toUpperCase() + r.slice(1) + '.'));
        for (const f of made.errors || []) row.append(el('div', 'mo-hint mo-error', `The checks object to this copy${f.line ? ' at line ' + f.line : ''}: ${f.text}`));
        const d = el('details', 'mo-scen-diff'); d.append(el('summary', '', `${made.changes.length} record${made.changes.length === 1 ? '' : 's'} differ${made.changes.length === 1 ? 's' : ''} from the base (and CHID)`));
        for (const c of made.changes) d.append(el('pre', 'mo-preview', `line ${c.line}\n− ${c.before}\n+ ${c.after}`));
        row.append(d);
        if (made.fds) row.append(el('div', 'mo-hint' + (made.fds.passed ? '' : ' mo-error'), made.fds.passed ? 'FDS accepts this copy (set-up check).' : 'FDS refuses this copy: ' + (made.fds.messages || []).filter(m => /ERROR/.test(m)).slice(0, 2).join(' ')));
        const run = runsOf[made.chid];
        if (run) row.append(el('div', 'mo-hint', `Run ${run.name}: ${run.state}${run.state === 'running' && run.time_s != null ? `, ${(+run.time_s).toFixed(1)} of ${run.t_end} s` : ''}${run.error ? ' – ' + run.error : ''}`));
      }
      box.append(row);
    });
  }
  async function make() {
    if (!list.length) return null;
    note('Making the copies…');
    try { built = await post('/api/agent/model/scenarios', { text: text(), scenarios: list }); built.of = text(); note(`${built.scenarios.filter(s => s.text).length} of ${list.length} copies made from ${built.base}.`); }
    catch (e) { built = null; note('The scenarios were not made: ' + e.message, true); }
    await runs(); table();
    return built;
  }
  async function check(k, btn) {
    const s = built && built.scenarios[k];
    if (!s || !s.text) return;
    if (btn) btn.disabled = true;
    try { s.fds = await post('/api/agent/check', { text: s.text }); } catch (e) { s.fds = { passed: false, messages: ['ERROR: ' + e.message] }; }
    table();
  }
  async function runs() {
    try {
      const r = await fetch('/api/agent/runs'), d = await r.json();
      runsOf = {};
      for (const x of (d.runs || []).slice().reverse()) runsOf[x.chid] = x;      // the newest run of each CHID
    } catch (e) { /* the list stays as it was */ }
  }
  function confirmRun(which) {
    const names = which.map(k => built.scenarios[k].chid), box = $('moScenConfirm');
    box.replaceChildren(el('span', '', `Start ${names.length === 1 ? 'the full run of ' + names[0] : names.length + ' full runs (' + names.join(', ') + '), one after another'} with FDS on this computer? `),
      button('Start', () => { box.replaceChildren(); queue(which); }, 'btn-danger'), ' ', button('No', () => box.replaceChildren()));
  }
  async function queue(which) {
    for (const k of which) {
      const s = built && built.scenarios[k];
      if (!s || !s.text) continue;
      note(`Starting ${s.chid}…`);
      try { await post('/api/agent/runs', { text: s.text, approved: true }); }
      catch (e) { note(`${s.chid} was not started: ${e.message}`, true); await runs(); table(); return; }
      for (;;) {                  // the next one starts when this one has ended; the page must stay open
        await new Promise(r => setTimeout(r, 4000));
        await runs(); table();
        const r = runsOf[s.chid];
        if (!r || !['running', 'stopping'].includes(r.state)) break;
        note(`${s.chid} is running: ${r.time_s != null ? (+r.time_s).toFixed(1) : 0} of ${r.t_end} s. Keep this page open; the next scenario starts when it ends.`);
      }
    }
    note('The runs of the scenarios have ended. Compare them below, or open one under Results.');
    compare();
  }
  const TINTS = ['#c0392b', '#1f77b4', '#2ca02c', '#b8860b', '#8e44ad', '#16a085', '#d35400', '#7f8c8d', '#e377c2', '#17becf', '#bcbd22', '#393b79'];
  async function compare() {
    await runs();
    const base = built ? built.base : M.chid(), wanted = [base, ...(built ? built.scenarios.map(s => s.chid) : [])].map(c => runsOf[c]).filter(Boolean);
    const box = $('moScenPlot');
    box.replaceChildren();
    if (!wanted.length) { box.append(el('p', 'mo-hint', 'None of these scenarios has been run yet.')); return; }
    let d;
    try { d = await post('/api/agent/runs/compare', { names: wanted.map(r => r.name), column: $('moScenCol').value || 'HRR' }); }
    catch (e) { box.append(el('p', 'mo-hint mo-error', e.message)); return; }
    const col = $('moScenCol'), had = col.value || 'HRR';
    col.replaceChildren(); for (const c of d.columns.length ? d.columns : ['HRR']) { const o = el('option', '', c); o.value = c; col.append(o); }
    col.value = d.columns.includes(had) ? had : 'HRR';
    const series = d.series.filter(s => s.t && s.t.length > 1);
    for (const s of d.series) if (s.note) box.append(el('p', 'mo-hint', `${s.chid}: ${s.note}.`));
    if (!series.length) return;
    const W = 720, H = 260, L = 56, R = 12, T = 10, B = 34, tmax = Math.max(...series.map(s => s.t[s.t.length - 1])), all = series.flatMap(s => s.v);
    let lo = Math.min(0, ...all), hi = Math.max(...all); if (hi <= lo) hi = lo + 1;
    const X = t => L + (W - L - R) * t / (tmax || 1), Y = v => T + (H - T - B) * (1 - (v - lo) / (hi - lo)), NS = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(NS, 'svg'); svg.setAttribute('viewBox', `0 0 ${W} ${H}`); svg.setAttribute('class', 'mo-scen-svg'); svg.setAttribute('role', 'img');
    const add = (tag, attrs, body) => { const n = document.createElementNS(NS, tag); for (const k in attrs) n.setAttribute(k, attrs[k]); if (body != null) n.textContent = body; svg.append(n); return n; };
    for (let k = 0; k <= 4; k++) {
      const v = lo + (hi - lo) * k / 4, t = tmax * k / 4;
      add('line', { x1: L, x2: W - R, y1: Y(v), y2: Y(v), class: 'mo-scen-grid' });
      add('text', { x: L - 6, y: Y(v) + 4, 'text-anchor': 'end', class: 'mo-scen-tick' }, Math.abs(v) >= 1000 ? v.toExponential(2) : +v.toPrecision(3));
      add('text', { x: X(t), y: H - B + 16, 'text-anchor': 'middle', class: 'mo-scen-tick' }, +t.toPrecision(3));
    }
    add('text', { x: (L + W - R) / 2, y: H - 4, 'text-anchor': 'middle', class: 'mo-scen-tick' }, 'time (s)');
    add('text', { x: 12, y: (T + H - B) / 2, 'text-anchor': 'middle', transform: `rotate(-90 12 ${(T + H - B) / 2})`, class: 'mo-scen-tick' }, `${d.column}${d.unit ? ' (' + d.unit + ')' : ''}`);
    const legend = el('div', 'mo-scen-legend');
    series.forEach((s, k) => {
      add('polyline', { points: s.t.map((t, i) => `${X(t).toFixed(1)},${Y(s.v[i]).toFixed(1)}`).join(' '), fill: 'none', stroke: TINTS[k % TINTS.length], 'stroke-width': s.chid === base ? 2.4 : 1.6 });
      const item = el('span', 'mo-scen-key'); item.append(Object.assign(el('i'), { style: `background:${TINTS[k % TINTS.length]}` }), ` ${s.chid}${s.chid === base ? ' (base)' : ''}${s.state === 'running' ? ', still running' : ''}: peak ${+(s.peak != null ? s.peak : Math.max(...s.v)).toPrecision(4)}${d.unit ? ' ' + d.unit : ''}`);
      legend.append(item);
    });
    box.append(svg, legend);
  }
  $('moScenMake').addEventListener('click', make);
  $('moScenCheck').addEventListener('click', async () => { const b = (built && built.of === text()) ? built : await make(); if (!b) return; for (let k = 0; k < b.scenarios.length; k++) { note(`FDS reads ${b.scenarios[k].chid}…`); await check(k); } note('FDS has read every copy.'); });
  $('moScenSave').addEventListener('click', async () => { const b = (built && built.of === text()) ? built : await make(); if (b) b.scenarios.filter(s => s.text).forEach((s, k) => setTimeout(() => save(s.chid + '.fds', s.text), 250 * k)); });
  $('moScenRun').addEventListener('click', async () => { const b = (built && built.of === text()) ? built : await make(); if (!b) return; const ok = b.scenarios.map((s, k) => (s.text ? k : -1)).filter(k => k >= 0); if (ok.length) confirmRun(ok); });
  $('moScenCompare').addEventListener('click', compare);
  $('moScenCol').addEventListener('change', compare);
  document.addEventListener('fdsmodel:tab', e => { if (e.detail === 'scen') { if (built && built.of !== text()) { built = null; note('The model has changed: make the copies again.'); } form(); table(); } });
  window.FdsScenarios = { list: () => list, built: () => built, make, set: next => { list = next; built = null; keep(); table(); } };
})();
