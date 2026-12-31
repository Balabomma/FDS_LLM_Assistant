"""The geometry of an FDS input as boxes to draw, with the line each one comes from.

It follows READ_MULT, READ_OBST, READ_HOLE and READ_VENT of the FDS source, but keeps the coordinates
as entered: FDS then moves obstructions and vents to the nearest cell faces.
"""

from __future__ import annotations

import json
import math
import re
from functools import cache
from pathlib import Path

from .fds_runner import Record, scan
from .tools import ToolError

MAX_BOXES = 60_000
MAX_FACES = 200_000
GREY, OPEN, FAR = (204, 204, 178), (255, 0, 255), -1e5       # FDS draws INERT in 204,204,178 and OPEN in magenta
RESERVED = {"INERT", "OPEN", "MIRROR", "PERIODIC", "PERIODIC FLOW ONLY", "HVAC", "MASSLESS TRACER", "MASSLESS TARGET", "DROPLET", "VEGETATION", "EVACUATION_OUTFLOW"}

_ASSIGN = re.compile(r"([A-Za-z]\w*)\s*(?:\(([^)]*)\))?\s*=")
_VALUE = re.compile(r"(?:(\d+)\*)?(?:'((?:[^']|'')*)'|\"([^\"]*)\"|([^\s,'\"]+))")


@cache
def colours() -> dict[str, tuple[int, int, int]]:
    """The colour names of FDS (COLOR2RGB in data.f90)."""
    return {k: tuple(v) for k, v in json.loads((Path(__file__).parent / "fds_colours.json").read_text(encoding="ascii")).items()}


def fields(body: str) -> dict[str, list]:
    """Parameters of a record as lists of text or numbers. Later values win, as in a namelist."""
    # quoted text is blanked for the search, so that "a=b" inside a title is not a parameter
    blank = re.sub(r"'(?:[^']|'')*'|\"[^\"]*\"", lambda m: "'" + "_" * (len(m[0]) - 2) + "'" if len(m[0]) > 1 else m[0], body)
    found = list(_ASSIGN.finditer(blank))
    out: dict[str, list] = {}
    for m, nxt in zip(found, [*found[1:], None]):
        values: list = []
        for v in _VALUE.finditer(body, m.end(), nxt.start() if nxt else len(body)):
            word = next(g for g in v.groups()[1:] if g is not None)
            if v[4] is not None:
                try:
                    word = float(re.sub(r"[dD]", "e", word))
                except ValueError:
                    pass
            values += [word] * min(int(v[1] or 1), 100_000)
        name, index = m[1].upper(), (m[2] or "").split(",")[0].split(":")[0].strip()
        first = int(index) - 1 if index.isdigit() and int(index) > 0 else 0
        if first and first < 1000:
            old = out.get(name, [])
            old += [None] * (first - len(old))
            old[first:first + len(values)] = values
            out[name] = old
        else:
            out[name] = values
    return out


def _reals(f: dict, name: str, n: int) -> list[float] | None:
    v = f.get(name, [])[:n]
    return [float(x) for x in v] if len(v) == n and all(isinstance(x, float) for x in v) else None


def _real(f: dict, name: str, default: float = 0.0) -> float:
    v = _reals(f, name, 1)
    return v[0] if v else default


def _text(f: dict, name: str) -> str | None:
    v = f.get(name)
    return v[0].strip() if v and isinstance(v[0], str) else None


def _colour(f: dict) -> list[int] | None:
    rgb = _reals(f, "RGB", 3)
    if rgb:
        return [max(0, min(255, int(x))) for x in rgb]
    c = colours().get((_text(f, "COLOR") or "").upper())
    return list(c) if c else None


def _copies(f: dict, mult: dict[str, dict]) -> list[list[float]]:
    """Shifts of the six coordinates for a MULT_ID; one zero shift without it."""
    name = _text(f, "MULT_ID")
    if name is None:
        return [[0.0] * 6]
    if name not in mult:
        raise ToolError(f"MULT_ID='{name}' has no &MULT record")
    m = mult[name]
    d = _reals(m, "DXB", 6) or [0.0] * 6
    for a, k in enumerate(("DX", "DY", "DZ")):
        if step := _real(m, k):
            d[2 * a] = d[2 * a + 1] = step
    zero = [_real(m, k) for k in ("DX0", "DY0", "DZ0")]
    i = lambda k, default=0.0: int(_real(m, k, default))
    in_order = i("N_LOWER") != 0 or i("N_UPPER") != 0
    lo = [i("N_LOWER"), 0, 0] if in_order else [i(f"{a}_LOWER") for a in "IJK"]
    hi = [i("N_UPPER"), 0, 0] if in_order else [i(f"{a}_UPPER") for a in "IJK"]
    names = ("N", "J", "K") if in_order else ("I", "J", "K")
    skip_lo, skip_hi = [i(f"{a}_LOWER_SKIP", -999) for a in names], [i(f"{a}_UPPER_SKIP", 999) for a in names]
    skips = any(s >= x for s, x in zip(skip_lo, lo)) or any(s <= x for s, x in zip(skip_hi, hi))
    n = 1
    for a, b in zip(lo, hi):
        n *= max(0, b - a + 1)
    if n > MAX_BOXES:
        raise ToolError(f"&MULT ID='{name}' makes {n:,} copies: too many to draw")
    out = []
    for kk in range(lo[2], hi[2] + 1):
        for jj in range(lo[1], hi[1] + 1):
            for ii in range(lo[0], hi[0] + 1):
                at = (ii, jj, kk)
                if skips and all(max(x, s) <= v <= min(y, t) for v, x, y, s, t in zip(at, lo, hi, skip_lo, skip_hi)):
                    continue
                k = (ii, ii, ii) if in_order else at
                out.append([zero[c // 2] + k[c // 2] * d[c] for c in range(6)])
    return out


def _cut(boxes: list[list[float]], hole: list[float]) -> list[list[float]]:
    """The boxes without the part inside the hole."""
    out = []
    for b in boxes:
        lo, hi = [max(b[2 * a], hole[2 * a]) for a in range(3)], [min(b[2 * a + 1], hole[2 * a + 1]) for a in range(3)]
        flat = [b[2 * a + 1] - b[2 * a] < 1e-9 for a in range(3)]
        if any(h < l or (h - l < 1e-9 and not f) for l, h, f in zip(lo, hi, flat)):
            out.append(b)
            continue
        rest = list(b)
        for a in range(3):
            if flat[a]:
                continue
            if lo[a] - rest[2 * a] > 1e-9:
                out.append([*rest[:2 * a + 1], lo[a], *rest[2 * a + 2:]])
            if rest[2 * a + 1] - hi[a] > 1e-9:
                out.append([*rest[:2 * a], hi[a], *rest[2 * a + 1:]])
            rest[2 * a:2 * a + 2] = [lo[a], hi[a]]
    return out


def _ring(rings: list[list[tuple]], ends: bool = True) -> tuple[list[float], list[int]]:
    """Triangles between rings of points with equal counts, closed by a flat end on each side."""
    n, pts, tri = len(rings[0]), [p for r in rings for p in r], []
    for i in range(len(rings) - 1):
        for k in range(n):
            a, b = i * n + k, i * n + (k + 1) % n
            tri += [a, b, b + n, a, b + n, a + n]
    if ends:
        for first in (0, (len(rings) - 1) * n):
            tri += [x for k in range(1, n - 1) for x in (first, first + k, first + k + 1)]
    return [x for p in pts for x in p], tri


def _moved(verts: list[float], m: dict) -> list[float]:
    """&MOVE as FDS applies it: scale and turn about X0,Y0,Z0, then shift (func.f90, TRANSFORM_COORDINATES)."""
    pts = [verts[i:i + 3] for i in range(0, len(verts) - 2, 3)]
    if t := _reals(m, "T34", 12):
        return [sum(t[3 * j + i] * v for j, v in enumerate([*p, 1.0])) for p in pts for i in range(3)]
    u = _reals(m, "AXIS", 3) or [0.0, 0.0, 1.0]
    size = math.sqrt(sum(x * x for x in u)) or 1.0
    u, a = [x / size for x in u], math.radians(_real(m, "ROTATION_ANGLE", 0.0))
    zero, shift = [_real(m, k, 0.0) for k in ("X0", "Y0", "Z0")], [_real(m, k, 0.0) for k in ("DX", "DY", "DZ")]
    scale = [_real(m, "SCALE", 1.0) * _real(m, k, 1.0) for k in ("SCALEX", "SCALEY", "SCALEZ")]
    out = []
    for p in pts:
        v = [(x - o) * s for x, o, s in zip(p, zero, scale)]
        dot, cross = sum(x * y for x, y in zip(u, v)), [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
        out += [o + math.cos(a) * x + math.sin(a) * c + (1 - math.cos(a)) * dot * n + d for o, x, c, n, d in zip(zero, v, cross, u, shift)]
    return out


def _geom(f: dict) -> tuple[list[float], list[int]] | None:
    """Corner points and triangles of a GEOM: VERTS and FACES, XB, ZVALS, sphere, cylinder or extruded polygon."""
    if (radius := _real(f, "SPHERE_RADIUS", 0.0)) > 0:
        o = _reals(f, "SPHERE_ORIGIN", 3) or [0.0] * 3
        return _ring([[(o[0] + radius * math.sin(t) * math.cos(p), o[1] + radius * math.sin(t) * math.sin(p), o[2] - radius * math.cos(t))
                       for p in (k * math.pi / 16 for k in range(32))] for t in (i * math.pi / 16 for i in range(17))], ends=False)
    if (radius := _real(f, "CYLINDER_RADIUS", 0.0)) > 0:
        o, axis, length = _reals(f, "CYLINDER_ORIGIN", 3) or [0.0] * 3, _reals(f, "CYLINDER_AXIS", 3) or [0.0, 0.0, 1.0], _real(f, "CYLINDER_LENGTH", 0.0)
        size = math.sqrt(sum(x * x for x in axis)) or 1.0
        w = [x / size for x in axis]
        side = [0.0, 1.0, 0.0] if abs(w[1]) < 0.9 else [1.0, 0.0, 0.0]
        p = [w[1] * side[2] - w[2] * side[1], w[2] * side[0] - w[0] * side[2], w[0] * side[1] - w[1] * side[0]]
        size = math.sqrt(sum(x * x for x in p))
        p = [x / size for x in p]
        q = [w[1] * p[2] - w[2] * p[1], w[2] * p[0] - w[0] * p[2], w[0] * p[1] - w[1] * p[0]]
        n = max(3, min(64, int(_real(f, "CYLINDER_NSEG_THETA", 8))))
        return _ring([[tuple(o[i] + s * length / 2 * w[i] + radius * (math.cos(2 * math.pi * k / n) * p[i] + math.sin(2 * math.pi * k / n) * q[i]) for i in range(3))
                       for k in range(n)] for s in (-1, 1)])
    if z := f.get("ZVALS"):         # x runs first, then y, both from the low end
        n, xb = [int(x) for x in f.get("IJK", [])[:2] if isinstance(x, float)], f.get("XB", [])[:4]
        if len(n) != 2 or len(xb) != 4 or min(n) < 2 or n[0] * n[1] != len(z) or not all(isinstance(x, float) for x in [*z, *xb]) or len(z) > MAX_FACES:
            return None
        pts = [v for j in range(n[1]) for i in range(n[0]) for v in (xb[0] + (xb[1] - xb[0]) * i / (n[0] - 1), xb[2] + (xb[3] - xb[2]) * j / (n[1] - 1), z[j * n[0] + i])]
        tri = [v for j in range(n[1] - 1) for i in range(n[0] - 1) for a in [j * n[0] + i] for v in (a, a + 1, a + 1 + n[0], a, a + 1 + n[0], a + n[0])]
        return pts, tri
    verts, faces = f.get("VERTS", []), f.get("FACES", [])
    if verts and faces and all(isinstance(x, float) for x in verts + faces):
        n = len(verts) // 3
        for width in (4, 3):        # v1,v2,v3,surface
            tri = [int(x) - 1 for i in range(0, len(faces) - width + 1, width) for x in faces[i:i + 3]]
            if len(faces) % width == 0 and tri and max(tri) < n and min(tri) >= 0:
                return (verts[:3 * n], tri) if len(tri) <= 3 * MAX_FACES else None
        return None
    if verts and "POLY" in f and (depth := _real(f, "EXTRUDE", 0.0)):
        order = [int(x) - 1 for x in f["POLY"] if isinstance(x, float)]
        if len(order) < 3 or min(order) < 0 or 3 * max(order) + 2 >= len(verts):
            return None
        ring = [tuple(verts[3 * i:3 * i + 3]) for i in order]
        n = [0.0, 0.0, 0.0]         # Newell's normal, also right for a polygon that is not convex
        for a, b in zip(ring, ring[1:] + ring[:1]):
            n = [n[0] + (a[1] - b[1]) * (a[2] + b[2]), n[1] + (a[2] - b[2]) * (a[0] + b[0]), n[2] + (a[0] - b[0]) * (a[1] + b[1])]
        size = math.sqrt(sum(x * x for x in n)) or 1.0
        return _ring([ring, [tuple(x + depth * v / size for x, v in zip(p, n)) for p in ring]], ends=False)     # sides only
    if b := _reals(f, "XB", 6):
        corners = [x for k in range(8) for x in (b[k & 1], b[2 + (k >> 1 & 1)], b[4 + (k >> 2)])]
        return corners, [0, 2, 1, 1, 2, 3, 4, 5, 6, 5, 7, 6, 0, 1, 4, 1, 5, 4, 2, 6, 3, 3, 6, 7, 0, 4, 2, 2, 4, 6, 1, 3, 5, 3, 7, 5]
    return None


def geometry(text: str) -> dict:
    """What to draw for an input text.

    Returns:
        `objects`: kind (MESH, OBST, HOLE, VENT, DEVC, GEOM), line and end_line in the text, id, surf, and
        `boxes` with x1,x2,y1,y2,z1,z2 each; `colours` holds one RGB for all faces or six in the order
        xmin, xmax, ymin, ymax, zmin, zmax. `problems` are certain mistakes, `notes` what is not drawn.

    Raises:
        ToolError: The records cannot be read, for example without a closing slash.
    """
    text = text.replace("\r\n", "\n")
    records = [r for r in scan(text)]
    line, at, where = 1, 0, {}
    for r in records:
        line += text.count("\n", at, r.start)
        at = r.start
        where[id(r)] = (line, line + text.count("\n", r.start, r.end))
    parsed: list[tuple[Record, dict]] = [(r, fields(r.body)) for r in records]
    group = lambda g: [(r, f) for r, f in parsed if r.group.upper() == g]
    problems: list[dict] = []
    notes: list[str] = []
    say = lambda r, message: problems.append({"line": where[id(r)][0], "text": f"&{r.group.upper()}: {message}"})

    mult = {n: f for _, f in group("MULT") if (n := _text(f, "ID"))}
    surf: dict[str, dict] = {}
    base = "INERT"
    for _, f in group("SURF"):
        if name := _text(f, "ID"):
            surf[name] = {"rgb": _colour(f), "alpha": _real(f, "TRANSPARENCY", 1.0), "hidden": (_text(f, "COLOR") or "").upper() == "INVISIBLE"}
            if str(f.get("DEFAULT", ["F"])[0]).strip(".").upper().startswith("T"):
                base = name
    if misc := next((n for _, f in group("MISC") if (n := _text(f, "SURF_DEFAULT"))), None):
        base = misc
    known = set(surf) | RESERVED
    look = lambda name: surf.get(name) or {"rgb": list(OPEN) if name == "OPEN" else None, "alpha": 1.0, "hidden": False}

    objects: list[dict] = []
    total = 0

    def add(kind: str, r: Record, f: dict, boxes: list, **more) -> None:
        nonlocal total
        total += len(boxes)
        if total > MAX_BOXES:
            raise ToolError(f"more than {MAX_BOXES:,} boxes: too many to draw")
        a, b = where[id(r)]
        objects.append({"kind": kind, "line": a, "end_line": b, "id": _text(f, "ID") or "", "boxes": boxes} | more)

    def placed(r: Record, f: dict, xb: list[float]) -> list[list[float]]:
        try:
            copies = _copies(f, mult)
        except ToolError as e:
            (notes.append(f"line {where[id(r)][0]}: {e}; only the first is shown") if "too many" in str(e) else say(r, str(e)))
            copies = [[0.0] * 6]
        out = [[x + d for x, d in zip(xb, c)] for c in copies]
        return [[f(b[2 * (k // 2)], b[2 * (k // 2) + 1]) for k, f in enumerate((min, max) * 3)] for b in out]

    def box(r: Record, f: dict) -> list[float] | None:
        xb = _reals(f, "XB", 6)
        if not xb and "XB" in f:
            say(r, f"XB needs 6 numbers, it has {len(f['XB'])}")
        return xb

    def names(r: Record, f: dict) -> list[str]:
        """The surface of each of the six faces."""
        one, three, six = _text(f, "SURF_ID"), f.get("SURF_IDS"), f.get("SURF_ID6")
        out = [one or base] * 6
        if three and len(three) >= 3:
            out = [three[1]] * 4 + [three[2], three[0]]         # given as top, sides, bottom
        if six and len(six) >= 6:
            out = list(six[:6])
        out = [str(x or base).strip() for x in out]
        for n in dict.fromkeys(out):
            if n not in known:
                say(r, f"SURF_ID='{n}' has no &SURF record")
        return out

    meshes = []
    for r, f in group("MESH"):
        xb = box(r, f) or [0.0, 1.0] * 3
        ijk = [int(x) for x in _reals(f, "IJK", 3) or (10, 10, 10)]
        boxes = placed(r, f, xb)
        meshes += boxes
        add("MESH", r, f, boxes, ijk=ijk)
    if any(group(g) for g in ("TRNX", "TRNY", "TRNZ")):
        notes.append("&TRNX, &TRNY, &TRNZ: cells are stretched, but the cell lines are drawn evenly")

    all_of = [g(b[k] for b in meshes) for k, g in enumerate((min, max) * 3)] if meshes else None
    outside = lambda b: all_of and any(b[2 * a] > all_of[2 * a + 1] + 1e-6 or b[2 * a + 1] < all_of[2 * a] - 1e-6 for a in range(3))

    holes = []
    for r, f in group("HOLE"):
        if xb := box(r, f):
            boxes = placed(r, f, xb)
            holes += boxes
            add("HOLE", r, f, boxes)
    for r, f in group("OBST"):
        xb = box(r, f)
        if not xb:
            if "XB" not in f:
                notes.append(f"line {where[id(r)][0]}: &OBST without XB is not drawn")
            continue
        boxes = placed(r, f, xb)
        if boxes and all(outside(b) for b in boxes):
            say(r, "lies outside all meshes, so FDS ignores it")
        if not str(f.get("PERMIT_HOLE", ["T"])[0]).strip(".").upper().startswith("F"):
            uncut = boxes
            for h in holes:
                boxes = _cut(boxes, h)
            if uncut and not boxes:
                notes.append(f"line {where[id(r)][0]}: &OBST is removed completely by holes")
        ids, own = names(r, f), _colour(f)
        looks = [look(n) for n in ids]
        rgb = [own or k["rgb"] or list(GREY) for k in looks]
        alpha = _real(f, "TRANSPARENCY", min(k["alpha"] for k in looks))
        hidden = (_text(f, "COLOR") or "").upper() == "INVISIBLE" or (not own and all(k["hidden"] for k in looks))
        same = len(set(ids)) == 1
        add("OBST", r, f, boxes, surf=ids[0] if same else ", ".join(dict.fromkeys(ids)), alpha=max(0.0, min(1.0, alpha)),
            hidden=hidden, colours=rgb[:1] if all(c == rgb[0] for c in rgb) else rgb)
    for r, f in group("VENT"):
        xb, face = box(r, f), (_text(f, "DB") or _text(f, "MB") or "").upper()
        planes = [(a, _real(f, k, FAR)) for a, k in enumerate(("PBX", "PBY", "PBZ")) if _real(f, k, FAR) > FAR]
        every = [all_of] if _text(f, "DB") else meshes
        if planes or re.fullmatch(r"[XYZ](MIN|MAX)", face):
            boxes = []
            for m in every if all_of else []:
                a, v = planes[0] if planes else ("XYZ".index(face[0]), m[2 * "XYZ".index(face[0]) + face.endswith("MAX")])
                if m[2 * a] - 1e-6 <= v <= m[2 * a + 1] + 1e-6:
                    part = [[*m[:2 * a], v, v, *m[2 * a + 2:]]]
                    # where another mesh continues the domain, FDS uses that mesh and not this surface
                    for o in meshes if len(meshes) <= 300 else ():
                        beyond = o[2 * a] - 1e-6 <= v < o[2 * a + 1] - 1e-6 if abs(v - m[2 * a + 1]) < 1e-6 else o[2 * a] + 1e-6 < v <= o[2 * a + 1] + 1e-6
                        if o is not m and (abs(v - m[2 * a]) < 1e-6 or abs(v - m[2 * a + 1]) < 1e-6) and beyond:
                            part = _cut(part, [*o[:2 * a], v, v, *o[2 * a + 2:]])
                    boxes += part
        elif xb:
            boxes = placed(r, f, xb)
            if min(abs(xb[2 * a + 1] - xb[2 * a]) for a in range(3)) > 1e-9:
                say(r, "XB must be flat: two of its coordinates have to be equal")
        else:
            notes.append(f"line {where[id(r)][0]}: &VENT without a position is not drawn")
            continue
        if boxes and all(outside(b) for b in boxes):
            say(r, "lies outside all meshes")
        name = _text(f, "SURF_ID") or base
        if name not in known:
            say(r, f"SURF_ID='{name}' has no &SURF record")
        k = look(name)
        more = {}
        if (radius := _real(f, "RADIUS", -1.0)) > 0 and (centre := _reals(f, "XYZ", 3)):
            more = {"radius": radius, "centre": centre}
        add("VENT", r, f, boxes, surf=name, colours=[_colour(f) or k["rgb"] or list(GREY)], alpha=_real(f, "TRANSPARENCY", k["alpha"]),
            hidden=k["hidden"] or (_text(f, "COLOR") or "").upper() == "INVISIBLE", **more)
    for r, f in group("DEVC"):
        xyz, xb = _reals(f, "XYZ", 3), _reals(f, "XB", 6)
        if xyz or xb:
            b = [xyz[0]] * 2 + [xyz[1]] * 2 + [xyz[2]] * 2 if xyz else xb
            if outside([min(b[2 * (k // 2):2 * (k // 2) + 2]) if k % 2 == 0 else max(b[2 * (k // 2):2 * (k // 2) + 2]) for k in range(6)]):
                say(r, f"{_text(f, 'ID') or 'device'} lies outside all meshes")
            add("DEVC", r, f, [b], quantity=_text(f, "QUANTITY") or "", points=int(_real(f, "POINTS", 1)) if xb else 1)
    moves = {n: f for _, f in group("MOVE") if (n := _text(f, "ID"))}
    for r, f in group("GEOM"):
        shape = _geom(f)
        if (binary := _text(f, "BINARY_FILE")) and not shape:
            order = [s for s in f.get("SURF_ID", []) if isinstance(s, str)]
            add("GEOM", r, f, [], surf=order[0] if order else base, colours=[list(GREY)], alpha=1.0, hidden=False, verts=[], faces=[], file=binary,
                palette=[look(s)["rgb"] or list(GREY) for s in order])
            continue
        if not shape:
            notes.append(f"line {where[id(r)][0]}: this form of &GEOM is not drawn")
            continue
        if (move := _text(f, "MOVE_ID")) and move in moves:
            shape = (_moved(shape[0], moves[move]), shape[1])
        elif move:
            say(r, f"MOVE_ID='{move}' has no &MOVE record")
        if any(k in f for k in ("AZIM", "ELEV", "SCALE")):
            notes.append(f"line {where[id(r)][0]}: AZIM, ELEV and SCALE of this GEOM are not drawn")
        name = _text(f, "SURF_ID") or base
        add("GEOM", r, f, [], surf=name, colours=[_colour(f) or look(name)["rgb"] or list(GREY)], alpha=1.0, hidden=False, verts=shape[0], faces=shape[1])

    if not meshes:
        problems.append({"line": 1, "text": "there is no &MESH record"})
    head = next((f for _, f in group("HEAD")), {})
    return {"chid": _text(head, "CHID") or "", "objects": objects, "problems": sorted(problems, key=lambda p: p["line"])[:100],
            "notes": notes[:50], "counts": {k: sum(o["kind"] == k for o in objects) for k in ("MESH", "OBST", "HOLE", "VENT", "DEVC", "GEOM")},
            "cells": sum(max(1, o["ijk"][0]) * max(1, o["ijk"][1]) * max(1, o["ijk"][2]) * len(o["boxes"]) for o in objects if o["kind"] == "MESH")}
