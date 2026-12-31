/* Two views of the Model workspace that say plainly what the input sets up:
   Mesh – which meshes are fine and which coarse, where they meet and whether they fit (hybrid meshes);
   Layers – what every surface is made of, from the gas inwards, what lies behind it and where it is used.
   Both come from one report of the server, made from the text as it stands. */
(function () {
  'use strict';
  const M = window.FdsModel, D = typeof FdsDoc !== 'undefined' ? FdsDoc : null, $ = id => document.getElementById(id);
  if (!M || !D) return;
  const { el, button, post } = M.ui;
  const NS = 'http://www.w3.org/2000/svg';
  // level 1 is the finest mesh: warm for fine, cool for coarse
  const LEVELS = ['#e4572e', '#f2a541', '#59a14f', '#4e79a7', '#9c6ade', '#8c8c8c'];
  const MATERIALS = ['#4e79a7', '#f28e2b', '#59a14f', '#b07aa1', '#76b7b2', '#edc948', '#9c755f', '#ff9da7', '#8ca252', '#6b6ecf', '#ce6dbd', '#84b4e4'];
  const tone = level => LEVELS[Math.min(level, LEVELS.length) - 1];
  const fmt = (x, digits) => x == null || !Number.isFinite(x) ? '–' : String(+x.toPrecision(digits || 4));
  const mm = m => m == null ? '–' : fmt(m * 1000, 4) + ' mm';
  const svgNode = (tag, attrs, body) => { const n = document.createElementNS(NS, tag); for (const k in attrs) n.setAttribute(k, attrs[k]); if (body != null) n.textContent = body; return n; };
  const chip = colour => { const c = el('span', 'mo-chip'); c.style.background = colour; return c; };
  const goto = line => { const recs = M.state().recs, i = recs.findIndex(r => r.line === line); if (i >= 0) M.select(i, true); };
  const lineLink = (label, line) => { const b = button(label, () => goto(line), 'btn-link p-0 mo-linelink'); b.title = 'Show line ' + line; return b; };

  let data = null, asked = '', timer = 0, waiting = false;

  async function load() {
    const text = M.state().text;
    if (text === asked && data) { show(); return; }
    if (!text.trim()) { data = null; asked = ''; show(); return; }
    waiting = true;
    try {
      const got = await post('/api/agent/model/overview', { text });
      if (M.state().text !== text) return;          // the text has moved on; the next call answers for it
      data = got; asked = text;
    } catch (e) { data = { error: e.message }; asked = text; }
    waiting = false;
    show();
  }
  function show() { meshMap(); layersTab(); levels(); document.dispatchEvent(new CustomEvent('fdsmodel:overview')); }      // a redraw that follows calls levels again, which is harmless

  // ── Mesh: how the meshes meet ──
  function sketch(table, a, b, title) {
    const lo = k => Math.min(...table.map(m => m.xb[2 * k])), hi = k => Math.max(...table.map(m => m.xb[2 * k + 1]));
    const w = hi(a) - lo(a), h = hi(b) - lo(b);
    if (!(w > 0) || !(h > 0)) return null;
    const W = 300, H = Math.max(40, Math.min(220, W * h / w)), s = Math.min(W / w, H / h), pad = 16;
    const svg = svgNode('svg', { viewBox: `0 0 ${w * s + 2 * pad} ${h * s + 2 * pad + 14}`, class: 'mo-meshsvg', role: 'img', 'aria-label': title });
    svg.append(svgNode('text', { x: pad, y: 11, class: 'mo-svg-title' }, title));
    // coarse first, so that a fine mesh inside a coarse one stays visible
    for (const m of table.slice().sort((p, q) => q.level - p.level)) {
      const x = pad + (m.xb[2 * a] - lo(a)) * s, y = pad + 14 + (hi(b) - m.xb[2 * b + 1]) * s, mw = (m.xb[2 * a + 1] - m.xb[2 * a]) * s, mh = (m.xb[2 * b + 1] - m.xb[2 * b]) * s;
      const g = svgNode('g', { class: 'mo-meshbox' });
      g.append(svgNode('title', {}, `Mesh ${m.n}${m.id ? ' (' + m.id + ')' : ''}: cells of ${m.cell_m.map(c => fmt(c * 100, 3)).join(' × ')} cm, ${m.cells.toLocaleString('en-GB')} cells`));
      g.append(svgNode('rect', { x, y, width: Math.max(1, mw), height: Math.max(1, mh), fill: tone(m.level), 'fill-opacity': 0.32, stroke: tone(m.level), 'stroke-width': 1.5 }));
      // a few cell lines, so that fine and coarse can be told apart at a glance
      const step = k => { const n = m.ijk[k], every = Math.max(1, Math.ceil(n / 24)); return { n, every }; };
      for (const [k, horizontal] of [[a, false], [b, true]]) {
        const { n, every } = step(k);
        for (let i = every; i < n; i += every) {
          const at = i / n;
          g.append(horizontal ? svgNode('line', { x1: x, x2: x + mw, y1: y + at * mh, y2: y + at * mh, stroke: tone(m.level), 'stroke-opacity': 0.45, 'stroke-width': 0.5 })
            : svgNode('line', { x1: x + at * mw, x2: x + at * mw, y1: y, y2: y + mh, stroke: tone(m.level), 'stroke-opacity': 0.45, 'stroke-width': 0.5 }));
        }
      }
      if (mw > 14 && mh > 12) g.append(svgNode('text', { x: x + mw / 2, y: y + mh / 2 + 4, 'text-anchor': 'middle', class: 'mo-svg-label' }, String(m.n)));
      g.addEventListener('click', () => goto(m.line));
      svg.append(g);
    }
    svg.append(svgNode('text', { x: pad, y: h * s + pad + 14 + 12, class: 'mo-svg-axis' }, `${'xyz'[a]} →   ${fmt(lo(a))} to ${fmt(hi(a))} m`));
    svg.append(svgNode('text', { x: w * s + 2 * pad - 2, y: h * s + pad + 14 + 12, 'text-anchor': 'end', class: 'mo-svg-axis' }, `${'xyz'[b]} ↑  ${fmt(lo(b))} to ${fmt(hi(b))} m`));
    return svg;
  }

  function meshMap() {
    const box = $('moMeshMap');
    if (!box) return;
    box.replaceChildren();
    const mesh = data && data.mesh;
    if (!mesh || !mesh.meshes) { if (data && (data.error || (mesh && mesh.error))) box.append(el('p', 'mo-hint', 'The meshes could not be compared: ' + (data.error || mesh.error))); return; }
    const table = mesh.table || [], name = n => { const m = table.find(x => x.n === n); return `mesh ${n}${m && m.id ? ' (' + m.id + ')' : ''}`; };
    box.append(el('div', 'mo-sub', 'How the meshes meet'));
    if (!table.length) { box.append(el('p', 'mo-hint', (mesh.notes || []).join(' ') || 'Too many meshes to compare here.')); return; }

    // what kind of mesh set-up this is, in one line
    const head = el('p', 'mo-meshkind');
    const hybrid = mesh.levels > 1;
    head.append(el('strong', '', table.length === 1 ? 'One mesh' : hybrid ? `Hybrid mesh: ${mesh.levels} cell sizes side by side` : `${table.length} meshes of one cell size`));
    head.append(el('span', '', table.length === 1 ? '. Every cell has the same size; nothing has to fit to a neighbour.'
      : hybrid ? '. Fine meshes resolve the fire, coarse ones carry the rest; where they touch, the cells must fit as the rules below say.'
        : '. The domain is only divided for parallel running; the cells fit at every interface if the meshes are aligned.'));
    if (mesh.stretched) head.append(el('span', 'mo-warning-text', ' The meshes are stretched (TRNX, TRNY or TRNZ): cell sizes here are averages, and the interfaces are not judged.'));
    box.append(head);

    const levels = el('div', 'mo-levels');
    for (let level = 1; level <= mesh.levels; level++) {
      const of = table.filter(m => m.level === level), cells = of.reduce((s, m) => s + m.cells, 0);
      const row = el('div', 'mo-level');
      row.append(chip(tone(level)), el('strong', '', `Level ${level}${mesh.levels > 1 ? level === 1 ? ' (finest)' : level === mesh.levels ? ' (coarsest)' : '' : ''}`),
        el('span', '', ` cells of ${of[0].cell_m.map(c => fmt(c * 100, 3)).join(' × ')} cm · ${of.length} mesh${of.length === 1 ? '' : 'es'} · ${cells.toLocaleString('en-GB')} cells · `));
      of.slice(0, 12).forEach((m, k) => { if (k) row.append(el('span', '', ', ')); row.append(lineLink(m.id || 'mesh ' + m.n, m.line)); });
      if (of.length > 12) row.append(el('span', '', ` and ${of.length - 12} more`));
      levels.append(row);
    }
    box.append(levels);

    if (table.length > 1 && table.length <= 120) {
      const views = el('div', 'mo-meshviews');
      for (const [a, b, title] of [[0, 1, 'Plan (from above)'], [0, 2, 'Side (from the front)']]) { const s = sketch(table, a, b, title); if (s) views.append(s); }
      box.append(views, el('p', 'mo-hint', 'Each rectangle is a mesh, coloured by its level; the lines show every few cells. Click a mesh to select its record. Show ▸ Mesh levels draws the same colours in the 3-D view.'));
    }

    // every place where two meshes meet
    const pairs = mesh.pairs || [];
    if (pairs.length) {
      const t = el('table', 'table table-sm mo-table'), h = el('tr');
      ['Between', 'They meet at', 'Cell size ratio', 'Do the cells fit?'].forEach(x => h.append(el('th', '', x)));
      t.append(el('thead', '', h));
      const body = el('tbody');
      const rank = p => p.state === 'not aligned' ? 0 : p.state === 'overlap' ? 1 : p.ratio > 1.01 ? 2 : 3;
      const shownPairs = pairs.slice().sort((p, q) => rank(p) - rank(q)).slice(0, 40);
      for (const p of shownPairs) {
        const row = el('tr'), who = el('td');
        const [m1, m2] = p.meshes.map(n => table.find(x => x.n === n));
        who.append(chip(tone(m1.level)), lineLink(name(p.meshes[0]), m1.line), el('span', '', '  and  '), chip(tone(m2.level)), lineLink(name(p.meshes[1]), m2.line));
        const verdict = el('td');
        if (p.state === 'aligned') verdict.append(el('span', 'mo-good', p.ratio > 1.01 ? `yes: each coarse cell covers ${fmt(p.ratio, 3)} fine cells in each direction across the face` : 'yes: same cells on both sides'));
        else if (p.state === 'not aligned') verdict.append(el('span', 'mo-bad', 'no: the cell faces do not line up. FDS stops with ERROR 431; see the fault below for cell counts that fit'));
        else if (p.state === 'overlap') verdict.append(el('span', 'mo-warn', 'they overlap: inside the shared volume the two meshes do not feel each other'));
        else verdict.append(el('span', 'mo-hint', 'not judged for stretched meshes'));
        row.append(who, el('td', '', p.axis ? `the plane ${p.axis} = ${fmt(p.at_m)} m` : 'a shared volume'),
          el('td', '', p.ratio ? (p.ratio > 1.01 ? `${fmt(p.ratio, 3)} : 1` + (p.finer ? ` (mesh ${p.finer} is finer)` : '') + (p.ratio > 4.01 ? ' · more than the 4 : 1 that the guide advises' : '') : '1 : 1') : '–'), verdict);
        body.append(row);
      }
      t.append(body);
      box.append(t);
      if (pairs.length > shownPairs.length) box.append(el('p', 'mo-hint', `${pairs.length} interfaces in all; the ${shownPairs.length} that matter most are listed.`));
    } else if (table.length > 1) box.append(el('p', 'mo-warning-text', 'No two meshes touch: each one is a separate domain, and nothing passes between them.'));

    // the load of each MPI process
    const load = mesh.cells_per_process || {}, ranks = Object.keys(load);
    if (ranks.length > 1) {
      const most = Math.max(...ranks.map(r => load[r])), bars = el('div', 'mo-loads');
      bars.append(el('div', 'mo-sub', 'Cells of each MPI process'));
      for (const r of ranks) {
        const row = el('div', 'mo-load'), bar = el('div', 'mo-load-bar');
        bar.style.width = `${Math.max(2, 100 * load[r] / most)}%`;
        row.append(el('span', '', 'process ' + r), el('div', 'mo-load-track', bar), el('span', '', load[r].toLocaleString('en-GB')));
        bars.append(row);
      }
      box.append(bars);
    } else if (table.length > 1 && table.every(m => m.process == null)) box.append(el('p', 'mo-hint', 'No mesh names an MPI process (MPI_PROCESS): FDS then runs one process for each mesh, or everything on one. Run proposes a division.'));

    // what breaks FDS, what the guide advises against, and remarks
    const list = el('div', 'mo-rules');
    const add = (kind, label, item) => {
      const row = el('div', 'mo-finding mo-' + kind), text = typeof item === 'string' ? item : item.text;
      row.append(el('strong', '', label + ' '));
      if (item.line) row.append(lineLink('line ' + item.line, item.line), el('span', '', ': '));
      row.append(el('span', '', text.charAt(0).toUpperCase() + text.slice(1)));
      list.append(row);
    };
    (mesh.faults || []).forEach(f => add('error', 'FDS stops:', f));
    (mesh.rules || []).forEach(f => add('warning', 'Against the guide:', f));
    (mesh.notes || []).filter(n => !/overlaps/.test(n) || !(mesh.rules || []).length).forEach(n => add('note', 'Note:', n));
    if (list.childNodes.length) box.append(el('div', 'mo-sub', 'What to look at'), list);
    else if (table.length > 1) box.append(el('p', 'mo-good', 'The meshes follow the rules that are checked here.'));

    if (table.length > 1 || hybrid) {
      const rules = el('details', 'mo-rulebook');
      rules.append(el('summary', '', 'The rules FDS sets for several meshes'));
      const ul = el('ul');
      ['Where two meshes touch, the cells must be the same size or the coarse cell must cover a whole number of fine cells, in both directions across the face. Otherwise FDS stops (ERROR 431).',
        'List the meshes from finest to coarsest. Where two overlap, the one listed first decides.',
        'Meshes exchange data only at their outer faces. A fine mesh set inside a coarse one is not felt by the coarse cells it covers: let the coarse meshes end at the faces of the fine one.',
        'Keep the step in cell size small. The guide advises against more than 4 : 1; 2 : 1 is the usual choice, with the interface away from the fire and from openings where the flow is strong.',
        'Do not put a thin obstruction beside an interface: within half a cell of it, only one of the two meshes sees it.',
        'Give every MPI process a comparable number of cells: at each time step all processes wait for the slowest.',
        'Cell counts built from the factors 2, 3 and 5 keep the pressure solver fast.'].forEach(x => ul.append(el('li', '', x)));
      rules.append(ul, el('p', 'mo-hint', 'From the FDS User\'s Guide, sections Multiple Meshes and Mesh Alignment, in our words. New ▸ Refined mesh region builds a set that follows them.'));
      box.append(rules);
    }
  }

  // ── the mesh levels in the 3-D view ──
  let group = null;
  function levels() {
    const viewer = M.state().viewer, on = $('moLevels') && $('moLevels').checked, key = $('moLevelKey');
    if (group && group.parent) group.parent.remove(group);
    if (group) group.traverse(o => { if (o.geometry) o.geometry.dispose(); if (o.material) o.material.dispose(); });
    group = null;
    const table = data && data.mesh && data.mesh.table || [];
    if (key) { key.replaceChildren(); key.classList.toggle('d-none', !on || !table.length); }
    if (!viewer || !on || !table.length || typeof THREE === 'undefined') return;
    group = new THREE.Group();
    for (const m of table) {
      const b = m.xb, colour = new THREE.Color(tone(m.level));
      // FDS x, y, z are x, -z, y of the view
      const g = new THREE.BoxGeometry(b[1] - b[0], b[5] - b[4], b[3] - b[2]);
      const edges = new THREE.LineSegments(new THREE.EdgesGeometry(g), new THREE.LineBasicMaterial({ color: colour, depthTest: false }));
      const fill = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color: colour, transparent: true, opacity: 0.07, depthWrite: false, side: THREE.DoubleSide }));
      for (const o of [edges, fill]) { o.position.set((b[0] + b[1]) / 2, (b[4] + b[5]) / 2, -(b[2] + b[3]) / 2); o.renderOrder = 5; o.raycast = () => {}; group.add(o); }
    }
    viewer.scene.add(group);
    if (key) {
      key.append(el('h2', '', 'Mesh level'));
      for (let level = 1; level <= data.mesh.levels; level++) {
        const of = table.filter(m => m.level === level), row = el('div', 'mo-legend-row');
        row.append(chip(tone(level)), el('span', '', `${level}: ${of[0].cell_m.map(c => fmt(c * 100, 3)).join(' × ')} cm × ${of.length}`));
        key.append(row);
      }
    }
  }

  // ── Layers: what every surface is made of ──
  const prop = (p, unit) => p == null ? '–' : p.ramp ? `ramp ${p.ramp}` : fmt(p.value) + (unit ? ' ' + unit : '');
  function layersTab() {
    const box = $('moLayers');
    if (!box) return;
    box.replaceChildren();
    if (waiting && !data) { box.append(el('p', 'mo-hint', 'Reading the surfaces…')); return; }
    const rep = data && data.layers;
    if (!rep) { box.append(el('p', 'mo-hint', data && data.error ? 'The surfaces could not be read: ' + data.error : 'The model has no surfaces yet. Add one with New ▸ Surface.')); return; }
    const mats = rep.materials || [], tint = id => { const k = mats.findIndex(m => m.id.toUpperCase() === String(id).toUpperCase()); return k < 0 ? '#b8b8b8' : MATERIALS[k % MATERIALS.length]; };
    const layered = rep.surfaces.filter(s => s.layers.length), plain = rep.surfaces.filter(s => !s.layers.length);
    (rep.notes || []).forEach(n => box.append(el('p', 'mo-hint', n.charAt(0).toUpperCase() + n.slice(1) + '.')));

    box.append(el('div', 'mo-sub', `Surfaces with layers (${layered.length})`));
    if (!layered.length) box.append(el('p', 'mo-hint', 'No surface has solid layers: every wall is inert, at a fixed temperature, or only a burner or a flow. A wall heats up and conducts only if its &SURF names a material and a thickness (New ▸ Surface ▸ layered).'));
    else box.append(el('p', 'mo-hint', 'FDS conducts heat through these layers and through nothing else: layer 1 faces the gas, and the thickness written here counts, not the size of the obstruction.'));
    const deepest = Math.max(1e-9, ...layered.map(s => s.total_m || 0)), same = $('moLayerScale') && $('moLayerScale').checked;
    for (const s of layered) {
      const card = el('div', 'mo-surfcard'), top = el('div', 'mo-surfcard-top');
      top.append(lineLink(s.id, s.line));
      if (s.burns) top.append(el('span', 'mo-tag mo-tag-fire', 'burns or reacts'));
      if (s.ht3d) top.append(el('span', 'mo-tag', '3-D conduction (HT3D)'));
      if (s.geometry !== 'CARTESIAN') top.append(el('span', 'mo-tag', s.geometry.toLowerCase()));
      const used = [s.used.OBST ? `${s.used.OBST} obstruction${s.used.OBST === 1 ? '' : 's'}` : '', s.used.VENT ? `${s.used.VENT} vent${s.used.VENT === 1 ? '' : 's'}` : '',
        s.used.other ? `${s.used.other} other record${s.used.other === 1 ? '' : 's'}` : '', s.used.default ? 'every face without a surface (DEFAULT)' : ''].filter(Boolean);
      top.append(el('span', 'mo-hint', used.length ? 'on ' + used.join(', ') : 'used nowhere'));
      if (s.used.OBST) {
        const fine = button('Finer mesh around it…', () => M.NEW.refine({ around: 'surf:' + s.id }), 'btn-outline-secondary btn-sm mo-cardact');
        fine.title = 'A hybrid mesh: finer cells in a box around everything that carries this surface, coarse cells elsewhere, fitted to each other as FDS requires';
        top.append(fine);
      }
      card.append(top);

      // the cross-section, to scale: gas on the left, what lies behind on the right
      const section = el('div', 'mo-section'), total = s.total_m || 0;
      section.append(el('div', 'mo-section-gas', 'GAS →'));
      const strip = el('div', 'mo-section-strip');
      strip.style.flex = `${same ? Math.max(4, 100 * total / deepest) : 100} 1 0`;
      s.layers.forEach((x, k) => {
        const part = el('div', 'mo-section-layer'), ids = x.materials.map(p => p.id);
        part.style.flex = `${total ? Math.max(5, 100 * (x.thickness_m || 0) / total) : 1} 1 0`;
        part.style.background = ids.length > 1 ? `repeating-linear-gradient(135deg, ${ids.map((id, j) => `${tint(id)} ${j * 8}px ${(j + 1) * 8}px`).join(', ')})` : tint(ids[0] || '');
        part.title = `Layer ${k + 1}: ${ids.join(' + ') || 'no material'}, ${mm(x.thickness_m)}`;
        part.append(el('b', '', String(k + 1)), el('span', '', ids.join(' + ') || '?'), el('small', '', mm(x.thickness_m)));
        strip.append(part);
      });
      const behind = el('div', 'mo-section-back mo-back-' + s.backing.toLowerCase());
      behind.append(el('b', '', { EXPOSED: 'other side', VOID: 'air gap', INSULATED: 'insulated' }[s.backing] || s.backing),
        el('small', '', `BACKING='${s.backing}'${s.backing_stated ? '' : ' (the default)'}`));
      behind.title = { EXPOSED: 'Heat passes through the layers to the gas on the other side of the obstruction, and back.', VOID: 'Behind the last layer is air at ambient temperature; nothing on the other side is heated through it.',
        INSULATED: 'Nothing passes the back of the last layer.' }[s.backing] || '';
      section.append(strip, behind);
      if (same) { const rest = el('div', 'mo-section-rest'); rest.style.flex = `${Math.max(0, 100 - 100 * total / deepest)} 1 0`; section.append(rest); }
      card.append(section);

      const t = el('table', 'table table-sm mo-table mo-layertable'), h = el('tr');
      ['Layer', 'Material', 'Thickness', 'Conductivity', 'Density', 'Specific heat', 'Reactions'].forEach(x => h.append(el('th', '', x)));
      t.append(el('thead', '', h));
      const body = el('tbody');
      s.layers.forEach((x, k) => {
        const parts = x.materials.length ? x.materials : [{ id: null }];
        parts.forEach((p, j) => {
          const m = p.id ? mats.find(q => q.id.toUpperCase() === p.id.toUpperCase()) : null, row = el('tr'), name = el('td');
          if (p.id) { name.append(chip(tint(p.id)), m ? lineLink(p.id, m.line) : el('span', 'mo-bad', p.id + ' (not defined)')); if (parts.length > 1) name.append(el('span', 'mo-hint', p.share != null ? ` ${fmt(p.share * 100, 3)} % by mass` : ' share not given')); }
          else name.append(el('span', 'mo-bad', 'no material'));
          row.append(el('td', '', j ? '' : `${k + 1}${k === 0 ? ' (faces the gas)' : k === s.layers.length - 1 ? ' (last)' : ''}`), name, el('td', '', j ? '' : mm(x.thickness_m)),
            el('td', '', m ? prop(m.conductivity_W_mK, 'W/(m·K)') : '–'), el('td', '', m ? prop(m.density_kg_m3, 'kg/m³') : '–'), el('td', '', m ? prop(m.specific_heat_kJ_kgK, 'kJ/(kg·K)') : '–'),
            el('td', '', m ? (m.reactions ? `${m.reactions}${m.gives.length ? ' → gas ' + m.gives.join(', ') : ''}${m.leaves.length ? ' → solid ' + m.leaves.join(', ') : ''}` : m.boils ? 'evaporates' : 'none (inert)') : '–'));
          body.append(row);
        });
      });
      t.append(body);
      card.append(t, el('p', 'mo-hint', `Total ${mm(total)}. Behind the last layer: ${s.behind || s.backing}.`));
      for (const n of s.notes) card.append(el('div', 'mo-finding mo-warning', n.charAt(0).toUpperCase() + n.slice(1) + '.'));
      box.append(card);
    }
    if (layered.length > 1) {
      const scale = el('label', 'mo-inline mo-hint'), c = el('input');
      c.type = 'checkbox'; c.id = 'moLayerScale'; c.checked = !!same; c.onchange = layersTab;
      scale.append(c, el('span', '', ' Draw all cross-sections to one scale'));
      box.insertBefore(scale, box.querySelector('.mo-surfcard'));
    }

    if (plain.length) {
      box.append(el('div', 'mo-sub', `Surfaces without layers (${plain.length})`));
      const t = el('table', 'table table-sm mo-table'), body = el('tbody');
      const say = { fire: 'burner: the heat release is given, nothing is conducted', flow: 'supply or exhaust of gas', inert: 'inert: stays at ambient temperature and takes up heat without warming',
        'fixed temperature': 'held at the temperature it names', adiabatic: 'adiabatic: no heat passes it (diagnostic)', 'given heat flux': 'a given heat flux passes it' };
      for (const s of plain) {
        const row = el('tr'), name = el('td'); name.append(lineLink(s.id, s.line));
        const used = (s.used.OBST || 0) + (s.used.VENT || 0) + (s.used.other || 0);
        row.append(name, el('td', '', say[s.kind] || s.kind), el('td', 'mo-hint', used ? `used ${used} time${used === 1 ? '' : 's'}` : s.used.default ? 'the default surface' : 'used nowhere'));
        body.append(row);
      }
      t.append(body); box.append(t);
    }

    box.append(el('div', 'mo-sub', `Materials (${mats.length})`));
    if (!mats.length) { box.append(el('p', 'mo-hint', 'No material is defined. Add one with New ▸ Material, then name it in a layer of a surface.')); return; }
    const t = el('table', 'table table-sm mo-table'), h = el('tr');
    ['Material', 'Conductivity', 'Density', 'Specific heat', 'Emissivity', 'Reactions', 'In the layers of', ''].forEach(x => h.append(el('th', '', x)));
    t.append(el('thead', '', h));
    const body = el('tbody');
    for (const m of mats) {
      const row = el('tr'), name = el('td'), where = el('td');
      name.append(chip(tint(m.id)), lineLink(m.id, m.line));
      m.used_by.forEach((id, k) => { const s = rep.surfaces.find(x => x.id === id); if (k) where.append(el('span', '', ', ')); where.append(s ? lineLink(id, s.line) : el('span', '', id)); });
      if (!m.used_by.length) where.append(el('span', 'mo-hint', '–'));
      row.append(name, el('td', '', prop(m.conductivity_W_mK, 'W/(m·K)')), el('td', '', prop(m.density_kg_m3, 'kg/m³')), el('td', '', prop(m.specific_heat_kJ_kgK, 'kJ/(kg·K)')),
        el('td', '', m.emissivity == null ? '0.9 (default)' : fmt(m.emissivity)), el('td', '', m.reactions ? String(m.reactions) : m.boils ? 'evaporates' : 'none'), where,
        el('td', m.notes.length ? 'mo-warn' : '', m.notes.join('; ')));
      body.append(row);
    }
    t.append(body); box.append(t);
  }

  /* The first material of a surface, for the colours of the 3-D view; null where it has no layers. */
  function firstMaterial(surface) {
    const s = data && data.layers && data.layers.surfaces.find(x => x.id.toUpperCase() === String(surface).toUpperCase());
    const id = s && s.layers[0] && s.layers[0].materials[0] && s.layers[0].materials[0].id;
    if (!id) return null;
    const k = data.layers.materials.findIndex(m => m.id.toUpperCase() === id.toUpperCase()), c = k < 0 ? '#b8b8b8' : MATERIALS[k % MATERIALS.length];
    return { id, rgb: [1, 3, 5].map(i => parseInt(c.slice(i, i + 2), 16)) };
  }

  document.addEventListener('fdsmodel:text', () => { clearTimeout(timer); timer = setTimeout(load, 700); });
  document.addEventListener('fdsmodel:draw', levels);
  document.addEventListener('fdsmodel:tab', e => { if (e.detail === 'mesh' || e.detail === 'layers') { clearTimeout(timer); load(); } });
  if ($('moLevels')) $('moLevels').addEventListener('change', () => { try { localStorage.setItem('fds_model_levels', $('moLevels').checked ? '1' : ''); } catch (e) { /* not kept */ } if (!data) load(); else levels(); });
  try { if ($('moLevels') && localStorage.getItem('fds_model_levels')) $('moLevels').checked = true; } catch (e) { /* none */ }
  window.FdsClear = { firstMaterial, refresh: load, state: () => data };
  timer = setTimeout(load, 400);
})();
