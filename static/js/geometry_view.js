/* A small WebGL view of boxes, triangles, points and lines: no library, no request outside this computer. */
class GeometryView {
  constructor(canvas, axes) {
    this.canvas = canvas; this.axes = axes;
    const gl = this.gl = canvas.getContext('webgl', { antialias: true, alpha: false });
    if (!gl) throw new Error('This browser has no WebGL, so the 3D view is not available.');
    this.program = this.link(`
      attribute vec3 p; attribute vec3 n; attribute vec4 c; attribute vec4 id;
      uniform mat4 m; uniform vec3 eye; uniform float pick, size, flat_;
      varying vec4 col; varying vec3 pos;
      void main() {
        gl_Position = m * vec4(p, 1.0); gl_PointSize = size; pos = p;
        float l = dot(n, n) < 0.5 || flat_ > 0.5 ? 1.0 : 0.62 + 0.30 * abs(dot(n, normalize(eye - p))) + 0.08 * n.z;
        col = pick > 0.5 ? id : vec4(c.rgb * l, c.a);
      }`, `
      precision mediump float; varying vec4 col; varying vec3 pos;
      uniform vec3 axis; uniform float cut, round_;
      void main() {
        if (dot(axis, axis) > 0.5 && dot(axis, pos) > cut) discard;
        if (round_ > 0.5 && length(gl_PointCoord - 0.5) > 0.5) discard;
        gl_FragColor = col;
      }`);
    this.at = Object.fromEntries(['p', 'n', 'c', 'id'].map(k => [k, gl.getAttribLocation(this.program, k)]));
    this.un = Object.fromEntries(['m', 'eye', 'pick', 'size', 'flat_', 'axis', 'cut', 'round_'].map(k => [k, gl.getUniformLocation(this.program, k)]));
    this.layers = {};
    this.box = [0, 1, 0, 1, 0, 1];
    this.centre = [0, 0, 0];          // subtracted from all coordinates: keeps 32-bit numbers exact
    this.cut = null;
    this.target = [0, 0, 0]; this.az = -0.9; this.el = 0.45; this.distance = 5;
    this.onpick = () => {};
    this.controls();
    new ResizeObserver(() => this.draw()).observe(canvas);
    canvas.addEventListener('webglcontextlost', e => e.preventDefault());
    canvas.addEventListener('webglcontextrestored', () => location.reload());
  }

  link(vs, fs) {
    const gl = this.gl, p = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
      const s = gl.createShader(type);
      gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      gl.attachShader(p, s);
    }
    gl.linkProgram(p);
    return p;
  }

  setBounds(box) {
    this.box = box;
    this.centre = [0, 1, 2].map(a => (box[2 * a] + box[2 * a + 1]) / 2);
    this.radius = Math.max(1e-3, Math.hypot(...[0, 1, 2].map(a => box[2 * a + 1] - box[2 * a])) / 2);
  }

  /* data: {pos: [], nor: [], col: [0-255 rgba], id: [object number]} per vertex */
  set(name, mode, data, how = {}) {
    const gl = this.gl, old = this.layers[name];
    if (old) old.buffers.forEach(b => gl.deleteBuffer(b));
    const n = data.pos.length / 3;
    if (!n) { delete this.layers[name]; return; }
    const ids = new Uint8Array(4 * n);
    data.id.forEach((v, i) => { const k = v + 1; ids.set([k & 255, k >> 8 & 255, k >> 16 & 255, 255], 4 * i); });
    const pos = new Float32Array(data.pos.length);
    for (let i = 0; i < pos.length; i++) pos[i] = data.pos[i] - this.centre[i % 3];
    const buffers = [pos, data.nor.length ? new Float32Array(data.nor) : new Float32Array(3 * n), new Uint8Array(data.col), ids].map(a => {
      const b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.bufferData(gl.ARRAY_BUFFER, a, gl.STATIC_DRAW); return b;
    });
    this.layers[name] = { mode, n, buffers, visible: true, ...how };
  }

  static box(d, b, colours, alpha, id) {
    const face = (n, q, k) => {
      const c = colours[k % colours.length];
      for (const i of [0, 1, 2, 0, 2, 3]) { d.pos.push(...q[i]); d.nor.push(...n); d.col.push(c[0], c[1], c[2], alpha); d.id.push(id); }
    };
    const [a, A, b1, B, c, C] = b, dx = A - a > 1e-9, dy = B - b1 > 1e-9, dz = C - c > 1e-9;
    if (dy && dz) { face([-1, 0, 0], [[a, b1, c], [a, B, c], [a, B, C], [a, b1, C]], 0); if (dx) face([1, 0, 0], [[A, b1, c], [A, B, c], [A, B, C], [A, b1, C]], 1); }
    if (dx && dz) { face([0, -1, 0], [[a, b1, c], [A, b1, c], [A, b1, C], [a, b1, C]], 2); if (dy) face([0, 1, 0], [[a, B, c], [A, B, c], [A, B, C], [a, B, C]], 3); }
    if (dx && dy) { if (dz) face([0, 0, -1], [[a, b1, c], [A, b1, c], [A, B, c], [a, B, c]], 4); face([0, 0, 1], [[a, b1, C], [A, b1, C], [A, B, C], [a, B, C]], 5); }
  }

  static edges(d, b, colour, id) {
    const p = k => [b[k & 1], b[2 + (k >> 1 & 1)], b[4 + (k >> 2 & 1)]];
    for (const [i, j] of [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]]) {
      d.pos.push(...p(i), ...p(j)); d.col.push(...colour, ...colour); d.id.push(id, id);
    }
  }

  // ── camera ──
  direction() { return [Math.cos(this.el) * Math.cos(this.az), Math.cos(this.el) * Math.sin(this.az), Math.sin(this.el)]; }
  look(name) {
    [this.az, this.el] = { '3d': [-1.05, 0.45], top: [-Math.PI / 2, Math.PI / 2 - 1e-4], front: [-Math.PI / 2, 0], side: [0, 0] }[name];
    this.fit();
  }
  fit() {
    // the distance at which all corners of the box are inside the picture
    this.target = [0, 0, 0];
    const { right, up, back } = this.frame(), t = Math.tan(FOV / 2), aspect = this.canvas.clientWidth / Math.max(1, this.canvas.clientHeight);
    const h = [0, 1, 2].map(a => (this.box[2 * a + 1] - this.box[2 * a]) / 2);
    let d = 1e-3;
    for (let k = 0; k < 8; k++) {
      const c = [k & 1 ? h[0] : -h[0], k & 2 ? h[1] : -h[1], k & 4 ? h[2] : -h[2]];
      d = Math.max(d, dot(c, back) + Math.max(Math.abs(dot(c, up)) / t, Math.abs(dot(c, right)) / (t * aspect)));
    }
    this.distance = d * 1.12;
    this.draw();
  }
  frame() {
    const back = this.direction(), right = [-Math.sin(this.az), Math.cos(this.az), 0];
    return { back, right, up: cross(back, right) };
  }
  matrix() {
    const { back, right, up } = this.frame(), eye = this.target.map((t, i) => t + back[i] * this.distance);
    const near = Math.max(this.distance / 500, this.distance - 4 * this.radius), far = this.distance + 4 * this.radius;
    const f = 1 / Math.tan(FOV / 2), a = this.canvas.width / Math.max(1, this.canvas.height), z = (far + near) / (near - far), w = 2 * far * near / (near - far);
    const row = v => [v[0], v[1], v[2], -dot(v, eye)], R = row(right), U = row(up), B = row(back), m = new Float32Array(16);
    for (let c = 0; c < 4; c++) { m[4 * c] = R[c] * f / a; m[4 * c + 1] = U[c] * f; m[4 * c + 2] = B[c] * z + (c === 3 ? w : 0); m[4 * c + 3] = -B[c]; }
    return { m, eye };
  }
  controls() {
    const c = this.canvas, held = new Map();
    let moved = 0;
    c.addEventListener('contextmenu', e => e.preventDefault());
    c.addEventListener('pointerdown', e => { c.setPointerCapture(e.pointerId); held.set(e.pointerId, [e.clientX, e.clientY]); moved = 0; });
    c.addEventListener('pointermove', e => {
      const was = held.get(e.pointerId);
      if (!was) return;
      const dx = e.clientX - was[0], dy = e.clientY - was[1];
      moved += Math.abs(dx) + Math.abs(dy);
      if (held.size === 2) {
        const other = [...held].find(([k]) => k !== e.pointerId)[1], gap = p => Math.hypot(p[0] - other[0], p[1] - other[1]);
        this.zoom(gap(was) / Math.max(1, gap([e.clientX, e.clientY])));
      } else if (e.buttons & 6 || e.shiftKey) this.pan(dx, dy);
      else { this.az -= dx * 0.008; this.el = Math.max(-1.5707, Math.min(1.5707, this.el + dy * 0.008)); }
      held.set(e.pointerId, [e.clientX, e.clientY]);
      this.draw();
    });
    const up = e => {
      if (held.delete(e.pointerId) && e.type === 'pointerup' && moved < 4 && e.button === 0) this.onpick(this.pick(e.offsetX, e.offsetY));
    };
    c.addEventListener('pointerup', up); c.addEventListener('pointercancel', up);
    c.addEventListener('dblclick', () => this.fit());
    c.addEventListener('wheel', e => { e.preventDefault(); this.zoom(Math.exp(Math.max(-60, Math.min(60, e.deltaY)) * 0.002)); this.draw(); }, { passive: false });
    c.addEventListener('keydown', e => {
      const k = { ArrowLeft: [-40, 0], ArrowRight: [40, 0], ArrowUp: [0, -40], ArrowDown: [0, 40] }[e.key];
      if (k && e.shiftKey) this.pan(...k);
      else if (k) { this.az -= k[0] * 0.004; this.el = Math.max(-1.5707, Math.min(1.5707, this.el + k[1] * 0.004)); }
      else if (e.key === '+' || e.key === '=') this.zoom(0.9);
      else if (e.key === '-') this.zoom(1.1);
      else return;
      e.preventDefault(); this.draw();
    });
  }
  zoom(f) { this.distance = Math.max(this.radius / 200, Math.min(this.radius * 40, this.distance * f)); }
  pan(dx, dy) {
    const s = 2 * this.distance * Math.tan(FOV / 2) / Math.max(1, this.canvas.clientHeight), { right, up } = this.frame();
    this.target = this.target.map((t, i) => t - right[i] * dx * s + up[i] * dy * s);
  }

  // ── drawing ──
  draw() {
    if (this.queued) return;
    this.queued = true;
    requestAnimationFrame(() => { this.queued = false; this.render(false); });
  }
  render(pick, weak) {
    const gl = this.gl, c = this.canvas, r = window.devicePixelRatio || 1, w = Math.round(c.clientWidth * r), h = Math.round(c.clientHeight * r);
    if (!w || !h) return;
    if (!pick && (c.width !== w || c.height !== h)) { c.width = w; c.height = h; }
    const { m, eye } = this.matrix(), bg = pick ? [0, 0, 0] : this.background || [0, 0, 0];
    gl.viewport(0, 0, c.width, c.height);
    gl.clearColor(bg[0] / 255, bg[1] / 255, bg[2] / 255, 1);
    gl.depthMask(true);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.useProgram(this.program);
    gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LEQUAL);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    gl.uniformMatrix4fv(this.un.m, false, m); gl.uniform3fv(this.un.eye, eye);
    gl.uniform1f(this.un.pick, pick ? 1 : 0);
    gl.uniform3fv(this.un.axis, this.cut ? [0, 1, 2].map(a => +(a === this.cut.axis)) : [0, 0, 0]);
    gl.uniform1f(this.un.cut, this.cut ? this.cut.at - this.centre[this.cut.axis] : 0);
    // walls on the edge of the domain are left out while they stand between the viewer and the inside
    const hides = l => l.face != null && (l.face % 2 ? 1 : -1) * (eye[l.face >> 1] - this.box[l.face] + this.centre[l.face >> 1]) > 0;
    const all = Object.values(this.layers).filter(l => l.visible && !hides(l) && !(pick && (l.nopick || (l.weak && !weak))));
    for (const l of [...all.filter(x => !x.clear), ...all.filter(x => x.clear)]) {
      l.buffers.forEach((b, i) => {
        gl.bindBuffer(gl.ARRAY_BUFFER, b);
        gl.enableVertexAttribArray(this.at[['p', 'n', 'c', 'id'][i]]);
        gl.vertexAttribPointer(this.at[['p', 'n', 'c', 'id'][i]], i < 2 ? 3 : 4, i < 2 ? gl.FLOAT : gl.UNSIGNED_BYTE, i > 1, 0, 0);
      });
      const see = l.clear && !pick;
      gl[see ? 'enable' : 'disable'](gl.BLEND); gl.depthMask(!see);
      // faces step back a little, so that vents and edges on them are not lost
      if (l.back) { gl.enable(gl.POLYGON_OFFSET_FILL); gl.polygonOffset(l.back, l.back); } else gl.disable(gl.POLYGON_OFFSET_FILL);
      gl.uniform1f(this.un.size, (l.size || 1) * r); gl.uniform1f(this.un.round_, l.mode === 'POINTS' ? 1 : 0); gl.uniform1f(this.un.flat_, l.flat ? 1 : 0);
      if (l.onTop) gl.disable(gl.DEPTH_TEST); else gl.enable(gl.DEPTH_TEST);
      gl.drawArrays(gl[l.mode], 0, l.n);
    }
    gl.depthMask(true);
    if (!pick) this.drawAxes();
  }
  pick(x, y) {
    const hit = this.pickAt(x, y, false);
    return hit >= 0 ? hit : this.pickAt(x, y, true);
  }
  pickAt(x, y, weak) {
    const gl = this.gl, c = this.canvas, r = c.width / Math.max(1, c.clientWidth), f = gl.createFramebuffer(), t = gl.createTexture(), z = gl.createRenderbuffer();
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, c.width, c.height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    for (const s of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D, s, gl.CLAMP_TO_EDGE);
    gl.bindRenderbuffer(gl.RENDERBUFFER, z); gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT16, c.width, c.height);
    gl.bindFramebuffer(gl.FRAMEBUFFER, f);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, 0);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, z);
    this.render(true, weak);
    const px = new Uint8Array(4);
    gl.readPixels(Math.round(x * r), Math.round(c.height - y * r), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.deleteFramebuffer(f); gl.deleteTexture(t); gl.deleteRenderbuffer(z);
    this.draw();
    return px[0] + (px[1] << 8) + (px[2] << 16) - 1;
  }
  drawAxes() {
    const x = this.axes.getContext('2d'), { right, up, back } = this.frame();
    x.clearRect(0, 0, 90, 90); x.lineWidth = 2; x.font = '12px "Segoe UI", sans-serif'; x.textAlign = 'center'; x.textBaseline = 'middle';
    [['x', '#e0573a'], ['y', '#4aa564'], ['z', '#4b8fd6']].map(([n, c], a) => ({ n, c, h: right[a], v: -up[a], d: back[a] })).sort((p, q) => p.d - q.d).forEach(k => {
      x.strokeStyle = x.fillStyle = k.c;
      x.beginPath(); x.moveTo(45, 45); x.lineTo(45 + 28 * k.h, 45 + 28 * k.v); x.stroke();
      x.fillText(k.n, 45 + 37 * k.h, 45 + 37 * k.v);
    });
  }
}
const FOV = 0.7;
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
