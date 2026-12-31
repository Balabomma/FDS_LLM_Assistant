"""The solid layers of every surface of an input, said plainly: what lies where, how thick, what is behind, and where it is used.

FDS conducts heat through the layers that &SURF lists, from the face inwards, and through nothing else: the size of the
obstruction plays no part (User's Guide, sections on solid boundaries and BACKING). This module reads those layers in every
way FDS lets them be written, and names what a reader of the file can easily get wrong.
"""
from __future__ import annotations

import re

from .fds_runner import Record, scan
from .geometry import _ASSIGN, _VALUE
from .tools import ToolError

MAX_SURFACES = 400
BEHIND = {"EXPOSED": "the other side of the solid", "VOID": "an air gap at ambient temperature", "INSULATED": "a perfect insulator"}
_FLOW = ("VEL", "VOLUME_FLOW", "MASS_FLUX_TOTAL", "MASS_FLOW", "MASS_FLUX")
_FIRE = ("HRRPUA", "MLRPUA")


def _values(body: str) -> list[tuple[str, list[int | None] | None, list, list[bool]]]:
    """Every assignment of a record as (NAME, the first index of each dimension or None, values, which dimensions are ranges)."""
    blank = re.sub(r"'(?:[^']|'')*'|\"[^\"]*\"", lambda m: "'" + "_" * (len(m[0]) - 2) + "'" if len(m[0]) > 1 else m[0], body)
    found = list(_ASSIGN.finditer(blank))
    out = []
    for m, nxt in zip(found, [*found[1:], None]):
        values: list = []
        for v in _VALUE.finditer(body, m.end(), nxt.start() if nxt else len(body)):
            word = next(g for g in v.groups()[1:] if g is not None)
            if v[4] is not None:
                try:
                    word = float(re.sub(r"[dD]", "e", word))
                except ValueError:
                    pass
            values += [word] * min(int(v[1] or 1), 1000)
        index, ranges = None, []
        if m[2] is not None:
            index = []
            for part in m[2].split(","):
                first = part.split(":")[0].strip()
                index.append(int(first) if first.isdigit() else 1 if not first and ":" in part else None)
                ranges.append(":" in part)
        out.append((m[1].upper(), index, values, ranges))
    return out


def _layers(body: str) -> tuple[list[dict], bool]:
    """The layers from the face inwards as {materials: [{id, share}], thickness_m}; and whether every index could be read."""
    layers: dict[int, dict] = {}
    clear = True
    at = lambda k: layers.setdefault(k, {"materials": {}, "thickness_m": None})
    for name, index, values, ranges in _values(body):
        if name not in ("MATL_ID", "MATL_MASS_FRACTION", "THICKNESS"):
            continue
        if index is not None and (not index or len(index) > 2 or index[0] is None or (len(index) == 2 and index[1] is None and len(values) > 1 and name == "THICKNESS")):
            clear = False
            continue
        if name == "THICKNESS":
            first = index[0] if index else 1
            for k, v in enumerate(values):
                if isinstance(v, float):
                    at(first + k)["thickness_m"] = v
        elif index is None or len(index) == 1:          # one material in each layer: MATL_ID='A','B' or MATL_ID(2)='B'
            first = index[0] if index else 1
            for k, v in enumerate(values):
                part = at(first + k)["materials"].setdefault(1, {"id": None, "share": None})
                part["id" if name == "MATL_ID" else "share"] = v
        else:                                           # MATL_ID(layer, component); the values run along the index that is a range
            along = 0 if ranges and ranges[0] and not ranges[1] else 1
            for k, v in enumerate(values):
                layer, part = (index[0] + k, index[1] or 1) if along == 0 else (index[0], (index[1] or 1) + k)
                one = at(layer)["materials"].setdefault(part, {"id": None, "share": None})
                one["id" if name == "MATL_ID" else "share"] = v
    out = []
    for k in range(1, max(layers, default=0) + 1):
        one = layers.get(k) or {"materials": {}, "thickness_m": None}
        parts = [p for _, p in sorted(one["materials"].items()) if isinstance(p["id"], str) and p["id"].strip()]
        alone = len(parts) == 1
        out.append({"materials": [{"id": p["id"].strip(), "share": 1.0 if alone and not isinstance(p["share"], float) else p["share"] if isinstance(p["share"], float) else None}
                                  for p in parts], "thickness_m": one["thickness_m"]})
    return out, clear


def _number(values: dict, name: str):
    v = values.get(name)
    return v[0] if v and isinstance(v[0], float) else None


def _text(values: dict, name: str) -> str | None:
    v = values.get(name)
    return v[0].strip() if v and isinstance(v[0], str) else None


def _true(values: dict, name: str) -> bool:
    return bool(values.get(name)) and str(values[name][0]).strip(".").upper() in ("T", "TRUE")


def _line(text: str, r: Record) -> int:
    return text.count("\n", 0, r.start) + 1


def report(script: str) -> dict:
    """{"surfaces": [...], "materials": [...], "notes": [...]}: every &SURF with its layers and every &MATL with its properties."""
    text = script.replace("\r\n", "\n")
    try:
        records = scan(text)
    except (ToolError, ValueError) as e:
        return {"surfaces": [], "materials": [], "notes": [str(e)]}
    of = lambda group: [r for r in records if r.group.upper() == group]
    read = lambda r: {name: values for name, _, values, _ in _values(r.body)}

    cells = []
    for r in of("MESH"):
        v = read(r)
        xb, ijk = v.get("XB") or [], v.get("IJK") or []
        if len(xb) >= 6 and len(ijk) >= 3 and all(isinstance(x, float) for x in [*xb[:6], *ijk[:3]]) and all(n >= 1 for n in ijk[:3]):
            cells.append([(xb[2 * a + 1] - xb[2 * a]) / ijk[a] for a in range(3)])
    finest = [min(c[a] for c in cells) for a in range(3)] if cells else None

    materials, known = [], {}
    for r in of("MATL"):
        v = read(r)
        name = _text(v, "ID")
        if not name:
            continue
        prop = lambda key: {"value": _number(v, key)} if _number(v, key) is not None else {"ramp": _text(v, key + "_RAMP")} if _text(v, key + "_RAMP") else None
        n = _number(v, "N_REACTIONS")
        reacts = int(n) if n else (1 if any(k in v for k in ("REFERENCE_TEMPERATURE", "A", "E")) else 0)
        m = {"id": name, "line": _line(text, r), "conductivity_W_mK": prop("CONDUCTIVITY"), "density_kg_m3": prop("DENSITY"), "specific_heat_kJ_kgK": prop("SPECIFIC_HEAT"),
             "emissivity": _number(v, "EMISSIVITY"), "reactions": reacts, "boils": _number(v, "BOILING_TEMPERATURE") is not None,
             "gives": [x for x in (v.get("SPEC_ID") or []) if isinstance(x, str)][:4], "leaves": [x for x in (v.get("MATL_ID") or []) if isinstance(x, str)][:4], "used_by": []}
        materials.append(m)
        known[name.upper()] = m

    # which surface each face of each obstruction carries, and how thick the obstruction is behind that face
    behind: dict[str, list[tuple[int, float, bool]]] = {}       # surface -> (line, depth of the solid behind the face, on every face)
    use: dict[str, dict[str, int]] = {}
    count = lambda name, kind: use.setdefault(name.upper(), {"OBST": 0, "VENT": 0, "other": 0}).__setitem__(kind, use[name.upper()][kind] + 1)
    default = next((_text(read(r), "ID") for r in of("SURF") if _true(read(r), "DEFAULT")), None)
    for r in of("OBST"):
        v = read(r)
        xb = v.get("XB") or []
        one, three, six = _text(v, "SURF_ID"), v.get("SURF_IDS"), v.get("SURF_ID6")
        faces = [one or default or "INERT"] * 6
        if three and len(three) >= 3:
            faces = [three[1]] * 4 + [three[2], three[0]]
        if six and len(six) >= 6:
            faces = list(six[:6])
        faces = [str(x or "INERT").strip() for x in faces]
        for name in dict.fromkeys(faces):
            count(name, "OBST")
        if len(xb) >= 6 and all(isinstance(x, float) for x in xb[:6]):
            least = min(abs(xb[2 * a + 1] - xb[2 * a]) for a in range(3))
            for k, name in enumerate(faces):
                a = k // 2
                if abs(xb[2 * a + 1] - xb[2 * a]) > least + 1e-9:
                    continue                    # the narrow edges of a wall or slab: heat is meant to cross its thin direction
                behind.setdefault(name.upper(), []).append((_line(text, r), abs(xb[2 * a + 1] - xb[2 * a]), len(set(faces)) == 1, a))
    for group in ("VENT", "PART", "GEOM", "HVAC"):
        for r in of(group):
            v = read(r)
            for name in [x for key in ("SURF_ID", "SURF_IDS", "SURF_ID6") for x in (v.get(key) or []) if isinstance(x, str)]:
                count(name.strip(), "VENT" if group == "VENT" else "other")

    surfaces, notes = [], []
    joined = bool(of("CATF"))
    if joined:
        notes.append("this input reads other files with &CATF: materials and surfaces defined there are not seen here")
    for r in of("SURF")[:MAX_SURFACES]:
        v = read(r)
        name = _text(v, "ID")
        if not name:
            continue
        layers, clear = _layers(r.body)
        if not any(x["materials"] for x in layers):
            layers = []                         # a THICKNESS alone, as for a surface of fixed temperature, makes no layer
        derived = any(k in v for k in ("SURFACE_VOLUME_RATIO", "RADIUS", "INNER_RADIUS")) or _true(v, "TGA_ANALYSIS") or _true(v, "HT3D")       # FDS takes the thickness from elsewhere
        stated = _text(v, "BACKING")
        backing = (stated or "EXPOSED").upper()
        total = sum(x["thickness_m"] or 0 for x in layers)
        kind = "layers" if layers else "fire" if any(k in v for k in _FIRE) else "flow" if any(k in v for k in _FLOW) else "fixed temperature" if "TMP_FRONT" in v else \
            "adiabatic" if _true(v, "ADIABATIC") else "given heat flux" if any(k in v for k in ("NET_HEAT_FLUX", "CONVECTIVE_HEAT_FLUX")) else "inert"
        s = {"id": name, "line": _line(text, r), "kind": kind, "layers": layers, "total_m": total if layers else None,
             "backing": backing if layers else None, "backing_stated": bool(stated), "behind": BEHIND.get(backing) if layers else None,
             "burns": any(k in v for k in _FIRE) or any(known.get(p["id"].upper(), {}).get("reactions") for x in layers for p in x["materials"]),
             "ht3d": _true(v, "HT3D"), "geometry": (_text(v, "GEOMETRY") or "CARTESIAN").upper(),
             "used": use.get(name.upper(), {"OBST": 0, "VENT": 0, "other": 0}) | ({"default": True} if _true(v, "DEFAULT") else {}), "notes": []}
        say = s["notes"].append
        if not clear:
            say("some layer indices of this surface could not be read here; the record itself is what FDS reads")
        for k, x in enumerate(layers, 1):
            if not x["materials"]:
                say(f"layer {k} has a thickness but no material")
            if x["thickness_m"] is None and derived:
                pass
            elif x["thickness_m"] is None:
                say(f"layer {k} has no THICKNESS: FDS needs one for every layer")
            elif x["thickness_m"] <= 0:
                say(f"layer {k} has THICKNESS {x['thickness_m']:g} m: it must be positive")
            for p in x["materials"]:
                if p["id"].upper() not in known and joined:
                    pass
                elif p["id"].upper() not in known:
                    say(f"layer {k} names the material {p['id']}, which no &MATL defines")
                else:
                    known[p["id"].upper()]["used_by"].append(name)
            shares = [p["share"] for p in x["materials"]]
            if len(shares) > 1 and all(isinstance(q, float) for q in shares) and abs(sum(shares) - 1) > 0.01:
                say(f"the mass fractions of layer {k} add up to {sum(shares):g}, not 1")
        if layers and not any(s["used"][k] for k in ("OBST", "VENT", "other")) and not s["used"].get("default"):
            say("no obstruction, vent or particle uses this surface")
        solids = behind.get(name.upper(), [])
        if layers and total > 0 and solids and backing == "EXPOSED" and not s["ht3d"]:
            cell = finest or [0.0] * 3           # the gas cell across the face
            deep = [(line, d) for line, d, _, a in solids if cell[a] > 0 and d - total >= cell[a] - 1e-9]
            if deep and len(deep) == len(solids):
                say(f"every obstruction that carries it is at least one cell thicker than its layers ({total * 1000:g} mm): FDS then takes BACKING='VOID' in place of 'EXPOSED', "
                    "so heat does not pass to the far side. BACKING='VOID' says the same openly")
            elif deep:
                say(f"{len({line for line, _ in deep})} of the obstructions that carry it, first on line {deep[0][0]}, are at least one cell thicker than its layers "
                    f"({total * 1000:g} mm): there FDS takes BACKING='VOID' in place of 'EXPOSED'")
            order = [tuple(sorted(p["id"].upper() for p in x["materials"])) for x in layers]
            if len(layers) > 1 and order != order[::-1] and any(whole and d - total < cell[a] for _, d, whole, a in solids):
                say("its layers differ front and back and it lies on both faces of a thin obstruction: from either face FDS starts with layer 1. If the far face should meet the "
                    "layers in the opposite order, give it a second &SURF with the layers reversed, with SURF_ID6 on the &OBST (User's Guide, solid boundaries)")
        if layers and solids and backing != "EXPOSED" and finest:
            thin = [line for line, d, _, _ in solids if d < 1e-9]
            if thin:
                say(f"it lies on an obstruction without thickness (line {thin[0]}) with BACKING='{backing}': both faces then conduct into their own {total * 1000:g} mm of layers, "
                    "and heat does not pass from one side to the other")
        surfaces.append(s)
    if len(of("SURF")) > MAX_SURFACES:
        notes.append(f"{len(of('SURF'))} surfaces: the first {MAX_SURFACES} are listed")
    for m in materials:
        m["used_by"] = list(dict.fromkeys(m["used_by"]))
        m["notes"] = []
        residues = {x.upper() for o in materials for x in o["leaves"]}
        if not m["used_by"] and m["id"].upper() not in residues and not joined:
            m["notes"].append("no surface uses this material")
        for key, label in (("conductivity_W_mK", "CONDUCTIVITY"), ("density_kg_m3", "DENSITY"), ("specific_heat_kJ_kgK", "SPECIFIC_HEAT")):
            if m[key] is None and (m["used_by"] or m["id"].upper() in residues):
                m["notes"].append(f"{label} is missing: FDS needs it for a material in a layer")
    return {"surfaces": surfaces, "materials": materials, "notes": notes, "cell_m": finest}
