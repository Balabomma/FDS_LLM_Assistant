/* The question before a run: what the input needs, what the computer has free, how many MPI processes, and the boundaries. */
(function () {
  'use strict';
  const M = window.FdsModel, D = typeof FdsDoc !== 'undefined' ? FdsDoc : null, $ = id => document.getElementById(id);
  if (!M || !D || !$('moRun')) return;
  const { el, post } = M.ui;
  const TINT = { open: '#78b4ff', wall: '#b0b8c6', blocked: '#7d8597', fire: '#e23e2e', 'flow in': '#46aa5a', 'flow out': '#d9a441', mirror: '#b07aa1', periodic: '#76b7b2', hvac: '#9c755f' };
  const WORD = { open: 'open', wall: 'solid wall', blocked: 'covered by an obstruction', fire: 'burner', 'flow in': 'air blown in', 'flow out': 'air drawn out', mirror: 'mirror', periodic: 'periodic', hvac: 'HVAC' };
  let plan = null, asked = 0;

  /* MPI_PROCESS for n processes: in the order of the file, without gaps, mesh 1 on process 0 (FDS errors 114 to 118),
     and with about the same number of cells on each. One process needs no MPI_PROCESS at all. */
  function shares(meshes, n) {
    if (n <= 1) return meshes.map(() => null);
    const total = meshes.reduce((s, m) => s + m.cells, 0) || 1, out = [];
    let before = 0, rank = 0;
    meshes.forEach((m, k) => {
      const want = Math.min(n - 1, Math.floor((before + m.cells / 2) / (total / n)));
      if (k > 0) rank = Math.max(rank, Math.min(rank + 1, want));
      if (k > 0 && meshes.length - k <= n - 1 - rank) rank += 1;         // every process must get a mesh
      out.push(rank); before += m.cells;
    });
    return out;
  }
  const inFile = () => plan.assigned ? Math.max(...plan.meshes.map(m => m.process)) + 1 : 0;
  function withProcesses(text, n) {
    // multiplied meshes are left alone, and so is a numbering of your own when it gives the chosen number of processes
    if (plan.meshes.some(m => m.mult)) return { text, ranks: plan.meshes.map(() => null) };
    if (n > 1 && n === inFile()) return { text, ranks: plan.meshes.map(m => m.process) };
    const ranks = shares(plan.meshes, n);
    let next = text;
    plan.meshes.forEach((m, k) => {
      const recs = D.scan(next).filter(r => r.group === 'MESH' && !r.disabled);
      if (recs[k]) next = D.setParam(next, recs[k], 'MPI_PROCESS', ranks[k] == null ? '' : String(ranks[k]));
    });
    return { text: next, ranks };
  }
  const chosen = () => Math.max(1, Math.min(plan.most_processes, +($('moRunN') || {}).value || 1));
  const multiplied = () => plan.meshes.some(m => m.mult);

  async function question() {
    const mine = ++asked, box = $('moRunQ'), n = chosen(), made = withProcesses(M.state().text, n);
    const cells = made.ranks.map((r, k) => [r || 0, plan.meshes[k].cells]).reduce((a, [r, c]) => { a[r] = (a[r] || 0) + c; return a; }, []);
    $('moRunSplit').textContent = n > 1 ? `Cells per process: ${Array.from(cells, c => (c || 0).toLocaleString('en-GB')).join(' · ')}. ${n === inFile() ? 'MPI_PROCESS stays as the file has it.' : `MPI_PROCESS is written on the ${plan.meshes.length} MESH lines.`}`
      : plan.meshes.length > 1 ? 'One process computes all meshes in turn; MPI_PROCESS is taken off the MESH lines.' : '';
    $('moRunLoad').textContent = n > plan.free_cores ? `${n} processes on ${plan.free_cores} free cores: this run and the ones already going will slow each other down.` : '';
    $('moRunStart').disabled = true;
    box.textContent = 'Asking what the run needs…';
    try {
      const r = await post('/api/agent/runs', { text: made.text, approved: false, processes: multiplied() && n > 1 ? n : undefined });
      if (mine !== asked) return;
      box.textContent = r.approve ? r.approve + '.' : 'FDS can start this run.';
      $('moRunStart').disabled = false;
    } catch (e) { if (mine === asked) box.textContent = 'This cannot be run as it is: ' + e.message; }
  }

  function draw() {
    const body = $('moRunBody'), b = plan.boundaries || { sides: [], findings: [] }, errors = Object.values(M.state().found || {}).filter(Array.isArray).flat().filter(f => f.severity === 'error').length;
    body.replaceChildren();
    const grid = el('dl', 'mo-run-grid'), row = (k, v) => grid.append(el('dt', '', k), el('dd', '', v));
    row('Input', M.name());
    row('Meshes', `${plan.mesh_count || plan.meshes.length} with ${plan.cells.toLocaleString('en-GB')} cells`);
    row('This computer', `${plan.cores} cores; ${plan.fds_running} FDS process${plan.fds_running === 1 ? ' is' : 'es are'} running now, so about ${plan.free_cores} ${plan.free_cores === 1 ? 'is' : 'are'} free`);
    if (plan.runs_here.length) row('Started here and still running', plan.runs_here.map(j => `${j.chid} (${j.processes} process${j.processes > 1 ? 'es' : ''}, at ${Math.round(j.time_s)} of ${Math.round(j.t_end)} s)`).join(', '));
    const pick = el('select', 'form-select form-select-sm d-inline-block w-auto'); pick.id = 'moRunN';
    const mine = Math.min(inFile(), plan.most_processes);
    for (const n of plan.choices || Array.from({ length: plan.most_processes }, (_, k) => k + 1)) { const o = el('option', '', n + (n === mine ? ' (as in the file)' : n === plan.proposed ? ' (proposed)' : '')); o.value = n; pick.append(o); }
    pick.value = multiplied() ? plan.proposed : mine || plan.proposed; pick.onchange = question;
    const why = multiplied() ? (plan.most_processes > 1 ? ` The meshes are multiplied with MULT to ${plan.mesh_count}: FDS runs them on one process or on ${plan.mesh_count}, one per mesh.`
      : ' The meshes are multiplied with MULT, so they run on one process here.')
      : plan.most_processes === 1 ? ' One mesh runs on one process; to use more cores, split the mesh (Mesh tab).'
        : ` At most one process per mesh (${plan.meshes.length}); proposed is the smaller of that and the free cores.`;
    row('MPI processes', [pick, el('span', 'mo-hint', why)]);
    body.append(grid);
    const split = el('p', 'mo-hint'); split.id = 'moRunSplit';
    const load = el('p', 'mo-error'); load.id = 'moRunLoad';
    body.append(split, load);
    if (plan.meshes.length > 1) {
      const t = el('table', 'mo-run-table');
      t.append(el('tr', '', [el('th', '', 'Mesh'), el('th', '', 'Cells'), el('th', '', 'Process')]));
      plan.meshes.slice(0, 40).forEach((m, k) => t.append(el('tr', '', [el('td', '', m.id), el('td', '', m.cells.toLocaleString('en-GB')), Object.assign(el('td', 'mo-run-rank', ''), { fdsK: k })])));
      const fill = () => t.querySelectorAll('.mo-run-rank').forEach(c => { const r = withProcesses(M.state().text, chosen()).ranks[c.fdsK]; c.textContent = r == null ? '0' : String(r); });
      fill(); pick.addEventListener('change', fill);
      body.append(t);
      if (plan.meshes.length > 40) body.append(el('p', 'mo-hint', `… and ${plan.meshes.length - 40} more meshes.`));
    }
    body.append(el('div', 'mo-sub', 'Boundaries of the domain'));
    if (b.not_evaluated) body.append(el('p', 'mo-hint', b.not_evaluated));
    if (b.sides.length) {
      const t = el('table', 'mo-run-table');
      t.append(el('tr', '', [el('th', '', 'Side'), el('th', '', 'Area'), el('th', '', ''), el('th', '', 'What is there')]));
      for (const s of b.sides) {
        const bar = el('td'); bar.style.width = '9rem';
        for (const p of s.parts) { const part = el('span', 'mo-bar-part'); part.style.width = (p.share * 100) + '%'; part.style.background = TINT[p.kind] || '#888'; part.title = `${WORD[p.kind] || p.kind} (${p.surface})`; bar.append(part); }
        t.append(el('tr', '', [el('td', '', s.side), el('td', '', s.area_m2 + ' m²'), bar,
          el('td', '', s.parts.map(p => `${Math.round(p.share * 100) || '<1'} % ${WORD[p.kind] || p.kind}${/^(OPEN|INERT|MIRROR|PERIODIC|HVAC)$/.test(p.surface) || p.kind === 'blocked' ? '' : ' (' + p.surface + ')'}`).join(', '))]));
      }
      body.append(t);
    }
    for (const f of b.findings) body.append(el('p', f.severity === 'error' ? 'mo-error' : 'mo-hint', (f.severity === 'error' ? 'Error: ' : 'Note: ') + f.text));
    if (b.sides.length && !b.findings.length) body.append(el('p', 'mo-hint', 'Nothing stands out at the boundaries.'));
    if (errors) body.append(el('p', 'mo-error', `The model checks show ${errors} error${errors > 1 ? 's' : ''} (Checks tab). FDS will probably stop at once; check with FDS first.`));
    const q = el('div', 'mo-run-q'); q.id = 'moRunQ';
    body.append(q);
    question();
  }

  async function open(uploaded) {
    const text = M.state().text;
    if (!text.trim()) return;
    $('moRunTitle').textContent = uploaded ? `${M.name()} is open. Run it with FDS?` : 'Run with FDS';
    $('moRunBody').replaceChildren(el('p', 'mo-hint', 'Reading the meshes, the cores and the boundaries…'));
    $('moRunNote').textContent = 'Nothing starts before you choose "Start the run".';
    $('moRunStart').disabled = true;
    bootstrap.Modal.getOrCreateInstance($('moRun')).show();
    try { plan = await post('/api/agent/model/plan', { text }); draw(); }
    catch (e) { $('moRunBody').replaceChildren(el('p', 'mo-error', 'The run could not be planned: ' + e.message)); }
  }
  $('moRunStart').addEventListener('click', async () => {
    if (!plan) return;
    const made = withProcesses(M.state().text, chosen());
    bootstrap.Modal.getOrCreateInstance($('moRun')).hide();
    if (made.text !== M.state().text) M.setText(made.text);
    await M.start(multiplied() && chosen() > 1 ? chosen() : undefined);
  });
  $('moRunCheck').addEventListener('click', () => { bootstrap.Modal.getOrCreateInstance($('moRun')).hide(); M.check(); });
  window.FdsRun = { open, shares };
})();
