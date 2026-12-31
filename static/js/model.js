/* The model workspace: object tree, 3-D view, property forms, record view, checks and the assistant, all on one FDS
   input text. The text is the model: every form change is a change of one parameter in it. */
(function () {
  'use strict';
  const D = FdsDoc, $ = id => document.getElementById(id), KEY = 'fds_model';
  const area = $('moText');
  let text = '', name = 'model.fds', caseId = '', recs = [], sel = -1;
  let undo = [], redo = [], viewer = null, marker = null, parsed = null;
  let found = { lint: [], server: [], fds: null, error: '' }, checkTimer = 0, checkCall = null, hrr = null;

  function el(tag, cls, content) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (content != null) n.append(...[].concat(content));
    return n;
  }
  function button(label, act, cls) {
    const b = el('button', 'btn btn-sm ' + (cls || 'btn-outline-secondary'), label);
    b.type = 'button';
    b.onclick = act;
    return b;
  }
  async function post(url, data, signal) {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data), signal });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(d.error || 'HTTP ' + r.status); e.status = r.status; throw e; }
    return d;
  }
  const keep = () => { try { sessionStorage.setItem(KEY, JSON.stringify({ name, text, caseId })); } catch (e) { /* too large to keep */ } };
  const idOf = r => { const v = D.get(text, r, 'ID'); return v ? D.string(v) : ''; };
  const ids = group => recs.filter(r => r.group === group && !r.disabled).map(idOf).filter(Boolean);
  const meshes = () => recs.filter(r => r.group === 'MESH' && !r.disabled).map(r => ({ rec: r, ...D.mesh(text, r) })).filter(m => m.xb);

  // ── the text and its history ──
  function setText(next, opt = {}) {
    if (next === text && !opt.force) return;
    if (!opt.fresh) { undo.push({ text, sel }); if (undo.length > 200) undo.shift(); redo = []; }
    else { undo = []; redo = []; found.fds = null; hrr = null; }
    text = next;
    if (area.value !== text) area.value = text;
    if (opt.select != null) sel = opt.select;
    refresh(opt.fresh);
  }
  function step(from, to) {
    if (!from.length) return;
    to.push({ text, sel });
    const s = from.pop();
    text = s.text; sel = s.sel; area.value = text;
    refresh();
  }

  function refresh(fit) {
    recs = D.scan(text);
    if (sel >= recs.length) sel = -1;
    $('moName').textContent = name;
    $('moEmpty').classList.toggle('d-none', recs.length > 0);
    lines();
    tree();
    draw(fit);
    props();
    if (window.FdsResults) window.FdsResults.heading();
    meshTab();
    keep();
    document.dispatchEvent(new CustomEvent('fdsmodel:text'));
    found.lint = lint();
    clearTimeout(checkTimer);
    checkTimer = setTimeout(serverChecks, 900);
    checksTab();
  }

  function lines() {
    const n = text.split('\n').length, marks = new Map();
    for (const f of allFound()) if (f.line && (!marks.has(f.line) || f.severity === 'error')) marks.set(f.line, f.severity);
    const box = $('moLines');
    box.replaceChildren();
    for (let k = 1; k <= n; k++) {
      const s = el('span', marks.has(k) ? 'mo-' + marks.get(k) : '', String(k));
      box.append(s, '\n');
    }
    box.scrollTop = area.scrollTop;
  }

  // ── the tree ──
  const GROUPS = [
    ['Simulation', ['HEAD', 'TIME', 'MISC', 'DUMP', 'RADI', 'PRES', 'COMB', 'WIND', 'CLIP', 'CATF']],
    ['Meshes', ['MESH', 'MULT', 'TRNX', 'TRNY', 'TRNZ']],
    ['Reactions and species', ['REAC', 'SPEC']],
    ['Materials', ['MATL']],
    ['Surfaces', ['SURF']],
    ['Ramps and tables', ['RAMP', 'TABL']],
    ['Obstructions and holes', ['OBST', 'HOLE', 'GEOM', 'MOVE']],
    ['Vents', ['VENT']],
    ['Zones and HVAC', ['ZONE', 'HVAC']],
    ['Particles and device properties', ['PART', 'PROP']],
    ['Devices', ['DEVC']],
    ['Controls', ['CTRL']],
    ['Initial conditions', ['INIT']],
    ['Output', ['SLCF', 'BNDF', 'ISOF', 'PROF', 'BNDE', 'SM3D']]
  ];
  const closed = new Set();
  function label(r) {
    const id = idOf(r);
    if (id) return id;
    const first = k => D.get(text, r, k);
    for (const k of ['CHID', 'QUANTITY', 'FUEL', 'MB', 'T_END', 'SURF_ID']) if (first(k)) return D.string(first(k));
    for (const k of ['XB', 'XYZ', 'PBX', 'PBY', 'PBZ']) if (first(k)) return k + ' ' + D.numbers(first(k)).map(D.fmt).join(', ');
    return 'line ' + r.line;
  }
  function tree() {
    const box = $('moTree'), q = $('moFind').value.trim().toLowerCase(), used = new Set();
    const bad = new Map();
    for (const f of allFound()) { const r = recordAt(f.line); if (r && (!bad.has(r.index) || f.severity === 'error')) bad.set(r.index, f.severity); }
    box.replaceChildren();
    const add = (title, list) => {
      list = list.filter(r => r.group !== 'TAIL' && (!q || text.slice(r.start, r.end).toLowerCase().includes(q)));
      if (!list.length) return;
      const head = el('button', 'mo-group', [el('i', 'bi ' + (closed.has(title) && !q ? 'bi-chevron-right' : 'bi-chevron-down')), ' ' + title + ' ', el('span', 'mo-n', String(list.length))]);
      head.type = 'button';
      head.onclick = () => { closed.has(title) ? closed.delete(title) : closed.add(title); tree(); };
      box.append(head);
      if (closed.has(title) && !q) return;
      // long lists stay usable: only the first rows are built, the rest on request
      const show = list.length > 400 && !q ? list.slice(0, 400) : list;
      for (const r of show) {
        const row = el('button', 'mo-item' + (r.index === sel ? ' active' : '') + (r.disabled ? ' off' : ''), [el('span', 'mo-kind', r.group), ' ' + label(r)]);
        row.type = 'button';
        row.dataset.rec = r.index;
        if (bad.has(r.index)) row.append(el('i', 'bi bi-exclamation-triangle-fill mo-' + bad.get(r.index)));
        row.onclick = () => select(r.index, true);
        box.append(row);
      }
      if (show.length < list.length) box.append(el('div', 'mo-more', `${list.length - show.length} more: use Find to reach them`));
    };
    for (const [title, groups] of GROUPS) {
      const list = recs.filter(r => groups.includes(r.group));
      list.forEach(r => used.add(r.index));
      add(title, list);
    }
    add('Other records', recs.filter(r => !used.has(r.index)));
  }

  function select(i, show) {
    sel = i;
    tree(); props(); mark();
    const r = recs[i];
    if (r && show) {
      const row = $('moTree').querySelector(`[data-rec="${i}"]`);
      if (row) row.scrollIntoView({ block: 'nearest' });
      area.scrollTop = Math.max(0, (r.line - 3) * 18);        // 18 px a line, as the style sheet sets it
      $('moLines').scrollTop = area.scrollTop;
    }
  }
  const recordAt = line => line ? recs.filter(r => r.line <= line).pop() : null;

  // ── the 3-D view ──
  function draw(fit) {
    if (typeof THREE === 'undefined' || typeof FDSViewer === 'undefined') return;
    const box = $('moView');
    if (!viewer) {
      try { viewer = new FDSViewer(box); } catch (e) { $('moEmpty').textContent = 'The 3-D view needs WebGL, which this browser does not offer. The tree, the forms and the checks still work.'; $('moEmpty').classList.remove('d-none'); viewer = false; }
      if (!viewer) return;
      box.addEventListener('objectSelected', e => picked(e.detail));
      // before the viewer's own handler: the wheel zooms towards what the pointer is on
      box.addEventListener('wheel', e => {
        if (!viewer.controls || viewer.controls.enabled === false || e.target !== viewer.renderer.domElement) return;
        e.preventDefault(); e.stopPropagation();
        zoomBy(Math.max(0.5, Math.min(2, Math.exp((e.deltaMode === 1 ? e.deltaY * 33 : e.deltaY) * 0.0012))), under(e));
      }, { capture: true, passive: false });
      new ResizeObserver(() => viewer._onResize && viewer._onResize()).observe(box);
    }
    if (!viewer) return;
    // records that are switched off are comments for FDS and are not drawn
    try { parsed = new FDSParser().parse(text); } catch (e) { parsed = null; }
    if (!parsed) return;
    // open and mirror boundaries span whole mesh faces: drawn faintly, or not at all, so that the model stays visible
    const faint = $('moOpen').checked;
    parsed.vents = parsed.vents.filter(v => {
      if (!/^(OPEN|MIRROR|PERIODIC)$/i.test(String(v.surf_id || ''))) return true;
      if (!v.color && !v.rgb) v.rgb = [120, 180, 255];
      if (v.transparency == null) v.transparency = 0.12;
      return faint;
    });
    colour(parsed);
    const cam = viewer.camera.position.clone(), target = viewer.controls.target.clone(), had = !!viewer.boundingBox;
    try { viewer.loadData(parsed); } catch (e) { return; }
    // a model without geometry leaves the camera nowhere: the view of the loader is taken then, not the old one
    if (had && !fit && [cam.x, cam.y, cam.z, target.x, target.y, target.z].every(Number.isFinite)) { viewer.camera.position.copy(cam); viewer.controls.target.copy(target); viewer.controls.update(); }
    document.querySelectorAll('[data-layer]').forEach(c => viewer.setVisibility(c.dataset.layer, c.checked));
    solid();
    marker = null;
    mark();
    document.dispatchEvent(new CustomEvent('fdsmodel:draw'));
  }
  // ── colours: every surface has one clear colour, and the legend says which ──
  const PALETTE = [[78, 121, 167], [242, 142, 43], [89, 161, 79], [176, 122, 161], [118, 183, 178], [237, 201, 72], [156, 117, 95], [255, 157, 167],
    [140, 162, 82], [107, 110, 207], [206, 109, 189], [132, 180, 228]];
  const KINDS = { wall: ['Obstruction', [176, 184, 198]], fire: ['Burner', [226, 62, 46]], flow: ['Supply or exhaust', [70, 170, 90]], open: ['Open boundary', [120, 180, 255]],
    vent: ['Other vent', [240, 160, 60]], geom: ['GEOM shape', [150, 120, 200]] };
  const hex = c => '#' + c.map(x => Math.max(0, Math.min(255, Math.round(x))).toString(16).padStart(2, '0')).join('');
  const surfaceOf = item => { const s = item.surf_id != null ? item.surf_id : item.surf_ids != null ? item.surf_ids : item.surf_id6; return String((Array.isArray(s) ? s[0] : s) || 'INERT'); };
  let legend = [];
  function colour(data) {
    // The surfaces are read from the records here: the viewer's reader takes ID='A', MATL_ID(1,1)=… for one long name.
    const read = data.surfs || {}, surfs = {};
    for (const r of recs) {
      if (r.group !== 'SURF' || r.disabled || !idOf(r)) continue;
      const id = idOf(r), all = Object.fromEntries(D.params(text, r).filter(p => !p.index).map(p => [p.key, p.raw]));
      const was = read[id] || read[Object.keys(read).find(k => k.startsWith(id + ',')) || ''] || {};
      surfs[id] = { ...was, id, rgb: all.RGB ? D.numbers(all.RGB) : null, color: all.COLOR ? D.string(all.COLOR) : null,
        transparency: all.TRANSPARENCY ? D.numbers(all.TRANSPARENCY)[0] : null, hrrpua: all.HRRPUA ? D.numbers(all.HRRPUA)[0] : null, _params: all };
    }
    data.surfs = surfs;
    const mode = $('moColour').value, none = [-1, -1, -1], own = {}, seen = new Map();
    const find = name => Object.keys(surfs).find(k => k.toUpperCase() === name.toUpperCase());
    // a colour that the file gives to a surface is kept; the others take the next free one of the palette, in the order of the file
    let next = 0;
    for (const k of ['INERT', ...Object.keys(surfs)]) {
      const key = k.toUpperCase();
      if (own[key]) continue;
      const set = typeof resolveFDSColor === 'function' && surfs[k] ? resolveFDSColor({ surf_id: k }, surfs, none) : none;
      own[key] = set !== none ? { rgb: set.slice(0, 3), defined: true } : key === 'INERT' ? { rgb: [176, 184, 198], defined: false }
        : /^(OPEN|MIRROR|PERIODIC)$/.test(key) ? { rgb: [120, 180, 255], defined: false } : { rgb: PALETTE[next++ % PALETTE.length], defined: false };
    }
    const kindOf = (item, what) => {
      const s = (surfs[find(surfaceOf(item)) || ''] || {})._params || {}, name = surfaceOf(item).toUpperCase();
      if (what === 'geom') return 'geom';
      if (s.HRRPUA != null || s.MLRPUA != null) return 'fire';
      if (what === 'obst') return 'wall';
      if (/^(OPEN|MIRROR|PERIODIC)$/.test(name)) return 'open';
      return ['VEL', 'VOLUME_FLOW', 'MASS_FLUX_TOTAL', 'MASS_FLOW'].some(k => s[k] != null) ? 'flow' : 'vent';
    };
    const paint = (list, what) => {
      for (const item of list || []) {
        const name = surfaceOf(item), key = name.toUpperCase();
        if (!own[key]) own[key] = /^(OPEN|MIRROR|PERIODIC|HVAC)$/.test(key) ? { rgb: [120, 180, 255], defined: false } : { rgb: PALETTE[next++ % PALETTE.length], defined: false, missing: true };
        const kind = kindOf(item, what);
        if (mode === 'material') {                         // what the face is made of: the material that meets the gas
          const first = window.FdsClear ? window.FdsClear.firstMaterial(name) : null, label = first ? first.id : kind === 'wall' ? 'no layers' : KINDS[kind][0];
          const rgb = first ? first.rgb : kind === 'wall' ? [200, 200, 200] : KINDS[kind][1], was = seen.get(label) || { n: 0 };
          seen.set(label, { n: was.n + 1, name: label, rgb, defined: false, record: null });
          item.rgb = rgb.slice(); item.color = undefined;
          continue;
        }
        const entry = mode === 'kind' ? kind : key;
        const had = seen.get(entry) || { n: 0 };
        seen.set(entry, { n: had.n + 1, name: mode === 'kind' ? KINDS[kind][0] : name, rgb: mode === 'kind' ? KINDS[kind][1] : own[key].rgb,
          defined: mode !== 'kind' && own[key].defined, record: mode === 'kind' ? null : find(name), missing: mode !== 'kind' && own[key].missing });
        if (mode === 'fds') continue;                     // the viewer already follows COLOR and RGB of the object and of its surface
        if (mode === 'surface' && (item.rgb || item.color) && !/^(OPEN|MIRROR|PERIODIC)$/.test(key)) continue;      // the object's own colour was set on purpose
        item.rgb = (mode === 'kind' ? KINDS[kind][1] : own[key].rgb).slice();
        item.color = undefined;
      }
    };
    paint(data.obsts, 'obst'); paint(data.vents, 'vent'); paint(data.geoms, 'geom');
    legend = [...seen.values()];
    showLegend();
  }
  function showLegend() {
    const box = $('moLegend'), mode = $('moColour').value;
    box.replaceChildren();
    box.classList.toggle('d-none', !legend.length);
    if (!legend.length) return;
    box.append(el('h2', '', mode === 'kind' ? 'Kind of object' : mode === 'material' ? 'Material of the first layer' : 'Surface'));
    for (const e of legend) {
      const row = el('div', 'mo-legend-row'), pick = el('input');
      pick.type = 'color'; pick.value = hex(e.rgb);
      const i = e.record ? recs.findIndex(r => r.group === 'SURF' && !r.disabled && idOf(r) === e.record) : -1;
      pick.disabled = i < 0;
      pick.title = i >= 0 ? 'Give this surface its own colour: it is written as RGB on its &SURF, and Smokeview shows it too'
        : mode === 'material' ? 'These colours follow the materials, as in the Layers tab; choose "by surface" to set your own'
        : mode === 'kind' ? 'Colours by kind are fixed; choose "by surface" to set your own' : e.missing ? 'No &SURF defines this surface' : 'A surface that FDS defines itself: it has no record to write a colour on';
      pick.onchange = () => setColour(i, 'RGB', [1, 3, 5].map(k => parseInt(pick.value.slice(k, k + 2), 16)).join(','));
      const name = el('button', '', e.name); name.type = 'button';
      if (i >= 0) { name.title = 'Show this surface'; name.onclick = () => select(i, true); }
      row.append(pick, name, el('span', '', '× ' + e.n + (e.missing ? ' · not defined' : mode === 'fds' && !e.defined && i >= 0 ? ' · no colour set' : '')));
      box.append(row);
    }
  }
  /* COLOR and RGB say the same thing in two ways, so writing one takes the other out. */
  function setColour(i, key, value) {
    const other = key === 'RGB' ? 'COLOR' : 'RGB';
    const first = D.setParam(text, recs[i], other, '');
    setText(D.setParam(first, D.scan(first)[i], key, value));
  }

  function boxOf(r) {
    if (!r) return null;
    const xb = D.numbers(D.get(text, r, 'XB')), xyz = D.numbers(D.get(text, r, 'XYZ'));
    if (xb.length === 6) return xb;
    if (xyz.length === 3) return [xyz[0] - 0.08, xyz[0] + 0.08, xyz[1] - 0.08, xyz[1] + 0.08, xyz[2] - 0.08, xyz[2] + 0.08];
    const all = meshes();
    if (!all.length) return null;
    const dom = [0, 1, 2].flatMap(a => [Math.min(...all.map(m => m.xb[2 * a])), Math.max(...all.map(m => m.xb[2 * a + 1]))]);
    for (const a of [0, 1, 2]) {
      const p = D.numbers(D.get(text, r, 'PB' + 'XYZ'[a]));
      if (p.length === 1) { const b = dom.slice(); b[2 * a] = b[2 * a + 1] = p[0]; return b; }
    }
    const mb = D.get(text, r, 'MB') || D.get(text, r, 'DB');
    if (mb) {
      const m = /([XYZ])(MIN|MAX)/i.exec(mb);
      if (m) { const a = 'XYZ'.indexOf(m[1].toUpperCase()), b = dom.slice(); b[2 * a] = b[2 * a + 1] = dom[2 * a + (m[2].toUpperCase() === 'MAX' ? 1 : 0)]; return b; }
    }
    return null;
  }
  function mark() {
    if (!viewer) return;
    if (marker) { viewer.scene.remove(marker); marker.geometry.dispose(); marker.material.dispose(); marker = null; }
    const b = boxOf(recs[sel]);
    if (!b) return;
    // FDS x, y, z are x, -z, y of the view
    const pad = 0.015, g = new THREE.BoxGeometry(b[1] - b[0] + 2 * pad, b[5] - b[4] + 2 * pad, b[3] - b[2] + 2 * pad);
    marker = new THREE.LineSegments(new THREE.EdgesGeometry(g), new THREE.LineBasicMaterial({ color: 0xffd400, depthTest: false }));
    g.dispose();
    marker.position.set((b[0] + b[1]) / 2, (b[4] + b[5]) / 2, -(b[2] + b[3]) / 2);
    marker.renderOrder = 999;
    viewer.scene.add(marker);
  }
  function picked(d) {
    if (!d) { select(-1); return; }
    const same = (a, b) => a && b && a.length === b.length && a.every((x, k) => Math.abs(x - b[k]) < 1e-6);
    const group = d.type === 'FIRE' ? ['VENT', 'OBST'] : [d.type];
    let hit = recs.find(r => !r.disabled && group.includes(r.group) && (same(D.numbers(D.get(text, r, 'XB')), d.xb) || same(D.numbers(D.get(text, r, 'XYZ')), d.xyz)));
    if (!hit && d.id) hit = recs.find(r => !r.disabled && group.includes(r.group) && idOf(r) === d.id);
    select(hit ? hit.index : -1, true);
  }

  // ── property forms ──
  const Q_GAS = ['TEMPERATURE', 'THERMOCOUPLE', 'VELOCITY', 'U-VELOCITY', 'V-VELOCITY', 'W-VELOCITY', 'VISIBILITY', 'HRRPUV', 'PRESSURE', 'DENSITY', 'MIXTURE FRACTION',
    'VOLUME FRACTION', 'MASS FRACTION', 'OPTICAL DENSITY', 'EXTINCTION COEFFICIENT', 'RADIATIVE HEAT FLUX GAS', 'LAYER HEIGHT', 'UPPER TEMPERATURE', 'LOWER TEMPERATURE', 'TIME'];
  const Q_WALL = ['WALL TEMPERATURE', 'BACK WALL TEMPERATURE', 'INSIDE WALL TEMPERATURE', 'GAUGE HEAT FLUX', 'NET HEAT FLUX', 'INCIDENT HEAT FLUX', 'RADIATIVE HEAT FLUX',
    'CONVECTIVE HEAT FLUX', 'ADIABATIC SURFACE TEMPERATURE', 'BURNING RATE', 'WALL THICKNESS'];
  const SURFS = () => ['INERT', 'OPEN', 'MIRROR', 'PERIODIC', 'HVAC', ...ids('SURF')];
  const XB = { key: 'XB', label: 'Extent', type: 'box' };
  const FORMS = {
    HEAD: [{ key: 'CHID', label: 'Name of the output files', type: 'string' }, { key: 'TITLE', label: 'Title', type: 'string' }],
    TIME: [{ key: 'T_END', label: 'End time', unit: 's', type: 'number' }, { key: 'T_BEGIN', label: 'Start time', unit: 's', type: 'number' }, { key: 'DT', label: 'First time step', unit: 's', type: 'number' }],
    MISC: [{ key: 'TMPA', label: 'Ambient temperature', unit: '°C', type: 'number' }, { key: 'P_INF', label: 'Ambient pressure', unit: 'Pa', type: 'number' },
      { key: 'HUMIDITY', label: 'Relative humidity', unit: '%', type: 'number' }, { key: 'GVEC', label: 'Gravity vector', unit: 'm/s²', type: 'numbers', n: 3 },
      { key: 'SIMULATION_MODE', label: 'Simulation mode', type: 'choice', options: () => ['DNS', 'LES', 'VLES', 'SVLES'] }],
    DUMP: [{ key: 'DT_DEVC', label: 'Device output every', unit: 's', type: 'number' }, { key: 'DT_SLCF', label: 'Slice output every', unit: 's', type: 'number' },
      { key: 'DT_BNDF', label: 'Boundary output every', unit: 's', type: 'number' }, { key: 'DT_HRR', label: 'HRR output every', unit: 's', type: 'number' },
      { key: 'NFRAMES', label: 'Number of output frames', type: 'number' }, { key: 'DT_RESTART', label: 'Restart file every', unit: 's', type: 'number' }],
    RADI: [{ key: 'RADIATION', label: 'Radiation transport', type: 'bool', on: true }, { key: 'NUMBER_RADIATION_ANGLES', label: 'Number of radiation angles', type: 'number' }],
    MESH: [{ key: 'ID', label: 'Name', type: 'string' }, XB, { key: 'IJK', label: 'Cells in x, y, z', type: 'numbers', n: 3 }, { key: 'MPI_PROCESS', label: 'MPI process', type: 'number' }],
    OBST: [{ key: 'ID', label: 'Name', type: 'string' }, XB, { key: 'SURF_ID', label: 'Surface on all faces', type: 'choice', options: SURFS },
      { key: 'SURF_IDS', label: 'Surfaces: top, sides, bottom', type: 'raw' }, { key: 'COLOR', label: 'Colour', type: 'colour' }, { key: 'TRANSPARENCY', label: 'Transparency (0 clear to 1 solid)', type: 'number' },
      { key: 'THICKEN', label: 'At least one cell thick', type: 'bool' }, { key: 'PERMIT_HOLE', label: 'Holes may cut it', type: 'bool', on: true }, { key: 'REMOVABLE', label: 'Can be removed', type: 'bool', on: true },
      { key: 'DEVC_ID', label: 'Created or removed by device', type: 'choice', options: () => ids('DEVC') }, { key: 'CTRL_ID', label: 'Created or removed by control', type: 'choice', options: () => ids('CTRL') }],
    HOLE: [{ key: 'ID', label: 'Name', type: 'string' }, XB, { key: 'DEVC_ID', label: 'Opened by device', type: 'choice', options: () => ids('DEVC') },
      { key: 'CTRL_ID', label: 'Opened by control', type: 'choice', options: () => ids('CTRL') }, { key: 'COLOR', label: 'Colour while closed', type: 'colour' }],
    VENT: [{ key: 'ID', label: 'Name', type: 'string' }, XB, { key: 'MB', label: 'Whole mesh boundary', type: 'choice', options: () => ['XMIN', 'XMAX', 'YMIN', 'YMAX', 'ZMIN', 'ZMAX'] },
      { key: 'SURF_ID', label: 'Surface', type: 'choice', options: SURFS }, { key: 'IOR', label: 'Facing direction (±1 x, ±2 y, ±3 z)', type: 'number' },
      { key: 'XYZ', label: 'Centre of a round vent', type: 'numbers', n: 3 }, { key: 'RADIUS', label: 'Radius of a round vent', unit: 'm', type: 'number' },
      { key: 'COLOR', label: 'Colour', type: 'colour' }, { key: 'DEVC_ID', label: 'Switched by device', type: 'choice', options: () => ids('DEVC') },
      { key: 'CTRL_ID', label: 'Switched by control', type: 'choice', options: () => ids('CTRL') }],
    SURF: [{ key: 'ID', label: 'Name', type: 'string' }, { key: 'COLOR', label: 'Colour', type: 'colour' }, { key: 'TRANSPARENCY', label: 'Transparency (0 clear to 1 solid)', type: 'number', rare: true },
      { key: 'MATL_ID', type: 'layers' }, { key: 'BACKING', label: 'What lies behind the last layer', type: 'choice', options: () => ['VOID', 'INSULATED', 'EXPOSED'] },
      { key: 'HRRPUA', label: 'Heat release rate per area', unit: 'kW/m²', type: 'number' }, { key: 'MLRPUA', label: 'Mass loss rate per area', unit: 'kg/(m²·s)', type: 'number' },
      { key: 'TAU_Q', label: 'Ramp-up time (negative: t²)', unit: 's', type: 'number' }, { key: 'RAMP_Q', label: 'Heat release ramp', type: 'choice', options: () => ids('RAMP') },
      { key: 'IGNITION_TEMPERATURE', label: 'Ignition temperature', unit: '°C', type: 'number' }, { key: 'BURN_AWAY', label: 'Burns away', type: 'bool' },
      { key: 'VEL', label: 'Normal velocity (negative: into the domain)', unit: 'm/s', type: 'number' }, { key: 'VOLUME_FLOW', label: 'Volume flow (negative: into the domain)', unit: 'm³/s', type: 'number' },
      { key: 'MASS_FLUX_TOTAL', label: 'Mass flux (negative: into the domain)', unit: 'kg/(m²·s)', type: 'number' }, { key: 'TMP_FRONT', label: 'Surface temperature', unit: '°C', type: 'number' },
      { key: 'EMISSIVITY', label: 'Emissivity', type: 'number' },
      { key: 'ADIABATIC', label: 'Adiabatic', type: 'bool' }, { key: 'EXTERNAL_FLUX', label: 'External heat flux', unit: 'kW/m²', type: 'number' }],
    MATL: [{ key: 'ID', label: 'Name', type: 'string' }, { key: 'DENSITY', label: 'Density', unit: 'kg/m³', type: 'number' }, { key: 'CONDUCTIVITY', label: 'Conductivity', unit: 'W/(m·K)', type: 'number' },
      { key: 'SPECIFIC_HEAT', label: 'Specific heat', unit: 'kJ/(kg·K)', type: 'number' }, { key: 'EMISSIVITY', label: 'Emissivity', type: 'number' },
      { key: 'ABSORPTION_COEFFICIENT', label: 'Absorption coefficient', unit: '1/m', type: 'number' }, { key: 'N_REACTIONS', label: 'Number of reactions', type: 'number' },
      { key: 'REFERENCE_TEMPERATURE', label: 'Reference temperature', unit: '°C', type: 'raw' }, { key: 'HEAT_OF_REACTION', label: 'Heat of reaction', unit: 'kJ/kg', type: 'raw' },
      { key: 'HEAT_OF_COMBUSTION', label: 'Heat of combustion', unit: 'kJ/kg', type: 'raw' }],
    REAC: [{ key: 'ID', label: 'Name', type: 'string' }, { key: 'FUEL', label: 'Fuel', type: 'string' }, { key: 'FORMULA', label: 'Formula', type: 'string' },
      { key: 'C', label: 'Carbon atoms', type: 'number' }, { key: 'H', label: 'Hydrogen atoms', type: 'number' }, { key: 'O', label: 'Oxygen atoms', type: 'number' }, { key: 'N', label: 'Nitrogen atoms', type: 'number' },
      { key: 'SOOT_YIELD', label: 'Soot yield', unit: 'kg/kg', type: 'number' }, { key: 'CO_YIELD', label: 'CO yield', unit: 'kg/kg', type: 'number' },
      { key: 'HEAT_OF_COMBUSTION', label: 'Heat of combustion', unit: 'kJ/kg', type: 'number' }, { key: 'RADIATIVE_FRACTION', label: 'Radiative fraction', type: 'number' }],
    DEVC: [{ key: 'ID', label: 'Name', type: 'string' }, { key: 'XYZ', label: 'Position', type: 'numbers', n: 3 }, XB,
      { key: 'QUANTITY', label: 'Quantity', type: 'choice', options: () => Q_GAS.concat(Q_WALL), free: true }, { key: 'PROP_ID', label: 'Device properties', type: 'choice', options: () => ids('PROP') },
      { key: 'IOR', label: 'Facing direction (±1 x, ±2 y, ±3 z)', type: 'number' }, { key: 'SPEC_ID', label: 'Species', type: 'string' },
      { key: 'SETPOINT', label: 'Changes state at', type: 'number' }, { key: 'INITIAL_STATE', label: 'State at the start is true', type: 'bool' }, { key: 'LATCH', label: 'Changes state only once', type: 'bool' },
      { key: 'SPATIAL_STATISTIC', label: 'Statistic in space', type: 'string' }, { key: 'DEPTH', label: 'Depth into the solid', unit: 'm', type: 'number' }],
    PROP: [{ key: 'ID', label: 'Name', type: 'string' }, { key: 'QUANTITY', label: 'Kind', type: 'string' }, { key: 'RTI', label: 'Response time index', unit: '√(m·s)', type: 'number' },
      { key: 'ACTIVATION_TEMPERATURE', label: 'Activation temperature', unit: '°C', type: 'number' }, { key: 'ACTIVATION_OBSCURATION', label: 'Activation obscuration', unit: '%/m', type: 'number' },
      { key: 'FLOW_RATE', label: 'Flow rate', unit: 'L/min', type: 'number' }, { key: 'PART_ID', label: 'Droplets', type: 'choice', options: () => ids('PART') }],
    CTRL: [{ key: 'ID', label: 'Name', type: 'string' }, { key: 'FUNCTION_TYPE', label: 'Function', type: 'choice', options: () => ['ANY', 'ALL', 'ONLY', 'AT_LEAST', 'TIME_DELAY', 'DEADBAND', 'KILL', 'RESTART', 'CUSTOM'] },
      { key: 'INPUT_ID', label: 'Inputs', type: 'raw' }, { key: 'DELAY', label: 'Delay', unit: 's', type: 'number' }, { key: 'N', label: 'How many inputs', type: 'number' },
      { key: 'INITIAL_STATE', label: 'State at the start is true', type: 'bool' }, { key: 'LATCH', label: 'Changes state only once', type: 'bool' }],
    SLCF: [{ key: 'ID', label: 'Name', type: 'string' }, { key: 'PBX', label: 'Plane x =', unit: 'm', type: 'number' }, { key: 'PBY', label: 'Plane y =', unit: 'm', type: 'number' },
      { key: 'PBZ', label: 'Plane z =', unit: 'm', type: 'number' }, XB, { key: 'QUANTITY', label: 'Quantity', type: 'choice', options: () => Q_GAS, free: true },
      { key: 'VECTOR', label: 'With velocity vectors', type: 'bool' }, { key: 'CELL_CENTERED', label: 'Cell-centred values', type: 'bool' }, { key: 'SPEC_ID', label: 'Species', type: 'string' }],
    BNDF: [{ key: 'QUANTITY', label: 'Quantity', type: 'choice', options: () => Q_WALL, free: true }, { key: 'CELL_CENTERED', label: 'Cell-centred values', type: 'bool' }],
    GEOM: [{ key: 'ID', label: 'Name', type: 'string' }, { key: 'SURF_ID', label: 'Surface on all faces', type: 'choice', options: SURFS },
      { key: 'SURF_IDS', label: 'Surfaces: top, sides, bottom', type: 'raw', rare: true }, { key: 'COLOR', label: 'Colour', type: 'colour' },
      { key: 'SPHERE_ORIGIN', label: 'Centre of the sphere', unit: 'm', type: 'numbers', n: 3, rare: true }, { key: 'SPHERE_RADIUS', label: 'Radius of the sphere', unit: 'm', type: 'number', rare: true },
      { key: 'N_LEVELS', label: 'Refinement of the sphere (0: 20 faces, each level four times as many)', type: 'number', rare: true },
      { key: 'N_LAT', label: 'Divisions in latitude', type: 'number', rare: true }, { key: 'N_LONG', label: 'Divisions in longitude', type: 'number', rare: true },
      { key: 'CYLINDER_ORIGIN', label: 'Centre of the cylinder', unit: 'm', type: 'numbers', n: 3, rare: true }, { key: 'CYLINDER_AXIS', label: 'Direction of its axis', type: 'numbers', n: 3, rare: true },
      { key: 'CYLINDER_LENGTH', label: 'Length', unit: 'm', type: 'number', rare: true }, { key: 'CYLINDER_RADIUS', label: 'Radius', unit: 'm', type: 'number', rare: true },
      { key: 'CYLINDER_NSEG_THETA', label: 'Segments around', type: 'number', rare: true }, { key: 'CYLINDER_NSEG_AXIS', label: 'Segments along the axis', type: 'number', rare: true },
      { ...XB, rare: true }, { key: 'IJK', label: 'Parts of the block in x, y, z', type: 'numbers', n: 3, rare: true },
      { key: 'EXTRUDE', label: 'Extrusion of the outline', unit: 'm', type: 'number', rare: true },
      { key: 'MOVE_ID', label: 'Turned, shifted or scaled by', type: 'choice', options: () => ids('MOVE') }, { key: 'TRANSPARENCY', label: 'Transparency (0 clear to 1 solid)', type: 'number', rare: true }],
    MOVE: [{ key: 'ID', label: 'Name', type: 'string' }, { key: 'X0', label: 'Turning point x', unit: 'm', type: 'number' }, { key: 'Y0', label: 'Turning point y', unit: 'm', type: 'number' },
      { key: 'Z0', label: 'Turning point z', unit: 'm', type: 'number' }, { key: 'AXIS', label: 'Axis to turn about', type: 'numbers', n: 3 },
      { key: 'ROTATION_ANGLE', label: 'Angle', unit: '°', type: 'number' }, { key: 'DX', label: 'Shift along x', unit: 'm', type: 'number' }, { key: 'DY', label: 'Shift along y', unit: 'm', type: 'number' },
      { key: 'DZ', label: 'Shift along z', unit: 'm', type: 'number' }, { key: 'SCALE', label: 'Scale in all directions', type: 'number' },
      { key: 'SCALEX', label: 'Scale along x', type: 'number', rare: true }, { key: 'SCALEY', label: 'Scale along y', type: 'number', rare: true }, { key: 'SCALEZ', label: 'Scale along z', type: 'number', rare: true }],
    ZONE: [{ key: 'ID', label: 'Name', type: 'string' }, XB, { key: 'LEAK_AREA', label: 'Leak areas', unit: 'm²', type: 'raw' }],
    INIT: [{ key: 'ID', label: 'Name', type: 'string' }, XB, { key: 'TEMPERATURE', label: 'Temperature', unit: '°C', type: 'number' }],
    RAMP: [{ key: 'ID', label: 'Name', type: 'string' }, { key: 'T', label: 'Time or temperature', type: 'number' }, { key: 'F', label: 'Value', type: 'number' }]
  };
  const AXES = ['x min', 'x max', 'y min', 'y max', 'z min', 'z max'];

  function field(r, f, raw) {
    const row = el('label', 'mo-field'), set = v => setText(D.setParam(text, recs[r.index], f.key, v));
    row.append(el('span', 'mo-label', f.label + (f.unit ? ` (${f.unit})` : '')));
    const input = (value, cls) => { const i = el('input', 'form-control form-control-sm ' + (cls || '')); i.value = value; i.dataset.key = f.key; return i; };
    if (f.type === 'bool') {
      const i = el('input', 'form-check-input');
      // `on` marks parameters that FDS takes as true when they are not written
      i.type = 'checkbox'; i.checked = raw != null ? D.truth(raw) : !!f.on; i.dataset.key = f.key;
      i.onchange = () => set(i.checked === !!f.on ? '' : i.checked ? '.TRUE.' : '.FALSE.');
      row.classList.add('mo-check'); row.prepend(i);
    } else if (f.type === 'box' || f.type === 'numbers') {
      const n = f.type === 'box' ? 6 : f.n, v = D.numbers(raw), grid = el('span', 'mo-grid mo-grid' + (n === 6 ? 2 : 3));
      const cells = [];
      for (let k = 0; k < n; k++) {
        const i = input(v.length === n ? D.fmt(v[k]) : '');
        i.type = 'number'; i.step = 'any'; i.dataset.key = f.key + k;
        if (f.type === 'box') { i.title = AXES[k]; i.placeholder = AXES[k]; }
        i.onchange = () => {
          const now = cells.map(c => c.value.trim());
          if (now.every(x => x === '')) set('');
          else if (now.every(x => x !== '' && !Number.isNaN(+x))) set(now.map(x => D.fmt(+x)).join(','));
        };
        cells.push(i); grid.append(i);
      }
      row.append(grid);
      if (f.type === 'box' && v.length === 6) row.append(el('span', 'mo-hint', `size ${D.fmt(v[1] - v[0])} × ${D.fmt(v[3] - v[2])} × ${D.fmt(v[5] - v[4])} m`));
    } else if (f.type === 'colour') {
      const all = D.params(text, r), rgb = (all.find(p => p.key === 'RGB' && !p.index) || {}).raw, named = raw == null ? '' : D.string(raw);
      const table = typeof FDS_COLORS !== 'undefined' ? FDS_COLORS : {};
      const now = rgb ? D.numbers(rgb).slice(0, 3) : named && typeof resolveFDSNamedColor === 'function' ? resolveFDSNamedColor(named) : null;
      const pick = el('input', 'form-control form-control-sm'), list = el('select', 'form-select form-select-sm'), box = el('span', 'mo-colour');
      pick.type = 'color'; pick.value = now && now.length === 3 ? hex(now) : '#b0b8c6'; pick.dataset.key = 'RGB'; pick.title = 'Any colour: written as RGB';
      pick.onchange = () => setColour(r.index, 'RGB', [1, 3, 5].map(k => parseInt(pick.value.slice(k, k + 2), 16)).join(','));
      list.dataset.key = f.key; list.title = 'A colour name that FDS knows: written as COLOR';
      for (const o of [...new Set(['', named, 'INVISIBLE', ...Object.keys(table).filter(k => !/\d/.test(k))])].filter((o, k) => o || k === 0)) {
        const op = el('option', '', o || (rgb ? 'own colour (RGB ' + D.numbers(rgb).slice(0, 3).join(', ') + ')' : 'not set')); op.value = o; list.append(op);
      }
      list.value = named;
      list.onchange = () => { if (list.value) setColour(r.index, 'COLOR', D.quoted(list.value)); else { const first = D.setParam(text, recs[r.index], 'RGB', ''); setText(D.setParam(first, D.scan(first)[r.index], 'COLOR', '')); } };
      box.append(pick, list);
      row.append(box);
      if (!rgb && !named) row.append(el('span', 'mo-hint', r.group === 'SURF' ? 'Not set: FDS shows the surface in its default colour.' : 'Not set: the object takes the colour of its surface.'));
    } else if (f.type === 'choice') {
      const now = raw == null ? '' : D.string(raw), options = [...new Set(['', ...f.options(), now])], s = el('select', 'form-select form-select-sm');
      s.dataset.key = f.key;
      for (const o of options) { const op = el('option', '', o || '—'); op.value = o; s.append(op); }
      s.value = now;
      s.onchange = () => set(s.value ? D.quoted(s.value) : '');
      row.append(s);
    } else {
      const i = input(raw == null ? '' : f.type === 'string' ? D.string(raw) : raw);
      if (f.type === 'number') { i.type = 'number'; i.step = 'any'; i.value = raw == null ? '' : D.fmt(D.numbers(raw)[0]); }
      i.onchange = () => { const v = i.value.trim(); set(!v ? '' : f.type === 'string' ? D.quoted(v) : f.type === 'number' ? D.fmt(+v) : v); };
      row.append(i);
    }
    return row;
  }

  function props() {
    const box = $('moProps'), r = recs[sel];
    box.replaceChildren();
    $('moPropsHead').textContent = r ? `${r.group}${idOf(r) ? ' · ' + idOf(r) : ''} · line ${r.line}` : 'Nothing selected';
    if (!r) {
      box.append(el('p', 'mo-hint', 'Choose an object in the tree or click one in the 3-D view. Its parameters appear here; each change is written into the record view below.'));
      return;
    }
    if (r.disabled) box.append(el('p', 'mo-note', 'This record is switched off: FDS reads it as a comment.'));
    if (r.open) box.append(el('p', 'mo-note mo-error', 'This record has no closing slash.'));
    const tools = el('div', 'mo-tools');
    tools.append(
      button('Copy', () => copy(r)), button(r.disabled ? 'Switch on' : 'Switch off', () => setText(D.enable(text, r, r.disabled))),
      button('Delete', () => { setText(D.remove(text, r), { select: -1 }); }, 'btn-outline-danger'));
    if (boxOf(r) && !D.get(text, r, 'MB')) tools.append(button('Move…', () => moveDialog(r)), button('Mirror…', () => mirrorDialog(r)), button('Turn 90°', () => {
      const b = boxOf(recs[sel]); setText(D.turn(text, recs[sel], (b[0] + b[1]) / 2, (b[2] + b[3]) / 2));
    }));
    tools.append(button('Explain', () => askAbout(r)));
    if (r.group === 'DEVC' && window.FdsResults && window.FdsResults.has(idOf(r))) tools.append(button('Plot the result', () => window.FdsResults.plot(idOf(r)), 'btn-outline-danger'));
    box.append(tools);
    const all = D.params(text, r), have = new Map(all.filter(p => !p.index).map(p => [p.key, p.raw])), form = FORMS[r.group] || [], known = new Set(form.map(f => f.key));
    const usual = form.filter(f => have.has(f.key) || !f.rare);
    const layered = r.group === 'SURF', inLayers = p => layered && ['MATL_ID', 'THICKNESS'].includes(p.key);
    const rest = all.filter(p => (p.index || !known.has(p.key)) && !(p.key === 'RGB' && !p.index && known.has('COLOR')) && !inLayers(p));
    for (const f of usual) {
      if (f.type === 'layers') box.append(layers(r, all)); else box.append(field(r, f, have.has(f.key) ? have.get(f.key) : null));
    }
    if (rest.length) box.append(el('div', 'mo-sub', 'Other parameters'));
    for (const p of rest) {
      const row = el('label', 'mo-field'), i = el('input', 'form-control form-control-sm');
      row.append(el('span', 'mo-label mo-code', p.key + p.index));
      i.value = p.raw; i.dataset.key = p.key + p.index;
      i.disabled = !!p.index;
      i.onchange = () => setText(D.setParam(text, recs[r.index], p.key, i.value));
      row.append(i); box.append(row);
    }
    const more = el('div', 'mo-add'), k = el('input', 'form-control form-control-sm'), v = el('input', 'form-control form-control-sm');
    k.placeholder = 'PARAMETER'; v.placeholder = 'value'; k.setAttribute('aria-label', 'New parameter'); v.setAttribute('aria-label', 'Its value');
    const addIt = () => { const key = k.value.trim().toUpperCase(); if (/^[A-Z_][A-Z0-9_]*$/.test(key) && v.value.trim()) setText(D.setParam(text, recs[r.index], key, v.value)); };
    v.onchange = addIt;
    more.append(k, v, button('Add', addIt));
    box.append(el('div', 'mo-sub', 'Add a parameter'), more);
  }

  // ── the layers of a surface, from the gas inwards, each with its material ──
  function readLayers(all) {
    const of = k => all.filter(p => p.key === k), plain = k => of(k).find(p => !p.index);
    const indexed = [...of('MATL_ID'), ...of('THICKNESS'), ...of('MATL_MASS_FRACTION')].filter(p => p.index);
    if (!indexed.length) {
      const m = plain('MATL_ID') ? D.strings(plain('MATL_ID').raw) : [], th = plain('THICKNESS') ? D.numbers(plain('THICKNESS').raw) : [];
      return { simple: true, layers: Array.from({ length: Math.max(m.length, th.length) }, (_, k) => ({ parts: m[k] ? [{ id: m[k], share: 1 }] : [], thickness: th[k] })) };
    }
    // MATL_ID(layer, component), THICKNESS(layer) and MATL_MASS_FRACTION(layer, component): shown, and edited as text
    const out = [], at = n => (out[n - 1] = out[n - 1] || { parts: [], thickness: undefined });
    for (const p of indexed) {
      // an index is a number or a range a:b; the values then follow in the order of the range
      const dims = p.index.replace(/[()\s]/g, '').split(',').map(d => /^(\d+)(?::(\d+))?$/.exec(d));
      if (dims.some(d => !d) || dims.length > 2 || dims.filter(d => d[2]).length > 1 || (p.key === 'THICKNESS' && dims.length > 1)) return { simple: false, layers: null };
      const values = p.key === 'MATL_ID' ? D.strings(p.raw) : D.numbers(p.raw), ranged = dims.findIndex(d => d[2]);
      values.forEach((v, n) => {
        if (ranged < 0 && n > 0) return;
        const at2 = dims.map((d, k) => +d[1] + (k === ranged ? n : 0));
        if (ranged >= 0 && at2[ranged] > +dims[ranged][2]) return;
        const layer = at(at2[0]), c = (at2[1] || 1) - 1;
        if (p.key === 'THICKNESS') layer.thickness = v;
        else { layer.parts[c] = layer.parts[c] || { id: '', share: 1 }; if (p.key === 'MATL_ID') layer.parts[c].id = v; else layer.parts[c].share = v; }
      });
    }
    if (plain('THICKNESS')) D.numbers(plain('THICKNESS').raw).forEach((v, k) => { at(k + 1).thickness = v; });
    return { simple: false, layers: Array.from(out, x => x || { parts: [], thickness: undefined }).map(x => ({ ...x, parts: Array.from(x.parts, q => q || { id: '?', share: 0 }) })) };
  }
  function material(id) {
    const m = recs.find(x => x.group === 'MATL' && !x.disabled && idOf(x).toUpperCase() === String(id).toUpperCase());
    if (!m) return null;
    const one = (k, unit) => { const raw = D.get(text, m, k), ramp = D.get(text, m, k + '_RAMP'); return ramp ? `${k.toLowerCase().replace('_', ' ')} by ramp ${D.string(ramp)}` : raw ? `${D.fmt(D.numbers(raw)[0])} ${unit}` : null; };
    return { rec: m, k: one('CONDUCTIVITY', 'W/(m·K)'), rho: one('DENSITY', 'kg/m³'), c: one('SPECIFIC_HEAT', 'kJ/(kg·K)'), burns: !!(D.get(text, m, 'N_REACTIONS') || D.get(text, m, 'HEAT_OF_REACTION')) };
  }
  function layers(r, all) {
    const box = el('div', 'mo-layers'), got = readLayers(all), names = ids('MATL');
    box.append(el('div', 'mo-sub', 'Layers'));
    if (!got.layers) { box.append(el('p', 'mo-hint', 'The layers of this surface are written in a form that is not shown here; edit them in the record view.')); return box; }
    const list = got.layers, total = list.reduce((s, x) => s + (x.thickness || 0), 0);
    if (list.length) {
      const strip = el('div', 'mo-strip'), tint = id => PALETTE[Math.max(0, names.map(n => n.toUpperCase()).indexOf(String(id).toUpperCase())) % PALETTE.length];
      list.forEach((x, k) => {
        const part = el('div', '', (x.parts[0] && x.parts[0].id) || '?');
        part.style.flex = `${Math.max(2.5, total ? 100 * (x.thickness || 0) / total : 1)} 1 0`; part.style.background = hex(tint(x.parts[0] ? x.parts[0].id : ''));
        part.title = `Layer ${k + 1}: ${x.parts.map(q => q.id).join(' + ') || 'no material'}, ${x.thickness != null ? D.fmt(x.thickness * 1000) + ' mm' : 'no thickness'}`;
        strip.append(part);
      });
      const backing = D.get(text, r, 'BACKING'), behind = backing ? D.string(backing).toUpperCase() : 'EXPOSED';
      box.append(strip, el('div', 'mo-sides', [el('span', '', '← gas side (layer 1)'), el('span', '', `total ${D.fmt(+(total * 1000).toFixed(3))} mm`),
        el('span', '', { VOID: 'air gap behind →', INSULATED: 'insulated behind →', EXPOSED: 'other side of the wall →' }[behind] || behind + ' →')]));
    } else box.append(el('p', 'mo-hint', 'No layers: FDS takes the surface as inert, at a fixed temperature. Add a layer to let it heat up.'));
    // one material per layer can be written plainly, MATL_ID='A','B' with THICKNESS=a,b, whatever form the file used
    const editable = !all.some(p => p.key === 'MATL_MASS_FRACTION') && list.every(x => x.parts.length <= 1) && (got.simple || (list.length > 0 && list.every(x => x.parts.length === 1 && x.parts[0].share === 1 && x.parts[0].id !== '?')));
    const write = next => {
      let from = text;
      for (const p of D.params(text, recs[r.index]).filter(q => q.index && ['MATL_ID', 'THICKNESS'].includes(q.key)).sort((x, y) => y.ka - x.ka)) {
        const last = p.next >= recs[r.index].bodyEnd;          // nothing follows it: the comma before it goes too
        from = (last ? from.slice(0, p.ka).replace(/[,\s]+$/, ' ') : from.slice(0, p.ka)) + from.slice(p.next);
      }
      const now = () => D.scan(from)[r.index];
      from = D.setParam(from, now(), 'MATL_ID', next.map(x => D.quoted(x.parts[0].id)).join(','));
      setText(D.setParam(from, now(), 'THICKNESS', next.map(x => D.fmt(x.thickness)).join(',')));
    };
    const whole = list.every(x => x.parts.length === 1 && x.parts[0].id && x.thickness > 0);
    list.forEach((x, k) => {
      const card = el('div', 'mo-layer'), top = el('div', 'mo-layer-top');
      top.append(el('span', 'mo-hint', String(k + 1)));
      if (editable) {
        const s = el('select', 'form-select form-select-sm'), th = el('input', 'form-control form-control-sm'), now = x.parts[0] ? x.parts[0].id : '';
        for (const o of [...new Set([now, ...names])].filter(Boolean)) { const op = el('option', '', o); op.value = o; s.append(op); }
        s.value = now; s.dataset.key = 'layer-material-' + k; s.setAttribute('aria-label', `Material of layer ${k + 1}`);
        th.type = 'number'; th.step = 'any'; th.min = '0'; th.value = x.thickness != null ? D.fmt(x.thickness) : ''; th.title = 'Thickness in m'; th.dataset.key = 'layer-thickness-' + k;
        th.setAttribute('aria-label', `Thickness of layer ${k + 1} in m`);
        const change = () => {
          if (!s.value || !(+th.value > 0)) return;
          write(list.map((y, n) => n === k ? { parts: [{ id: s.value, share: 1 }], thickness: +th.value } : y).filter(y => y.parts.length && y.thickness > 0));
        };
        s.onchange = change; th.onchange = change;
        const tools = el('span', 'btn-group btn-group-sm');
        const swap = d => () => { const n = list.slice(); [n[k], n[k + d]] = [n[k + d], n[k]]; write(n); };
        const up = button('↑', swap(-1)), down = button('↓', swap(1)), out = button('✕', () => write(list.filter((_, n) => n !== k)), 'btn-outline-danger');
        up.title = 'Towards the gas side'; down.title = 'Away from the gas side'; out.title = 'Remove this layer';
        up.disabled = k === 0 || !whole; down.disabled = k === list.length - 1 || !whole; out.disabled = !whole && list.length > 1 && !(x.parts.length && x.thickness > 0);
        tools.append(up, down, out);
        top.append(s, th, tools);
      } else {
        top.append(el('span', '', x.parts.map(q => `${q.id}${x.parts.length > 1 ? ' ' + D.fmt(q.share * 100) + ' %' : ''}`).join(' + ') || 'no material'),
          el('span', '', x.thickness != null ? D.fmt(x.thickness) + ' m' : '—'), el('span'));
      }
      card.append(top);
      for (const q of x.parts) {
        const m = material(q.id), go = el('a', '', q.id);
        if (!m) { card.append(el('p', 'mo-error', `No &MATL is called ${q.id}.`)); continue; }
        go.href = '#'; go.title = 'Show this material'; go.onclick = e => { e.preventDefault(); select(m.rec.index, true); };
        card.append(el('p', '', [go, ': ', [m.k && 'k ' + m.k, m.rho && 'ρ ' + m.rho, m.c && 'c ' + m.c].filter(Boolean).join(' · ') || 'no thermal properties given', m.burns ? ' · reacts' : '']));
      }
      box.append(card);
    });
    if (editable || !list.length) {
      const more = button('Add a layer', () => write([...list.filter(y => y.parts.length && y.thickness > 0), { parts: [{ id: names[0], share: 1 }], thickness: 0.01 }]));
      more.disabled = !names.length || (list.length > 0 && !whole);
      box.append(more);
      if (!names.length) box.append(el('span', 'mo-hint', ' Add a material first (New ▸ Material).'));
      else if (list.length && !whole) box.append(el('span', 'mo-hint', ' Give every layer a material and a thickness first.'));
    } else box.append(el('p', 'mo-hint', 'Layers that mix several materials are shown here and edited in the record view.'));
    return box;
  }

  function copy(r) {
    let line = text.slice(r.start, r.end);
    const one = D.scan(line)[0];
    if (D.get(line, one, 'ID')) line = D.setParam(line, one, 'ID', D.quoted(D.freeName(text, D.string(D.get(line, one, 'ID')))));
    const b = boxOf(r), put = D.insert(text, line, r);
    let next = put.text;
    const made = D.scan(next).find(x => x.start === put.start);
    // the copy stands beside the original, so that both can be seen
    if (b && ['OBST', 'HOLE', 'VENT', 'DEVC', 'INIT'].includes(r.group)) next = D.move(next, made, [Math.max(b[1] - b[0], 0.2), 0, 0]);
    setText(next, { select: made.index });
  }

  // ── dialogs ──
  let dialog = null;
  function ask(title, fields, build, done) {
    const body = $('moDialogBody'), values = () => Object.fromEntries(fields.map(f => [f.key, f.input.type === 'checkbox' ? f.input.checked : f.input.value.trim()]));
    $('moDialogTitle').textContent = title;
    body.replaceChildren();
    for (const f of fields) {
      const row = el('label', 'mo-field' + (f.type === 'bool' ? ' mo-check' : ''));
      if (f.options) { f.input = el('select', 'form-select form-select-sm'); for (const o of f.options) { const pair = Array.isArray(o) ? o : [o, o], op = el('option', '', pair[1]); op.value = pair[0]; f.input.append(op); } }
      else { f.input = el('input', f.type === 'bool' ? 'form-check-input' : 'form-control form-control-sm'); f.input.type = f.type === 'bool' ? 'checkbox' : f.type || 'number'; if (f.input.type === 'number') f.input.step = 'any'; }
      if (f.type === 'bool') f.input.checked = !!f.value; else if (f.value != null) f.input.value = f.value;
      f.input.dataset.key = f.key;
      row.append(el('span', 'mo-label', f.label));
      f.type === 'bool' ? row.prepend(f.input) : row.append(f.input);
      if (f.when) row.dataset.when = '1';
      f.row = row;
      body.append(row);
    }
    const show = () => {
      const v = values();
      for (const f of fields) if (f.when) f.row.classList.toggle('d-none', !f.when(v));
      let out;
      try { out = build(v); } catch (e) { out = { error: e.message }; }
      $('moDialogPreview').textContent = out.error || out.note || (out.records || []).join('\n');
      $('moDialogPreview').classList.toggle('mo-error', !!out.error);
      return out;
    };
    body.oninput = show; body.onchange = show;
    dialog = { show, done };
    show();
    bootstrap.Modal.getOrCreateInstance($('moDialog')).show();
  }
  $('moDialogForm').addEventListener('submit', e => {
    e.preventDefault();
    if (!dialog) return;
    const out = dialog.show();
    if (out.error) return;
    bootstrap.Modal.getOrCreateInstance($('moDialog')).hide();
    if (dialog.done) { dialog.done(out); return; }
    let next = out.text != null ? out.text : text, first = -1;
    for (const line of out.records || []) { const put = D.insert(next, line); next = put.text; if (first < 0) first = put.start; }
    if (out.after) next = out.after(next);
    const made = D.scan(next).find(x => x.start === first);
    setText(next, { select: made ? made.index : sel });
  });
  const num = (v, what) => { if (v === '' || Number.isNaN(+v)) throw new Error(what + ' is missing.'); return +v; };

  function domain() {
    const all = meshes();
    if (!all.length) return [0, 4, 0, 4, 0, 2.4];
    return [0, 1, 2].flatMap(a => [Math.min(...all.map(m => m.xb[2 * a])), Math.max(...all.map(m => m.xb[2 * a + 1]))]);
  }
  /* A place on the cell faces of the first mesh, so that new objects need no snapping by FDS. */
  function onGrid(x, axis) {
    const m = meshes()[0];
    return m ? D.fmt(m.xb[2 * axis] + Math.round((x - m.xb[2 * axis]) / m.size[axis]) * m.size[axis]) : D.fmt(x);
  }
  function openVents(v) {
    const all = meshes(), dom = domain(), faces = ['XMIN', 'XMAX', 'YMIN', 'YMAX', 'ZMIN', 'ZMAX'].filter(f => v[f]);
    if (all.length <= 1) return faces.map(f => `&VENT MB='${f}', SURF_ID='OPEN' /`);
    // with several meshes MB can be taken for more than one of them, so the outer faces are written out
    const out = [];
    for (const m of all) for (const f of faces) {
      const k = ['XMIN', 'XMAX', 'YMIN', 'YMAX', 'ZMIN', 'ZMAX'].indexOf(f);
      if (Math.abs(m.xb[k] - dom[k]) > 1e-6) continue;
      const xb = m.xb.slice(); xb[k ^ 1] = xb[k];
      out.push(`&VENT XB=${D.list(xb)}, SURF_ID='OPEN' /`);
    }
    return out;
  }
  const FACES = [['XMIN', 'x min'], ['XMAX', 'x max'], ['YMIN', 'y min'], ['YMAX', 'y max'], ['ZMAX', 'top'], ['ZMIN', 'bottom']];

  const NEW = {
    mesh() {
      const d = meshes().length ? domain() : [0, 4, 0, 4, 0, 2.4], first = !meshes().length;
      const f = AXES.map((a, k) => ({ key: 'b' + k, label: a + ' (m)', value: first ? d[k] : (k === 0 ? d[1] : k === 1 ? d[1] + (d[1] - d[0]) : d[k]) }));
      ask('New mesh', [...f, { key: 'dx', label: 'Cell size (m)', value: 0.1 }, { key: 'open', label: 'Open the outer boundaries (sides and top)', type: 'bool', value: first }], v => {
        const xb = f.map(x => num(v[x.key], x.label)), dx = num(v.dx, 'The cell size');
        if (dx <= 0 || [0, 1, 2].some(a => xb[2 * a + 1] <= xb[2 * a])) throw new Error('Each maximum must be larger than its minimum, and the cell size positive.');
        const ijk = [0, 1, 2].map(a => D.nearGood(Math.max(1, Math.round((xb[2 * a + 1] - xb[2 * a]) / dx))));
        const cells = ijk[0] * ijk[1] * ijk[2];
        if (cells > 5e7) throw new Error(`${cells.toLocaleString('en-GB')} cells: choose a larger cell size.`);
        const records = [`&MESH ID='${D.freeName(text, 'Mesh')}', IJK=${ijk.join(',')}, XB=${D.list(xb)} /`];
        if (v.open) for (const face of ['XMIN', 'XMAX', 'YMIN', 'YMAX', 'ZMAX']) records.push(`&VENT MB='${face}', SURF_ID='OPEN' /`);
        return { records, cells };
      });
    },
    /* Finer cells in a box, the mesh around it cut into coarse parts that meet the fine one on whole cell faces. */
    refine(pre) {
      const burns = r => { const s = recs.find(x => x.group === 'SURF' && !x.disabled && idOf(x) === D.string(D.get(text, r, 'SURF_ID') || '')); return !!s && !!(D.get(text, s, 'HRRPUA') || D.get(text, s, 'MLRPUA')); };
      const fire = recs.find(r => ['VENT', 'OBST'].includes(r.group) && !r.disabled && boxOf(r) && burns(r)), d = domain(), f = fire && boxOf(fire);
      const start = f ? [f[0] - 0.5, f[1] + 0.5, f[2] - 0.5, f[3] + 0.5, f[4], d[5]] : [(d[0] + d[1]) / 2 - 1, (d[0] + d[1]) / 2 + 1, (d[2] + d[3]) / 2 - 1, (d[2] + d[3]) / 2 + 1, d[4], d[5]];
      // what the fine cells are for: the fire, the selected object, or everything that carries one layered surface (a composite panel, a lining)
      const named = r => ['SURF_ID', 'SURF_IDS', 'SURF_ID6'].flatMap(k => D.strings(D.get(text, r, k) || ''));
      const around = new Map(), union = list => list.length ? [0, 1, 2].flatMap(a => [Math.min(...list.map(b => b[2 * a])), Math.max(...list.map(b => b[2 * a + 1]))]) : null;
      if (f) around.set('fire', ['the fire: ' + label(fire), null]);
      const chosen = recs[sel];
      if (chosen && ['OBST', 'VENT', 'HOLE'].includes(chosen.group) && !chosen.disabled && boxOf(chosen)) around.set('sel', ['the selected object: ' + label(chosen), boxOf(chosen)]);
      for (const s of recs.filter(r => r.group === 'SURF' && !r.disabled && D.params(text, r).some(q => q.key === 'MATL_ID'))) {
        const on = recs.filter(r => r.group === 'OBST' && !r.disabled && boxOf(r) && named(r).includes(idOf(s))).map(boxOf);
        if (on.length) around.set('surf:' + idOf(s), [`everything with the surface ${idOf(s)} (${on.length} obstruction${on.length === 1 ? '' : 's'})`, union(on)]);
      }
      around.set('box', ['the box given below', null]);
      const first = pre && around.has(pre.around) ? pre.around : around.has('sel') ? 'sel' : f ? 'fire' : 'box', boxed = v => v.around === 'box' || v.around === 'fire';
      ask('Refined mesh region', [{ key: 'around', label: 'Finer cells around', value: first, options: [...around].map(([k, x]) => [k, x[0]]) },
        { key: 'margin', label: 'Margin around it (m)', value: 0.3, when: v => !boxed(v) },
        ...AXES.map((a, k) => ({ key: 'b' + k, label: a + ' (m)', value: D.fmt(Math.max(d[k - k % 2], Math.min(d[k - k % 2 + 1], start[k]))), when: boxed })),
        { key: 'ratio', label: 'Cells in the region', options: [['2', 'half the size (2 fine cells per coarse cell)'], ['3', 'a third of the size'], ['4', 'a quarter of the size']] }], v => {
        const target = boxed(v) ? null : around.get(v.around)[1], margin = target ? num(v.margin, 'The margin') : 0, ratio = +v.ratio;
        if (margin < 0) throw new Error('The margin cannot be negative.');
        // around an object the region is its box and the margin, kept inside the domain
        const want = target ? target.map((x, k) => k % 2 ? Math.min(d[k], x + margin) : Math.max(d[k], x - margin)) : AXES.map((a, k) => num(v['b' + k], a));
        if ([0, 1, 2].some(a => want[2 * a + 1] <= want[2 * a])) throw new Error('Each maximum must be larger than its minimum.');
        if (recs.some(r => /^TRN[XYZ]$/.test(r.group) && !r.disabled)) throw new Error('The model has stretched meshes (TRNX, TRNY or TRNZ); refine those in the record view.');
        const mid = [0, 1, 2].map(a => (want[2 * a] + want[2 * a + 1]) / 2), inside = (m, p) => [0, 1, 2].every(a => p[a] >= m.xb[2 * a] - 1e-9 && p[a] <= m.xb[2 * a + 1] + 1e-9);
        const m = meshes().find(x => inside(x, mid));
        if (!m) throw new Error('The middle of the region lies in no mesh.');
        if (!inside(m, [want[0], want[2], want[4]]) || !inside(m, [want[1], want[3], want[5]])) throw new Error(`The region reaches beyond ${m.id || 'its mesh'}; keep it inside one mesh, or refine the meshes one after the other.`);
        if (D.get(text, m.rec, 'MULT_ID')) throw new Error('This mesh is multiplied with MULT; refine it in the record view.');
        // the region grows to the nearest faces of the coarse cells
        const at = [0, 1, 2].map(a => { const lo = Math.max(0, Math.min(m.ijk[a] - 1, Math.round((want[2 * a] - m.xb[2 * a]) / m.size[a]))); return [lo, Math.max(lo + 1, Math.min(m.ijk[a], Math.round((want[2 * a + 1] - m.xb[2 * a]) / m.size[a])))]; });
        const whole = [0, 1, 2].map(a => [0, m.ijk[a]]), base = m.id || 'Mesh', raw = text.slice(m.rec.start, m.rec.end);
        const parts = [[base + ' fine', at, ratio], [base + ' x below', [[0, at[0][0]], whole[1], whole[2]], 1], [base + ' x above', [[at[0][1], m.ijk[0]], whole[1], whole[2]], 1],
          [base + ' y below', [at[0], [0, at[1][0]], whole[2]], 1], [base + ' y above', [at[0], [at[1][1], m.ijk[1]], whole[2]], 1],
          [base + ' z below', [at[0], at[1], [0, at[2][0]]], 1], [base + ' z above', [at[0], at[1], [at[2][1], m.ijk[2]]], 1]].filter(p => p[1].every(q => q[1] > q[0]));
        let cells = 0;
        const lines = parts.map(([id, range, times]) => {       // the fine mesh first: FDS wants meshes from finest to coarsest
          const xb = range.flatMap((q, a) => [m.xb[2 * a] + q[0] * m.size[a], m.xb[2 * a] + q[1] * m.size[a]]), ijk = range.map(q => (q[1] - q[0]) * times);
          cells += ijk[0] * ijk[1] * ijk[2];
          let part = raw;
          for (const [k, val] of [['XB', D.list(xb)], ['IJK', ijk.join(',')], ['ID', D.quoted(id)], ['MPI_PROCESS', '']]) part = D.setParam(part, D.scan(part)[0], k, val);
          return part;
        });
        if (cells > 5e7) throw new Error(`${cells.toLocaleString('en-GB')} cells: choose a smaller region or a smaller ratio.`);
        const fine = parts[0][1].map((q, a) => (q[1] - q[0]) * ratio), odd = fine.filter(n => !D.goodCount(n));
        let next = text.slice(0, m.rec.start) + lines.join('\n') + text.slice(m.rec.end);
        const numbered = meshes().some(x => D.get(text, x.rec, 'MPI_PROCESS'));
        if (numbered) for (let k = D.scan(next).length - 1; k >= 0; k--) { const r = D.scan(next)[k]; if (r.group === 'MESH' && !r.disabled) next = D.setParam(next, r, 'MPI_PROCESS', ''); }
        return { text: next,
          note: (numbered ? 'MPI_PROCESS is taken off all meshes, because the numbers no longer fit; Run proposes new ones. ' : '') + `${m.id || 'The mesh'} becomes ${lines.length} meshes: ${D.fmt(m.size[0] / ratio)} m cells in ${D.list(parts[0][1].flatMap((q, a) => [m.xb[2 * a] + q[0] * m.size[a], m.xb[2 * a] + q[1] * m.size[a]]))}, `
            + `${D.fmt(m.size[0])} m around it. ${m.cells.toLocaleString('en-GB')} cells become ${cells.toLocaleString('en-GB')}.`
            + (odd.length ? ` The fine mesh has ${odd.join(' and ')} cells in a direction, which the pressure solver likes less than numbers built from 2, 3 and 5.` : '')
            + ' The time step follows the smallest cell, so the run takes longer than the cell count alone suggests.' };
      });
    },
    obst() {
      const d = domain(), cx = (d[0] + d[1]) / 2, cy = (d[2] + d[3]) / 2;
      add(`&OBST ID='${D.freeName(text, 'Block')}', XB=${[onGrid(cx - 0.5, 0), onGrid(cx + 0.5, 0), onGrid(cy - 0.5, 1), onGrid(cy + 0.5, 1), onGrid(d[4], 2), onGrid(d[4] + 1, 2)].join(',')}, SURF_ID='INERT' /`);
    },
    hole() {
      const r = recs[sel], b = r && r.group === 'OBST' ? boxOf(r) : null;
      if (!b) { say('Select the obstruction that the hole should cut, then choose New ▸ Hole again.'); return; }
      // through the thinnest direction of the obstruction, a little beyond both faces
      const thin = [0, 1, 2].reduce((a, c) => b[2 * c + 1] - b[2 * c] < b[2 * a + 1] - b[2 * a] ? c : a, 0), xb = b.slice();
      for (const a of [0, 1, 2]) {
        if (a === thin) { xb[2 * a] -= 0.01; xb[2 * a + 1] += 0.01; }
        else if (a === 2) { xb[5] = Math.min(b[5], b[4] + 2); }
        else { const mid = (b[2 * a] + b[2 * a + 1]) / 2, w = Math.min(0.5, (b[2 * a + 1] - b[2 * a]) / 4); xb[2 * a] = +onGrid(mid - w, a); xb[2 * a + 1] = +onGrid(mid + w, a); }
      }
      add(`&HOLE ID='${D.freeName(text, 'Opening')}', XB=${D.list(xb)} /`);
    },
    sphere() {
      const d = domain(), size = meshes()[0] ? Math.max(...meshes()[0].size) : 0.1;
      ask('New sphere (GEOM)', [{ key: 'x', label: 'Centre x (m)', value: D.fmt((d[0] + d[1]) / 2) }, { key: 'y', label: 'Centre y (m)', value: D.fmt((d[2] + d[3]) / 2) },
        { key: 'z', label: 'Centre z (m)', value: D.fmt((d[4] + d[5]) / 2) }, { key: 'r', label: 'Radius (m)', value: 0.5 },
        { key: 'fine', label: 'Faces', options: [['', 'as fine as the cells (FDS chooses)'], ['1', '80 faces'], ['2', '320 faces'], ['3', '1,280 faces'], ['4', '5,120 faces']] },
        { key: 'surf', label: 'Surface', options: SURFS().filter(s => !/^(OPEN|MIRROR|PERIODIC|HVAC)$/.test(s)) }], v => {
        const r = num(v.r, 'The radius');
        if (r <= 0) throw new Error('The radius must be positive.');
        const note = r < 2 * size ? `\n! The radius is under two cells (${D.fmt(size)} m): the sphere will hardly be round in the flow.` : '';
        return { records: [`&GEOM ID='${D.freeName(text, 'Sphere')}', SURF_ID='${v.surf}', SPHERE_ORIGIN=${D.list([num(v.x, 'x'), num(v.y, 'y'), num(v.z, 'z')])}, SPHERE_RADIUS=${D.fmt(r)}${v.fine ? ', N_LEVELS=' + v.fine : ''} /${note}`] };
      });
    },
    cylinder() {
      const d = domain();
      ask('New cylinder (GEOM)', [{ key: 'x', label: 'Centre x (m)', value: D.fmt((d[0] + d[1]) / 2) }, { key: 'y', label: 'Centre y (m)', value: D.fmt((d[2] + d[3]) / 2) },
        { key: 'z', label: 'Centre z (m)', value: D.fmt(d[4] + 0.5) }, { key: 'axis', label: 'Axis', options: [['0,0,1', 'upright (z)'], ['1,0,0', 'along x'], ['0,1,0', 'along y']] },
        { key: 'len', label: 'Length (m)', value: 1 }, { key: 'r', label: 'Radius (m)', value: 0.5 }, { key: 'around', label: 'Segments around', value: 48 }, { key: 'along', label: 'Segments along the axis', value: 6 },
        { key: 'surf', label: 'Surface', options: SURFS().filter(s => !/^(OPEN|MIRROR|PERIODIC|HVAC)$/.test(s)) }], v => {
        const r = num(v.r, 'The radius'), len = num(v.len, 'The length'), around = Math.round(num(v.around, 'The number of segments around')), along = Math.round(num(v.along, 'The number of segments along'));
        if (r <= 0 || len <= 0) throw new Error('Radius and length must be positive.');
        if (around < 3 || around > 720 || along < 1 || along > 500) throw new Error('Between 3 and 720 segments around, and 1 to 500 along the axis.');
        return { records: [`&GEOM ID='${D.freeName(text, 'Cylinder')}', SURF_ID='${v.surf}', CYLINDER_ORIGIN=${D.list([num(v.x, 'x'), num(v.y, 'y'), num(v.z, 'z')])}, CYLINDER_AXIS=${v.axis}, `
          + `CYLINDER_LENGTH=${D.fmt(len)}, CYLINDER_RADIUS=${D.fmt(r)}, CYLINDER_NSEG_THETA=${around}, CYLINDER_NSEG_AXIS=${along} /`] };
      });
    },
    outline() {
      const d = domain(), cx = (d[0] + d[1]) / 2, cy = (d[2] + d[3]) / 2;
      ask('New extruded outline (GEOM)', [
        { key: 'points', label: 'Corners of the outline as x,y pairs, in order round it', type: 'text', value: `${D.fmt(cx - 1)},${D.fmt(cy - 0.5)}; ${D.fmt(cx + 1)},${D.fmt(cy - 0.5)}; ${D.fmt(cx + 0.4)},${D.fmt(cy + 0.6)}; ${D.fmt(cx - 1)},${D.fmt(cy + 0.6)}` },
        { key: 'z', label: 'Height of the outline z (m)', value: D.fmt(d[4]) }, { key: 'h', label: 'Extruded upwards by (m); negative: downwards', value: 1 },
        { key: 'surf', label: 'Surface', options: SURFS().filter(s => !/^(OPEN|MIRROR|PERIODIC|HVAC)$/.test(s)) }], v => {
        const pts = v.points.split(/[;\n]+/).map(s => s.trim()).filter(Boolean).map(s => s.split(/[\s,]+/).map(Number));
        if (pts.length < 3 || pts.some(q => q.length !== 2 || q.some(Number.isNaN))) throw new Error('Give at least three corners as x,y pairs, separated by semicolons.');
        if (pts.length > 1000) throw new Error('FDS takes at most 1000 corners.');
        if (new Set(pts.map(q => q.join())).size !== pts.length) throw new Error('A corner is given twice; FDS needs a simple outline.');
        const cross = (a, b, c, e) => { const o = (p, q, s) => Math.sign((q[0] - p[0]) * (s[1] - p[1]) - (q[1] - p[1]) * (s[0] - p[0])); return o(a, b, c) * o(a, b, e) < 0 && o(c, e, a) * o(c, e, b) < 0; };
        for (let i = 0; i < pts.length; i++) for (let j = i + 2; j < pts.length; j++) {
          if (i === 0 && j === pts.length - 1) continue;
          if (cross(pts[i], pts[i + 1], pts[j], pts[(j + 1) % pts.length])) throw new Error(`The sides after corners ${i + 1} and ${j + 1} cross; FDS needs a simple outline.`);
        }
        const z = num(v.z, 'The height'), h = num(v.h, 'The extrusion');
        if (!h) throw new Error('The extrusion must not be zero.');
        // FDS extrudes along the normal of the outline, which points up when the corners run anticlockwise seen from above
        if (pts.reduce((s, q, k) => s + q[0] * pts[(k + 1) % pts.length][1] - pts[(k + 1) % pts.length][0] * q[1], 0) < 0) pts.reverse();
        return { records: [`&GEOM ID='${D.freeName(text, 'Outline')}', SURF_ID='${v.surf}',\n      VERTS=${pts.map(q => `${D.fmt(q[0])},${D.fmt(q[1])},${D.fmt(z)}`).join(',\n            ')},\n      POLY=${pts.map((_, k) => k + 1).join(',')},\n      EXTRUDE=${D.fmt(h)} /`] };
      });
    },
    move() {
      const r = recs[sel], shape = r && r.group === 'GEOM' ? r : null;
      if (!shape) { say('Select the GEOM shape to turn, shift or scale, then choose New ▸ Turn, shift or scale a shape again. Boxes (OBST) are moved with Move… and Turn 90° in their properties.'); return; }
      ask('Turn, shift or scale ' + label(shape), [{ key: 'angle', label: 'Turn by (degrees)', value: 0 }, { key: 'axis', label: 'About', options: [['0,0,1', 'the upright axis (z)'], ['1,0,0', 'the x axis'], ['0,1,0', 'the y axis']] },
        { key: 'x0', label: 'Turning point x (m)', value: 0 }, { key: 'y0', label: 'Turning point y (m)', value: 0 }, { key: 'z0', label: 'Turning point z (m)', value: 0 },
        { key: 'dx', label: 'Shift along x (m)', value: 0 }, { key: 'dy', label: 'Shift along y (m)', value: 0 }, { key: 'dz', label: 'Shift along z (m)', value: 0 }, { key: 'scale', label: 'Scale (1: unchanged)', value: 1 }], v => {
        const n = k => num(v[k], k), id = D.freeName(text, 'Move'), parts = [`ID='${id}'`];
        if (n('scale') <= 0) throw new Error('The scale must be positive.');
        if (n('angle')) parts.push(`X0=${D.fmt(n('x0'))}, Y0=${D.fmt(n('y0'))}, Z0=${D.fmt(n('z0'))}`, `AXIS=${v.axis}`, `ROTATION_ANGLE=${D.fmt(n('angle'))}`);
        if (n('scale') !== 1) parts.push(`SCALE=${D.fmt(n('scale'))}`);
        if (n('dx') || n('dy') || n('dz')) parts.push(`DX=${D.fmt(n('dx'))}, DY=${D.fmt(n('dy'))}, DZ=${D.fmt(n('dz'))}`);
        if (parts.length === 1) throw new Error('Nothing would change: give an angle, a shift or a scale.');
        return { records: [`&MOVE ${parts.join(', ')} /`], after: next => { const nth = recs.filter(x => x.group === 'GEOM').indexOf(shape), g = D.scan(next).filter(x => x.group === 'GEOM')[nth]; return g ? D.setParam(next, g, 'MOVE_ID', `'${id}'`) : next; } };
      });
    },
    vent() {
      const d = domain(), cx = (d[0] + d[1]) / 2, cy = (d[2] + d[3]) / 2;
      add(`&VENT ID='${D.freeName(text, 'Vent')}', XB=${[onGrid(cx - 0.5, 0), onGrid(cx + 0.5, 0), onGrid(cy - 0.5, 1), onGrid(cy + 0.5, 1), D.fmt(d[4]), D.fmt(d[4])].join(',')}, SURF_ID='INERT' /`);
    },
    fire() {
      const d = domain();
      ask('New burner fire', [
        { key: 'q', label: 'Heat release rate (kW)', value: 500 }, { key: 'side', label: 'Side of the square burner (m)', value: 1 },
        { key: 'x', label: 'Centre x (m)', value: D.fmt((d[0] + d[1]) / 2) }, { key: 'y', label: 'Centre y (m)', value: D.fmt((d[2] + d[3]) / 2) },
        { key: 'z', label: 'Height of the burning face (m)', value: D.fmt(d[4]) },
        { key: 'grow', label: 'Growth', options: [['', 'full at once'], ['t2', 't² up to the time below'], ['lin', 'tanh ramp up to the time below']] },
        { key: 'tau', label: 'Time to reach the full rate (s)', value: 60, when: v => v.grow },
        { key: 'fuel', label: 'Fuel, if the model has no reaction yet', options: ['PROPANE', 'METHANE', 'N-HEPTANE', 'ETHANOL', 'METHANOL', 'ACETONE', 'TOLUENE'], when: () => !recs.some(r => r.group === 'REAC' && !r.disabled) }
      ], v => {
        const q = num(v.q, 'The heat release rate'), s = num(v.side, 'The side'), x = num(v.x, 'x'), y = num(v.y, 'y'), z = num(v.z, 'The height');
        if (q <= 0 || s <= 0) throw new Error('The heat release rate and the side must be positive.');
        const xb = [+onGrid(x - s / 2, 0), +onGrid(x + s / 2, 0), +onGrid(y - s / 2, 1), +onGrid(y + s / 2, 1)], area = (xb[1] - xb[0]) * (xb[3] - xb[2]);
        if (area <= 0) throw new Error('The burner is smaller than one cell.');
        const id = D.freeName(text, 'Burner'), ramp = v.grow ? `, TAU_Q=${v.grow === 't2' ? '-' : ''}${D.fmt(Math.abs(num(v.tau, 'The time')))}` : '';
        const records = [];
        if (!recs.some(r => r.group === 'REAC' && !r.disabled)) records.push(`&REAC FUEL='${v.fuel}', SOOT_YIELD=0.01 /`);
        records.push(`&SURF ID='${id}', HRRPUA=${D.fmt(q / area)}, COLOR='RED'${ramp} /`);
        const m = meshes().find(k => Math.abs(k.xb[4] - z) < 1e-6);
        // a burning face on the lower mesh boundary can be a vent; anywhere else it needs a solid under it
        if (m) records.push(`&VENT ID='${id}', XB=${D.list([...xb, z, z])}, SURF_ID='${id}' /`);
        else { const dz = meshes()[0] ? meshes()[0].size[2] : 0.1; records.push(`&OBST ID='${id}', XB=${D.list([...xb, z - Math.max(dz, 0.1), z])}, SURF_IDS='${id}','INERT','INERT' /`); }
        return { records };
      });
    },
    reac() {
      ask('New reaction', [
        { key: 'fuel', label: 'Fuel', options: ['PROPANE', 'METHANE', 'N-HEPTANE', 'ETHYLENE', 'ETHANOL', 'METHANOL', 'ACETONE', 'N-HEXANE', 'TOLUENE', ['', 'own formula']] },
        { key: 'name', label: 'Name of the fuel', type: 'text', value: 'MY FUEL', when: v => !v.fuel }, { key: 'formula', label: 'Formula, for example C3H8O', type: 'text', value: '', when: v => !v.fuel },
        { key: 'hoc', label: 'Heat of combustion (kJ/kg)', value: '', when: v => !v.fuel },
        { key: 'soot', label: 'Soot yield (kg/kg)', value: 0.01 }, { key: 'co', label: 'CO yield (kg/kg)', value: 0 }, { key: 'rad', label: 'Radiative fraction (empty: the FDS value for the fuel)', value: '' }
      ], v => {
        if (recs.some(r => r.group === 'REAC' && !r.disabled)) throw new Error('The model already has a reaction. With the simple chemistry model FDS takes one; switch the other off first.');
        let line = v.fuel ? `&REAC FUEL='${v.fuel}'` : `&REAC FUEL='${v.name || 'MY FUEL'}', FORMULA='${v.formula}'`;
        if (!v.fuel) { if (!/^([A-Z][a-z]?[0-9.]*)+$/.test(v.formula)) throw new Error('Give the formula, for example C3H8O.'); line += `, HEAT_OF_COMBUSTION=${D.fmt(num(v.hoc, 'The heat of combustion'))}`; }
        if (+v.soot) line += `, SOOT_YIELD=${D.fmt(+v.soot)}`;
        if (+v.co) line += `, CO_YIELD=${D.fmt(+v.co)}`;
        if (v.rad !== '') line += `, RADIATIVE_FRACTION=${D.fmt(+v.rad)}`;
        return { records: [line + ' /'] };
      });
    },
    surf() {
      const mats = ids('MATL');
      ask('New surface', [
        { key: 'kind', label: 'Kind', options: [['burner', 'Burner (heat release rate)'], ['supply', 'Supply (air into the domain)'], ['exhaust', 'Exhaust (out of the domain)'], ['hot', 'Heater or cooler (fixed temperature)'], ['layer', 'Layered solid']] },
        { key: 'id', label: 'Name', type: 'text', value: D.freeName(text, 'Surface') },
        { key: 'hrr', label: 'Heat release rate per area (kW/m²)', value: 500, when: v => v.kind === 'burner' },
        { key: 'flow', label: 'Volume flow (m³/s)', value: 1, when: v => v.kind === 'supply' || v.kind === 'exhaust' },
        { key: 'tmp', label: 'Temperature (°C)', value: 200, when: v => v.kind === 'hot' },
        { key: 'matl', label: 'Material', options: mats.length ? mats : [['', 'no material in the model yet']], when: v => v.kind === 'layer' },
        { key: 'thick', label: 'Thickness (m)', value: 0.012, when: v => v.kind === 'layer' },
        { key: 'back', label: 'Backing', options: [['EXPOSED', 'exposed: heat passes to the other side'], ['INSULATED', 'insulated'], ['VOID', 'air gap']], when: v => v.kind === 'layer' }
      ], v => {
        if (!v.id) throw new Error('Give the surface a name.');
        if (ids('SURF').includes(v.id)) throw new Error('A surface of this name exists already.');
        const head = `&SURF ID='${v.id}'`;
        if (v.kind === 'burner') return { records: [`${head}, HRRPUA=${D.fmt(num(v.hrr, 'The heat release rate'))}, COLOR='RED' /`] };
        if (v.kind === 'supply') return { records: [`${head}, VOLUME_FLOW=${D.fmt(-Math.abs(num(v.flow, 'The flow')))}, COLOR='BLUE' /`] };
        if (v.kind === 'exhaust') return { records: [`${head}, VOLUME_FLOW=${D.fmt(Math.abs(num(v.flow, 'The flow')))}, COLOR='GREEN' /`] };
        if (v.kind === 'hot') return { records: [`${head}, TMP_FRONT=${D.fmt(num(v.tmp, 'The temperature'))}, COLOR='ORANGE' /`] };
        if (!v.matl) throw new Error('A layered surface needs a material: add one with New ▸ Material first.');
        return { records: [`${head}, MATL_ID='${v.matl}', THICKNESS=${D.fmt(num(v.thick, 'The thickness'))}, BACKING='${v.back}' /`] };
      });
    },
    matl() { add(`&MATL ID='${D.freeName(text, 'Material')}', DENSITY=1000., CONDUCTIVITY=0.5, SPECIFIC_HEAT=1., EMISSIVITY=0.9 /`); },
    devc() {
      const d = domain();
      ask('New device', [
        { key: 'kind', label: 'Kind', options: [['THERMOCOUPLE', 'Thermocouple'], ['TEMPERATURE', 'Gas temperature'], ['VELOCITY', 'Gas velocity'], ['VISIBILITY', 'Visibility'],
          ['WALL TEMPERATURE', 'Wall temperature'], ['GAUGE HEAT FLUX', 'Heat flux gauge on a wall'], ['smoke', 'Smoke detector'], ['heat', 'Heat detector'], ['sprinkler', 'Sprinkler'], ['TIME', 'Timer']] },
        { key: 'id', label: 'Name', type: 'text', value: D.freeName(text, 'Device') },
        { key: 'x', label: 'x (m)', value: D.fmt((d[0] + d[1]) / 2) }, { key: 'y', label: 'y (m)', value: D.fmt((d[2] + d[3]) / 2) }, { key: 'z', label: 'z (m)', value: D.fmt(d[5] - 0.1) },
        { key: 'ior', label: 'The solid face looks towards', options: [['-3', 'down (ceiling)'], ['3', 'up (floor)'], ['1', '+x'], ['-1', '−x'], ['2', '+y'], ['-2', '−y']], when: v => /WALL|GAUGE/.test(v.kind) },
        { key: 'obsc', label: 'Activation obscuration (%/m)', value: 3.24, when: v => v.kind === 'smoke' },
        { key: 'act', label: 'Activation temperature (°C)', value: 74, when: v => v.kind === 'heat' || v.kind === 'sprinkler' },
        { key: 'rti', label: 'Response time index (√(m·s))', value: 100, when: v => v.kind === 'heat' || v.kind === 'sprinkler' },
        { key: 'flow', label: 'Flow rate (L/min)', value: 80, when: v => v.kind === 'sprinkler' },
        { key: 'at', label: 'Changes state at (s)', value: 60, when: v => v.kind === 'TIME' }
      ], v => {
        if (!v.id) throw new Error('Give the device a name.');
        if (ids('DEVC').includes(v.id)) throw new Error('A device of this name exists already.');
        const head = `&DEVC ID='${v.id}', XYZ=${D.list([num(v.x, 'x'), num(v.y, 'y'), num(v.z, 'z')])}`, records = [];
        if (v.kind === 'smoke') {
          const p = D.freeName(text, 'Smoke detector');
          records.push(`&PROP ID='${p}', QUANTITY='CHAMBER OBSCURATION', LENGTH=1.8, ACTIVATION_OBSCURATION=${D.fmt(num(v.obsc, 'The obscuration'))} /`, `${head}, PROP_ID='${p}' /`);
        } else if (v.kind === 'heat') {
          const p = D.freeName(text, 'Heat detector');
          records.push(`&PROP ID='${p}', QUANTITY='LINK TEMPERATURE', RTI=${D.fmt(num(v.rti, 'The RTI'))}, ACTIVATION_TEMPERATURE=${D.fmt(num(v.act, 'The temperature'))} /`, `${head}, PROP_ID='${p}' /`);
        } else if (v.kind === 'sprinkler') {
          const p = D.freeName(text, 'Sprinkler head'), part = ids('PART')[0] || 'water drops';
          if (!recs.some(r => r.group === 'SPEC' && !r.disabled && idOf(r) === 'WATER VAPOR')) records.push(`&SPEC ID='WATER VAPOR' /`);
          if (!ids('PART').length) records.push(`&PART ID='${part}', SPEC_ID='WATER VAPOR', DIAMETER=1000. /`);
          records.push(`&PROP ID='${p}', QUANTITY='SPRINKLER LINK TEMPERATURE', RTI=${D.fmt(num(v.rti, 'The RTI'))}, ACTIVATION_TEMPERATURE=${D.fmt(num(v.act, 'The temperature'))}, FLOW_RATE=${D.fmt(num(v.flow, 'The flow rate'))}, PARTICLE_VELOCITY=10., SPRAY_ANGLE=30.,80., PART_ID='${part}' /`, `${head}, PROP_ID='${p}' /`);
        } else if (v.kind === 'TIME') records.push(`${head}, QUANTITY='TIME', SETPOINT=${D.fmt(num(v.at, 'The time'))} /`);
        else records.push(`${head}, QUANTITY='${v.kind}'${/WALL|GAUGE/.test(v.kind) ? ', IOR=' + v.ior : ''} /`);
        return { records };
      });
    },
    ctrl() {
      const devs = ids('DEVC'), targets = recs.filter(r => !r.disabled && ['OBST', 'HOLE', 'VENT'].includes(r.group) && !D.get(text, r, 'DEVC_ID') && !D.get(text, r, 'CTRL_ID'));
      if (!devs.length) { say('A control needs a device that triggers it. Add a detector, a sprinkler or a timer with New ▸ Device first.'); return; }
      if (!targets.length) { say('There is no obstruction, hole or vent that a control could switch.'); return; }
      const at = targets.findIndex(r => r.index === sel);
      ask('New activation control', [
        { key: 'input', label: 'When this device changes state', options: devs },
        { key: 'delay', label: 'Delay (s)', value: 0 },
        { key: 'target', label: 'This object', options: targets.map((r, k) => [String(k), `${r.group} ${label(r)} (line ${r.line})`]), value: String(Math.max(at, 0)) },
        { key: 'act', label: 'Is', options: [['on', 'created or switched on (an obstruction appears, a hole opens, a vent starts)'], ['off', 'removed or switched off']] }
      ], v => {
        const r = targets[+v.target], delay = num(v.delay, 'The delay');
        if (delay < 0) throw new Error('The delay cannot be negative.');
        // a record follows the state of its control: true means present. To take something away the control starts true.
        const id = D.freeName(text, 'Control'), line = `&CTRL ID='${id}', FUNCTION_TYPE='TIME_DELAY', INPUT_ID='${v.input}', DELAY=${D.fmt(delay)}${v.act === 'off' ? ', INITIAL_STATE=.TRUE.' : ''} /`;
        const plain = v.act === 'on' && delay === 0;
        let changed = D.setParam(text, r, plain ? 'DEVC_ID' : 'CTRL_ID', D.quoted(plain ? v.input : id)), extra = '';
        // an obstruction that fills a hole (a door leaf) would be cut away by that hole
        const b = boxOf(r), inHole = r.group === 'OBST' && b && recs.some(h => h.group === 'HOLE' && !h.disabled && (hb => hb && [0, 1, 2].every(a => Math.min(b[2 * a + 1], hb[2 * a + 1]) - Math.max(b[2 * a], hb[2 * a]) > 1e-9))(boxOf(h)));
        if (inHole && !D.get(text, r, 'PERMIT_HOLE')) { changed = D.setParam(changed, D.scan(changed)[r.index], 'PERMIT_HOLE', '.FALSE.'); extra = ' and PERMIT_HOLE=.FALSE., because it stands in a hole that would cut it away'; }
        return { text: changed, records: plain ? [] : [line], note: plain ? `${r.group} ${label(r)} gets DEVC_ID='${v.input}'${extra}` : line + `\n${r.group} ${label(r)} gets CTRL_ID='${id}'${extra}` };
      });
    },
    slcf() {
      const d = domain();
      ask('New slice', [
        { key: 'axis', label: 'Plane', options: [['Y', 'y = constant (vertical)'], ['X', 'x = constant (vertical)'], ['Z', 'z = constant (horizontal)']] },
        { key: 'at', label: 'Position (m)', value: D.fmt((d[2] + d[3]) / 2) },
        { key: 'q', label: 'Quantity', options: ['TEMPERATURE', 'VELOCITY', 'VISIBILITY', 'HRRPUV', 'PRESSURE', 'VOLUME FRACTION'] },
        { key: 'spec', label: 'Species', options: ['OXYGEN', 'CARBON DIOXIDE', 'CARBON MONOXIDE', 'WATER VAPOR', 'SOOT'], when: v => v.q === 'VOLUME FRACTION' },
        { key: 'vec', label: 'With velocity vectors', type: 'bool' }, { key: 'cc', label: 'Cell-centred values', type: 'bool' }
      ], v => ({ records: [`&SLCF PB${v.axis}=${D.fmt(num(v.at, 'The position'))}, QUANTITY='${v.q}'${v.q === 'VOLUME FRACTION' ? `, SPEC_ID='${v.spec}'` : ''}${v.vec ? ', VECTOR=.TRUE.' : ''}${v.cc ? ', CELL_CENTERED=.TRUE.' : ''} /`] }));
    },
    bndf() { add(`&BNDF QUANTITY='WALL TEMPERATURE' /`); }
  };
  function add(line) {
    const put = D.insert(text, line), made = D.scan(put.text).find(x => x.start === put.start);
    setText(put.text, { select: made.index });
  }
  function moveDialog(r) {
    ask('Move ' + r.group + ' ' + label(r), [{ key: 'x', label: 'Along x (m)', value: 0 }, { key: 'y', label: 'Along y (m)', value: 0 }, { key: 'z', label: 'Along z (m)', value: 0 },
      { key: 'n', label: 'Copies (0: move the object itself)', value: 0 }], v => {
      const d = [num(v.x, 'x'), num(v.y, 'y'), num(v.z, 'z')], n = Math.round(num(v.n, 'The number'));
      if (n < 0 || n > 200) throw new Error('Between 0 and 200 copies.');
      let next = text;
      if (!n) next = D.move(next, r, d);
      for (let k = n; k >= 1; k--) {
        let line = text.slice(r.start, r.end);
        const one = D.scan(line)[0];
        if (D.get(line, one, 'ID')) line = D.setParam(line, one, 'ID', D.quoted(D.freeName(next, D.string(D.get(line, one, 'ID')))));
        const put = D.insert(next, line, D.scan(next)[r.index]);
        next = D.move(put.text, D.scan(put.text).find(x => x.start === put.start), d.map(x => x * k));
      }
      return { text: next, note: n ? `${n} cop${n === 1 ? 'y' : 'ies'}, each ${d.map(D.fmt).join(', ')} m further` : `moved by ${d.map(D.fmt).join(', ')} m` };
    });
  }
  function mirrorDialog(r) {
    const b = boxOf(r);
    ask('Mirror ' + r.group + ' ' + label(r), [{ key: 'axis', label: 'Mirror plane', options: [['0', 'x = constant'], ['1', 'y = constant'], ['2', 'z = constant']] },
      { key: 'at', label: 'Position of the plane (m)', value: D.fmt(b[1]) }, { key: 'copy', label: 'Keep the original (mirror a copy)', type: 'bool', value: true }], v => {
      const axis = +v.axis, at = num(v.at, 'The position');
      let next = text, target = r;
      if (v.copy) {
        let line = text.slice(r.start, r.end);
        const one = D.scan(line)[0];
        if (D.get(line, one, 'ID')) line = D.setParam(line, one, 'ID', D.quoted(D.freeName(text, D.string(D.get(line, one, 'ID')))));
        const put = D.insert(text, line, r);
        next = put.text; target = D.scan(next).find(x => x.start === put.start);
      }
      return { text: D.mirror(next, target, axis, at), note: `mirrored at ${'xyz'[axis]} = ${D.fmt(at)} m` };
    });
  }

  // ── mesh tab ──
  function fireKw() {
    let q = 0;
    const per = new Map(recs.filter(r => r.group === 'SURF' && !r.disabled).map(r => [idOf(r), D.numbers(D.get(text, r, 'HRRPUA'))[0] || 0]));
    for (const r of recs) {
      if (r.disabled) continue;
      const xb = D.numbers(D.get(text, r, 'XB'));
      if (xb.length !== 6) continue;
      const side = [xb[1] - xb[0], xb[3] - xb[2], xb[5] - xb[4]];
      if (r.group === 'VENT') q += (per.get(D.string(D.get(text, r, 'SURF_ID') || '')) || 0) * side.filter(s => s > 0).reduce((a, s) => a * s, 1);
      if (r.group === 'OBST') {
        const one = D.get(text, r, 'SURF_ID'), three = D.strings(D.get(text, r, 'SURF_IDS'));
        const top = side[0] * side[1], walls = 2 * (side[0] + side[1]) * side[2];
        if (one) q += (per.get(D.string(one)) || 0) * (2 * top + walls);
        if (three.length === 3) q += (per.get(three[0]) || 0) * top + (per.get(three[1]) || 0) * walls + (per.get(three[2]) || 0) * top;
      }
    }
    return q;
  }
  function meshTab() {
    const box = $('moMesh'), all = meshes();
    box.replaceChildren();
    if (!all.length) { box.append(el('p', 'mo-hint', 'The model has no mesh yet. Add one with New ▸ Mesh.')); return; }
    const kw = hrr != null ? hrr : fireKw(), ds = kw > 0 ? D.dStar(kw) : 0;
    const table = el('table', 'table table-sm mo-table'), head = el('tr');
    ['Mesh', 'Extent (m)', 'Cells', 'Cell size (m)', 'Total', ds ? 'D*/dx' : '', ''].forEach(h => head.append(el('th', '', h)));
    table.append(el('thead', '', head));
    const body = el('tbody');
    let total = 0;
    for (const m of all) {
      total += m.cells;
      const row = el('tr'), poor = m.ijk.map((n, a) => D.goodCount(n) ? null : `${n} → ${D.nearGood(n)}`).filter(Boolean);
      const ratio = Math.max(...m.size) / Math.min(...m.size), dx = Math.max(...m.size);
      const cells = el('td', '', m.ijk.join(' × '));
      if (poor.length) cells.append(el('div', 'mo-warning', 'The pressure solver is fastest with numbers made of the factors 2, 3 and 5: ' + poor.join(', ')));
      const size = el('td', '', m.size.map(D.fmt).join(' × '));
      if (ratio > 2.001) size.append(el('div', 'mo-warning', `Cells are ${D.fmt(+ratio.toFixed(2))} times longer in one direction than in another; keep them close to cubes.`));
      const act = el('td', 'mo-acts');
      act.append(button('Cell size…', () => cellDialog(m)), button('Split…', () => splitDialog(m)), button('Refine a region…', () => NEW.refine()));
      const name = el('td'), link = button(m.id || 'line ' + m.rec.line, () => select(m.rec.index, true), 'btn-link p-0');
      name.append(link);
      row.append(name, el('td', '', `${D.fmt(m.xb[0])}–${D.fmt(m.xb[1])}, ${D.fmt(m.xb[2])}–${D.fmt(m.xb[3])}, ${D.fmt(m.xb[4])}–${D.fmt(m.xb[5])}`), cells, size,
        el('td', '', m.cells.toLocaleString('en-GB')), el('td', '', ds ? D.fmt(+(ds / dx).toFixed(1)) : ''), act);
      body.append(row);
    }
    table.append(body);
    const sum = el('p', 'mo-hint', `${all.length} mesh${all.length === 1 ? '' : 'es'}, ${total.toLocaleString('en-GB')} cells in all.`);
    const calc = el('div', 'mo-calc'), q = el('input', 'form-control form-control-sm');
    q.type = 'number'; q.step = 'any'; q.value = kw ? D.fmt(+kw.toFixed(1)) : ''; q.setAttribute('aria-label', 'Heat release rate in kW');
    q.onchange = () => { hrr = q.value.trim() === '' ? null : Math.max(0, +q.value); meshTab(); };
    calc.append(el('span', '', 'Heat release rate of the fire (kW) '), q);
    if (ds) calc.append(el('span', '', ` D* = ${D.fmt(+ds.toFixed(3))} m. Cell size for D*/dx = 5: ${D.fmt(+(ds / 5).toFixed(3))} m, 10: ${D.fmt(+(ds / 10).toFixed(3))} m, 20: ${D.fmt(+(ds / 20).toFixed(3))} m.`));
    else calc.append(el('span', '', ' Give the rate to see the characteristic fire diameter D* and how many cells span it.'));
    const open = el('div', 'mo-calc');
    open.append(button('Open boundaries…', openDialog), el('span', 'mo-hint', ' D*/dx is the number of cells across the characteristic fire diameter. The FDS User\'s Guide names no acceptable minimum: the values in the Validation Guide span two orders of magnitude and each came from a grid study. Run two cell sizes and compare the results.'));
    box.append(table, sum, calc, open);
  }
  function cellDialog(m) {
    ask('Cell size of ' + (m.id || 'the mesh'), [{ key: 'dx', label: 'Cell size (m)', value: D.fmt(Math.max(...m.size)) }], v => {
      const dx = num(v.dx, 'The cell size');
      if (dx <= 0) throw new Error('The cell size must be positive.');
      const ijk = [0, 1, 2].map(a => D.nearGood(Math.max(1, Math.round((m.xb[2 * a + 1] - m.xb[2 * a]) / dx)))), cells = ijk[0] * ijk[1] * ijk[2];
      if (cells > 5e7) throw new Error(`${cells.toLocaleString('en-GB')} cells: choose a larger cell size.`);
      const real = ijk.map((n, a) => D.fmt((m.xb[2 * a + 1] - m.xb[2 * a]) / n));
      return { text: D.setParam(text, recs[m.rec.index], 'IJK', ijk.join(',')), note: `IJK=${ijk.join(',')}: cells of ${real.join(' × ')} m, ${cells.toLocaleString('en-GB')} in all (was ${m.cells.toLocaleString('en-GB')})` };
    });
  }
  function splitDialog(m) {
    ask('Split ' + (m.id || 'the mesh'), [{ key: 'axis', label: 'Along', options: [['0', 'x'], ['1', 'y'], ['2', 'z']] }, { key: 'n', label: 'Number of parts', value: 2 },
      { key: 'mpi', label: 'Give each part its own MPI process', type: 'bool', value: false }], v => {
      const axis = +v.axis, n = Math.round(num(v.n, 'The number'));
      if (n < 2 || n > m.ijk[axis]) throw new Error(`Between 2 and ${m.ijk[axis]} parts in this direction.`);
      let next = D.split(text, recs[m.rec.index], axis, n);
      if (v.mpi) {
        const list = D.scan(next).filter(r => r.group === 'MESH' && !r.disabled);
        for (let k = list.length - 1; k >= 0; k--) next = D.setParam(next, D.scan(next)[list[k].index], 'MPI_PROCESS', String(k));
      }
      return { text: next, note: `${n} meshes of ${Math.round(m.cells / n).toLocaleString('en-GB')} cells each, cut on cell faces${v.mpi ? '; run with as many MPI processes as there are meshes' : ''}` };
    });
  }
  function openDialog() {
    const has = new Set(recs.filter(r => r.group === 'VENT' && !r.disabled).map(r => D.string(D.get(text, r, 'MB') || '').toUpperCase()));
    ask('Open boundaries', FACES.map(([k, l]) => ({ key: k, label: 'Open at ' + l, type: 'bool', value: k !== 'ZMIN' && !has.has(k) })), v => {
      const records = openVents(v);
      if (!records.length) throw new Error('Choose at least one side.');
      return { records };
    });
  }

  // ── checks ──
  /* Rules of the copied reader that stayed silent on all 4,037 input files of the FDS verification and validation suites.
     Its other rules report faults in files that FDS accepts (repeated RAMP names, missing commas, reversed XB), so they are left out. */
  const QUIET = new Set(['burn-away-surf-id6', 'ctrl-devc-conflict', 'ctrl-id-undefined', 'ctrl-missing-function-type', 'ctrl-no-inputs', 'devc-missing-output',
    'devc-quantity-range', 'devc-zone-needs-xb', 'dump-nframes-positive', 'init-fraction-conflict', 'matl-arrhenius-incomplete', 'matl-zero-properties', 'mesh-cylindrical',
    'mesh-xb-degenerate', 'mult-id-undefined', 'prop-id-undefined', 'ramp-id-undefined', 'ramp-t-monotonic', 'reac-yield-range', 'surf-hrrpua-zero', 'surf-mass-flux-negative',
    'surf-matl-mass-fraction', 'surf-missing-id', 'time-t-begin-end', 'vel-sign-convention', 'vent-not-planar']);
  function lint() {
    if (typeof fdsLint !== 'function' || !text.trim()) return [];
    try { return fdsLint(text).filter(f => QUIET.has(f.rule) && !/info/i.test(f.severity)).map(f => ({ rule: f.rule, severity: /error/i.test(f.severity) ? 'error' : 'warning', text: f.message, hint: f.hint || '', line: f.line || 0, source: 'reader' })); }
    catch (e) { return []; }
  }
  async function serverChecks() {
    if (checkCall) checkCall.abort();
    if (!text.trim()) { found.server = []; found.error = ''; checksTab(); return; }
    checkCall = new AbortController();
    const asked = text;
    try {
      const r = await post('/api/agent/model/checks', { text, case: caseId }, checkCall.signal);
      if (asked !== text) return;
      found.server = r.findings || []; found.error = '';
    } catch (e) {
      if (e.name === 'AbortError') return;
      found.server = []; found.error = e.status === 404 ? '' : e.message;
    }
    checksTab(); lines(); tree();
  }
  function allFound() {
    const out = [], seen = new Set();
    for (const f of [...found.server, ...found.lint]) {
      // both sets of rules may see the same fault: one entry per line and kind is enough
      const key = f.line + '|' + f.severity + '|' + (f.rule || f.text.slice(0, 40));
      if (seen.has(key)) continue;
      seen.add(key); out.push(f);
    }
    return out.sort((a, b) => (a.severity === 'error' ? 0 : 1) - (b.severity === 'error' ? 0 : 1) || a.line - b.line);
  }
  function checksTab() {
    const box = $('moChecks'), all = allFound(), errors = all.filter(f => f.severity === 'error').length;
    $('moCount').textContent = all.length ? String(all.length) : '';
    $('moCount').className = 'badge ' + (errors ? 'text-bg-danger' : all.length ? 'text-bg-warning' : 'text-bg-secondary');
    // a question that waits for its answer and a message stay when the findings are drawn again, as long as they are about this text
    const waiting = [...box.querySelectorAll('.mo-kept')].filter(n => n.fdsText === text);
    box.replaceChildren(...waiting);
    const row = (cls, body, line, f) => {
      const item = el('div', 'mo-finding mo-' + cls), main = el('button', 'mo-finding-text', body);
      main.type = 'button';
      if (line) { main.prepend(el('span', 'mo-line', 'line ' + line + ' ')); main.onclick = () => { const r = recordAt(line); if (r) select(r.index, true); tab('records'); }; }
      item.append(main);
      if (f) item.append(button('Ask the assistant', () => askFinding(f)));
      box.append(item);
    };
    const c = found.fds;
    if (c) {
      const old = c.text !== text ? ' (before the last change)' : '';
      row(c.passed ? 'good' : 'error', c.passed ? `FDS ${(c.fds_version || '').replace(/^FDS-?/i, '').replace(/-\d+-g[0-9a-f]+.*$/, '')} accepts the input${old}${c.cells ? ', ' + c.cells.toLocaleString('en-GB') + ' cells' : ''}. This covers syntax and set-up, not physical validity.` : `FDS does not accept the input${old}:`);
      for (const m of c.messages || []) { const n = /line (?:number )?(\d+)/i.exec(m); row(c.passed ? 'note' : 'error', m, n ? +n[1] : 0, c.passed ? null : { text: m, line: n ? +n[1] : 0 }); }
      for (const m of [...(c.hints || []), ...(c.warnings || [])]) row('note', m);
    }
    if (found.error) row('note', 'The model checks did not run: ' + found.error);
    for (const f of all) row(f.severity, f.hint ? [f.text, el('span', 'mo-hint', ' ' + f.hint)] : f.text, f.line, f);
    if (box.childNodes.length === waiting.length) row('note', text.trim() ? 'The model checks found nothing. They look at the layout, the fire, the mesh and the parameter names; use "Check with FDS" for the reading by FDS itself.' : 'Nothing to check yet.');
  }
  function say(message, cls, passing) {
    tab('checks');
    const item = el('div', 'mo-finding mo-' + (passing ? '' : 'mo-kept mo-') + (cls || 'note'), message + ' ');
    item.fdsText = text;
    if (!passing) item.append(button('Dismiss', () => item.remove()));
    $('moChecks').prepend(item);
  }
  function confirmFirst(question, yes, act) {
    tab('checks');
    const item = el('div', 'mo-finding mo-kept mo-note', question + ' ');
    item.fdsText = text;
    item.append(button(yes, () => { item.remove(); act(); }, 'btn-warning'), ' ', button('No', () => item.remove()));
    $('moChecks').prepend(item);
  }
  async function fdsCheck(approved) {
    if (!text.trim()) return;
    tab('checks');
    const b = document.querySelector('[data-act="fds"]');
    b.disabled = true;
    say('FDS is reading the input…', 'note', true);
    try {
      const r = await post('/api/agent/check', { text, approved: approved === true, case: caseId });
      if (r.approve) { checksTab(); confirmFirst(r.approve + '. Run it?', 'Run the check', () => fdsCheck(true)); return; }
      found.fds = { text, ...r };
      checksTab();
    } catch (e) { checksTab(); say(e.message, 'error'); }
    finally { b.disabled = false; }
  }
  async function run(approved) {
    if (!text.trim()) return;
    try {
      const r = await post('/api/agent/runs', { text, approved: approved === true, case: caseId });
      if (r.approve) { confirmFirst(r.approve + '.', 'Start the run', () => run(true)); return; }
      keep();
      if (window.FdsResults) window.FdsResults.show(); else location.href = '/runs';      // the run is followed under Results
    } catch (e) { say('Nothing was started: ' + e.message, 'error'); }
  }

  // ── assistant ──
  const LONG = 10000;
  let running = null, chat = '';
  try { chat = sessionStorage.getItem('fds_model_chat') || ''; } catch (e) { /* none */ }
  if (!chat) { chat = 'model-' + Math.random().toString(36).slice(2) + Date.now().toString(36); try { sessionStorage.setItem('fds_model_chat', chat); } catch (e) { /* none */ } }
  function bubble(cls, body, refused) {
    const b = el('div', 'mo-msg mo-' + cls);
    if (cls !== 'answer') { b.textContent = body; }
    else {
      // fenced blocks are FDS text that can be taken over into the model
      const parts = body.split(/```[a-z]*\n?/i);
      parts.forEach((p, k) => {
        if (k % 2 === 0) { if (p.trim()) b.append(el('div', 'mo-prose', p.trim())); return; }
        const code = el('pre', 'mo-code-block', p.trimEnd()), tools = el('div', 'mo-tools');
        if (refused) tools.append(el('span', 'mo-hint', 'FDS does not accept this text, so it is not offered for the model.'));
        else if (/^\s*&(HEAD|MESH)\b/im.test(p) && /&TAIL/i.test(p)) tools.append(button('Use as the model', () => setText(p.trimEnd() + '\n'), 'btn-outline-danger'));
        else if (/^\s*&[A-Z]{4}/m.test(p)) tools.append(button('Add to the model', () => { let next = text; for (const r of D.scan(p)) next = D.insert(next, p.slice(r.start, r.end)).text; setText(next); }));
        b.append(code, tools);
      });
    }
    $('moLog').append(b);
    $('moLog').scrollTop = $('moLog').scrollHeight;
    return b;
  }
  function around(lines_) {
    const all = text.split('\n');
    return lines_.filter(Boolean).slice(0, 6).map(n => { const r = recordAt(n); return r ? `Line ${r.line}: ${text.slice(r.start, r.end).replace(/\s*\n\s*/g, ' ')}` : `Line ${n}: ${all[n - 1] || ''}`; });
  }
  function askFinding(f) {
    tab('assistant');
    send(`What does this message about my FDS input mean, and how should the record read?\n\nMessage: ${f.text}${f.hint ? '\nHint: ' + f.hint : ''}\n${around([f.line]).join('\n')}`, `Explain: ${f.text}`);
  }
  function askAbout(r) {
    tab('assistant');
    send(`Explain what this FDS record does and what each of its parameters means. Say if a value looks unusual.\n\n${text.slice(r.start, r.end)}`, `Explain ${r.group} ${label(r)}`);
  }
  async function askWhole(repair) {
    if (!text.trim()) return;
    if (text.length <= LONG) { send((repair ? 'Check this FDS input file and correct what FDS rejects. Keep everything else unchanged.' : 'Check this FDS input file. List what is wrong or doubtful, most serious first; do not rewrite the file.') + '\n\n```\n' + text.replace(/\s+$/, '') + '\n```', repair ? 'Repair the model' : 'Check the model', true); return; }
    // too long for the model's context: it gets what the checks and FDS found, with the records concerned
    if (!found.fds || found.fds.text !== text) await fdsCheck();
    const c = found.fds, list = [...(c && !c.passed ? (c.messages || []).map(m => ({ text: m, line: +(/line (?:number )?(\d+)/i.exec(m) || [])[1] || 0 })) : []), ...allFound()].slice(0, 6);
    if (!list.length) { bubble('note', 'Neither FDS nor the model checks report a fault, so there is nothing to repair. Ask a question about a record instead.'); return; }
    send('What is wrong in these FDS records, and how should they read?\n\n' + list.map(f => `Message: ${f.text}\n${around([f.line]).join('\n')}`).join('\n\n'), repair ? 'Repair the model' : 'Check the model', true);
  }
  /* `alone` is for the buttons that judge the whole model: they start from the file, not from what was said before. */
  async function send(message, shown, alone, results) {
    if (running) return;
    running = new AbortController();
    bubble('user', shown || message);
    const steps = bubble('steps', 'Working…');
    $('moSend').classList.add('d-none'); $('moStop').classList.remove('d-none');
    let done = false;
    const turn = alone ? 'model-' + Math.random().toString(36).slice(2) + Date.now().toString(36) : chat;
    const on = {
      mode: d => { steps.textContent = { doc_qa: 'Reading the documentation…', generate: 'Preparing an input file…', analyse: 'Looking at the results…', run: 'Looking at the run…' }[d.mode] || 'Working…'; },
      tool: d => { steps.append(el('div', '', d.id + ' ' + d.name)); },
      approve: d => {
        const box = bubble('note', d.question + '. Run it? ');
        const answer = yes => post('/api/agent/approve', { chat: turn, id: d.id, yes }).then(() => { box.textContent = yes ? 'Check approved.' : 'Check declined.'; }).catch(() => {});
        box.append(button('Run the check', () => answer(true), 'btn-warning'), ' ', button('Do not run', () => answer(false)));
      },
      // the assistant heads an input that FDS refused to the end with these words
      answer: d => {
        done = true;
        const b = bubble('answer', d.text || '', /^\s*\*\*FAILING INPUT/.test(d.text || ''));
        (d.plots || []).forEach(p => { const img = el('img', 'mo-plot'); img.src = '/api/agent/plots/' + encodeURIComponent(p); img.alt = 'Plot ' + p; b.append(img); });
        $('moLog').scrollTop = $('moLog').scrollHeight;
      },
      error: d => { done = true; bubble('error', d.error); }
    };
    try {
      const r = await fetch('/api/agent/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ chat: turn, message, path: results || '' }), signal: running.signal });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'HTTP ' + r.status);
      const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = '';
      for (;;) {
        const { done: end, value } = await reader.read();
        if (end) break;
        buffer += value;
        let cut;
        while ((cut = buffer.indexOf('\n\n')) >= 0) {
          const part = buffer.slice(0, cut), m = /^event: (\w+)\ndata: (.*)$/s.exec(part);
          buffer = buffer.slice(cut + 2);
          if (m && on[m[1]]) on[m[1]](JSON.parse(m[2]));
        }
      }
      if (!done) throw new Error('The connection was closed before the answer was complete.');
    } catch (e) { bubble('error', e.name === 'AbortError' ? 'Stopped.' : e.message); }
    steps.remove();
    running = null;
    $('moSend').classList.remove('d-none'); $('moStop').classList.add('d-none');
  }

  // ── files, examples and controls ──
  const START = name_ => `&HEAD CHID='${name_}', TITLE='New model' /\n\n&TIME T_END=60. /\n\n&TAIL /\n`;
  /* How solid the obstructions are drawn. Only the view changes: the file keeps its own TRANSPARENCY. */
  function solid() {
    const v = +$('moOpacity').value;
    $('moSee').classList.toggle('active', v < 100);
    if (viewer) viewer.setObstOpacity(v / 100);
    try { localStorage.setItem('fds_model_opacity', String(v)); } catch (e) { /* not kept */ }
  }
  /* A file that is opened goes to a window of its own while this one holds a model, so both stay at hand. */
  function openFile(body, as) {
    if (text.trim() && recs.length) {
      const key = 'fds_open_' + Math.random().toString(36).slice(2);
      let w = null;
      try { localStorage.setItem(key, JSON.stringify({ text: body, name: as })); w = window.open('/model#open=' + key, '_blank'); } catch (e) { /* too large, or no storage */ }
      if (w) { say(`${as} is open in a new window; ${name} stays here.`, 'note'); return; }
      try { localStorage.removeItem(key); } catch (e) { /* none */ }
      sure(() => { load(body, as); offerRun(); });        // the browser did not allow a new window
      return;
    }
    load(body, as); offerRun();
  }
  const offerRun = () => { if (window.FdsRun && meshes().length) window.FdsRun.open(true); };
  function load(next, as, id) { name = as; caseId = id || ''; sel = -1; setText(next.replace(/\r\n?/g, '\n'), { fresh: true, force: true }); }
  function sure(act) {
    if (!text.trim() || !undo.length) { act(); return; }
    confirmFirst(`This replaces ${name} and its unsaved changes.`, 'Replace it', act);
  }
  function tab(which) {
    document.querySelectorAll('[data-tab]').forEach(b => b.classList.toggle('active', b.dataset.tab === which));
    document.querySelectorAll('[data-pane]').forEach(p => p.classList.toggle('d-none', p.dataset.pane !== which));
    document.querySelector('.mo-page').classList.toggle('mo-results', which === 'results');
    document.dispatchEvent(new CustomEvent('fdsmodel:tab', { detail: which }));
  }
  /* Zoom: the wheel zooms towards the pointer, the buttons and keys on the middle; Fit frames the model or the selected record. */
  const span = () => (viewer.boundingBox ? viewer.boundingBox.max.distanceTo(viewer.boundingBox.min) : 0) || 10;
  function under(e) {
    const cam = viewer.camera, T = viewer.controls.target, r = viewer.renderer.domElement.getBoundingClientRect(), ray = new THREE.Raycaster();
    ray.setFromCamera(new THREE.Vector2((e.clientX - r.left) / r.width * 2 - 1, -(e.clientY - r.top) / r.height * 2 + 1), cam);
    const n = cam.getWorldDirection(new THREE.Vector3());
    const hit = ray.intersectObjects(viewer.scene.children, true).find(h => h.object.isMesh && h.object.visible && h.object.material && h.object.material.opacity > 0.05);
    const p = hit ? hit.point.clone() : ray.ray.intersectPlane(new THREE.Plane().setFromNormalAndCoplanarPoint(n, T), new THREE.Vector3());
    if (!p) return null;
    return cam.isOrthographicCamera ? p.addScaledVector(n, -n.dot(p.clone().sub(T))) : p;      // parallel view: only the place in the picture counts
  }
  function zoomBy(f, pivot) {
    if (!viewer) return;
    const cam = viewer.camera, c = viewer.controls, T = c.target, p = pivot || T.clone();
    if (cam.isOrthographicCamera) {
      const z = Math.max(0.02, Math.min(500, cam.zoom / f)), shift = p.clone().sub(T).multiplyScalar(1 - cam.zoom / z);
      cam.zoom = z; cam.position.add(shift); T.add(shift); cam.updateProjectionMatrix();
    } else {
      const d = cam.position.distanceTo(T) * f;
      if (d < span() * 0.002 || d > span() * 40) return;
      cam.position.sub(p).multiplyScalar(f).add(p); T.sub(p).multiplyScalar(f).add(p);
      cam.near = Math.max(d / 500, 0.001); cam.far = Math.max(cam.far, d * 20 + span() * 4); cam.updateProjectionMatrix();
    }
    c.update();
  }
  function fitView(xb) {
    if (!viewer || !(xb || viewer.boundingBox)) return;
    const cam = viewer.camera, c = viewer.controls, T = c.target;
    const lo = xb ? new THREE.Vector3(xb[0], xb[4], -xb[3]) : viewer.boundingBox.min, hi = xb ? new THREE.Vector3(xb[1], xb[5], -xb[2]) : viewer.boundingBox.max;
    const mid = lo.clone().add(hi).multiplyScalar(0.5), radius = Math.max(lo.distanceTo(hi) / 2, span() * 0.01);
    if (![cam.position.x, cam.position.y, cam.position.z].every(Number.isFinite)) { viewer.resetCamera(); return; }
    const dir = cam.position.clone().sub(T), far = dir.length() || 1;
    dir.normalize();
    if (cam.isOrthographicCamera) {
      cam.zoom = Math.max(0.02, Math.min(500, Math.min(cam.right - cam.left, cam.top - cam.bottom) / (2.3 * radius)));
      cam.position.copy(mid).addScaledVector(dir, far);
    } else {
      const half = Math.min(cam.fov, cam.fov * Math.min(1, cam.aspect)) * Math.PI / 360, d = radius / Math.sin(half) * 1.1;
      cam.position.copy(mid).addScaledVector(dir, d);
      cam.near = Math.max(d / 500, 0.001); cam.far = Math.max(cam.far, d * 20 + span() * 4);
    }
    T.copy(mid); cam.updateProjectionMatrix(); c.update();
  }
  const ACTS = {
    zoomin: () => zoomBy(1 / 1.25), zoomout: () => zoomBy(1.25), fit: () => fitView(),
    fitsel: () => { const r = recs[sel], xb = r && D.numbers(D.get(text, r, 'XB')).length === 6 || r && D.numbers(D.get(text, r, 'XYZ')).length === 3 ? boxOf(r) : null; xb ? fitView(xb) : say('Select a record with XB or XYZ first: an obstruction, vent, mesh or device.'); },
    new: () => sure(() => load(START('model'), 'model.fds')),
    open: () => $('moFile').click(),
    save: () => {
      const a = el('a'), url = URL.createObjectURL(new Blob([text], { type: 'text/plain' }));
      a.href = url; a.download = /\.fds$/i.test(name) ? name : name + '.fds';
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
    undo: () => step(undo, redo), redo: () => step(redo, undo),
    ortho: e => { if (!viewer) return; const on = e.currentTarget.classList.toggle('active'); viewer.setProjection(on ? 'orthographic' : 'perspective'); },
    walk: () => { if (!viewer) return; if (viewer.walkMode) { viewer.exitWalkMode(); $('moHud').classList.add('d-none'); } else { $('moHud').classList.remove('d-none'); viewer.enterWalkMode('moHud'); } },
    checks: () => { tab('checks'); serverChecks(); },
    fds: () => fdsCheck(), run: () => (window.FdsRun ? window.FdsRun.open() : run()),
    results: () => { if (window.FdsResults) window.FdsResults.show(); else tab('results'); },
    see: () => { const o = $('moOpacity'); o.value = +o.value < 100 ? 100 : 30; solid(); },
    max: () => { const on = $('moPage').classList.toggle('mo-max'); $('moMax').classList.toggle('active', on); fit(); }
  };
  // ── the borders between the parts can be dragged ──
  const SIZES = { tree: ['--mo-tree', 140, 0.4], props: ['--mo-props', 200, 0.5], bottom: ['--mo-bottom', 90, 0.8] };
  const fit = () => window.dispatchEvent(new Event('resize'));          // the 3-D view follows its box
  function size(which, px, store) {
    const [name, least, share] = SIZES[which], page = $('moPage'), whole = which === 'bottom' ? page.clientHeight : page.clientWidth;
    if (px == null) page.style.removeProperty(name); else page.style.setProperty(name, Math.round(Math.max(least, Math.min(px, whole * share))) + 'px');
    if (store) { try { px == null ? localStorage.removeItem('fds_model_' + which) : localStorage.setItem('fds_model_' + which, page.style.getPropertyValue(name)); } catch (e) { /* not kept */ } }
    fit();
  }
  document.querySelectorAll('.mo-split').forEach(bar => {
    const which = bar.dataset.split;
    try { const had = parseFloat(localStorage.getItem('fds_model_' + which)); if (had > 0) size(which, had); } catch (e) { /* none */ }
    bar.addEventListener('pointerdown', e => {
      e.preventDefault(); bar.setPointerCapture(e.pointerId); bar.classList.add('mo-drag');
      const page = $('moPage').getBoundingClientRect();
      const at = ev => which === 'tree' ? ev.clientX - page.left : which === 'props' ? page.right - ev.clientX : page.bottom - ev.clientY;
      const move = ev => size(which, at(ev));
      const up = ev => { bar.classList.remove('mo-drag'); bar.removeEventListener('pointermove', move); bar.removeEventListener('pointerup', up); bar.removeEventListener('pointercancel', up); size(which, at(ev), true); };
      bar.addEventListener('pointermove', move); bar.addEventListener('pointerup', up); bar.addEventListener('pointercancel', up);
    });
    bar.addEventListener('dblclick', () => size(which, null, true));
  });
  try { const had = +localStorage.getItem('fds_model_opacity'); if (had >= 5 && had <= 100) $('moOpacity').value = had; } catch (e) { /* none */ }
  try { const had = localStorage.getItem('fds_model_colour'); if (had && [...$('moColour').options].some(o => o.value === had)) $('moColour').value = had; } catch (e) { /* none */ }
  $('moColour').addEventListener('change', () => { try { localStorage.setItem('fds_model_colour', $('moColour').value); } catch (e) { /* not kept */ } draw(); });
  document.querySelectorAll('[data-act]').forEach(b => b.addEventListener('click', e => ACTS[b.dataset.act](e)));
  document.querySelectorAll('[data-new]').forEach(b => b.addEventListener('click', () => {
    if (!recs.length) { load(START('model'), 'model.fds'); }
    if (b.dataset.new !== 'mesh' && !meshes().length) { say('Add a mesh first (New ▸ Mesh): it sets the space in which objects are placed.'); return; }
    NEW[b.dataset.new]();
  }));
  document.querySelectorAll('[data-view]').forEach(b => b.addEventListener('click', () => { if (!viewer) return; b.dataset.view === 'iso' ? viewer.resetCamera() : viewer.setView(b.dataset.view); }));
  document.querySelectorAll('[data-layer]').forEach(c => c.addEventListener('change', () => viewer && viewer.setVisibility(c.dataset.layer, c.checked)));
  $('moOpen').addEventListener('change', () => draw());
  $('moOpacity').addEventListener('input', solid);
  document.querySelectorAll('[data-tab]').forEach(b => b.addEventListener('click', () => tab(b.dataset.tab)));
  document.querySelectorAll('[data-example]').forEach(b => b.addEventListener('click', () => sure(async () => {
    try { const r = await fetch(`/static/examples/${b.dataset.example}.fds`); if (!r.ok) throw new Error('HTTP ' + r.status); load(await r.text(), b.dataset.example + '.fds'); }
    catch (e) { say('The example could not be opened: ' + e.message, 'error'); }
  })));
  document.querySelectorAll('[data-ask]').forEach(b => b.addEventListener('click', () => {
    if (b.dataset.ask === 'selection') { if (recs[sel]) askAbout(recs[sel]); else bubble('note', 'Select an object first.'); }
    else askWhole(b.dataset.ask === 'repair');
  }));
  $('moAsk').addEventListener('submit', e => {
    e.preventDefault();
    const q = $('moQuestion').value.trim();
    if (!q || running) return;
    $('moQuestion').value = '';
    const r = recs[sel];
    send(r ? `${q}\n\nThe record I have selected:\n${text.slice(r.start, r.end)}` : q, q);
  });
  $('moStop').addEventListener('click', () => running && running.abort());
  $('moFile').addEventListener('change', async e => {
    const f = e.target.files[0];
    e.target.value = '';
    if (!f) return;
    if (f.size > 20e6) { say('This file is larger than 20 MB and is not an FDS input.', 'error'); return; }
    openFile(await f.text(), f.name);
  });
  $('moFind').addEventListener('input', tree);
  let typing = 0;
  area.addEventListener('input', () => { clearTimeout(typing); typing = setTimeout(() => setText(area.value), 400); });
  area.addEventListener('scroll', () => { $('moLines').scrollTop = area.scrollTop; });
  area.addEventListener('click', () => {
    const at = area.selectionStart, r = recs.find(x => at >= x.start && at <= x.end);
    if (r && r.index !== sel && area.selectionStart === area.selectionEnd) { sel = r.index; tree(); props(); mark(); }
  });
  document.addEventListener('keydown', e => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.target === area || /^(INPUT|SELECT|TEXTAREA|BUTTON)$/.test(e.target.tagName) || e.target.isContentEditable) return;
    if (document.pointerLockElement || document.querySelector('.modal.show')) return;          // walking, or a dialog is open
    const act = { '+': 'zoomin', '=': 'zoomin', '-': 'zoomout', f: 'fit', F: 'fit', s: 'fitsel', S: 'fitsel' }[e.key];
    if (act && viewer) { e.preventDefault(); ACTS[act](); }
  });
  document.addEventListener('keydown', e => {
    if (!(e.ctrlKey || e.metaKey) || e.target === area || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    if (e.key === 'z') { e.preventDefault(); step(undo, redo); }
    if (e.key === 'y') { e.preventDefault(); step(redo, undo); }
  });

  // cases of the FDS repository and the user's own
  async function findCases() {
    const list = $('moCaseList');
    list.textContent = 'Searching…';
    try {
      const r = await fetch('/api/agent/cases?' + new URLSearchParams({ q: $('moCaseText').value, group: $('moCaseGroup').value }));
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || 'HTTP ' + r.status);
      const groups = $('moCaseGroup');
      if (groups.options.length <= 1) for (const g of d.groups || []) { const o = el('option', '', g.name); o.value = g.id; groups.append(o); }
      list.replaceChildren(el('p', 'mo-hint', d.total > d.cases.length ? `${d.total.toLocaleString('en-GB')} cases, the first ${d.cases.length} are shown` : `${d.total} case${d.total === 1 ? '' : 's'}`));
      for (const c of d.cases || []) {
        const row = button([el('b', '', c.name), ' ', el('span', 'mo-hint', [c.group, c.folder !== '.' && c.folder, c.title].filter(Boolean).join(' · '))], () => sure(async () => {
          try { const got = await post('/api/agent/case', { id: c.id }); load(got.text, got.name, c.id); bootstrap.Modal.getOrCreateInstance($('moCases')).hide(); }
          catch (e) { say(e.message, 'error'); }
        }), 'btn-link mo-case');
        list.append(row);
      }
    } catch (e) { list.textContent = e.message; }
  }
  $('moCases').addEventListener('shown.bs.modal', () => { $('moCaseText').focus(); findCases(); });
  $('moCaseForm').addEventListener('submit', e => { e.preventDefault(); findCases(); });

  // start: the model of this tab, else what the input editor holds, else nothing
  let kept = null;
  try { kept = JSON.parse(sessionStorage.getItem(KEY)) || JSON.parse(sessionStorage.getItem('fds_editor')); } catch (e) { /* none */ }
  // a file handed over by another window (File ▸ Open there) comes first
  let handed = null;
  const from = /^#open=(fds_open_[a-z0-9]+)$/.exec(location.hash);
  if (from) {
    try { handed = JSON.parse(localStorage.getItem(from[1])); localStorage.removeItem(from[1]); } catch (e) { /* gone */ }
    history.replaceState(null, '', location.pathname);
  }
  if (handed && handed.text) load(handed.text, handed.name || 'model.fds');
  else if (kept && kept.text) load(kept.text, kept.name || 'model.fds', kept.caseId);
  else refresh(true);
  // the colours by material need the layers, which the server reads: drawn again when they arrive
  document.addEventListener('fdsmodel:overview', () => { if ($('moColour').value === 'material') draw(); });
  window.FdsModel = {
    state: () => ({ text, name, sel, recs, found, viewer }), select, setText, NEW, load, tab, open: openFile, ui: { el, button, post },
    chid: () => { const h = recs.find(r => r.group === 'HEAD' && !r.disabled), v = h && D.get(text, h, 'CHID'); return v ? D.string(v) : ''; },
    selectId: (group, id) => { const i = recs.findIndex(r => r.group === group && idOf(r) === id); if (i >= 0) select(i, true); return i >= 0; },
    ask: (message, shown, results) => { tab('assistant'); return send(message, shown, true, results); },
    redraw: () => props(), name: () => name, check: () => fdsCheck(), say,
    start: async (processes) => { try { await post('/api/agent/runs', { text, approved: true, case: caseId, processes: processes || undefined }); keep(); if (window.FdsResults) window.FdsResults.show(); } catch (e) { say('Nothing was started: ' + e.message, 'error'); } }
  };
  if (handed && handed.text) { chat = 'model-' + Math.random().toString(36).slice(2) + Date.now().toString(36); try { sessionStorage.setItem('fds_model_chat', chat); } catch (e) { /* none */ } setTimeout(offerRun, 300); }
})();
