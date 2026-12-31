"""Geometry from drawings: outlines of a 2-D DXF drawing and the building elements of an IFC (BIM) model.

Neither reader writes FDS records. A DXF drawing gives rectangles and loose lines by layer, in the units of the drawing;
the Model workspace extrudes them to obstructions or holes. An IFC model gives boxes in metres by class of element.
Both are read from text that the browser sends: no file of the computer is opened here.

DXF is read by this module itself (ASCII DXF, the entities LINE, LWPOLYLINE and POLYLINE). IFC needs the package
ifcopenshell (LGPL), which is optional.
"""
from __future__ import annotations

import math
from collections import defaultdict

from .tools import ToolError

MAX_TEXT = 40_000_000           # characters of a drawing or model
MAX_SHAPES = 20_000             # rectangles or boxes given back
# $INSUNITS of the DXF header: metres per drawing unit
UNITS = {1: ("inch", 0.0254), 2: ("foot", 0.3048), 4: ("mm", 0.001), 5: ("cm", 0.01), 6: ("m", 1.0), 8: ("microinch", 2.54e-8),
         9: ("mil", 2.54e-5), 10: ("yard", 0.9144), 14: ("dm", 0.1)}
CURVED = {"CIRCLE", "ARC", "ELLIPSE", "SPLINE"}


def _pairs(text: str) -> list[tuple[int, str]]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out = []
    for k in range(0, len(lines) - 1, 2):
        try:
            out.append((int(lines[k].strip()), lines[k + 1].strip()))
        except ValueError:
            raise ToolError(f"line {k + 1} of the drawing is not a DXF group code: only text (ASCII) DXF files can be read, not DWG or binary DXF") from None
    return out


def _slabs(points: list[tuple[float, float]], tol: float) -> list[list[float]] | None:
    """A closed outline with right angles only, cut into rectangles [u0, u1, v0, v1]; None if an edge is sloped."""
    n = len(points)
    upright = []
    for k in range(n):
        (a, b), (c, d) = points[k], points[(k + 1) % n]
        if abs(a - c) <= tol and abs(b - d) <= tol:
            continue
        if abs(a - c) <= tol:
            upright.append((a, min(b, d), max(b, d)))
        elif abs(b - d) > tol:
            return None
    levels = sorted({round(v, 9) for _, lo, hi in upright for v in (lo, hi)})
    out: list[list[float]] = []
    for lo, hi in zip(levels, levels[1:]):
        if hi - lo <= tol:
            continue
        mid = (lo + hi) / 2
        cuts = sorted(u for u, a, b in upright if a < mid < b)
        for u0, u1 in zip(cuts[::2], cuts[1::2]):
            if u1 - u0 <= tol:
                continue
            # a slab that continues the rectangle below it is joined to it
            below = next((r for r in out if abs(r[0] - u0) <= tol and abs(r[1] - u1) <= tol and abs(r[3] - lo) <= tol), None)
            if below:
                below[3] = hi
            else:
                out.append([u0, u1, lo, hi])
    return out


def _loops(lines: list[tuple[float, float, float, float]], tol: float) -> tuple[list[list[tuple[float, float]]], list[tuple[float, float, float, float]]]:
    """Single lines that close to outlines, and the lines that are left."""
    key = lambda u, v: (round(u / tol), round(v / tol))
    at: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, (a, b, c, d) in enumerate(lines):
        at[key(a, b)].append(i)
        at[key(c, d)].append(i)
    used, loops = set(), []
    for start in range(len(lines)):
        if start in used:
            continue
        a, b, c, d = lines[start]
        path, chain, here, first = [(a, b)], [start], key(c, d), key(a, b)
        point = (c, d)
        while here != first:
            nxt = [i for i in at[here] if i not in chain and i not in used]
            if len(at[here]) != 2 or len(nxt) != 1:
                chain = []
                break
            path.append(point)
            chain.append(nxt[0])
            a, b, c, d = lines[nxt[0]]
            point = (a, b) if key(c, d) == here else (c, d)
            here = key(*point)
        if len(chain) >= 4:
            used |= set(chain)
            loops.append(path)
    return loops, [ln for i, ln in enumerate(lines) if i not in used]


def read_dxf(text: str) -> dict:
    """Outlines of an ASCII DXF drawing by layer.

    Args:
        text: The content of the .dxf file.

    Returns:
        ``kind`` '2d'; ``unit`` and ``metres_per_unit`` as the drawing states them (None if it does not); ``bounds``
        [u0, u1, v0, v1]; ``layers``, each with ``name``, ``rects`` [u0, u1, v0, v1] and loose ``lines`` [u0, v0, u1, v1]
        in drawing units; and ``notes`` on what was left out.
    """
    if len(text) > MAX_TEXT:
        raise ToolError("the drawing is too large to read here")
    if "\x00" in text[:2000] or text.lstrip().startswith("AutoCAD Binary DXF"):
        raise ToolError("this is a binary file: save the drawing as text (ASCII) DXF; DWG files cannot be read")
    pairs = _pairs(text)
    unit = None
    for k, (code, v) in enumerate(pairs):
        if code == 9 and v == "$INSUNITS" and k + 1 < len(pairs):
            try:
                unit = int(pairs[k + 1][1])
            except ValueError:
                pass
            break
        if code == 2 and v == "ENTITIES":
            break
    start = next((k for k, (code, v) in enumerate(pairs) if code == 2 and v == "ENTITIES" and k and pairs[k - 1] == (0, "SECTION")), None)
    if start is None:
        raise ToolError("the file has no ENTITIES section, so it holds no drawing")
    entities: list[tuple[str, list[tuple[int, str]]]] = []
    for code, v in pairs[start + 1:]:
        if code == 0:
            if v == "ENDSEC":
                break
            entities.append((v, []))
        elif entities:
            entities[-1][1].append((code, v))
    num = lambda s: float(s)
    outlines: dict[str, list[tuple[list[tuple[float, float]], bool]]] = defaultdict(list)
    single: dict[str, list[tuple[float, float, float, float]]] = defaultdict(list)
    skipped: dict[str, int] = defaultdict(int)
    bulged = 0
    open_poly: tuple[str, list[tuple[float, float]], bool] | None = None
    for kind, data in entities:
        get = lambda c, d=data: next((v for code, v in d if code == c), None)
        layer = get(8) or "0"
        try:
            if kind == "LINE":
                single[layer].append((num(get(10)), num(get(20)), num(get(11)), num(get(21))))
            elif kind == "LWPOLYLINE":
                xs, ys = [num(v) for c, v in data if c == 10], [num(v) for c, v in data if c == 20]
                bulged += any(c == 42 and abs(num(v)) > 1e-9 for c, v in data)
                outlines[layer].append((list(zip(xs, ys)), bool(int(get(70) or 0) & 1)))
            elif kind == "POLYLINE":
                open_poly = (layer, [], bool(int(get(70) or 0) & 1))
            elif kind == "VERTEX" and open_poly:
                open_poly[1].append((num(get(10)), num(get(20))))
                bulged += get(42) is not None and abs(num(get(42))) > 1e-9
            elif kind == "SEQEND" and open_poly:
                outlines[open_poly[0]].append((open_poly[1], open_poly[2]))
                open_poly = None
            elif kind not in ("VERTEX", "SEQEND"):
                skipped[kind] += 1
        except (TypeError, ValueError):
            skipped[kind + " (unreadable)"] += 1
    every = [p for group in outlines.values() for pts, _ in group for p in pts] + [q for group in single.values() for a, b, c, d in group for q in ((a, b), (c, d))]
    if not every:
        raise ToolError("the drawing has no lines or polylines"
                        + (": it holds " + ", ".join(f"{n} {k}" for k, n in sorted(skipped.items())) if skipped else ""))
    bounds = [min(p[0] for p in every), max(p[0] for p in every), min(p[1] for p in every), max(p[1] for p in every)]
    tol = max(bounds[1] - bounds[0], bounds[3] - bounds[2], 1e-9) * 1e-7
    layers, sloped, total = [], 0, 0
    for name in sorted(set(outlines) | set(single)):
        rects: list[list[float]] = []
        loose = list(single.get(name, []))
        closed = []
        for pts, shut in outlines.get(name, []):
            if len(pts) > 2 and math.dist(pts[0], pts[-1]) <= tol:
                pts, shut = pts[:-1], True
            if shut and len(pts) >= 3:
                closed.append(pts)
            else:
                loose += [(*p, *q) for p, q in zip(pts, pts[1:])]
        loops, loose = _loops(loose, tol)
        for pts in closed + loops:
            got = _slabs(pts, tol)
            if got is None:
                sloped += 1
                loose += [(*p, *q) for p, q in zip(pts, pts[1:] + pts[:1])]
            else:
                rects += got
        straight = [ln for ln in loose if abs(ln[0] - ln[2]) <= tol or abs(ln[1] - ln[3]) <= tol]
        sloped_lines = len(loose) - len(straight)
        total += len(rects) + len(straight)
        layers.append({"name": name, "rects": rects, "lines": [list(ln) for ln in straight], "sloped_lines": sloped_lines})
    if total > MAX_SHAPES:
        raise ToolError(f"the drawing has {total:,} outlines and lines, more than the {MAX_SHAPES:,} that can be turned into obstructions here: export fewer layers")
    notes = []
    if unit not in UNITS:
        notes.append("the drawing does not state its unit: give the length of one drawing unit")
    if sloped:
        notes.append(f"{sloped} closed outlines have sloped edges: they are given as lines, not as areas")
    if n := sum(layer["sloped_lines"] for layer in layers):
        notes.append(f"{n} sloped lines are left out: an obstruction is a box along the axes")
    if bulged:
        notes.append(f"{bulged} polylines have arc segments, which are read as straight")
    curved = sum(n for k, n in skipped.items() if k in CURVED)
    if curved:
        notes.append(f"{curved} circles, arcs and splines are left out")
    if skipped.get("INSERT"):
        notes.append(f"{skipped['INSERT']} block references (INSERT) are left out: explode the blocks in the CAD program first")
    other = {k: n for k, n in skipped.items() if k not in CURVED and k != "INSERT"}
    if other:
        notes.append("not geometry, left out: " + ", ".join(f"{n} {k}" for k, n in sorted(other.items())[:8]))
    return {"kind": "2d", "unit": UNITS[unit][0] if unit in UNITS else None, "metres_per_unit": UNITS[unit][1] if unit in UNITS else None,
            "bounds": bounds, "layers": layers, "notes": notes}


# ── IFC ──

# what an element of a class becomes unless the user says otherwise
IFC_USE = {"IfcOpeningElement": "hole", "IfcDoor": "skip", "IfcWindow": "skip", "IfcSpace": "skip", "IfcFurnishingElement": "skip",
           "IfcFlowTerminal": "skip", "IfcFlowSegment": "skip", "IfcFlowFitting": "skip", "IfcAnnotation": "skip", "IfcGrid": "skip",
           "IfcSite": "skip", "IfcVirtualElement": "skip", "IfcRailing": "skip"}
MAX_ELEMENTS = 5000
MAX_CELLS = 400_000             # of the grid over one element that is not a box


def _volume(v, f) -> float:
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    import numpy as np
    return abs(float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) / 6.0)


def _fill(v, f, cell: float) -> list[list[float]]:
    """Boxes on a grid of the given cell size that cover the cells whose centres lie inside a closed surface."""
    import numpy as np
    lo = np.floor(v.min(axis=0) / cell + 1e-9).astype(int)
    hi = np.ceil(v.max(axis=0) / cell - 1e-9).astype(int)
    n = np.maximum(hi - lo, 1)
    if int(n[0]) * int(n[1]) * int(n[2]) > MAX_CELLS:
        return []
    cx = (lo[0] + np.arange(n[0]) + 0.5) * cell
    cy = (lo[1] + np.arange(n[1]) + 0.5) * cell
    cz = (lo[2] + np.arange(n[2]) + 0.5) * cell
    hits: dict[tuple[int, int], list[float]] = defaultdict(list)
    for a, b, c in v[f]:
        i0, i1 = np.searchsorted(cx, min(a[0], b[0], c[0])), np.searchsorted(cx, max(a[0], b[0], c[0]))
        j0, j1 = np.searchsorted(cy, min(a[1], b[1], c[1])), np.searchsorted(cy, max(a[1], b[1], c[1]))
        det = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if i0 == i1 or j0 == j1 or abs(det) < 1e-14:
            continue
        x, y = np.meshgrid(cx[i0:i1], cy[j0:j1], indexing="ij")
        p = ((b[1] - c[1]) * (x - c[0]) + (c[0] - b[0]) * (y - c[1])) / det
        q = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (y - c[1])) / det
        r = 1 - p - q
        inside = (p >= 0) & (q >= 0) & (r >= 0)
        z = p * a[2] + q * b[2] + r * c[2]
        for i, j in zip(*np.nonzero(inside)):
            hits[(i0 + int(i), j0 + int(j))].append(float(z[i, j]))
    solid = np.zeros(tuple(int(x) for x in n), dtype=bool)
    for (i, j), zs in hits.items():
        zs = sorted(zs)
        merged = [z for k, z in enumerate(zs) if k == 0 or z - zs[k - 1] > 1e-7]
        for z0, z1 in zip(merged[::2], merged[1::2]):
            solid[i, j, (cz > z0) & (cz < z1)] = True
    # runs along x, then joined along y, then along z
    runs: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for j in range(solid.shape[1]):
        for k in range(solid.shape[2]):
            row, i, found = solid[:, j, k], 0, []
            while i < len(row):
                if row[i]:
                    e = i
                    while e < len(row) and row[e]:
                        e += 1
                    found.append((i, e))
                    i = e
                else:
                    i += 1
            if found:
                runs[(j, k)] = found
    plates: dict[tuple[int, int, int], list[list[int]]] = defaultdict(list)       # (i0, i1, k) -> [j0, j1]
    for (j, k), found in sorted(runs.items()):
        for i0, i1 in found:
            spans = plates[(i0, i1, k)]
            if spans and spans[-1][1] == j:
                spans[-1][1] = j + 1
            else:
                spans.append([j, j + 1])
    blocks: dict[tuple[int, int, int, int], list[list[int]]] = defaultdict(list)  # (i0, i1, j0, j1) -> [k0, k1]
    for (i0, i1, k), spans in sorted(plates.items(), key=lambda t: t[0][2]):
        for j0, j1 in spans:
            stack = blocks[(i0, i1, j0, j1)]
            if stack and stack[-1][1] == k:
                stack[-1][1] = k + 1
            else:
                stack.append([k, k + 1])
    out = []
    for (i0, i1, j0, j1), stack in blocks.items():
        for k0, k1 in stack:
            out.append([float((lo[0] + i0) * cell), float((lo[0] + i1) * cell), float((lo[1] + j0) * cell), float((lo[1] + j1) * cell),
                        float((lo[2] + k0) * cell), float((lo[2] + k1) * cell)])
    return out


def _material(m, scale: float) -> tuple[str, list[dict]]:
    """The name of an element's material and, for a layered one, its layers as {material, thickness_m} from the first to the last."""
    if m is None:
        return "", []
    if m.is_a("IfcMaterialLayerSetUsage"):
        m = m.ForLayerSet
    elif m.is_a("IfcMaterialProfileSetUsage"):
        m = m.ForProfileSet
    name = lambda x: str(getattr(x, "Name", None) or "") if x is not None else ""
    if m.is_a("IfcMaterialLayerSet"):
        layers = [{"material": name(layer.Material) or "unnamed", "thickness_m": round(float(layer.LayerThickness or 0) * scale, 6)} for layer in m.MaterialLayers or []]
        return getattr(m, "LayerSetName", None) or " + ".join(x["material"] for x in layers), layers
    parts = (getattr(m, "Materials", None) or [c.Material for c in getattr(m, "MaterialConstituents", None) or []]
             or [x.Material for x in getattr(m, "MaterialProfiles", None) or []])
    if parts:
        return name(m) or " + ".join(dict.fromkeys(n for x in parts if (n := name(x)))), []
    return name(m), []


def read_ifc(text: str, cell: float = 0.1) -> dict:
    """Building elements of an IFC model as boxes in metres, by class.

    An element that fills the box around it (a straight wall or slab along the axes) is one box with its exact size.
    Any other shape is covered by boxes on a grid of the given cell size. Openings are not cut out of the walls: they
    come as boxes of their own (class IfcOpeningElement), which the workspace writes as holes.

    Args:
        text: The content of the .ifc file.
        cell: Size in metres of the grid for elements that are not boxes along the axes.

    Returns:
        ``kind`` '3d'; ``bounds`` [x0, x1, y0, y1, z0, z1]; ``layers``, each with ``name`` (the IFC class), ``use``
        (obstruction, hole or skip, as a first choice) and ``items``, each with ``name``, ``material`` and ``boxes``;
        ``notes``.
    """
    if len(text) > MAX_TEXT:
        raise ToolError("the model is too large to read here")
    if not 0.01 <= cell <= 5:
        raise ToolError("the cell size must lie between 0.01 and 5 m")
    try:
        import ifcopenshell
        import ifcopenshell.geom
        import ifcopenshell.util.element as element_util
        import numpy as np
    except ImportError:
        raise ToolError("reading IFC needs the package ifcopenshell: install it with  pip install ifcopenshell") from None
    if not text.lstrip().startswith("ISO-10303-21"):
        raise ToolError("the file is not an IFC model in text form (it does not begin with ISO-10303-21)")
    try:
        model = ifcopenshell.file.from_string(text)
        model.by_type("IfcProduct")
    except Exception as e:      # the reader raises its own kinds of error
        raise ToolError(f"the file cannot be read as IFC: {str(e)[:200]}") from None
    try:
        import ifcopenshell.util.unit as unit_util
        scale = float(unit_util.calculate_unit_scale(model))        # metres per length unit of the file; shapes come in metres already
    except Exception:
        scale = 1.0
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    settings.set("disable-opening-subtractions", True)
    products = [p for p in model.by_type("IfcProduct") if getattr(p, "Representation", None)]
    notes = []
    if len(products) > MAX_ELEMENTS:
        notes.append(f"the model has {len(products):,} elements with a shape; the first {MAX_ELEMENTS:,} were read")
        products = products[:MAX_ELEMENTS]
    layers: dict[str, list[dict]] = defaultdict(list)
    failed = coarse = gridded = total = 0
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    for p in products:
        try:
            shape = ifcopenshell.geom.create_shape(settings, p)
            v = np.array(shape.geometry.verts, dtype=float).reshape(-1, 3)
            f = np.array(shape.geometry.faces, dtype=int).reshape(-1, 3)
        except Exception:       # a shape that the geometry kernel cannot build
            failed += 1
            continue
        if not len(v) or not len(f):
            continue
        a, b = v.min(axis=0), v.max(axis=0)
        whole = [float(a[0]), float(b[0]), float(a[1]), float(b[1]), float(a[2]), float(b[2])]
        around = float(np.prod(np.maximum(b - a, 1e-9)))
        if _volume(v, f) >= 0.97 * around:
            boxes = [whole]
        else:
            boxes = _fill(v, f, cell)
            gridded += 1
            if not boxes:       # thinner than the grid, or too large for it: the box around it is the best that can be said
                boxes = [whole]
                coarse += 1
        try:
            material, build_up = _material(element_util.get_material(p), scale)
        except Exception:
            material, build_up = "", []
        total += len(boxes)
        if total > MAX_SHAPES:
            notes.append(f"more than {MAX_SHAPES:,} boxes: the rest of the model was left out; use a larger cell size or export fewer storeys")
            break
        for k in range(3):
            lo[k], hi[k] = min(lo[k], whole[2 * k]), max(hi[k], whole[2 * k + 1])
        layers[p.is_a()].append({"name": (p.Name or p.GlobalId or "")[:60], "material": str(material or "")[:80], "boxes": [[round(x, 6) for x in box] for box in boxes]}
                                 | ({"build_up": build_up} if build_up else {}))
    if not layers:
        raise ToolError("no element of the model has a shape that could be read" + (f" ({failed} failed)" if failed else ""))
    if failed:
        notes.append(f"{failed} elements have a shape that could not be built and are left out")
    if gridded:
        notes.append(f"{gridded} elements are not boxes along the axes (turned, sloped or curved): they are covered by boxes on a {cell:g} m grid")
    if coarse:
        notes.append(f"{coarse} of them are thinner than the grid or too large for it: these are given as the box around them")
    return {"kind": "3d", "bounds": [lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]], "notes": notes,
            "layers": [{"name": name, "use": IFC_USE.get(name, "obstruction"), "items": items} for name, items in sorted(layers.items())]}


def read(name: str, text: str, cell: float = 0.1) -> dict:
    """A drawing or model by the ending of its file name."""
    ending = name.lower().rsplit(".", 1)[-1]
    if ending == "dxf":
        return read_dxf(text)
    if ending == "ifc":
        return read_ifc(text, cell)
    if ending in ("dwg", "rvt", "ifczip", "ifcxml", "pln", "skp"):
        raise ToolError(f".{ending} files cannot be read: export the drawing as DXF (text) or the model as IFC (.ifc)")
    raise ToolError("only .dxf drawings and .ifc models can be imported")
