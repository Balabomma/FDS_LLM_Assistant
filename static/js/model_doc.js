/* The FDS input as text: finding records and parameters, and changing them without touching the rest of the file.
   No page elements are used here, so tests can load this file alone. */
const FdsDoc = (function () {
  'use strict';

  /* Records as FDS finds them: & is the first character of a line that is not a blank. A line that starts with !& is a
     record that was switched off here; FDS reads it as a comment. */
  function scan(text) {
    const out = [], re = /^[ \t]*(!?)&([A-Za-z_]\w*)/gm;
    let m, line = 1, counted = 0;
    while ((m = re.exec(text))) {
      const start = m.index + m[0].length - m[2].length - 1 - m[1].length, bodyStart = m.index + m[0].length;
      let i = bodyStart, quote = null, end = -1;
      for (; i < text.length; i++) {
        const c = text[i];
        if (quote) { if (c === quote || c === '\n') quote = null; continue; }
        if (c === "'" || c === '"') { quote = c; continue; }
        if (c === '/') { end = i + 1; break; }
        if (c === '\n' && /^[ \t]*!?&[A-Za-z_]/.test(text.slice(i + 1, i + 60))) break;     // the next record begins: this one has no end
      }
      const open = end < 0;
      if (open) end = i;
      for (; counted < start; counted++) if (text[counted] === '\n') line++;
      out.push({ group: m[2].toUpperCase(), start, end, bodyStart, bodyEnd: open ? end : end - 1, disabled: !!m[1], open, line, index: out.length });
      re.lastIndex = Math.max(end, bodyStart);
    }
    return out;
  }

  /* NAME=value pairs of one record, with their places in the text. */
  function params(text, rec) {
    const body = text.slice(rec.bodyStart, rec.bodyEnd);
    let masked = '', quote = null;
    for (const c of body) {
      if (quote) { masked += c === quote ? c : ' '; if (c === quote) quote = null; }
      else { masked += c; if (c === "'" || c === '"') quote = c; }
    }
    const re = /(^|[\s,])([A-Za-z_][A-Za-z0-9_]*)[ \t]*(\([^)=]*\))?[ \t]*=/g, found = [];
    let m;
    while ((m = re.exec(masked))) found.push({ key: m[2].toUpperCase(), index: (m[3] || '').replace(/\s/g, ''), ka: m.index + m[1].length, a: m.index + m[0].length });
    return found.map((p, k) => {
      const stop = k + 1 < found.length ? found[k + 1].ka : body.length;
      const value = body.slice(p.a, stop), raw = value.replace(/[\s,]+$/, '').replace(/^\s+/, '');
      const a = rec.bodyStart + p.a + (value.length - value.replace(/^\s+/, '').length);
      return { key: p.key, index: p.index, raw, ka: rec.bodyStart + p.ka, a, b: a + raw.length, next: rec.bodyStart + stop };
    });
  }

  function get(text, rec, key) {
    const p = params(text, rec).find(q => q.key === key && !q.index);
    return p ? p.raw : null;
  }

  /* The text with one parameter of a record set, added or (raw empty) taken out. */
  function setParam(text, rec, key, raw) {
    const all = params(text, rec), p = all.find(q => q.key === key && !q.index);
    raw = raw == null ? '' : String(raw).trim();
    if (p && raw) return text.slice(0, p.a) + raw + text.slice(p.b);
    if (p) {
      const last = p === all[all.length - 1];
      const head = last ? text.slice(0, p.ka).replace(/[,\s]+$/, all.length > 1 ? ' ' : ' ') : text.slice(0, p.ka);
      return head + text.slice(last ? rec.bodyEnd : p.next);
    }
    if (!raw) return text;
    const head = text.slice(0, rec.bodyEnd).replace(/[,\s]+$/, '');
    return head + (all.length ? ', ' : ' ') + key + '=' + raw + ' ' + text.slice(rec.bodyEnd);
  }

  const numbers = raw => (raw || '').split(/[\s,]+/).filter(Boolean).map(Number).filter(x => !Number.isNaN(x));
  const strings = raw => Array.from((raw || '').matchAll(/'([^']*)'|"([^"]*)"/g), m => m[1] != null ? m[1] : m[2]);
  const string = raw => { const s = strings(raw); return s.length ? s[0] : (raw || '').trim(); };
  const truth = raw => /^\.?t/i.test((raw || '').trim());
  const fmt = x => String(Number(Number(x).toFixed(6)));
  const list = xs => xs.map(fmt).join(',');
  const quoted = s => "'" + String(s).replace(/'/g, '') + "'";

  /* A new record goes behind the last one of its group, else before &TAIL, else to the end. */
  function insert(text, record, after) {
    const recs = scan(text), group = scan(record)[0].group;
    const same = recs.filter(r => r.group === group), tail = recs.find(r => r.group === 'TAIL' && !r.disabled);
    let at;
    if (after) at = lineEnd(text, after.end);
    else if (same.length) at = lineEnd(text, same[same.length - 1].end);
    else if (tail) at = lineStart(text, tail.start);
    else at = text.length;
    const before = text.slice(0, at), gap = before && !before.endsWith('\n') ? '\n' : '';
    const out = before + gap + record.trimEnd() + '\n' + text.slice(at);
    return { text: out, start: at + gap.length };
  }
  const lineEnd = (text, i) => { const n = text.indexOf('\n', i); return n < 0 ? text.length : n + 1; };
  const lineStart = (text, i) => text.lastIndexOf('\n', i - 1) + 1;

  function remove(text, rec) {
    const a = lineStart(text, rec.start), b = lineEnd(text, rec.end);
    return /^[ \t]*$/.test(text.slice(a, rec.start)) ? text.slice(0, a) + text.slice(b) : text.slice(0, rec.start) + text.slice(rec.end);
  }

  function enable(text, rec, on) {
    if (on === !rec.disabled) return text;
    return on ? text.slice(0, rec.start) + text.slice(rec.start + 1) : text.slice(0, rec.start) + '!' + text.slice(rec.start);
  }

  /* Positions of a record: XB, XYZ and the plane of a slice. `change` gets the six or three numbers and returns the new ones. */
  function place(text, rec, change) {
    const now = scan(text)[rec.index], edits = [], later = [];
    const xb = numbers(get(text, now, 'XB')), xyz = numbers(get(text, now, 'XYZ'));
    if (xb.length === 6) edits.push(['XB', list(change.xb(xb))]);
    if (xyz.length === 3) edits.push(['XYZ', list(change.xyz(xyz))]);
    for (const a of [0, 1, 2]) {
      const v = numbers(get(text, now, 'PB' + 'XYZ'[a]));
      if (v.length !== 1 || !change.plane) continue;
      const to = change.plane(a, v[0]);
      if (to.axis === a) edits.push(['PB' + 'XYZ'[a], fmt(to.value)]);
      else { edits.push(['PB' + 'XYZ'[a], '']); later.push(['PB' + 'XYZ'[to.axis], fmt(to.value)]); }
    }
    const ior = numbers(get(text, now, 'IOR'));
    if (change.ior && ior.length === 1) edits.push(['IOR', String(change.ior(ior[0]))]);
    for (const [key, raw] of edits.concat(later)) text = setParam(text, scan(text)[rec.index], key, raw);
    return text;
  }

  const move = (text, rec, d) => place(text, rec, {
    xb: v => v.map((x, k) => x + d[k >> 1]), xyz: v => v.map((x, k) => x + d[k]), plane: (axis, x) => ({ axis, value: x + d[axis] }) });

  const mirror = (text, rec, axis, at) => place(text, rec, {
    xb: v => v.map((x, k) => (k >> 1) !== axis ? x : 2 * at - v[2 * axis + 1 - (k & 1)]),
    xyz: v => v.map((x, k) => k === axis ? 2 * at - x : x),
    plane: (a, x) => ({ axis: a, value: a === axis ? 2 * at - x : x }),
    ior: i => Math.abs(i) === axis + 1 ? -i : i });

  /* A quarter turn about a vertical line through (cx, cy), anticlockwise seen from above. */
  const turn = (text, rec, cx, cy) => place(text, rec, {
    xb: v => [cx - (v[3] - cy), cx - (v[2] - cy), cy + (v[0] - cx), cy + (v[1] - cx), v[4], v[5]],
    xyz: v => [cx - (v[1] - cy), cy + (v[0] - cx), v[2]],
    plane: (a, x) => a === 0 ? { axis: 1, value: cy + (x - cx) } : a === 1 ? { axis: 0, value: cx - (x - cy) } : { axis: 2, value: x },
    ior: i => Math.abs(i) === 1 ? 2 * Math.sign(i) : Math.abs(i) === 2 ? -Math.sign(i) : i });

  /* A name that no record of the file has yet. */
  function freeName(text, base) {
    const taken = new Set();
    for (const r of scan(text)) { const id = get(text, r, 'ID'); if (id) taken.add(string(id).toUpperCase()); }
    if (!taken.has(base.toUpperCase())) return base;
    for (let n = 2; ; n++) if (!taken.has((base + ' ' + n).toUpperCase())) return base + ' ' + n;
  }

  /* Cells of a mesh and the part of them in each direction. */
  function mesh(text, rec) {
    const xb = numbers(get(text, rec, 'XB')), ijk = numbers(get(text, rec, 'IJK'));
    if (xb.length !== 6 || ijk.length !== 3) return null;
    const size = [0, 1, 2].map(a => (xb[2 * a + 1] - xb[2 * a]) / ijk[a]);
    return { xb, ijk, size, cells: ijk[0] * ijk[1] * ijk[2], id: string(get(text, rec, 'ID') || '') };
  }

  /* Whether the pressure solver likes a number of cells: only the factors 2, 3 and 5. */
  function goodCount(n) {
    if (n < 1 || n !== Math.round(n)) return false;
    for (const f of [2, 3, 5]) while (n % f === 0) n /= f;
    return n === 1;
  }
  function nearGood(n) {
    for (let d = 0; d < 200; d++) { if (goodCount(n + d)) return n + d; if (n - d > 0 && goodCount(n - d)) return n - d; }
    return n;
  }

  /* Characteristic fire diameter D* in metres for a heat release rate in kW (air at 20 °C). */
  const dStar = kw => Math.pow(kw / (1.204 * 1.005 * 293.15 * Math.sqrt(9.81)), 0.4);

  /* One mesh cut into n parts along an axis, on cell faces. */
  function split(text, rec, axis, n) {
    const m = mesh(text, rec);
    if (!m || n < 2 || n > m.ijk[axis]) return text;
    const raw = text.slice(rec.start, rec.end), lines = [];
    let done = 0;
    for (let k = 0; k < n; k++) {
      const cells = Math.round((k + 1) * m.ijk[axis] / n) - done, xb = m.xb.slice(), ijk = m.ijk.slice();
      xb[2 * axis] = m.xb[2 * axis] + done * m.size[axis];
      xb[2 * axis + 1] = xb[2 * axis] + cells * m.size[axis];
      ijk[axis] = cells;
      done += cells;
      let part = raw, r = scan(part)[0];
      part = setParam(part, r, 'XB', list(xb));
      part = setParam(part, scan(part)[0], 'IJK', ijk.join(','));
      if (m.id) part = setParam(part, scan(part)[0], 'ID', quoted(m.id + ' ' + (k + 1)));
      lines.push(part);
    }
    return text.slice(0, rec.start) + lines.join('\n') + text.slice(rec.end);
  }

  return { scan, params, get, setParam, numbers, strings, string, truth, fmt, list, quoted, insert, remove, enable, move, mirror, turn,
           freeName, mesh, goodCount, nearGood, dStar, split };
})();
if (typeof module !== 'undefined') module.exports = FdsDoc;
