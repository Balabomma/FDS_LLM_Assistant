/* Results in the Model workspace: the runs started here and other cases, their heat release rate and device curves,
   the other viewers of the webapp, and questions to the assistant about the output. It uses the routes that the
   viewers and the Runs page use; nothing here changes them. */
(() => {
  'use strict';
  const M = window.FdsModel;
  if (!M) return;
  const { el, button, post } = M.ui;
  const $ = id => document.getElementById(id);
  const MAX_CURVES = 8, AGAIN = 30000;        // a running case is read again every 30 s
  let read = 0;
  let runs = [], path = '', info = null, devices = [], columns = [], timer = null, busy = 0, picked = false, filter = '';
  const chosen = new Set();

  async function get(url) {
    const r = await fetch(url), d = await r.json().catch(() => ({}));
    if (!r.ok || d.error) throw new Error(d.error || 'HTTP ' + r.status);
    return d;
  }
  const visible = () => !$('moResults').closest('[data-pane]').classList.contains('d-none');
  const span = s => s > 5400 ? (s / 3600).toFixed(1) + ' h' : s > 90 ? Math.round(s / 60) + ' min' : Math.round(s) + ' s';
  const runOf = p => runs.find(r => r.smv && r.smv === p);
  const kept = () => { try { return localStorage.getItem('fds_sim_path') || ''; } catch (e) { return ''; } };
  const note = (t, cls) => { $('moResNote').className = 'mo-hint' + (cls ? ' ' + cls : ''); $('moResNote').textContent = t || ''; };

  // ── the list of cases ──
  function cases() {
    const box = $('moResCase'), other = kept();
    box.replaceChildren(el('option', '', 'Choose a run or a case…'));
    box.firstChild.value = '';
    for (const r of runs) {
      const at = r.time_s == null ? 'no time step yet' : `${r.time_s} of ${r.t_end} s`;
      const o = el('option', '', `${r.chid} · ${r.state}, ${at}` + (r.smv ? '' : ' · no output yet'));
      o.value = r.smv || '';
      o.disabled = !r.smv;
      box.append(o);
    }
    if (other && !runOf(other)) { const o = el('option', '', 'Loaded in the viewers: ' + other.split(/[\\/]/).pop()); o.value = other; box.append(o); }
    if (path && ![...box.options].some(o => o.value === path)) { const o = el('option', '', path.split(/[\\/]/).pop()); o.value = path; box.append(o); }
    box.value = path;
  }
  async function refresh(first) {
    try { runs = (await get('/api/agent/runs')).runs || []; } catch (e) { runs = []; note('The runs could not be listed: ' + e.message, 'mo-error'); }
    cases();
    // the newest run of this model is what one wants to see after "Run"
    if (!path && !picked) {
      const mine = runs.find(r => r.smv && r.chid === M.chid()) || (first ? null : runs.find(r => r.smv));
      if (mine) { open(mine.smv); return; }
    }
    if (!path && runs.some(r => r.state === 'running' && !r.smv)) note('The run has started. Its output appears here as soon as FDS has written the first files.');
    progress();
    const now = runOf(path);
    if (now && now.state === 'running' && visible() && Date.now() - read > AGAIN) { open(path, true); return; }
    clearTimeout(timer);
    if (visible() && runs.some(r => r.state === 'running')) timer = setTimeout(refresh, 5000);
  }
  function progress() {
    const r = runOf(path), box = $('moResRun');
    box.replaceChildren();
    if (!r) return;
    const done = r.time_s == null ? 0 : (r.time_s - r.t_begin) / (r.t_end - r.t_begin);
    const bar = el('progress'); bar.max = 1; bar.value = done; bar.setAttribute('aria-label', 'Progress of the run');
    box.append(el('span', 'mo-state mo-' + r.state, r.state), bar,
      el('span', '', (r.time_s == null ? 'no time step yet' : `${r.time_s} of ${r.t_end} s`) + (r.left_s ? `, about ${span(r.left_s)} left` : '')));
    if (r.state === 'running') {
      box.append(button('Stop', async e => { e.target.disabled = true; try { await post('/api/agent/runs/stop', { name: r.name }); refresh(); } catch (x) { note(x.message, 'mo-error'); } }),
        button('Read again', () => open(path, true)));
    }
    if (r.error) box.append(el('span', 'mo-error', 'FDS says: ' + r.error));
    if (box.dataset.state === 'running' && r.state !== 'running') open(path, true);        // it has just ended: show all of it
    box.dataset.state = r.state;
  }

  // ── one case ──
  async function open(p, again) {
    if (!p) { path = ''; info = null; devices = []; columns = []; chosen.clear(); picked = true; cases(); draw(); return; }
    const mine = ++busy;
    read = Date.now();
    if (!again) note('Reading the output files…');
    try {
      if (again) await post('/api/reload', { path: p }).catch(() => {});
      const d = await post('/api/load', { path: p });
      if (mine !== busy) return;
      if (d.success === false) throw new Error(d.error || 'the case could not be read');
      if (path !== d.path && path !== p) chosen.clear();
      path = runOf(p) ? p : d.path; info = d.info;
      try { localStorage.setItem('fds_sim_path', d.path); localStorage.setItem('fds_sim_chid', d.info.chid || ''); } catch (e) { /* the viewers then ask for the case */ }
      const [h, v] = await Promise.all([get('/api/hrr?path=' + encodeURIComponent(d.path)).catch(() => ({ columns: [] })),
                                        get('/api/devices?path=' + encodeURIComponent(d.path)).catch(() => [])]);
      if (mine !== busy) return;
      columns = (h.columns || []).filter(c => c !== 'Time');
      devices = Array.isArray(v) ? v : [];
      for (const id of [...chosen]) if (!devices.some(x => x.id === id && x.has_data)) chosen.delete(id);
      note('');
    } catch (e) {
      if (mine !== busy) return;
      info = null; devices = []; columns = [];
      note('The results could not be read: ' + e.message, 'mo-error');
    }
    cases(); draw(); progress(); M.redraw();
    clearTimeout(timer);
    if (visible() && runs.some(r => r.state === 'running')) timer = setTimeout(refresh, 5000);
  }
  const real = () => (runOf(path) ? kept() : path) || path;       // the CHID.smv that the routes read

  function picture(box, call, alt) {
    const mine = box.dataset.call = String(Math.random());
    if (!box.querySelector('img')) box.replaceChildren(el('p', 'mo-hint', 'Drawing…'));       // a curve stays until its newer one is there
    call().then(d => {
      if (box.dataset.call !== mine) return;
      const img = el('img'); img.src = /^data:/.test(d.image_b64) ? d.image_b64 : 'data:image/png;base64,' + d.image_b64; img.alt = alt; img.title = 'Click to enlarge';
      img.onclick = () => large(img.src, alt);
      box.replaceChildren(img);
    }).catch(e => { if (box.dataset.call === mine) box.replaceChildren(el('p', 'mo-hint mo-error', e.message)); });
  }
  function large(src, alt) {
    const box = $('moPlot'), img = el('img'); img.src = src; img.alt = alt;
    box.replaceChildren(button('Close', () => box.classList.add('d-none')), img);
    box.classList.remove('d-none');
  }
  function curves() {
    const box = $('moResDevc');
    questions();
    if (!chosen.size) { box.replaceChildren(el('p', 'mo-hint', devices.some(d => d.has_data) ? 'Tick devices in the list, or select a device in the model and press "Plot the result".' : 'This case has no device results.')); return; }
    picture(box, () => post('/api/device/render', { path: real(), device_ids: [...chosen] }), 'Device results: ' + [...chosen].join(', '));
  }
  function list() {
    const box = $('moResList'), words = filter.toLowerCase();
    box.replaceChildren();
    for (const d of devices.filter(d => !words || (d.id + ' ' + d.quantity).toLowerCase().includes(words))) {
      const tick = el('input'); tick.type = 'checkbox'; tick.checked = chosen.has(d.id); tick.disabled = !d.has_data;
      tick.onchange = () => {
        if (tick.checked && chosen.size >= MAX_CURVES) { tick.checked = false; note(`At most ${MAX_CURVES} curves in one plot; the Devices page compares more.`); return; }
        tick.checked ? chosen.add(d.id) : chosen.delete(d.id);
        curves();
      };
      const name = el('a', '', d.id); name.href = '#'; name.title = 'Show this device in the model';
      name.onclick = e => { e.preventDefault(); if (!M.selectId('DEVC', d.id)) note(`The model has no device called ${d.id}.`); };
      box.append(el('label', 'mo-res-item' + (d.has_data ? '' : ' mo-off'), [tick, name, el('span', 'mo-hint', ` ${d.quantity}${d.unit ? ' (' + d.unit + ')' : ''}${d.has_data ? '' : ' · no data'}`)]));
    }
    if (!box.childNodes.length) box.append(el('p', 'mo-hint', devices.length ? 'No device matches.' : 'No devices.'));
  }
  function questions() {
    const ask = $('moResAsk'), r = runOf(path);
    ask.replaceChildren();
    if (!info) return;
    ask.append(button('Summarise the results', () => M.ask('Summarise the results of this run: the peak heat release rate and when it occurs, and what the devices show.', 'Summarise the results', real())));
    if (chosen.size) ask.append(button('Explain the plotted devices', () => M.ask(`What do the devices ${[...chosen].join(', ')} show over the run? Give their peak values and times.`, 'Explain the plotted devices', real())));
    if (r && r.state !== 'finished') ask.append(button(r.state === 'failed' ? 'Debug this run' : 'How is the run going?', () => M.ask(`Debug the run "${r.folder}"`, r.state === 'failed' ? 'Debug this run' : 'How is the run going?', '')));
  }
  function heading() {
    const head = $('moResInfo');
    head.replaceChildren();
    if (!info) return;
    head.append(el('strong', '', info.chid), el('span', 'mo-hint', ` ${info.meshes} mesh${info.meshes === 1 ? '' : 'es'}`));
    if (info.chid && M.chid() && info.chid !== M.chid()) head.append(el('span', 'mo-hint mo-warning', ` These are results of ${info.chid}; the model is ${M.chid()}.`));
    (info.load_errors || []).slice(0, 2).forEach(t => head.append(el('div', 'mo-hint mo-warning', ('Not read: ' + (typeof t === 'string' ? t : [t.kind || t.type || t.name, t.error || t.message || t.text].filter(Boolean).join(': ') || 'part of the output')).slice(0, 200))));
  }
  function draw() {
    const links = $('moResLinks');
    $('moResInfo').replaceChildren(); links.replaceChildren(); $('moResAsk').replaceChildren();
    $('moResBody').classList.toggle('d-none', !info);
    if (!info) { $('moResEmpty').classList.remove('d-none'); return; }
    $('moResEmpty').classList.add('d-none');
    heading();
    const pages = [['Overview', '/overview', 1], ['Heat release', '/hrr', info.n_hrr_columns], ['Devices', '/devices', info.n_devices], ['Slices', '/slices', info.n_slices],
      ['Boundaries', '/boundaries', info.n_obstructions], ['Smoke 3D', '/smoke3d', info.n_smoke3d], ['Profiles', '/profiles', info.n_profiles], ['Plot3D', '/plot3d', info.n_plot3d],
      ['Particles', '/particles', info.n_particles], ['Isosurfaces', '/isosurfaces', info.n_isosurfaces], ['3-D smoke and fire', '/smokeview', 1], ['3-D, see-through walls', '/smokeview#see=0.25', 1]];
    for (const [label, href, n] of pages) {
      if (!n) continue;
      const a = el('a', 'btn btn-sm btn-outline-secondary', label + (n > 1 ? ` (${n})` : '')); a.href = href; a.target = '_blank'; a.rel = 'noopener';
      links.append(a);
    }
    questions();
    const hrr = $('moResHrr');
    const col = columns.includes('HRR') ? 'HRR' : columns[0];
    if (col) picture(hrr, () => post('/api/hrr/render', { path: real(), columns: [col] }), 'Heat release rate');
    else hrr.replaceChildren(el('p', 'mo-hint', 'No heat release rate file yet.'));
    list(); curves();
  }

  // ── what the rest of the page calls ──
  window.FdsResults = {
    has: id => devices.some(d => d.id === id && d.has_data),
    plot: id => { chosen.clear(); chosen.add(id); M.tab('results'); list(); curves(); },
    heading,
    show: () => { M.tab('results'); picked = false; path = ''; refresh(); },
    state: () => ({ path, info, devices, columns, runs, chosen: [...chosen] })
  };
  $('moResCase').addEventListener('change', e => { picked = true; open(e.target.value); });
  $('moResRefresh').addEventListener('click', () => { path ? open(path, true) : refresh(); if (path) refresh(); });
  $('moResOpen').addEventListener('submit', e => { e.preventDefault(); const p = $('moResPath').value.trim(); if (p) { picked = true; open(p); } });
  $('moResFilter').addEventListener('input', e => { filter = e.target.value; list(); });
  document.addEventListener('fdsmodel:tab', e => { if (e.detail === 'results') { heading(); refresh(!runs.length); } else clearTimeout(timer); });
})();
