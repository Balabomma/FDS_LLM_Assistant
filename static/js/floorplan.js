/* Floor plan: draw the storeys of a building in 2D (walls, doors, windows, furniture, fires) and write
   them as an FDS input file. Everything runs in the browser; nothing is sent anywhere. */
(() => {
  'use strict';
  const root = document.getElementById('fpRoot');
  if (!root) return;
  const KEY = 'fds_floorplan';

  // Generic sizes in metres (length, depth, height); colours are only for telling the pieces apart.
  const FURNITURE = [
    ['Sofa', 2.0, 0.9, 0.8, [128, 0, 128]], ['Armchair', 0.9, 0.9, 0.8, [150, 60, 150]],
    ['Double bed', 2.0, 1.6, 0.5, [70, 110, 170]], ['Single bed', 2.0, 0.9, 0.5, [90, 130, 190]],
    ['Dining table', 1.6, 0.9, 0.8, [150, 100, 50]], ['Desk', 1.4, 0.7, 0.8, [160, 115, 65]],
    ['Chair', 0.5, 0.5, 0.9, [175, 130, 80]], ['Wardrobe', 1.2, 0.6, 2.0, [120, 80, 40]],
    ['Bookshelf', 0.9, 0.3, 1.8, [135, 90, 45]], ['Kitchen counter', 2.0, 0.6, 0.9, [170, 170, 170]],
    ['TV unit', 1.5, 0.4, 0.5, [60, 60, 60]], ['Fridge', 0.6, 0.7, 1.8, [210, 210, 215]],
    ['Bath', 1.7, 0.7, 0.6, [225, 235, 240]], ['Box', 1.0, 1.0, 1.0, [140, 140, 140]], ['Block', 0.5, 0.5, 2.4, [200, 200, 200]],
  ];
  const TOOLS = [
    ['select', 'cursor', 'Select and move'], ['room', 'bounding-box', 'Room: drag a rectangle'], ['wall', 'dash-lg', 'Wall: drag a line'],
    ['door', 'door-open', 'Door: click a wall'], ['window', 'window', 'Window: click a wall'],
    ['item', 'lamp', 'Furniture: click to place'], ['fire', 'fire', 'Fire: click the floor or a piece of furniture'],
  ];

  const blank = () => ({ walls: [], openings: [], items: [], fires: [], rooms: [], labels: [] });
  let P = { name: 'floor_plan', cell: 0.1, height: 2.4, wall: 0.2, tEnd: 300, floors: [blank()] };
  let cur = 0, tool = 'select', pick = null, piece = 0, nextId = 1;
  let view = { s: 60, ox: 60, oy: 60 }, drag = null, under = null, scale2 = null;
  try {
    const kept = JSON.parse(localStorage.getItem(KEY));
    if (kept && Array.isArray(kept.floors) && kept.floors.length) { kept.floors = kept.floors.map(f => Object.assign(blank(), f)); P = kept; }
  } catch (e) { /* nothing kept */ }
  const ids = () => { P.floors.forEach(f => [...f.walls, ...f.openings, ...f.items, ...f.fires, ...f.rooms].forEach(o => { nextId = Math.max(nextId, (o.id || 0) + 1); })); };
  ids();
  const F = () => P.floors[cur];
  const keep = () => { try { localStorage.setItem(KEY, JSON.stringify(P)); } catch (e) { /* not kept */ } };
  const sn = v => +(Math.round(v / P.cell) * P.cell).toFixed(4);
  const n3 = v => String(+(+v).toFixed(3));
  const slab = () => Math.max(P.cell, 0.2);
  const z0 = i => +(i * (P.height + slab())).toFixed(4);

  // ── page ──
  root.innerHTML = `
  <div class="fp-page">
    <aside class="fp-tools" id="fpTools"></aside>
    <section class="fp-mid">
      <div class="fp-bar">
        <label>Storey <select id="fpFloor" class="form-select form-select-sm"></select></label>
        <button class="btn btn-sm btn-outline-secondary" id="fpAddFloor" type="button" title="A new empty storey above"><i class="bi bi-plus-lg"></i> Storey</button>
        <button class="btn btn-sm btn-outline-secondary" id="fpCopyFloor" type="button" title="A copy of this storey above the top one"><i class="bi bi-layers"></i> Copy up</button>
        <button class="btn btn-sm btn-outline-secondary" id="fpDelFloor" type="button" title="Remove this storey"><i class="bi bi-trash"></i></button>
        <span class="fp-gap"></span>
        <input type="file" id="fpImage" accept="image/png,image/jpeg,image/webp" hidden>
        <input type="file" id="fpCad" accept=".dxf,.ifc,.pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp" multiple hidden>
        <button class="btn btn-sm btn-outline-secondary" id="fpImport" type="button" title="Walls, doors, windows and furniture from a CAD drawing (text DXF), a building model (IFC), a PDF or a scan (PNG, JPEG, TIFF). Each page of a PDF is one storey. A drawing with the plans of several floors, or several drawings chosen together, becomes one storey each"><i class="bi bi-building"></i> Import CAD / IFC / PDF</button>
        <button class="btn btn-sm btn-outline-secondary" id="fpTrace" type="button" title="Show a picture of a drawing under the grid and trace over it"><i class="bi bi-image"></i> Trace a picture</button>
        <button class="btn btn-sm btn-outline-secondary d-none" id="fpScale" type="button" title="Click two points of a known distance on the picture"><i class="bi bi-rulers"></i> Set scale</button>
        <div class="btn-group btn-group-sm" role="group" aria-label="View">
          <button class="btn btn-outline-secondary active" id="fp2d" type="button">Plan</button>
          <button class="btn btn-outline-secondary" id="fp3d" type="button" title="All storeys of the building, seen from above">3D</button>
        </div>
        <button class="btn btn-sm btn-outline-secondary d-none" id="fpTurn" type="button" title="Look from the next corner"><i class="bi bi-arrow-clockwise"></i> Turn</button>
        <button class="btn btn-sm btn-outline-secondary" id="fpFit" type="button"><i class="bi bi-arrows-fullscreen"></i> Fit</button>
      </div>
      <div class="fp-view"><canvas id="fpCanvas" tabindex="0" aria-label="Floor plan"></canvas><div class="fp-hint" id="fpHint"></div></div>
    </section>
    <aside class="fp-side">
      <h2>Building</h2>
      <div class="fp-grid">
        <label>Name <input id="fpName" class="form-control form-control-sm" maxlength="40"></label>
        <label>Cell size, m <select id="fpCell" class="form-select form-select-sm"><option>0.05</option><option>0.1</option><option>0.2</option><option>0.25</option></select></label>
        <label>Storey height, m <input id="fpHeight" type="number" step="0.1" min="1.5" max="10" class="form-control form-control-sm"></label>
        <label>Wall thickness, m <input id="fpWall" type="number" step="0.05" min="0.05" max="1" class="form-control form-control-sm"></label>
        <label>Simulated time, s <input id="fpTime" type="number" step="10" min="1" max="36000" class="form-control form-control-sm"></label>
      </div>
      <h2>Selected</h2>
      <form id="fpSel" class="fp-grid" autocomplete="off"></form>
      <h2>FDS input</h2>
      <p class="fp-note" id="fpCount"></p>
      <div class="fp-buttons">
        <button class="btn btn-sm btn-danger" id="fpModel" type="button"><i class="bi bi-box"></i> Open in 3D (Model)</button>
        <button class="btn btn-sm btn-outline-secondary" id="fpEditor" type="button"><i class="bi bi-bounding-box"></i> Open in the input editor</button>
        <button class="btn btn-sm btn-outline-secondary" id="fpAsk" type="button"><i class="bi bi-chat-left-text"></i> Check with the assistant</button>
        <button class="btn btn-sm btn-outline-secondary" id="fpFds" type="button"><i class="bi bi-download"></i> Save .fds</button>
      </div>
      <h2>Plan</h2>
      <div class="fp-buttons">
        <input type="file" id="fpLoadFile" accept=".json" hidden>
        <button class="btn btn-sm btn-outline-secondary" id="fpSave" type="button"><i class="bi bi-download"></i> Save plan</button>
        <button class="btn btn-sm btn-outline-secondary" id="fpLoad" type="button"><i class="bi bi-folder2-open"></i> Open plan</button>
        <button class="btn btn-sm btn-outline-secondary" id="fpNew" type="button"><i class="bi bi-file-earmark"></i> New</button>
      </div>
      <p class="fp-note">Furniture and walls are written as plain blocks. Material and burning properties are not guessed here: set them in the Model page or ask the assistant.</p>
    </aside>
  </div>`;
  const $ = id => document.getElementById(id);
  const cv = $('fpCanvas'), g = cv.getContext('2d');

  $('fpTools').append(...TOOLS.map(([id, icon, title]) => {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'btn btn-sm btn-outline-secondary'; b.dataset.tool = id; b.title = title;
    b.innerHTML = `<i class="bi bi-${icon}"></i><span>${title.split(':')[0]}</span>`;
    b.addEventListener('click', () => setTool(id));
    return b;
  }));
  const list = document.createElement('select');
  list.id = 'fpPiece'; list.className = 'form-select form-select-sm'; list.title = 'Piece of furniture to place';
  FURNITURE.forEach((f, i) => list.add(new Option(`${f[0]} ${f[1]} x ${f[2]}`, i)));
  list.addEventListener('change', () => { piece = +list.value; setTool('item'); });
  $('fpTools').append(list);

  function setTool(t) {
    tool = t; drag = null;
    if (three) show3d(false);
    document.querySelectorAll('#fpTools [data-tool]').forEach(b => b.classList.toggle('active', b.dataset.tool === t));
    const says = { select: 'Click to select, drag to move. Delete removes, R turns furniture.', room: 'Drag a rectangle: four walls are drawn.', wall: 'Drag along x or y.', door: 'Click a wall to cut a door.', window: 'Click a wall to cut a window.', item: 'Click where the piece goes.', fire: 'Click the floor, or a piece of furniture to burn on its top.' };
    $('fpHint').textContent = scale2 ? 'Click two points of a known distance on the picture.' : says[t];
    cv.style.cursor = t === 'select' ? 'default' : 'crosshair';
  }

  // ── geometry ──
  const toW = (px, py) => [(px - view.ox) / view.s, (cv.clientHeight - py - view.oy) / view.s];
  const toS = (x, y) => [view.ox + x * view.s, cv.clientHeight - view.oy - y * view.s];
  const horizontal = w => w.y1 === w.y2;
  const len = w => Math.abs(horizontal(w) ? w.x2 - w.x1 : w.y2 - w.y1);
  const thick = () => Math.max(P.cell, sn(P.wall));
  /* How far a wall reaches to either side of its line: whole cells, so that its faces lie on the grid. */
  function sides() { const n = Math.round(thick() / P.cell), a = Math.floor(n / 2) * P.cell; return [a, thick() - a]; }
  function wallBox(w) {
    const [a, b] = sides();
    return [Math.min(w.x1, w.x2) - a, Math.max(w.x1, w.x2) + b, Math.min(w.y1, w.y2) - a, Math.max(w.y1, w.y2) + b].map(v => +v.toFixed(4));
  }
  function openBox(o) {            // the opening's box in plan, a little wider than the wall so that the hole goes through
    const w = F().walls.find(v => v.id === o.wall) || P.floors.flatMap(f => f.walls).find(v => v.id === o.wall);
    if (!w) return null;
    const [lo, hi] = sides().map(v => v + 0.01), a = Math.min(horizontal(w) ? w.x1 : w.y1, horizontal(w) ? w.x2 : w.y2) + o.at;
    return horizontal(w) ? [a - o.w / 2, a + o.w / 2, w.y1 - lo, w.y1 + hi] : [w.x1 - lo, w.x1 + hi, a - o.w / 2, a + o.w / 2];
  }
  const inBox = (b, x, y, m = 0) => b && x >= b[0] - m && x <= b[1] + m && y >= b[2] - m && y <= b[3] + m;
  const itemBox = i => [i.x, i.x + i.w, i.y, i.y + i.d];
  const fireBox = f => [f.x, f.x + f.w, f.y, f.y + f.d];
  function addWall(x1, y1, x2, y2) {
    if (x1 === x2 && y1 === y2) return null;
    const same = F().walls.find(w => (w.x1 === x1 && w.y1 === y1 && w.x2 === x2 && w.y2 === y2) || (w.x1 === x2 && w.y1 === y2 && w.x2 === x1 && w.y2 === y1));
    if (same) return same;
    const w = { id: nextId++, x1, y1, x2, y2 };
    F().walls.push(w);
    return w;
  }
  function hit(x, y) {
    const f = F(), m = 4 / view.s;
    for (const o of [...f.fires].reverse()) if (inBox(fireBox(o), x, y, m)) return { kind: 'fire', o };
    for (const o of [...f.items].reverse()) if (inBox(itemBox(o), x, y)) return { kind: 'item', o };
    for (const o of f.openings) if (inBox(openBox(o), x, y, m)) return { kind: 'opening', o };
    for (const o of f.walls) if (inBox(wallBox(o), x, y, m)) return { kind: 'wall', o };
    for (const o of f.rooms) if (inBox([o.x1, o.x2, o.y1, o.y2], x, y)) return { kind: 'room', o };
    return null;
  }
  function extent() {              // the plan's bounding box over every storey
    let b = null;
    P.floors.forEach(f => {
      [...f.walls.map(wallBox), ...f.items.map(itemBox), ...f.fires.map(fireBox)].forEach(v => { b = b ? [Math.min(b[0], v[0]), Math.max(b[1], v[1]), Math.min(b[2], v[2]), Math.max(b[3], v[3])] : v.slice(); });
    });
    return b;
  }

  // ── FDS ──
  function fds() {
    const b = extent();
    if (!b) return '';
    const c = P.cell, H = P.height, S = slab(), top = z0(P.floors.length - 1) + H + S;
    const up = v => +(Math.ceil((v - 1e-6) / c) * c).toFixed(4), dn = v => +(Math.floor((v + 1e-6) / c) * c).toFixed(4);
    const X0 = dn(b[0] - 1), X1 = up(b[1] + 1), Y0 = dn(b[2] - 1), Y1 = up(b[3] + 1), Z1 = up(top);
    const good = n => { for (;; n++) { let m = n; for (const p of [2, 3, 5]) while (m % p === 0) m /= p; if (m === 1) return n; } };   // the pressure solver wants only factors 2, 3 and 5
    const ijk = [X1 - X0, Y1 - Y0, Z1].map(v => good(Math.round(v / c)));
    const X2 = +(X0 + ijk[0] * c).toFixed(4), Y2 = +(Y0 + ijk[1] * c).toFixed(4), Z2 = +(ijk[2] * c).toFixed(4);
    const xb = v => v.map(n3).join(',');
    const id = (P.name || 'floor_plan').replace(/[^A-Za-z0-9_]/g, '_').slice(0, 40) || 'floor_plan';
    const out = [`&HEAD CHID='${id}', TITLE='Floor plan, ${P.floors.length} storey${P.floors.length > 1 ? 's' : ''}' /`,
      `&MESH IJK=${ijk.join(',')}, XB=${xb([X0, X2, Y0, Y2, 0, Z2])} /`, `&TIME T_END=${n3(P.tEnd)} /`, ''];
    const fires = P.floors.flatMap(f => f.fires);
    if (fires.length) out.push("&REAC FUEL='PROPANE', SOOT_YIELD=0.01 /", '');
    out.push("&SURF ID='WALL', RGB=200,200,200 /", "&SURF ID='SLAB', RGB=170,170,170 /");
    const kinds = [...new Set(P.floors.flatMap(f => f.items.map(i => i.kind)))];
    const surf = k => k.toUpperCase().replace(/[^A-Z0-9]/g, '_');
    kinds.forEach(k => { const f = FURNITURE.find(v => v[0] === k); out.push(`&SURF ID='${surf(k)}', RGB=${(f ? f[4] : [140, 140, 140]).join(',')} /`); });
    [...new Set(fires.map(f => +f.hrrpua))].forEach(q => out.push(`&SURF ID='FIRE_${n3(q).replace('.', '_')}', HRRPUA=${n3(q)}, COLOR='RED' /`));
    out.push('', "&VENT MB='XMIN', SURF_ID='OPEN' /", "&VENT MB='XMAX', SURF_ID='OPEN' /", "&VENT MB='YMIN', SURF_ID='OPEN' /", "&VENT MB='YMAX', SURF_ID='OPEN' /");
    if (Z2 > top + 1e-6) out.push("&VENT MB='ZMAX', SURF_ID='OPEN' /");
    P.floors.forEach((f, i) => {
      const z = z0(i), all = f.walls.map(wallBox);
      if (!all.length && !f.items.length && !f.fires.length) return;
      out.push('', `--- storey ${i + 1}, floor at z = ${n3(z)} m ---`);
      f.walls.forEach(w => out.push(`&OBST XB=${xb([...wallBox(w).map(sn), z, z + H])}, SURF_ID='WALL' /`));
      f.openings.forEach(o => {
        const q = openBox(o);
        const along = f.walls.find(v => v.id === o.wall);
        if (q && along) out.push(`&HOLE XB=${xb([...(horizontal(along) ? [sn(q[0]), sn(q[1]), q[2], q[3]] : [q[0], q[1], sn(q[2]), sn(q[3])]), z + sn(o.sill), z + sn(o.head)])} / ${o.kind}`);
      });
      if (all.length) {
        const s = all.reduce((a, v) => [Math.min(a[0], v[0]), Math.max(a[1], v[1]), Math.min(a[2], v[2]), Math.max(a[3], v[3])]);
        out.push(`&OBST XB=${xb([...s.map(sn), z + H, z + H + S])}, SURF_ID='SLAB' / ${i + 1 < P.floors.length ? 'floor of the storey above' : 'roof'}`);
      }
      f.items.forEach(o => out.push(`&OBST XB=${xb([...itemBox(o).map(sn), z, z + sn(o.h)])}, SURF_ID='${surf(o.kind)}' / ${o.kind}`));
      f.fires.forEach(o => {
        const on = f.items.find(v => v.id === o.on), zz = z + (on ? sn(on.h) : 0);
        out.push(`&VENT XB=${xb([...fireBox(o).map(sn), zz, zz])}, SURF_ID='FIRE_${n3(o.hrrpua).replace('.', '_')}' / ${n3(o.hrrpua * o.w * o.d)} kW${on ? ' on the ' + on.kind.toLowerCase() : ' on the floor'}`);
      });
      out.push(`&SLCF PBZ=${n3(sn(z + Math.min(1.5, H / 2)))}, QUANTITY='TEMPERATURE' /`);
    });
    out.push('', '&TAIL /', '');
    return out.join('\n');
  }
  function cells() {
    const b = extent();
    if (!b) return 0;
    const c = P.cell, top = z0(P.floors.length - 1) + P.height + slab();
    return Math.round((b[1] - b[0] + 2) / c) * Math.round((b[3] - b[2] + 2) / c) * Math.round(top / c);
  }

  // ── the building in 3D ──
  let three = false, turn = 0;
  /* A wall as boxes: whole beside its doors and windows, and the parts below and above each. */
  function wallParts(f, w, z) {
    const b = wallBox(w), hz = horizontal(w), lo = hz ? b[0] : b[2], hi = hz ? b[1] : b[3], from = Math.min(hz ? w.x1 : w.y1, hz ? w.x2 : w.y2), out = [];
    const piece = (a, c, z1, z2) => { if (c - a > 1e-6 && z2 - z1 > 1e-6) for (let s = a; s < c - 1e-6; s += 1) { const e = Math.min(c, s + 1); out.push(hz ? [s, e, b[2], b[3], z + z1, z + z2] : [b[0], b[1], s, e, z + z1, z + z2]); } };
    let at = lo;
    f.openings.filter(o => o.wall === w.id).sort((p, q) => p.at - q.at).forEach(o => {
      const a = Math.max(lo, from + o.at - o.w / 2), c = Math.min(hi, from + o.at + o.w / 2);
      piece(at, a, 0, P.height); piece(a, c, 0, o.sill); piece(a, c, o.head, P.height);
      at = Math.max(at, c);
    });
    piece(at, hi, 0, P.height);
    return out;
  }
  function solids() {
    const out = [];
    P.floors.forEach((f, i) => {
      const z = z0(i), part = [];
      f.walls.forEach(w => wallParts(f, w, z).forEach(b => part.push({ b, c: [222, 220, 214], a: 1 })));
      f.items.forEach(o => { const c = (FURNITURE.find(v => v[0] === o.kind) || [0, 0, 0, 0, [140, 140, 140]])[4]; part.push({ b: [...itemBox(o), z, z + o.h], c, a: 1 }); });
      f.fires.forEach(o => { const on = f.items.find(v => v.id === o.on), zz = z + (on ? on.h : 0); part.push({ b: [...fireBox(o), zz, zz + 0.05], c: [226, 60, 20], a: 1, late: 1 }); });
      const all = f.walls.map(wallBox);
      let slab = null;
      if (all.length) { const s = all.reduce((a, v) => [Math.min(a[0], v[0]), Math.max(a[1], v[1]), Math.min(a[2], v[2]), Math.max(a[3], v[3])]); slab = { b: [...s, z + P.height, z + P.height + slab_()], c: [150, 150, 150], a: 0.16 }; if (i === 0) out.push({ storey: -1, b: [...s, -0.02, 0], c: [205, 200, 190], a: 1 }); }
      part.forEach(p => { p.storey = i; out.push(p); });
      if (slab) { slab.storey = i + 0.5; out.push(slab); }
    });
    return out;
  }
  const slab_ = () => slab();
  function draw3d(w, h, ink) {
    const list = solids();
    if (!list.length) { g.fillStyle = ink; g.font = '13px system-ui, sans-serif'; g.textAlign = 'center'; g.fillText('Nothing drawn yet.', w / 2, h / 2); return; }
    const e = extent(), cx = (e[0] + e[1]) / 2, cy = (e[2] + e[3]) / 2;
    const spin = (x, y) => { let u = x - cx, v = y - cy; for (let k = 0; k < turn; k++) [u, v] = [v, -u]; return [u, v]; };
    list.forEach(p => { const [a, b] = spin(p.b[0], p.b[2]), [c, d] = spin(p.b[1], p.b[3]); p.q = [Math.min(a, c), Math.max(a, c), Math.min(b, d), Math.max(b, d), p.b[4], p.b[5]]; });
    const flat = (u, v, z) => [(u - v) * 0.866, -(u + v) * 0.5 - z];
    let x0 = 1e9, x1 = -1e9, y0 = 1e9, y1 = -1e9;
    list.forEach(p => { for (const u of [p.q[0], p.q[1]]) for (const v of [p.q[2], p.q[3]]) for (const z of [p.q[4], p.q[5]]) { const [X, Y] = flat(u, v, z); x0 = Math.min(x0, X); x1 = Math.max(x1, X); y0 = Math.min(y0, Y); y1 = Math.max(y1, Y); } });
    const s = Math.min((w - 60) / (x1 - x0 || 1), (h - 60) / (y1 - y0 || 1)), ox = (w - (x1 + x0) * s) / 2, oy = (h - (y1 + y0) * s) / 2;
    const at = (u, v, z) => { const [X, Y] = flat(u, v, z); return [ox + X * s, oy + Y * s]; };
    list.sort((p, q) => p.storey - q.storey || (p.late || 0) - (q.late || 0) || (q.q[0] + q.q[1] + q.q[2] + q.q[3]) - (p.q[0] + p.q[1] + p.q[2] + p.q[3]) || p.q[4] - q.q[4]);
    const face = (pts, c, shade, a) => { g.beginPath(); pts.forEach((p, k) => (k ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath(); g.globalAlpha = a; g.fillStyle = `rgb(${c.map(v => Math.round(v * shade)).join(',')})`; g.fill(); g.globalAlpha = Math.min(1, a * 2.5); g.strokeStyle = 'rgba(40,40,40,.55)'; g.lineWidth = 0.6; g.stroke(); };
    list.forEach(p => {
      const [u0, u1, v0, v1, a, b] = p.q;
      face([at(u0, v0, a), at(u0, v1, a), at(u0, v1, b), at(u0, v0, b)], p.c, 0.8, p.a);
      face([at(u0, v0, a), at(u1, v0, a), at(u1, v0, b), at(u0, v0, b)], p.c, 0.62, p.a);
      face([at(u0, v0, b), at(u1, v0, b), at(u1, v1, b), at(u0, v1, b)], p.c, 1, p.a);
    });
    g.globalAlpha = 1; g.fillStyle = ink; g.font = '12px system-ui, sans-serif'; g.textAlign = 'left'; g.textBaseline = 'top';
    g.fillText(`${P.floors.length} storey${P.floors.length > 1 ? 's' : ''}, ${n3(e[1] - e[0])} x ${n3(e[3] - e[2])} x ${n3(z0(P.floors.length - 1) + P.height + slab())} m. Floors and roof are drawn see-through.`, 12, 10);
  }
  function show3d(on) {
    three = on; drag = null;
    $('fp3d').classList.toggle('active', on); $('fp2d').classList.toggle('active', !on); $('fpTurn').classList.toggle('d-none', !on);
    cv.style.cursor = on ? 'default' : (tool === 'select' ? 'default' : 'crosshair');
    if (on) draw(); else fit();
  }

  // ── drawing ──
  function draw() {
    const w = cv.clientWidth, h = cv.clientHeight, r = window.devicePixelRatio || 1;
    if (cv.width !== Math.round(w * r) || cv.height !== Math.round(h * r)) { cv.width = Math.round(w * r); cv.height = Math.round(h * r); }
    g.setTransform(r, 0, 0, r, 0, 0);
    const css = getComputedStyle(document.documentElement), ink = css.getPropertyValue('--text-primary').trim() || '#222', soft = css.getPropertyValue('--border-color').trim() || '#bbb';
    g.fillStyle = css.getPropertyValue('--bg-primary').trim() || '#fff'; g.fillRect(0, 0, w, h);
    if (three) { draw3d(w, h, ink); count(); return; }
    if (under && under.img) { const [ax, ay] = toS(under.x, under.y + under.h); g.globalAlpha = 0.45; g.drawImage(under.img, ax, ay, under.w * view.s, under.h * view.s); g.globalAlpha = 1; }
    const [wx0, wy0] = toW(0, h), [wx1, wy1] = toW(w, 0), step = view.s * P.cell >= 7 ? P.cell : (view.s >= 14 ? 0.5 : 1);
    g.lineWidth = 1;
    for (const big of [false, true]) {
      const d = big ? 1 : step;
      g.strokeStyle = soft; g.globalAlpha = big ? 0.75 : 0.3; g.beginPath();
      for (let x = Math.floor(wx0 / d) * d; x <= wx1; x += d) { const [sx] = toS(x, 0); g.moveTo(Math.round(sx) + .5, 0); g.lineTo(Math.round(sx) + .5, h); }
      for (let y = Math.floor(wy0 / d) * d; y <= wy1; y += d) { const [, sy] = toS(0, y); g.moveTo(0, Math.round(sy) + .5); g.lineTo(w, Math.round(sy) + .5); }
      g.stroke();
    }
    g.globalAlpha = 1;
    const box = (b, fill, line, lw = 1) => { const [x, y] = toS(b[0], b[3]); if (fill) { g.fillStyle = fill; g.fillRect(x, y, (b[1] - b[0]) * view.s, (b[3] - b[2]) * view.s); } if (line) { g.strokeStyle = line; g.lineWidth = lw; g.strokeRect(x, y, (b[1] - b[0]) * view.s, (b[3] - b[2]) * view.s); } };
    const text = (s, x, y, size = 11, colour = ink) => { const [sx, sy] = toS(x, y); g.fillStyle = colour; g.font = `${size}px system-ui, sans-serif`; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText(s, sx, sy); };
    const f = F(), sel = o => pick && pick.o === o;
    if (cur > 0) { g.globalAlpha = 0.22; P.floors[cur - 1].walls.forEach(v => box(wallBox(v), ink)); g.globalAlpha = 1; }
    f.rooms.forEach(o => { text(o.name || 'Room', (o.x1 + o.x2) / 2, (o.y1 + o.y2) / 2 + 0.15, 12); text(`${n3((o.x2 - o.x1) * (o.y2 - o.y1))} m²`, (o.x1 + o.x2) / 2, (o.y1 + o.y2) / 2 - 0.15, 10, soft); if (sel(o)) box([o.x1, o.x2, o.y1, o.y2], null, '#2f7fd0', 1.5); });
    (f.labels || []).forEach(o => text(o.name, o.x, o.y, 12));
    f.walls.forEach(o => { box(wallBox(o), sel(o) ? '#2f7fd0' : ink); if (view.s > 35 && len(o) >= 1) text(`${n3(len(o))} m`, (o.x1 + o.x2) / 2 + (horizontal(o) ? 0 : 0.35), (o.y1 + o.y2) / 2 + (horizontal(o) ? 0.28 : 0), 10, soft); });
    f.openings.forEach(o => { const b = openBox(o); if (!b) return; box(b, o.kind === 'door' ? '#e9dcc0' : '#9fd3ee', sel(o) ? '#2f7fd0' : '#555', sel(o) ? 2 : 1); });
    f.items.forEach(o => { const c = (FURNITURE.find(v => v[0] === o.kind) || [0, 0, 0, 0, [140, 140, 140]])[4]; box(itemBox(o), `rgba(${c.join(',')},.8)`, sel(o) ? '#2f7fd0' : '#333', sel(o) ? 2 : 1); if (view.s * Math.min(o.w, o.d) > 26) text(o.kind, o.x + o.w / 2, o.y + o.d / 2, 10, '#fff'); });
    f.fires.forEach(o => { box(fireBox(o), 'rgba(226,60,20,.85)', sel(o) ? '#2f7fd0' : '#7a1c00', sel(o) ? 2 : 1); text(`${n3(o.hrrpua * o.w * o.d)} kW`, o.x + o.w / 2, o.y + o.d + 0.18, 10, '#c2360f'); });
    if (drag && drag.kind === 'room') box([Math.min(drag.x0, drag.x), Math.max(drag.x0, drag.x), Math.min(drag.y0, drag.y), Math.max(drag.y0, drag.y)], null, '#2f7fd0', 1.5);
    if (drag && drag.kind === 'wall') { const [a, b2] = toS(drag.x0, drag.y0), [c2, d] = toS(drag.x, drag.y); g.strokeStyle = '#2f7fd0'; g.lineWidth = Math.max(2, thick() * view.s); g.beginPath(); g.moveTo(a, b2); g.lineTo(c2, d); g.stroke(); }
    if (drag && (drag.kind === 'room' || drag.kind === 'wall')) text(`${n3(Math.abs(drag.x - drag.x0))} x ${n3(Math.abs(drag.y - drag.y0))} m`, drag.x, drag.y + 0.3, 11, '#2f7fd0');
    if (scale2) scale2.pts.forEach(p => { const [sx, sy] = toS(p[0], p[1]); g.fillStyle = '#d4491c'; g.beginPath(); g.arc(sx, sy, 4, 0, 6.3); g.fill(); });
    const [ox, oy] = toS(0, 0); g.strokeStyle = '#c33'; g.lineWidth = 1.5; g.beginPath(); g.moveTo(ox, oy); g.lineTo(ox + 40, oy); g.stroke(); g.strokeStyle = '#2a2'; g.beginPath(); g.moveTo(ox, oy); g.lineTo(ox, oy - 40); g.stroke();
    text('x', (ox + 48 - view.ox) / view.s, 0, 11, '#c33'); text('y', 0, (cv.clientHeight - (oy - 48) - view.oy) / view.s, 11, '#2a2');
    count();
  }
  function count() {
    const n = cells(), fl = P.floors.reduce((a, v) => a + v.walls.length + v.items.length, 0);
    $('fpCount').textContent = n ? `${fl} blocks, about ${n >= 1e6 ? (n / 1e6).toFixed(1) + ' million' : n.toLocaleString('en-GB')} cells at ${P.cell} m${n > 2e6 ? ': a large case, think of a coarser cell.' : '.'}` : 'Nothing drawn yet.';
    ['fpModel', 'fpEditor', 'fpAsk', 'fpFds'].forEach(k => { $(k).disabled = !n; });
  }

  // ── selection form ──
  function form() {
    const el = $('fpSel');
    el.replaceChildren();
    if (!pick) { el.innerHTML = '<p class="fp-note">Nothing selected.</p>'; return; }
    const o = pick.o, row = (label, key, step = P.cell, kind = 'number') => {
      const l = document.createElement('label'), i = document.createElement('input');
      l.textContent = label + ' '; i.className = 'form-control form-control-sm'; i.type = kind; if (kind === 'number') i.step = step; i.value = o[key];
      i.addEventListener('change', () => { o[key] = kind === 'number' ? (+i.value || 0) : i.value.slice(0, 40); if (key === 'at') o.at = +(sn(o.at - o.w / 2) + o.w / 2).toFixed(4); else if (kind === 'number' && key !== 'hrrpua') o[key] = Math.max(key === 'sill' || key === 'x' || key === 'y' || key === 'at' ? -1e3 : P.cell, sn(o[key])); changed(); });
      l.append(i); el.append(l);
    };
    const title = document.createElement('p');
    title.className = 'fp-what'; title.textContent = pick.kind === 'item' ? o.kind : pick.kind === 'opening' ? o.kind : pick.kind;
    el.append(title);
    if (pick.kind === 'item') { row('x, m', 'x'); row('y, m', 'y'); row('Length, m', 'w'); row('Depth, m', 'd'); row('Height, m', 'h'); }
    if (pick.kind === 'fire') { row('x, m', 'x'); row('y, m', 'y'); row('Length, m', 'w'); row('Depth, m', 'd'); row('HRRPUA, kW/m²', 'hrrpua', 10); }
    if (pick.kind === 'opening') { row('Width, m', 'w'); row('Along the wall, m', 'at'); row('Bottom, m', 'sill'); row('Top, m', 'head'); }
    if (pick.kind === 'room') row('Name', 'name', 0, 'text');
    if (pick.kind === 'wall') {
      const l = document.createElement('label'), i = document.createElement('input'), b = document.createElement('button');
      l.textContent = 'Length, m '; i.className = 'form-control form-control-sm'; i.type = 'number'; i.step = P.cell; i.min = P.cell; i.value = n3(len(o)); l.append(i);
      b.type = 'button'; b.className = 'btn btn-sm btn-outline-secondary'; b.innerHTML = '<i class="bi bi-rulers"></i> Scale the plan'; b.title = 'Make this wall the length given, and everything else in proportion';
      b.addEventListener('click', () => { const k = +i.value / len(o); scalePlan(k); pick = null; form(); keep(); fit(); $('fpHint').textContent = `The plan was scaled by ${n3(k)}.`; });
      el.append(l, b);
    }
    const del = document.createElement('button');
    del.type = 'button'; del.className = 'btn btn-sm btn-outline-secondary'; del.innerHTML = '<i class="bi bi-trash"></i> Remove'; del.addEventListener('click', remove);
    el.append(del);
  }
  function remove() {
    if (!pick) return;
    const f = F(), o = pick.o;
    if (pick.kind === 'wall') { f.walls = f.walls.filter(v => v !== o); f.openings = f.openings.filter(v => v.wall !== o.id); }
    if (pick.kind === 'opening') f.openings = f.openings.filter(v => v !== o);
    if (pick.kind === 'item') { f.items = f.items.filter(v => v !== o); f.fires.forEach(v => { if (v.on === o.id) v.on = null; }); }
    if (pick.kind === 'fire') f.fires = f.fires.filter(v => v !== o);
    if (pick.kind === 'room') f.rooms = f.rooms.filter(v => v !== o);
    pick = null; changed(); form();
  }
  function changed() { keep(); draw(); }
  function floors() {
    const s = $('fpFloor');
    s.replaceChildren(...P.floors.map((_, i) => new Option(`${i + 1} of ${P.floors.length}`, i)));
    s.value = cur; $('fpDelFloor').disabled = P.floors.length < 2;
  }
  function fields() {
    $('fpName').value = P.name; $('fpCell').value = String(P.cell); $('fpHeight').value = P.height; $('fpWall').value = P.wall; $('fpTime').value = P.tEnd;
  }
  function fit() {
    const b = extent() || [0, 8, 0, 6], w = cv.clientWidth, h = cv.clientHeight;
    view.s = Math.max(8, Math.min(160, Math.min((w - 80) / (b[1] - b[0] || 1), (h - 80) / (b[3] - b[2] || 1))));
    view.ox = (w - (b[1] - b[0]) * view.s) / 2 - b[0] * view.s; view.oy = (h - (b[3] - b[2]) * view.s) / 2 - b[2] * view.s;
    draw();
  }

  // ── mouse ──
  const at = e => { const r = cv.getBoundingClientRect(); return toW(e.clientX - r.left, e.clientY - r.top); };
  cv.addEventListener('contextmenu', e => e.preventDefault());
  cv.addEventListener('pointerdown', e => {
    cv.focus();
    if (three) return;
    cv.setPointerCapture(e.pointerId);
    const [x, y] = at(e), X = sn(x), Y = sn(y), f = F();
    if (e.button !== 0 || e.shiftKey) { drag = { kind: 'pan', px: e.clientX, py: e.clientY }; return; }
    if (scale2) { scale2.pts.push([x, y]); if (scale2.pts.length === 2) askScale(); draw(); return; }
    if (tool === 'select') {
      pick = hit(x, y); form();
      if (pick && pick.kind !== 'opening') drag = { kind: 'move', x0: X, y0: Y, moved: false };
      else if (!pick) drag = { kind: 'pan', px: e.clientX, py: e.clientY };
    } else if (tool === 'room' || tool === 'wall') drag = { kind: tool, x0: X, y0: Y, x: X, y: Y };
    else if (tool === 'door' || tool === 'window') {
      const h = hit(x, y), w = h && (h.kind === 'wall' ? h.o : h.kind === 'opening' ? f.walls.find(v => v.id === h.o.wall) : null);
      if (w) {
        const wide = Math.min(tool === 'door' ? 0.9 : 1.2, sn(len(w) - 2 * P.cell));
        if (wide >= P.cell) {
          const from = Math.min(horizontal(w) ? w.x1 : w.y1, horizontal(w) ? w.x2 : w.y2), along = (horizontal(w) ? x : y) - from;
          const o = { id: nextId++, wall: w.id, kind: tool, w: wide, at: +(sn(Math.max(P.cell, Math.min(len(w) - wide - P.cell, along - wide / 2))) + wide / 2).toFixed(4), sill: tool === 'door' ? 0 : 1.0, head: Math.min(tool === 'door' ? 2.0 : 2.0, sn(P.height - P.cell)) };
          f.openings.push(o); pick = { kind: 'opening', o }; form(); changed();
        }
      }
    } else if (tool === 'item') {
      const k = FURNITURE[piece], o = { id: nextId++, kind: k[0], x: sn(x - k[1] / 2), y: sn(y - k[2] / 2), w: k[1], d: k[2], h: Math.min(k[3], sn(P.height)) };
      f.items.push(o); pick = { kind: 'item', o }; form(); changed();
    } else if (tool === 'fire') {
      const h = hit(x, y), on = h && h.kind === 'item' ? h.o : null, s = on ? Math.max(P.cell, sn(Math.min(0.5, on.w, on.d))) : 0.5;
      const o = { id: nextId++, x: sn(x - s / 2), y: sn(y - s / 2), w: s, d: s, hrrpua: 500, on: on ? on.id : null };
      if (on) { o.x = Math.max(on.x, Math.min(on.x + on.w - s, o.x)); o.y = Math.max(on.y, Math.min(on.y + on.d - s, o.y)); }
      f.fires.push(o); pick = { kind: 'fire', o }; form(); changed();
    }
    draw();
  });
  cv.addEventListener('pointermove', e => {
    if (!drag) return;
    if (drag.kind === 'pan') { view.ox += e.clientX - drag.px; view.oy -= e.clientY - drag.py; drag.px = e.clientX; drag.py = e.clientY; draw(); return; }
    const [x, y] = at(e), X = sn(x), Y = sn(y);
    if (drag.kind === 'room') { drag.x = X; drag.y = Y; }
    else if (drag.kind === 'wall') { if (Math.abs(X - drag.x0) >= Math.abs(Y - drag.y0)) { drag.x = X; drag.y = drag.y0; } else { drag.x = drag.x0; drag.y = Y; } }
    else if (drag.kind === 'move' && pick) {
      const dx = +(X - drag.x0).toFixed(4), dy = +(Y - drag.y0).toFixed(4), o = pick.o, f = F();
      if (!dx && !dy) return;
      const shift = (v, a, b) => { a.forEach(k => { v[k] = +(v[k] + dx).toFixed(4); }); b.forEach(k => { v[k] = +(v[k] + dy).toFixed(4); }); };
      if (pick.kind === 'wall') shift(o, ['x1', 'x2'], ['y1', 'y2']);
      else if (pick.kind === 'room') shift(o, ['x1', 'x2'], ['y1', 'y2']);
      else { shift(o, ['x'], ['y']); if (pick.kind === 'item') f.fires.filter(v => v.on === o.id).forEach(v => shift(v, ['x'], ['y'])); if (pick.kind === 'fire') { const on = f.items.find(v => inBox(itemBox(v), o.x + o.w / 2, o.y + o.d / 2)); o.on = on ? on.id : null; } }
      drag.x0 = X; drag.y0 = Y; drag.moved = true;
    }
    draw();
  });
  cv.addEventListener('pointerup', () => {
    const d = drag; drag = null;
    if (!d) return;
    if (d.kind === 'room' && d.x !== d.x0 && d.y !== d.y0) {
      const x1 = Math.min(d.x0, d.x), x2 = Math.max(d.x0, d.x), y1 = Math.min(d.y0, d.y), y2 = Math.max(d.y0, d.y);
      addWall(x1, y1, x2, y1); addWall(x1, y2, x2, y2); addWall(x1, y1, x1, y2); addWall(x2, y1, x2, y2);
      const o = { id: nextId++, x1, y1, x2, y2, name: `Room ${F().rooms.length + 1}` };
      F().rooms.push(o); pick = { kind: 'room', o }; form();
    }
    if (d.kind === 'wall') { const w = addWall(d.x0, d.y0, d.x, d.y); if (w) { pick = { kind: 'wall', o: w }; form(); } }
    if (d.kind === 'move' && d.moved) form();
    changed();
  });
  cv.addEventListener('wheel', e => {
    e.preventDefault();
    if (three) return;
    const r = cv.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top, [x, y] = toW(px, py);
    view.s = Math.max(6, Math.min(400, view.s * (e.deltaY < 0 ? 1.15 : 1 / 1.15)));
    view.ox = px - x * view.s; view.oy = cv.clientHeight - py - y * view.s;
    draw();
  }, { passive: false });
  cv.addEventListener('keydown', e => {
    if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); remove(); }
    else if (e.key === 'Escape') { pick = null; scale2 = null; setTool('select'); form(); draw(); }
    else if ((e.key === 'r' || e.key === 'R') && pick && pick.kind === 'item') { const o = pick.o; [o.w, o.d] = [o.d, o.w]; F().fires.filter(v => v.on === o.id).forEach(v => { v.x = Math.max(o.x, Math.min(o.x + o.w - v.w, v.x)); v.y = Math.max(o.y, Math.min(o.y + o.d - v.d, v.y)); }); form(); changed(); }
  });

  // ── picture to trace ──
  $('fpTrace').addEventListener('click', () => $('fpImage').click());
  $('fpImage').addEventListener('change', () => {
    const file = $('fpImage').files[0];
    if (!file) return;
    const img = new Image();
    img.onload = () => { const w = 10; under = { img, x: 0, y: 0, w, h: w * img.naturalHeight / img.naturalWidth }; $('fpScale').classList.remove('d-none'); fit(); $('fpHint').textContent = 'The picture is shown 10 m wide. Use "Set scale" to give it its true size.'; };
    img.src = URL.createObjectURL(file);
    $('fpImage').value = '';
  });
  $('fpScale').addEventListener('click', () => { if (under) { scale2 = { pts: [] }; setTool(tool); } });
  function askScale() {
    const [a, b] = scale2.pts, d = Math.hypot(b[0] - a[0], b[1] - a[1]), el = $('fpSel');
    el.innerHTML = '<p class="fp-what">Scale of the picture</p><label>True distance between the two points, m <input id="fpDist" type="number" step="0.01" min="0.01" class="form-control form-control-sm"></label><button type="button" class="btn btn-sm btn-danger" id="fpDistOk">Apply</button>';
    $('fpDist').focus();
    $('fpDistOk').addEventListener('click', () => {
      const real = +$('fpDist').value;
      if (real > 0 && d > 0) { const k = real / d; under.x = a[0] - (a[0] - under.x) * k; under.y = a[1] - (a[1] - under.y) * k; under.w *= k; under.h *= k; }
      scale2 = null; setTool(tool); form(); draw();
    });
  }

  // ── a CAD drawing or a building model as a plan ──
  $('fpImport').addEventListener('click', () => $('fpCad').click());
  $('fpCad').addEventListener('change', async () => {
    const files = [...$('fpCad').files].sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
    $('fpCad').value = '';
    if (!files.length) return;
    const was = JSON.stringify(P);
    try {
      const said = [];
      let made = [];
      for (const file of files) {
        $('fpHint').textContent = 'Reading ' + file.name + ' …';
        const sheet = /\.(pdf|png|jpe?g|tiff?|bmp|webp)$/i.test(file.name);
        const r = sheet
          ? await fetch('/api/agent/model/floorplan', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ content: await base64(file) }) })
          : await fetch('/api/agent/model/drawing', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: file.name, content: await file.text(), cell: P.cell }) });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(file.name + ': ' + (d.error || 'HTTP ' + r.status));
        if (d.kind === '3d' && files.length > 1) throw new Error('choose one building model, or several drawings, one for each storey');
        P.floors = [];
        said.push(d.kind === '3d' ? fromModel(d) : fromDrawing(d));
        if (sheet) said.push((d.scale_found ? `Scale 1:${d.scale} read from the sheet.` : 'No scale is written on the sheet: select a wall, give its true length and press "Scale the plan".') + (d.traced ? ' The picture was traced, so check the walls.' : ''));
        // what the reader left out or took on trust, without the note on the layers, which says nothing to check
        const care = (d.notes || []).filter(n => /check|left out|no plan|only the first/.test(n) && !/^the walls are/.test(n)).slice(0, 4);
        if (sheet && care.length) said.push('Note: ' + care.join('; ') + '.');
        made = made.concat(P.floors);
      }
      if (!made.length) throw new Error('no walls were found');
      P.floors = made;
      P.name = files[0].name.replace(/\.[^.]+$/, '').slice(0, 40);
      cur = 0; pick = null; ids(); fields(); floors(); form(); keep();
      show3d(P.floors.length > 1);
      $('fpHint').textContent = (files.length > 1 ? `${files.length} drawings as ${made.length} storeys. ` : '') + said.join(' ');
    } catch (e) { P = JSON.parse(was); ids(); fields(); floors(); form(); draw(); $('fpHint').textContent = 'Not imported: ' + e.message; }
  });
  async function base64(file) {     // the bytes of a file as text that JSON can carry
    const bytes = new Uint8Array(await file.arrayBuffer());
    let s = '';
    for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(s);
  }
  /* The whole plan larger or smaller by a factor, as when the scale of a sheet was not known. */
  function scalePlan(k) {
    if (!(k > 0) || !isFinite(k)) return;
    const m = v => sn(v * k), wide = v => Math.max(P.cell, sn(v * k));
    P.floors.forEach(f => {
      f.walls.forEach(w => { w.x1 = m(w.x1); w.y1 = m(w.y1); w.x2 = m(w.x2); w.y2 = m(w.y2); });
      f.openings.forEach(o => { o.w = wide(o.w); o.at = +(sn(o.at * k - o.w / 2) + o.w / 2).toFixed(4); });
      f.items.forEach(o => { o.x = m(o.x); o.y = m(o.y); o.w = wide(o.w); o.d = wide(o.d); });
      f.fires.forEach(o => { o.x = m(o.x); o.y = m(o.y); o.w = wide(o.w); o.d = wide(o.d); });
      f.rooms.forEach(o => { o.x1 = m(o.x1); o.y1 = m(o.y1); o.x2 = m(o.x2); o.y2 = m(o.y2); });
      (f.labels || []).forEach(o => { o.x = +(o.x * k).toFixed(2); o.y = +(o.y * k).toFixed(2); });
      f.walls = f.walls.filter(w => w.x1 !== w.x2 || w.y1 !== w.y2);
      f.openings = f.openings.filter(o => f.walls.some(w => w.id === o.wall));
    });
  }
  const MAX_WALL = 0.6;            // a rectangle thinner than this is a wall drawn with its thickness
  function median(list, otherwise) { const s = list.slice().sort((a, b) => a - b); return s.length ? s[Math.floor(s.length / 2)] : otherwise; }
  /* A box in plan as a wall along its long side; returns its thickness. */
  function boxWall(f, b) {
    const dx = b[1] - b[0], dy = b[3] - b[2];
    if (dx >= dy) addWallTo(f, sn(b[0] + dy / 2), sn((b[2] + b[3]) / 2), sn(b[1] - dy / 2), sn((b[2] + b[3]) / 2));
    else addWallTo(f, sn((b[0] + b[1]) / 2), sn(b[2] + dx / 2), sn((b[0] + b[1]) / 2), sn(b[3] - dx / 2));
    return Math.min(dx, dy);
  }
  function addWallTo(f, x1, y1, x2, y2) { const keepCur = cur; cur = P.floors.indexOf(f); const w = addWall(x1, y1, x2, y2); cur = keepCur; return w; }
  /* The storey that a layer's name gives (0 the ground floor, -1 a basement), or null if it names none. */
  function levelOf(name) {
    const s = ' ' + name.toLowerCase().replace(/[_\-.]+/g, ' ') + ' ';
    let m;
    if ((m = s.match(/\b(?:basement|cellar)\s*(\d)?\b/)) || (m = s.match(/\sb\s?(\d)\s/))) return -(+(m[1] || 1));
    if (/\b(?:ground|gf|g f|eg)\b/.test(s)) return 0;
    const words = ['first', 'second', 'third', 'fourth', 'fifth', 'sixth', 'seventh', 'eighth', 'ninth', 'tenth'];
    for (let k = 0; k < words.length; k++) if (new RegExp('\\b' + words[k] + '\\b').test(s)) return k + 1;
    if ((m = s.match(/\b(?:floor|level|storey|story|lvl|fl|og|l|f)\s?0*(\d{1,2})\b/)) || (m = s.match(/\b0*(\d{1,2})\s?(?:st|nd|rd|th)?\s?(?:floor|level|storey|story|fl|f|og)\b/))) return +m[1];
    return null;
  }
  /* Groups of boxes that lie apart from each other by more than the gap: the plans of a sheet that shows several. */
  function apart(els, gap) {
    const of = els.map((_, i) => i), find = i => { while (of[i] !== i) { of[i] = of[of[i]]; i = of[i]; } return i; };
    for (let i = 0; i < els.length; i++) for (let j = i + 1; j < els.length; j++) {
      const a = els[i].b, b = els[j].b;
      if (a[0] <= b[1] + gap && b[0] <= a[1] + gap && a[2] <= b[3] + gap && b[2] <= a[3] + gap) of[find(i)] = find(j);
    }
    const groups = new Map();
    els.forEach((e, i) => { const k = find(i); if (!groups.has(k)) groups.set(k, []); groups.get(k).push(e); });
    return [...groups.values()];
  }
  /* A 2-D drawing: lines along the axes and thin rectangles are walls, other rectangles are rooms, door and window layers
     are openings. Layers named by floor, or plans that lie apart on the sheet, become storeys one above the other. */
  function fromDrawing(d) {
    const span = Math.max(d.bounds[1] - d.bounds[0], d.bounds[3] - d.bounds[2]), k = d.metres_per_unit || (span > 200 ? 0.001 : 1), els = [];
    for (const layer of d.layers) {
      const cut = /door/i.test(layer.name) ? 'door' : /window|glaz/i.test(layer.name) ? 'window' : /opening/i.test(layer.name) ? 'door' : '', level = levelOf(layer.name);
      for (const r of layer.rects) els.push({ layer: layer.name, level, cut, rect: true, b: [r[0] * k, r[1] * k, r[2] * k, r[3] * k] });
      for (const w of layer.labels || []) els.push({ layer: layer.name, level, label: String(w.text).slice(0, 40), b: [w.u * k, w.u * k, w.v * k, w.v * k] });
      for (const l of layer.lines) els.push({ layer: layer.name, level, cut, rect: false, line: [l[0] * k, l[1] * k, l[2] * k, l[3] * k], b: [Math.min(l[0], l[2]) * k, Math.max(l[0], l[2]) * k, Math.min(l[1], l[3]) * k, Math.max(l[1], l[3]) * k] });
    }
    let groups, how = '', left = 0;
    const levels = [...new Set(els.map(e => e.level).filter(v => v !== null))].sort((a, b) => a - b);
    if (levels.length > 1) {
      groups = levels.map(v => els.filter(e => e.level === v));
      left = els.filter(e => e.level === null).length;
      how = ` on ${levels.length} storeys by the names of the layers`;
    } else {
      const found = els.length <= 4000 ? apart(els, Math.max(1, 0.03 * span * k)) : [els];
      groups = found.filter(g => g.length >= 3);
      if (groups.length > 1) { left = els.length - groups.reduce((a, g) => a + g.length, 0); how = ` on ${groups.length} storeys, one for each plan of the sheet from left to right`; }
      else groups = [els];
      const corner = g => [Math.min(...g.map(e => e.b[0])), Math.min(...g.map(e => e.b[2]))];
      groups.sort((a, b) => corner(a)[0] - corner(b)[0] || corner(a)[1] - corner(b)[1]);
    }
    const widths = [];
    let skew = 0, walls = 0, made = 0;
    // layers named by floor share one origin; plans side by side are each moved to their own corner
    const all = levels.length > 1 ? [Math.min(...els.map(e => e.b[0])), Math.min(...els.map(e => e.b[2]))] : null;
    for (const g of groups) {
      const f = blank(), u0 = all ? all[0] : Math.min(...g.map(e => e.b[0])), v0 = all ? all[1] : Math.min(...g.map(e => e.b[2])), cuts = [];
      P.floors.push(f);
      for (const e of g) {
        const b = [e.b[0] - u0, e.b[1] - u0, e.b[2] - v0, e.b[3] - v0];
        if (e.label) { f.labels.push({ x: +b[0].toFixed(2), y: +b[2].toFixed(2), name: e.label }); continue; }
        if (e.cut && e.rect) { cuts.push([e.cut, b]); continue; }
        if (!e.rect) { const a = [sn(e.line[0] - u0), sn(e.line[1] - v0), sn(e.line[2] - u0), sn(e.line[3] - v0)]; if (a[0] === a[2] || a[1] === a[3]) addWallTo(f, ...a); else skew++; continue; }
        if (Math.min(b[1] - b[0], b[3] - b[2]) <= MAX_WALL) widths.push(boxWall(f, b));
        else { const [x1, x2, y1, y2] = b.map(sn); addWallTo(f, x1, y1, x2, y1); addWallTo(f, x1, y2, x2, y2); addWallTo(f, x1, y1, x1, y2); addWallTo(f, x2, y1, x2, y2); f.rooms.push({ id: nextId++, x1, y1, x2, y2, name: e.layer.slice(0, 40) }); }
      }
      if (widths.length) P.wall = Math.max(0.05, +median(widths, P.wall).toFixed(2));
      made += cuts.filter(([kind, b]) => cutIn(f, kind, b, kind === 'door' ? 0 : 1.0, 2.0)).length;
      walls += f.walls.length;
    }
    P.floors = P.floors.filter(f => f.walls.length);
    return `${walls} walls and ${made} doors and windows from the drawing${how}, one unit taken as ${+Number(k).toPrecision(4)} m`
      + (left ? `; ${left} pieces that belong to no storey were left out` : '') + (skew ? `; ${skew} lines not along x or y were left out.` : '.');
  }
  /* An opening where the box b lies on a wall of the storey; false if no wall is there or one is cut there already. */
  function cutIn(f, kind, b, sill, head) {
    const cx = (b[0] + b[1]) / 2, cy = (b[2] + b[3]) / 2, w = f.walls.find(v => inBox(wallBox(v), cx, cy, 0.15));
    if (!w) return false;
    const from = Math.min(horizontal(w) ? w.x1 : w.y1, horizontal(w) ? w.x2 : w.y2), wide = sn(horizontal(w) ? b[1] - b[0] : b[3] - b[2]), at = +(sn((horizontal(w) ? cx : cy) - from - wide / 2) + wide / 2).toFixed(4);   // the edges are on the grid, not the middle
    if (wide < P.cell || f.openings.some(o => o.wall === w.id && Math.abs(o.at - at) < (o.w + wide) / 2)) return false;
    f.openings.push({ id: nextId++, wall: w.id, kind, w: wide, at, sill: Math.max(0, sn(sill)), head: Math.min(sn(P.height), sn(head)) });
    return true;
  }
  function fromModel(d) {          // a building model: walls, doors, windows and furniture by storey
    const boxes = cls => d.layers.filter(l => cls.test(l.name)).flatMap(l => l.items.flatMap(i => i.boxes));
    const walls = boxes(/^IfcWall/i), x0 = d.bounds[0], y0 = d.bounds[2];
    if (!walls.length) throw new Error('the model has no walls');
    const levels = [...new Set(walls.map(b => Math.round(b[4] * 2) / 2))].sort((a, b) => a - b);
    const level = z => { let best = 0; levels.forEach((v, i) => { if (Math.abs(v - z) < Math.abs(levels[best] - z)) best = i; }); return best; };
    const under = z => { let best = 0; levels.forEach((v, i) => { if (v <= z + 0.25) best = i; }); return best; };
    const flat = b => [b[0] - x0, b[1] - x0, b[2] - y0, b[3] - y0], widths = [];
    P.floors = levels.map(() => blank());
    P.height = Math.max(1.5, Math.min(10, sn(median(walls.map(b => b[5] - b[4]), 2.4))));
    let turned = 0;
    d.layers.filter(l => /^IfcWall/i.test(l.name)).forEach(l => l.items.forEach(item => {
      const straight = item.boxes.length === 1 && Math.min(item.boxes[0][1] - item.boxes[0][0], item.boxes[0][3] - item.boxes[0][2]) <= MAX_WALL * 1.5;
      if (straight) { widths.push(boxWall(P.floors[level(item.boxes[0][4])], flat(item.boxes[0]))); return; }
      turned++;                    // a turned or curved wall comes as the blocks that cover it
      item.boxes.forEach(b => { const q = flat(b).map(sn); if (q[1] > q[0] && q[3] > q[2]) P.floors[level(b[4])].items.push({ id: nextId++, kind: 'Block', x: q[0], y: q[2], w: +(q[1] - q[0]).toFixed(4), d: +(q[3] - q[2]).toFixed(4), h: Math.max(P.cell, sn(b[5] - b[4])) }); });
    }));
    P.wall = Math.max(0.05, +median(widths, P.wall).toFixed(2));
    let cut = 0;
    for (const [cls, kind] of [[/^IfcDoor/i, 'door'], [/^IfcWindow/i, 'window'], [/^IfcOpening/i, '']]) {
      boxes(cls).forEach(b => { const i = under(b[4]), sill = b[4] - levels[i]; if (cutIn(P.floors[i], kind || (sill < 0.3 ? 'door' : 'window'), flat(b), sill, b[5] - levels[i])) cut++; });
    }
    let pieces = 0;
    boxes(/^IfcFurni|^IfcSystemFurniture/i).forEach(b => {
      const i = under(b[4]), q = flat(b).map(sn);
      if (q[1] - q[0] < P.cell || q[3] - q[2] < P.cell) return;
      P.floors[i].items.push({ id: nextId++, kind: 'Box', x: q[0], y: q[2], w: +(q[1] - q[0]).toFixed(4), d: +(q[3] - q[2]).toFixed(4), h: Math.max(P.cell, Math.min(sn(P.height), sn(b[5] - levels[i]))) });
      pieces++;
    });
    return `${P.floors.length} storey${P.floors.length > 1 ? 's' : ''}, ${P.floors.reduce((a, f) => a + f.walls.length, 0)} walls, ${cut} doors and windows, ${pieces} pieces of furniture from the model` + (turned ? `; ${turned} turned or curved wall${turned > 1 ? 's are' : ' is'} drawn as blocks.` : '.');
  }

  // ── bars and buttons ──
  $('fpFloor').addEventListener('change', () => { cur = +$('fpFloor').value; pick = null; form(); draw(); });
  $('fpAddFloor').addEventListener('click', () => { P.floors.push(blank()); cur = P.floors.length - 1; pick = null; floors(); form(); changed(); });
  $('fpCopyFloor').addEventListener('click', () => {
    const copy = JSON.parse(JSON.stringify(F())), map = {};
    [...copy.walls, ...copy.items].forEach(o => { map[o.id] = nextId; o.id = nextId++; });
    copy.openings.forEach(o => { o.id = nextId++; o.wall = map[o.wall]; });
    copy.fires = []; copy.rooms.forEach(o => { o.id = nextId++; });
    P.floors.push(copy); cur = P.floors.length - 1; pick = null; floors(); form(); changed();
  });
  $('fpDelFloor').addEventListener('click', () => { if (P.floors.length > 1) { P.floors.splice(cur, 1); cur = Math.min(cur, P.floors.length - 1); pick = null; floors(); form(); changed(); } });
  $('fpFit').addEventListener('click', () => (three ? draw() : fit()));
  $('fp2d').addEventListener('click', () => show3d(false));
  $('fp3d').addEventListener('click', () => show3d(true));
  $('fpTurn').addEventListener('click', () => { turn = (turn + 1) % 4; draw(); });
  $('fpName').addEventListener('change', () => { P.name = $('fpName').value.slice(0, 40); keep(); });
  $('fpCell').addEventListener('change', () => { P.cell = +$('fpCell').value; changed(); });
  $('fpHeight').addEventListener('change', () => { P.height = Math.max(1.5, Math.min(10, sn(+$('fpHeight').value || 2.4))); fields(); changed(); });
  $('fpWall').addEventListener('change', () => { P.wall = Math.max(0.05, Math.min(1, +$('fpWall').value || 0.2)); fields(); changed(); });
  $('fpTime').addEventListener('change', () => { P.tEnd = Math.max(1, Math.min(36000, +$('fpTime').value || 300)); fields(); keep(); });
  const fileName = () => ((P.name || 'floor_plan').replace(/[^A-Za-z0-9_]/g, '_') || 'floor_plan');
  const hand = () => { const text = fds(); sessionStorage.setItem('fds_editor', JSON.stringify({ name: fileName() + '.fds', text, base: text })); sessionStorage.removeItem('fds_model'); return text; };
  const save = (name, text, type) => { const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([text], { type })); a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000); };
  $('fpModel').addEventListener('click', () => { hand(); window.open('/model', '_blank'); });
  $('fpEditor').addEventListener('click', () => { hand(); window.open('/editor', '_blank'); });
  $('fpAsk').addEventListener('click', () => {
    const text = hand();
    sessionStorage.setItem('fds_agent_file', JSON.stringify({ name: fileName() + '.fds', text }));
    sessionStorage.setItem('fds_agent_ask', 'Check this input file drawn as a floor plan and say what it still needs before it can be run.');
    location.href = '/agent';
  });
  $('fpFds').addEventListener('click', () => save(fileName() + '.fds', fds(), 'text/plain'));
  $('fpSave').addEventListener('click', () => save(fileName() + '.plan.json', JSON.stringify(P, null, 1), 'application/json'));
  $('fpLoad').addEventListener('click', () => $('fpLoadFile').click());
  $('fpLoadFile').addEventListener('change', async () => {
    const file = $('fpLoadFile').files[0];
    if (!file) return;
    try {
      const got = JSON.parse(await file.text());
      if (!got || !Array.isArray(got.floors) || !got.floors.length) throw new Error('not a plan');
      got.floors = got.floors.map(f => Object.assign(blank(), f));
      P = Object.assign({ name: 'floor_plan', cell: 0.1, height: 2.4, wall: 0.2, tEnd: 300 }, got);
      cur = 0; pick = null; ids(); fields(); floors(); form(); keep(); show3d(false);
    } catch (e) { $('fpHint').textContent = 'That file is not a saved plan.'; }
    $('fpLoadFile').value = '';
  });
  $('fpNew').addEventListener('click', () => { P = { name: 'floor_plan', cell: 0.1, height: 2.4, wall: 0.2, tEnd: 300, floors: [blank()] }; cur = 0; pick = null; under = null; $('fpScale').classList.add('d-none'); fields(); floors(); form(); keep(); fit(); });

  new ResizeObserver(draw).observe(cv);
  window.fdsFloorPlan = { fds, plan: () => P };          // for the page's own checks
  fields(); floors(); form(); setTool('select'); fit();
})();
