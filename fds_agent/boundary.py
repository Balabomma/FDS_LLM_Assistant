"""What bounds the computational domain: for every outer face, how much of it is open, a wall, a fire or a flow.

FDS treats an outer mesh face as a solid wall with the default surface unless a VENT says otherwise. A file can
therefore be accepted and still be sealed by oversight, or blow air in with no way out. This module draws up the
faces as FDS will take them and names what stands out. It reads boxes (XB), MB, DB and PBX/PBY/PBZ; files with
GEOM, MULT or stretched meshes are not judged.
"""
from __future__ import annotations

import re

from .fds_runner import Record, reals, scan, value
from .tools import ToolError

E = 1e-6
SIDES = ("x min", "x max", "y min", "y max", "z min", "z max")
NAMES = ("XMIN", "XMAX", "YMIN", "YMAX", "ZMIN", "ZMAX")
BUILT_IN = {"INERT", "OPEN", "MIRROR", "PERIODIC", "HVAC"}
MOST = 120                      # sample points along one edge of a face
_FLOW = ("VEL", "VOLUME_FLOW", "MASS_FLUX_TOTAL", "MASS_FLOW")


def _has(body: str, *names: str) -> bool:
    return any(re.search(rf"\b{n}\s*(?:\([^)]*\)\s*)?=", body, re.I) for n in names)


def _number(body: str, name: str) -> float | None:
    got = reals(body, name, 1)
    return got[0] if got else None


def _line(text: str, r: Record) -> int:
    return text.count("\n", 0, r.start) + 1


def _kind(name: str, surfs: dict[str, str]) -> str:
    """What a surface does at a boundary: open, mirror, periodic, hvac, fire, flow in, flow out or wall."""
    up = name.upper()
    if up in ("OPEN", "MIRROR", "PERIODIC", "HVAC"):
        return up.lower()
    body = surfs.get(up, "")
    if _has(body, "HRRPUA", "MLRPUA"):
        return "fire"
    for n in _FLOW:
        if (v := _number(body, n)) is not None and v:
            return "flow in" if v < 0 else "flow out"
    return "wall"


def report(script: str) -> dict:
    """{"sides": [...], "findings": [...], "not_evaluated": str}; a side is {side, area_m2, parts: [{kind, surface, share}], text}."""
    records = scan(script)
    of = lambda g: [r for r in records if r.group.upper() == g]
    out: dict = {"sides": [], "findings": [], "not_evaluated": ""}
    meshes = [(r, reals(r.body, "XB", 6), re.search(r"\bIJK\s*=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", r.body, re.I)) for r in of("MESH")]
    for group, why in (("GEOM", "it has unstructured geometry (GEOM)"), ("MULT", "records are copied with MULT"),
                       ("TRNX", "the mesh is stretched"), ("TRNY", "the mesh is stretched"), ("TRNZ", "the mesh is stretched")):
        if of(group):
            out["not_evaluated"] = f"The boundaries of this file are not drawn up: {why}."
            return out
    if not meshes or any(b is None or n is None or min(b[1] - b[0], b[3] - b[2], b[5] - b[4]) <= 0 for _, b, n in meshes):
        out["not_evaluated"] = "The boundaries are not drawn up: a MESH with XB and IJK is needed."
        return out
    if any(_has(r.body, "CYLINDRICAL") for r, _, _ in meshes):
        out["not_evaluated"] = "The boundaries of a cylindrical mesh are not drawn up."
        return out

    surfs = {(value(r.body, "ID") or "").upper(): r.body for r in of("SURF")}
    default = next((n for n, b in surfs.items() if re.search(r"\bDEFAULT\s*=\s*\.?T", b, re.I)), None)
    default = default or (value(next((r.body for r in of("MISC")), ""), "SURF_DEFAULT") or "INERT").upper()
    dom = [f(b[k] for _, b, _ in meshes) for k, f in zip(range(6), (min, max) * 3)]
    solids = [b for r in of("OBST") if (b := reals(r.body, "XB", 6)) and min(b[1] - b[0], b[3] - b[2], b[5] - b[4]) > E]
    holes = [b for r in of("HOLE") if (b := reals(r.body, "XB", 6))]
    inside = lambda b, p: all(b[2 * a] - E <= p[a] <= b[2 * a + 1] + E for a in range(3))

    def patches() -> list[tuple[Record, str, int | None, list[float] | None, str | None]]:
        """Vents as (record, surface, axis, box, whole side): `whole side` for MB and DB, box otherwise."""
        got = []
        for r in of("VENT"):
            name = (value(r.body, "SURF_ID") or "INERT").upper()
            side = (value(r.body, "MB") or value(r.body, "DB") or "").upper()
            if side in NAMES:
                got.append((r, name, NAMES.index(side) // 2, None, side))
                continue
            b = reals(r.body, "XB", 6)
            for a, key in enumerate(("PBX", "PBY", "PBZ")):
                if (v := _number(r.body, key)) is not None:
                    b = list(dom)
                    b[2 * a] = b[2 * a + 1] = v
            if b:
                flat = [a for a in range(3) if abs(b[2 * a + 1] - b[2 * a]) < E]
                got.append((r, name, flat[0] if len(flat) == 1 else None, b, None))
        return got

    vents = patches()
    tally: dict[str, dict[tuple[str, str], float]] = {s: {} for s in (*SIDES, "inner outer faces")}
    areas = dict.fromkeys(tally, 0.0)
    used: set[int] = set()              # vents that cover at least one point of an outer face
    for m, (_, box, ijk) in enumerate(meshes):
        cells = [(box[2 * a + 1] - box[2 * a]) / int(ijk[a + 1]) for a in range(3)]
        for face in range(6):
            a, hi = face // 2, face % 2
            p, q = [x for x in range(3) if x != a]
            at = box[face]
            steps = [min(MOST, int(ijk[x + 1])) for x in (p, q)]
            size = [(box[2 * x + 1] - box[2 * x]) / n for x, n in zip((p, q), steps)]
            piece = size[0] * size[1]
            gas = at + (-cells[a] / 2 if hi else cells[a] / 2)                      # the first gas cell at this face
            # only what reaches that layer of cells can block the face: a large model has thousands of obstructions
            near, open_ = ([s for s in group if s[2 * a] - E <= gas <= s[2 * a + 1] + E] for group in (solids, holes))
            for i in range(steps[0]):
                for j in range(steps[1]):
                    point = [0.0, 0.0, 0.0]
                    point[p], point[q] = box[2 * p] + (i + 0.5) * size[0], box[2 * q] + (j + 0.5) * size[1]
                    point[a] = at + (cells[a] / 2 if hi else -cells[a] / 2)             # just outside
                    if any(k != m and inside(other, point) for k, (_, other, _) in enumerate(meshes)):
                        continue                                                    # another mesh goes on there
                    side = SIDES[face] if abs(at - dom[face]) < E else "inner outer faces"
                    areas[side] += piece
                    point[a] = at + (-cells[a] / 2 if hi else cells[a] / 2)             # the gas cell at the face
                    if any(inside(s, point) for s in near) and not any(inside(h, point) for h in open_):
                        key = ("blocked", "an obstruction")
                    else:
                        key = ("wall", default)
                        for n, (r, name, axis, b, whole) in enumerate(vents):          # the first VENT that covers a place counts
                            if whole:
                                hit = whole == NAMES[face] and abs(at - dom[face]) < E
                            else:
                                hit = (axis == a and abs(b[2 * a] - at) <= cells[a] / 2 + E
                                       and b[2 * p] - E <= point[p] <= b[2 * p + 1] + E and b[2 * q] - E <= point[q] <= b[2 * q + 1] + E)
                            if hit:
                                key = (_kind(name, surfs), name)
                                used.add(n)
                                break
                    tally[side][key] = tally[side].get(key, 0.0) + piece

    words = {"wall": "solid wall", "open": "open", "mirror": "mirror (symmetry)", "periodic": "periodic", "hvac": "HVAC", "fire": "burner",
             "flow in": "air blown in", "flow out": "air drawn out", "blocked": "covered by an obstruction"}
    for side, parts in tally.items():
        if not areas[side]:
            continue
        listed = sorted(({"kind": k, "surface": s, "share": round(v / areas[side], 4)} for (k, s), v in parts.items()), key=lambda d: -d["share"])
        text = ", ".join(f"{d['share']:.0%} {words[d['kind']]}" + (f" ({d['surface']})" if d["kind"] not in ("open", "mirror", "periodic", "hvac", "blocked") else "")
                         for d in listed if d["share"] >= 0.0005)
        out["sides"].append({"side": side, "area_m2": round(areas[side], 4), "parts": listed, "text": text})

    def add(severity: str, text: str, r: Record | None = None) -> None:
        out["findings"].append({"severity": severity, "text": text, "line": _line(script, r) if r else 0})

    # surfaces that are named but not defined: FDS stops (read.f90: ERROR 812 for a VENT, 605 for an OBST)
    for r in of("VENT"):
        name = value(r.body, "SURF_ID")
        if name and name.upper() not in BUILT_IN and name.upper() not in surfs:
            add("error", f"the VENT on line {_line(script, r)} names the surface '{name}', which no &SURF defines: FDS stops with ERROR 812 (SURF_ID not found)", r)
    for r in of("OBST"):
        named = re.findall(r"\bSURF_ID[S6]?\s*=\s*((?:'[^']*'\s*,?\s*)+)", r.body, re.I)
        for name in dict.fromkeys(n for part in named for n in re.findall(r"'([^']*)'", part)):
            if name.upper() not in BUILT_IN and name.upper() not in surfs:
                add("error", f"the OBST on line {_line(script, r)} names the surface '{name}', which no &SURF defines: FDS stops with ERROR 605 (SURF_ID does not exist)", r)
    # OPEN, MIRROR and PERIODIC belong on the outside of the domain. FDS 6.11 was run on both cases: on an obstruction
    # inside it stops with ERROR 819, in the air with ERROR 818
    for n, (r, name, axis, b, whole) in enumerate(vents):
        if name in ("OPEN", "MIRROR", "PERIODIC") and not whole and axis is not None and n not in used and not any(
                k < n and vents[k][3] and vents[k][2] == axis and abs(vents[k][3][2 * axis] - b[2 * axis]) < E for k in used):
            on_solid = any(abs(s[2 * axis + k] - b[2 * axis]) < E and all(s[2 * x] - E <= b[2 * x] and b[2 * x + 1] <= s[2 * x + 1] + E
                                                                      for x in range(3) if x != axis) for s in solids for k in (0, 1))
            add("error", f"the {name} VENT on line {_line(script, r)} does not lie on an outer face of a mesh: FDS stops with "
                         + ("ERROR 819 (OPEN, MIRROR or PERIODIC must be on an exterior boundary). For an opening in a wall use &HOLE"
                            if on_solid else "ERROR 818 (the VENT is not attached to a solid). An open boundary belongs on the outside of the domain"), r)

    kinds = {k for parts in tally.values() for (k, _), v in parts.items() if v > 0}
    leaks = any(_has(r.body, "LEAK_AREA") for r in of("ZONE")) or bool(of("HVAC")) or "hvac" in kinds
    burns = any(_has(b, "HRRPUA", "MLRPUA", "HEAT_OF_REACTION") for b in surfs.values()) or any(_has(r.body, "HRRPUV") for r in of("INIT"))
    opening = kinds & {"open", "flow out"} or "periodic" in kinds
    if not opening and not leaks:
        if "flow in" in kinds:
            add("warning", "air is blown into the domain, but no outer face is open and nothing draws air out, so the pressure keeps rising. "
                           "Add an OPEN vent or an exhaust")
        elif burns:
            add("warning", "no outer face is open and no leak is defined, so the domain is sealed: FDS then raises the background pressure as the fire heats "
                           "the gas, and the fire can run out of oxygen (User's Guide, Sealed Compartments, Leakage, and Void Spaces). If the room has "
                           "a door, a window or leaks, add an OPEN vent or a ZONE with LEAK_AREA")
    if "flow out" in kinds and not kinds & {"open", "flow in"} and not leaks:
        add("warning", "air is drawn out of the domain, but no outer face is open and nothing blows air in, so the pressure keeps falling. Add an OPEN vent or a supply")
    for one, other in (("x min", "x max"), ("y min", "y max"), ("z min", "z max")):
        has = lambda s: any(k == "periodic" and v > 0 for (k, _), v in tally[s].items())
        if has(one) != has(other):
            add("warning", f"{one if has(one) else other} is PERIODIC but {other if has(one) else one} is not: what leaves through a periodic face "
                           "enters through the opposite one, so both need it")
    return out


def findings(script: str) -> list[dict]:
    """The findings alone, for the model checks; an unreadable file gives none."""
    try:
        return report(script)["findings"]
    except (ToolError, ValueError, ZeroDivisionError):
        return []
