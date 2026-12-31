"""Write FDS inputs to the scratch folder and check them with a set-up-only run.

The input text comes from a language model, so it is treated as untrusted: FDS itself passes
BINGEOM_DIR to a system command and writes wherever RESULTS_DIR or CHID point.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from math import prod
from pathlib import Path
from typing import Callable

from . import system
from .config import Config
from .system import Job
from .tools import ToolError, Toolset

STOP_GRACE_S = 10.0
MAX_TEXT_BYTES = 2_000_000
# Parameters that name a file or folder. BINGEOM_DIR reaches a shell (FDS 6.11.0 read.f90, READ_DUMP).
FILE_PARAMETERS = re.compile(
    r"\b(BINGEOM_DIR|RESULTS_DIR|RENDER_FILE|OTHER_FILES|EXTERNAL_FILENAME|EXTERNAL_HEARTBEAT_FILENAME|RESTART_CHID"
    r"|BULK_DENSITY_FILE|BINARY_FILE|READ_BINARY|UVWFILE|TMPFILE|SPECFILE)\b", re.I)


@dataclass
class Record:
    group: str
    start: int        # of the ampersand
    end: int          # of the closing slash
    body: str         # without comments


def scan(text: str) -> list[Record]:
    """Namelist records, reading quotes and ! comments as Fortran does."""
    out, i = [], 0
    for m in re.finditer(r"^[ \t]*&(\w+)", text, re.M):
        if m.start() < i:
            continue
        j, quote, body = m.end(), "", []
        while j < len(text):
            ch = text[j]
            if quote:
                quote = "" if ch == quote else quote
            elif ch in "'\"":
                quote = ch
            elif ch == "!":
                j = text.find("\n", j)
                if j < 0:
                    j = len(text)
                continue
            elif ch == "/":
                break
            elif ch == "\n" and (nxt := re.match(r"\n[ \t]*&(\w+)", text[j:j + 40])):
                # FDS reads on to the next slash and drops the second record without a word
                line = text.count(chr(10), 0, m.start()) + 1
                raise ToolError(f"&{m[1]} on line {line} has no closing / before the next record, &{nxt[1]}: add it")
            body.append(ch)
            j += 1
        else:
            raise ToolError(f"&{m[1]} on line {text.count(chr(10), 0, m.start()) + 1} has no closing /")
        out.append(Record(m[1], text.index("&", m.start()), j, "".join(body)))
        i = j
    for g in ("MESH", "MULT", "TIME", "HEAD"):
        if len(re.findall(rf"^[ \t]*&{g}\b", text, re.M | re.I)) != sum(r.group.upper() == g for r in out):
            raise ToolError(f"cannot read the &{g} records reliably: check quotes and closing slashes")
    return out


def _integers(body: str, name: str, count: int, default: tuple[int, ...]) -> list[tuple[int, ...]]:
    """Every value given to an integer parameter; refuses forms this simple reader does not know."""
    body = re.sub(r"'[^']*'|\"[^\"]*\"", "''", body)
    found = []
    for m in re.finditer(rf"\b{name}\b", body, re.I):
        w = re.match(r"\s*=\s*((?:[-+]?\d+(?:\s*,\s*|\s+|$)){%d})" % count, body[m.end():] + " ")
        if not w:
            raise ToolError(f"cannot read {name}: write it as {name}={','.join(['n'] * count)}")
        found.append(tuple(int(x) for x in re.findall(r"[-+]?\d+", w[1])))
    return found or [default]


def mesh_copies(records: list[Record]) -> list[int]:
    """How many meshes each MESH record stands for, with its MULT copies."""
    copies: dict[str, int] = {}
    for r in records:
        if r.group.upper() == "MULT":
            def span(a):
                lo = min(x[0] for x in _integers(r.body, f"{a}_LOWER", 1, (0,)))
                hi = max(x[0] for x in _integers(r.body, f"{a}_UPPER", 1, (0,)))
                return max(1, hi - lo + 1)
            n = max(span("N"), prod(span(a) for a in "IJK"))
            for i in re.findall(r"\bID\s*=\s*['\"]([^'\"]*)", r.body, re.I) or [""]:
                copies[i.strip()] = max(n, copies.get(i.strip(), 1))
    return [max([copies.get(i.strip(), 1) for i in re.findall(r"\bMULT_ID\s*=\s*['\"]([^'\"]*)", r.body, re.I)], default=1)
            for r in records if r.group.upper() == "MESH"]


def total_cells(records: list[Record]) -> int:
    """Cells over all meshes with MULT copies; never too low (skipped copies are counted)."""
    copies: dict[str, int] = {}
    for r in records:
        if r.group.upper() == "MULT":
            def span(a):
                lo = min(x[0] for x in _integers(r.body, f"{a}_LOWER", 1, (0,)))
                hi = max(x[0] for x in _integers(r.body, f"{a}_UPPER", 1, (0,)))
                return max(1, hi - lo + 1)
            n = max(span("N"), prod(span(a) for a in "IJK"))
            for i in re.findall(r"\bID\s*=\s*['\"]([^'\"]*)", r.body, re.I) or [""]:
                copies[i.strip()] = max(n, copies.get(i.strip(), 1))
    total = 0
    for r in records:
        if r.group.upper() == "MESH":
            cells = max(prod(max(1, x) for x in v) for v in _integers(r.body, "IJK", 3, (10, 10, 10)))
            ids = re.findall(r"\bMULT_ID\s*=\s*['\"]([^'\"]*)", r.body, re.I)
            if len(ids) != len(re.findall(r"\bMULT_ID\b", r.body, re.I)):
                raise ToolError("cannot read MULT_ID: write it as MULT_ID='name'")
            total += cells * max([copies.get(i.strip(), 1) for i in ids], default=1)
    return total


def value(body: str, name: str) -> str | None:
    """The first value of a parameter in a record, without quotes."""
    m = re.search(rf"\b{name}\s*=\s*(?:'([^']*)'|\"([^\"]*)\"|([-+.\d][-+.\deE]*))", body, re.I)
    found = next((g for g in m.groups() if g is not None), None) if m else None
    if found is not None and m[3] is not None:
        try:
            float(found)
        except ValueError:              # a slip such as 0..5
            return None
    return found


def reals(body: str, name: str, n: int) -> list[float] | None:
    """The n numbers given to a parameter."""
    m = re.search(rf"\b{name}\s*=\s*((?:[-+.\d][-+.\deE]*(?:\s*,\s*|\s+|$)){{{n}}})", body + " ", re.I)
    try:
        return [float(x) for x in re.split(r"[\s,]+", m[1].strip(" ,\t\n"))] if m else None
    except ValueError:                  # a slip such as 0..5
        return None


def contents(records: list[Record], full: bool = False) -> dict:
    """Vents, devices and fire size worked out from the input, to compare with what was asked for.

    FDS accepts a door in the wrong place or a fire of the wrong size; this shows them. Records it cannot
    evaluate are named in `not_evaluated`.
    """
    out: dict = {"vents": [], "devices": [], "not_evaluated": [], "not_flat": [], "outside_mesh": []}
    meshes = [reals(r.body, "XB", 6) for r in records if r.group.upper() == "MESH" and not re.search(r"\bMULT_ID\b", r.body, re.I)]
    known = bool(meshes) and all(meshes) and len(meshes) == sum(r.group.upper() == "MESH" for r in records)
    box = [f(m[i] for m in meshes) for i, f in enumerate((min, max) * 3)] if known else None
    if box:
        numbers = [_integers(r.body, "IJK", 3, (10, 10, 10))[-1] for r in records if r.group.upper() == "MESH"]
        cells = [[round((m[2 * a + 1] - m[2 * a]) / max(1, n[a]), 6) for a in range(3)] for m, n in zip(meshes, numbers)]
        volume = [prod(m[2 * a + 1] - m[2 * a] for a in range(3)) for m in (box, *meshes)]
        # several meshes with equal cells that fill a box are one room
        if all(c == cells[0] for c in cells) and abs(sum(volume[1:]) - volume[0]) <= 1e-6 * abs(volume[0]):
            out["mesh_m"], out["cell_m"] = box, cells[0]
    solids = [xb for r in records if r.group.upper() == "OBST" and (xb := reals(r.body, "XB", 6))]
    all_solids = len(solids) == sum(r.group.upper() == "OBST" for r in records) and not any(r.group.upper() in ("GEOM", "HOLE") for r in records)
    per_area = {value(r.body, "ID"): float(q) for r in records
                if r.group.upper() == "SURF" and (q := value(r.body, "HRRPUA")) is not None}
    ignites = {value(r.body, "ID"): float(t) for r in records if r.group.upper() == "SURF" and (t := value(r.body, "IGNITION_TEMPERATURE")) is not None}
    moving = {value(r.body, "ID") for r in records if r.group.upper() == "SURF" and (value(r.body, "VEL") or value(r.body, "VOLUME_FLOW"))}
    fire = 0.0
    for r in records:
        group = r.group.upper()
        surf = value(r.body, "SURF_ID")
        if group == "VENT":
            xb = reals(r.body, "XB", 6)
            face = value(r.body, "DB") or (value(r.body, "MB") if len(meshes) == 1 else None)
            if not xb and box and face and re.fullmatch(r"[XYZ](MIN|MAX)", face.upper()):
                a = "XYZ".index(face[0].upper())
                xb = list(box)
                xb[2 * a] = xb[2 * a + 1] = box[2 * a + face.upper().endswith("MAX")]
            flat = [a for a in range(3) if xb and abs(xb[2 * a + 1] - xb[2 * a]) < 1e-6]
            thin = [a for a in range(3) if xb and "mesh_m" in out and abs(xb[2 * a + 1] - xb[2 * a]) <= out["cell_m"][a] + 1e-6]
            if xb and not flat and len(thin) == 1:
                # a plane that was given a small thickness; FDS wants the outer face itself
                a = thin[0]
                near = min(box[2 * a:2 * a + 2], key=lambda x: min(abs(x - xb[2 * a]), abs(x - xb[2 * a + 1])))
                if min(abs(near - x) for x in xb[2 * a:2 * a + 2]) < 1e-6:
                    out["loose"] = [*out.get("loose", []), {"xb_m": xb, "on_m": [near if i // 2 == a else x for i, x in enumerate(xb)]}]
            if xb and not flat:
                out["not_flat"].append("&VENT" + " ".join(r.body.split("\n")))
                continue
            if xb and box and any(xb[2 * a] < box[2 * a] - 1e-6 or xb[2 * a + 1] > box[2 * a + 1] + 1e-6 for a in range(3)):
                out["outside_mesh"].append("&VENT" + " ".join(r.body.split("\n")))    # FDS cuts it off without a word
            if len(flat) > 1:
                out["no_area"] = [*out.get("no_area", []), {"surface": surf, "xb_m": xb} | ({"moves": True} if surf in moving else {})]
                continue
            if not flat or re.search(r"\b(MULT_ID|RADIUS|SPREAD_RATE)\b", r.body, re.I):
                out["not_evaluated"].append(f"VENT {surf or ''} {value(r.body, 'ID') or value(r.body, 'MB') or ''}".strip())
                continue
            at = xb[2 * flat[0]]
            if "mesh_m" in out and all_solids:
                a = flat[0]
                near = min(box[2 * flat[0]:2 * flat[0] + 2], key=lambda x: abs(x - at))
                if 1e-6 < abs(near - at) <= 2 * out["cell_m"][flat[0]] + 1e-6 and not any(abs(at - s[2 * flat[0] + e]) < 1e-6 for s in solids for e in (0, 1)):
                    out["loose"] = [*out.get("loose", []), {"xb_m": xb, "on_m": [near if i // 2 == flat[0] else x for i, x in enumerate(xb)]}]
                elif surf in moving and box[2 * a] + 1e-6 < at < box[2 * a + 1] - 1e-6 and not any(abs(at - s[2 * a + e]) < 1e-6 for s in solids for e in (0, 1)):
                    # a fan in mid-air: two axes exchanged if that brings it to an outer face, else the nearest one
                    on = [near if i // 2 == a else x for i, x in enumerate(xb)]
                    for b in range(3):
                        low, high = box[2 * b:2 * b + 2]
                        edge = min((low, high), key=lambda x: abs(x - at))
                        if b != a and abs(edge - at) <= 2 * out["cell_m"][b] + 1e-6 and box[2 * a] - 1e-6 <= xb[2 * b] and xb[2 * b + 1] <= box[2 * a + 1] + 1e-6:
                            on = list(xb)
                            on[2 * a:2 * a + 2], on[2 * b:2 * b + 2] = xb[2 * b:2 * b + 2], [edge, edge]
                    out["loose"] = [*out.get("loose", []), {"xb_m": xb, "on_m": on}]
                elif flat[0] == 2 and surf in per_area and box[4] + 1e-6 < at < box[5] - 1e-6 and not any(abs(at - s[4 + e]) < 1e-6 for s in solids for e in (0, 1)):
                    out["hanging_fire"] = {"surface": surf, "xb_m": xb, "thick_m": [*xb[:4], round(max(box[4], at - out["cell_m"][2]), 4), at]}
            sides = [a for a in range(3) if a != flat[0]]
            area = prod(abs(xb[2 * a + 1] - xb[2 * a]) for a in sides)
            vent = {"surface": surf, "plane": f"{'xyz'[flat[0]]}={xb[2 * flat[0]]:g}"}
            vent |= {f"{'xyz'[a]}_m": sorted(xb[2 * a:2 * a + 2]) for a in sides}
            vent |= {f"size_{'xyz'[a]}_m": round(abs(xb[2 * a + 1] - xb[2 * a]), 4) for a in sides} | {"area_m2": round(area, 4)}
            if surf in per_area:
                vent["fire_kW"] = round(per_area[surf] * area, 3)
                if surf in ignites:
                    vent["ignites_C"] = ignites[surf]
                fire += per_area[surf] * area
            out["vents"].append(vent)
        elif group == "DEVC" and (xyz := reals(r.body, "XYZ", 3)):
            out["devices"].append({"id": value(r.body, "ID"), "quantity": value(r.body, "QUANTITY"), "xyz_m": xyz})
        elif group == "OBST" and any(s and re.search(rf"['\"]{re.escape(s)}['\"]", r.body) for s in per_area):
            xb, names = reals(r.body, "XB", 6), re.search(r"\bSURF_IDS\s*=\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'", r.body, re.I)
            size = [abs(xb[2 * a + 1] - xb[2 * a]) for a in range(3)] if xb else [0]
            if len(size) == 3 and size[2] < 1e-6 < min(size[:2]) and "mesh_m" in out and xb[4] > box[4] + 1e-6:
                out["thin_fire"] = {"xb_m": xb, "thick_m": [*xb[:4], round(max(box[4], xb[5] - out["cell_m"][2]), 4), xb[5]]}
            if min(size) < 1e-6 or re.search(r"\b(MULT_ID|SURF_ID6)\b", r.body, re.I) or not (names or surf):
                out["not_evaluated"].append("fire surface on an OBST" + (" without volume" if xb and min(size) < 1e-6 else ""))
                continue
            top, side = size[0] * size[1], 2 * size[2] * (size[0] + size[1])
            faces = [("top", names[1] if names else surf, top), ("sides", names[2] if names else surf, side)]
            for where, s, area in faces:
                if s in per_area:
                    kw = per_area[s] * area
                    fire += kw
                    v = {"surface": s, "plane": f"z={xb[5]:g}" if where == "top" else "the sides of an OBST", "area_m2": round(area, 4), "fire_kW": round(kw, 3)} | (
                        {"ignites_C": ignites[s]} if s in ignites else {})
                    if where == "top":
                        v |= {"obst_m": xb} | {f"{'xyz'[a]}_m": sorted(xb[2 * a:2 * a + 2]) for a in (0, 1)} | {f"size_{'xyz'[a]}_m": round(size[a], 4) for a in (0, 1)}
                    out["vents"].append(v)
    out["total_fire_kW"] = round(fire, 3)
    if full:
        out["solids"] = solids
    if not full:
        out["devices"] = out["devices"][:3]
        out["vents"] = out["vents"][:5]
    return {k: v for k, v in out.items() if v not in ([], None)}


def loose_vent(name: str, records: list[Record]) -> str:
    """The VENT that FDS names only by number, and where the outer faces are."""
    vents = [r for r in records if r.group.upper() == "VENT"]
    hit = next((r for r in vents if re.search(rf"\bID\s*=\s*'{re.escape(name)}'", r.body)), None)
    if not hit and name.isdigit() and 0 < int(name) <= len(vents):
        hit = vents[int(name) - 1]
    out = "a VENT must lie on an outer face of the mesh or on an OBST"
    if hit:
        out = f"&VENT {' '.join(hit.body.split())} / hangs in the open: " + out
    if mesh := contents(records).get("mesh_m"):
        out += "; the outer faces are " + ", ".join(f"{a}={mesh[2 * k]:g} and {a}={mesh[2 * k + 1]:g}" for k, a in enumerate("xyz"))
        xb = re.search(r"\bXB\s*=\s*([-+.\deE,\s]+)", hit.body, re.I) if hit else None
        xb = [float(x) for x in re.findall(r"[-+.\deE]+", xb[1])] if xb else []
        flat = [a for a in range(3) if len(xb) == 6 and xb[2 * a] == xb[2 * a + 1]]
        if len(flat) == 1:                  # the plane was often meant for another axis
            a = flat[0]
            for b in (b for b in (2, 1, 0) if b != a and xb[2 * a] in mesh[2 * b:2 * b + 2]):
                new = list(xb)
                new[2 * a:2 * a + 2], new[2 * b:2 * b + 2] = xb[2 * b:2 * b + 2], xb[2 * a:2 * a + 2]
                out += f"; if the face {'xyz'[b]}={xb[2 * a]:g} is meant: XB={','.join(f'{x:g}' for x in new)}"
                break
    return out[:600]


def wall_lining(records: list[Record], box: list[float] | None) -> dict | None:
    """The one SURF with a material and no fire, and the outer walls that it does not cover; None if that is not clear.

    Of overlapping VENTs FDS takes the first, so a lining listed before the door would close it: that wall counts as not covered.
    """
    # the SURF of an object in the room (a sofa, a table) is no lining: what counts is the one that no OBST names
    solid = " ".join(r.body for r in records if r.group.upper() in ("OBST", "GEOM"))
    linings = [r for r in records if r.group.upper() == "SURF" and value(r.body, "MATL_ID") and not re.search(r"\bHRRPUA\b|\bMLRPUA\b", r.body, re.I)
               and (i := value(r.body, "ID")) and f"'{i}'" not in solid]
    if any(re.search(r"\bDEFAULT\s*=\s*\.?T", r.body, re.I) for r in records if r.group.upper() == "SURF"):
        return None
    if len(linings) != 1 or not box:
        return None
    name = value(linings[0].body, "ID")
    vents = [r for r in records if r.group.upper() == "VENT"]
    last_other = max((r.start for r in vents if value(r.body, "SURF_ID") != name), default=-1)
    faces = {}
    for i, face in enumerate(("XMIN", "XMAX", "YMIN", "YMAX")):
        xb = list(box)
        xb[i - i % 2] = xb[i - i % 2 + 1] = box[i]
        faces[face] = xb
    bare = [f for f, xb in faces.items() if not any(
        value(r.body, "SURF_ID") == name and r.start > last_other
        and ((value(r.body, "DB") or value(r.body, "MB") or "").upper() == f or ((v := reals(r.body, "XB", 6)) and all(abs(p - q) < 1e-6 for p, q in zip(v, xb))))
        for r in vents)]
    return {"surface": name, "bare": bare, "faces": faces}


def settings(records: list[Record]) -> dict:
    """Duration, meshes, ambient temperature and constant material properties, with the FDS defaults where a value
    is absent. A value this simple reader cannot work out is left out."""
    def last(body, name):
        m = re.findall(rf"\b{name}(?:\(1(?::1)?\))?\s*=\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)", body, re.I)
        return float(m[-1]) if m else None

    def of(group):
        return [re.sub(r"\b(?:ID|FYI|TITLE)\s*=\s*(?:'[^']*'|\"[^\"]*\")", "", r.body, flags=re.I) for r in records if r.group.upper() == group]

    time, misc, meshes = " ".join(of("TIME")), " ".join(of("MISC")), of("MESH")
    end, begin, ambient = last(time, "T_END"), last(time, "T_BEGIN"), last(misc, "TMPA")
    out: dict = {"duration_s": (1.0 if end is None else end) - (begin or 0.0), "ambient_C": 20.0 if ambient is None else ambient}
    if meshes and not any(re.search(r"\bMULT_ID\b", b, re.I) for b in meshes):
        out["mesh_count"] = len(meshes)
        sizes = set()
        for b in meshes:
            xb = re.search(r"\bXB\s*=\s*([-+.\deE,\s]+)", b, re.I)
            x = [float(v) for v in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", xb[1])] if xb else []
            if len(x) != 6:
                break
            n = _integers(b, "IJK", 3, (10, 10, 10))[-1]
            sizes |= {round((x[2 * a + 1] - x[2 * a]) / max(1, n[a]), 4) for a in range(3)}
        else:
            if not any(of(g) for g in ("TRNX", "TRNY", "TRNZ")):
                out["cell_sizes_m"] = sorted(sizes)
    def text(body, name):
        m = re.search(rf"\b{name}\s*=\s*['\"]([^'\"]*)", body, re.I)
        return m[1].strip() if m else None

    boxes = [re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", m[1]) for b in meshes if (m := re.search(r"\bXB\s*=\s*([-+.\deE,\s]+)", b, re.I))]
    found = contents(records, full=True)
    box = None
    if boxes and len(boxes) == len(meshes) and all(len(b) == 6 for b in boxes) and "mesh_count" in out:
        box = [f(float(b[i]) for b in boxes) for i, f in enumerate((min, max) * 3)]
        faces = {}
        for i, name in enumerate(("XMIN", "XMAX", "YMIN", "YMAX", "ZMIN", "ZMAX")):
            area = prod(box[2 * a + 1] - box[2 * a] for a in range(3) if a != i // 2)
            is_open = sum(v["area_m2"] for v in found.get("vents", []) if (v["surface"] or "").upper() == "OPEN" and v["plane"] == f"{'xyz'[i // 2]}={box[i]:g}")
            faces[name] = is_open >= 0.99 * area
        out["open_faces"] = faces
        out["face_sizes_m"] = {name: [box[2 * a + 1] - box[2 * a] for a in range(3) if a != i // 2] for i, name in enumerate(faces)}
        out["long_axis"] = max("XYZ", key=lambda a: box[2 * "XYZ".index(a) + 1] - box[2 * "XYZ".index(a)])
    props = {text(r.body, "ID"): r.body for r in records if r.group.upper() == "PROP"}
    kinds = {"CHAMBER OBSCURATION": "smoke_detector", "LINK TEMPERATURE": "heat_detector", "SPRINKLER LINK TEMPERATURE": "sprinkler"}
    out["detectors"] = []
    for r in records:
        if r.group.upper() == "DEVC":
            p = props.get(text(r.body, "PROP_ID"), "")
            if kind := kinds.get((text(p, "QUANTITY") or text(r.body, "QUANTITY") or "").upper()):
                out["detectors"].append({"kind": kind, "rti": last(p, "RTI"), "activation_C": last(p, "ACTIVATION_TEMPERATURE"), "prop": text(r.body, "PROP_ID")})
    probes = [b for b in of("DEVC") if re.search(r"THERMOCOUPLE|(?<!LINK )TEMPERATURE", text(b, "QUANTITY") or "", re.I)]
    if not any(re.search(r"\bMULT_ID\b", b, re.I) for b in probes):
        out["thermometers"] = int(sum(last(b, "POINTS") or 1 for b in probes))
    flow = {text(r.body, "ID"): (last(r.body, "VEL"), last(r.body, "VOLUME_FLOW")) for r in records if r.group.upper() == "SURF"}
    out["flows"] = []
    for v in found.get("vents", []):
        vel, vol = flow.get(v["surface"], (None, None))
        if (vel or vol) and v["area_m2"]:
            vol = vel * v["area_m2"] if vol is None else vol
            face = next((n for i, n in enumerate(("XMIN", "XMAX", "YMIN", "YMAX", "ZMIN", "ZMAX")) if box and v["plane"] == f"{'xyz'[i // 2]}={box[i]:g}"), None)
            out["flows"].append({"surface": v["surface"], "direction": "in" if vol < 0 else "out", "volume_m3_s": abs(vol), "velocity_m_s": abs(vol) / v["area_m2"], "face": face})
    out["wall_lining"] = wall_lining(records, found.get("mesh_m"))
    wind = " ".join(of("WIND")) + " " + misc
    out["wind_m_s"] = last(wind, "SPEED") or ((last(wind, "U0") or 0.0) ** 2 + (last(wind, "V0") or 0.0) ** 2) ** 0.5
    ramps: dict = {}
    for r in records:
        if r.group.upper() == "RAMP" and (name := text(r.body, "ID")) and (t := last(r.body, "T")) is not None and (f := last(r.body, "F")) is not None:
            ramps.setdefault(name, []).append([t, f])
    out["fire_growth"] = [{"surface": text(r.body, "ID"), "tau_q": last(r.body, "TAU_Q"), "ramp": bool(re.search(r"\bRAMP_Q\b", r.body, re.I)),
                           "points": sorted(ramps.get(text(r.body, "RAMP_Q") or "", []))}
                          for r in records if r.group.upper() == "SURF" and last(r.body, "HRRPUA")]
    out["slices"] = [[a, v] for b in of("SLCF") for a in "XYZ" if (v := last(b, f"PB{a}")) is not None]
    out["slice_quantities"] = [(text(b, "QUANTITY") or "").upper() for b in of("SLCF")]
    out["boundary_quantities"] = [(text(b, "QUANTITY") or "").upper() for b in of("BNDF")]
    out["gas_devices"] = [(text(b, "SPEC_ID") or "").upper() for b in of("DEVC") if "FRACTION" in (text(b, "QUANTITY") or "").upper()]
    burning = [v for v in found.get("vents", []) if "fire_kW" in v and "x_m" in v and "y_m" in v]
    if box:
        out["box_m"] = box
        out["fire_at_m"] = [sum(burning[0]["x_m"]) / 2, sum(burning[0]["y_m"]) / 2] if burning else None
    names = {"conductivity": "CONDUCTIVITY", "density": "DENSITY", "specific_heat": "SPECIFIC_HEAT"}
    out["materials"] = [{k: last(b, n) for k, n in names.items()} for b in of("MATL")]
    out["thicknesses_m"] = sorted({float(v) for b in of("SURF") for m in re.findall(r"\bTHICKNESS(?:\([^)]*\))?\s*=\s*([-+.\deE,\s]+)", b, re.I)
                                   for v in re.findall(r"(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", m)})
    return out


def refuse_file_access(text: str, companions: set[str] = frozenset()) -> None:
    """Reject inputs that make FDS open or create files other than its own outputs.

    `companions` are the names of files that the caller puts beside the input; BINARY_FILE may name these.
    """
    text = re.sub(r"\bBINARY_FILE\s*=\s*(['\"])([^'\"/\\]*)\1", lambda m: "" if m[2].strip() in companions else m[0], text, flags=re.I)
    if m := FILE_PARAMETERS.search(text):
        raise ToolError(f"{m[1].upper()} is not allowed: it makes FDS use other files or folders")
    if re.search(r"^[ \t]*&(CATF|CSVF)\b", text, re.M | re.I):
        raise ToolError("&CATF and &CSVF are not allowed: they make FDS read other files")
    if "\0" in text:
        raise ToolError("the text contains a null character")


def setup_only(text: str, chid: str) -> tuple[str, list[str]]:
    """The input with T_END=0 and a safe CHID. Line numbers stay as they were.

    Later values win in a namelist, so the forced ones are put last in their record.
    """
    notes, records = [], scan(text)
    for r in reversed(records):
        if r.group == "TIME":
            text = text[:r.end] + " T_BEGIN=0. T_END=0. " + text[r.end:]
        elif r.group == "HEAD":
            text = text[:r.end] + f" CHID='{chid}' " + text[r.end:]
        elif r.group == "MESH" and re.search(r"\bMPI_PROCESS\b", r.body, re.I):
            rec = re.sub(r"\bMPI_PROCESS\s*=\s*\d+\s*,?", " ", text[r.start:r.end], flags=re.I)
            text = text[:r.start] + rec + text[r.end:]
            notes = ["MPI_PROCESS was ignored: the check runs in one process"]
    meshes = [r for r in scan(text) if r.group == "MESH"]
    if len(meshes) > 1 or any(re.search(r"\bMULT_ID\b", r.body, re.I) for r in meshes):
        # without this a set-up run does not compare neighbouring meshes (ERROR 431)
        text = text[:meshes[0].end] + " CHECK_MESH_ALIGNMENT=T " + text[meshes[0].end:]
    if not any(r.group == "TIME" for r in records):
        text = text.rstrip("\n") + "\n&TIME T_BEGIN=0., T_END=0. /\n"
    return text, notes


class FdsRunner(Toolset):
    """The two FDS tools. There is deliberately no tool for a run with T_END > 0.

    Args:
        cfg: Settings.
        approve: Asked, with a sentence describing the run, before a check above `max_cells_check`.
            It must put the question to the user. Without it such checks are refused.
    """

    NAMES = ("write_fds", "run_fds_check")

    def __init__(self, cfg: Config, approve: Callable[[str], bool] | None = None):
        super().__init__(cfg, threading.RLock())
        self.approve = approve
        self.declined = False       # set when the user says no
        self._env: dict[str, str] | None = None
        self.companions: list[Path] = []    # files the user's own input refers to, such as terrain; copied beside it
        self.written: set[Path] = set()     # only these may be overwritten: other files may be the user's

    # ── paths ──

    def _file(self, name: str) -> Path:
        stem = name[:-4] if name.lower().endswith(".fds") else name
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", stem) or \
                re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", stem):
            raise ToolError("name must be 1-40 letters, digits, _ or -, without a folder")
        base = self.cfg.scratch_dir.resolve()
        path = base / f"{stem}.fds"
        if path.is_symlink() or not path.resolve().is_relative_to(base):
            raise ToolError("the file is outside the scratch folder")
        return path

    # ── tools ──

    def write_fds(self, name: str, text: str, overwrite: bool = False) -> dict:
        """Save an FDS input file in the scratch folder. Check it with run_fds_check afterwards.

        Args:
            name: File name of letters, digits, _ and -, without a folder.
            text: The complete FDS input.
            overwrite: Set to true to replace a file you wrote earlier in this conversation.
        """
        path = self._file(name)
        data = text.replace("\r\n", "\n").rstrip("\n").encode() + b"\n"
        if len(data) > MAX_TEXT_BYTES:
            raise ToolError("the input is too long")
        refuse_file_access(text, {p.name for p in self.companions})
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path not in self.written:
            raise ToolError(f"{path.name} exists from before this conversation: use another name")
        try:
            with path.open("wb" if overwrite else "xb") as fh:
                fh.write(data)
        except FileExistsError:
            raise ToolError(f"{path.name} exists: use overwrite=true or another name") from None
        self.written.add(path)
        return {"quantity": "FDS input file", "source_file": path.name,
                "result": {"path": str(path), "sha256": hashlib.sha256(data).hexdigest(), "lines": data.count(b"\n")}}

    def run_fds_check(self, name: str) -> dict:
        """Let FDS read an input file and stop before the simulation starts; returns its errors and warnings.

        A pass means that FDS accepts the syntax and set-up. It says nothing about physical validity.

        Args:
            name: Name used with write_fds.
        """
        path = self._file(name)
        if not path.is_file():
            raise ToolError(f"{path.name} not found: write it first")
        text = path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")
        refuse_file_access(text, {p.name for p in self.companions})
        cells = total_cells(scan(text))
        if cells > self.cfg.max_cells_check:
            question = f"Set-up check of {path.name} with {cells:,} cells (limit {self.cfg.max_cells_check:,})"
            if self.approve and not self.approve(question):
                self.declined = True
                raise ToolError(f"the user declined the check with {cells} cells: stop and tell the user that the file is unchecked")
            if not self.approve:
                raise ToolError(f"{cells} cells exceed the limit of {self.cfg.max_cells_check} and nobody can approve it here")
        chid = path.stem
        summary = contents(scan(text))
        text, notes = setup_only(text, chid)
        folder = path.parent / "checks" / f"{chid}_{time.time_ns()}"
        folder.mkdir(parents=True)
        (folder / f"{chid}.fds").write_text(text, encoding="utf-8", newline="\n")
        for p in self.companions:
            shutil.copyfile(p, folder / p.name)
        code, seconds, timed_out = self._launch(folder, chid)

        console = (folder / "console.txt").read_text(encoding="utf-8", errors="replace")
        out_file = folder / f"{chid}.out"
        out = out_file.read_text(encoding="utf-8", errors="replace") if out_file.is_file() else ""
        found = messages(console) or messages(out)
        has_error = bool(re.search(r"\bERROR\b", console + out))
        # FDS exits with code 0 after an input error, so only its own words count
        passed = "Set-up only" in console + out and not has_error and not timed_out
        version = re.search(r"Revision\s*:\s*(\S+)", console + out)
        files = sorted(f.name for f in folder.iterdir() if f.name not in (f"{chid}.fds", "console.txt"))
        tail = [ln.rstrip()[:160] for ln in (out or console).splitlines() if ln.strip()][-20:]
        result = {"passed": passed, "timed_out": timed_out, "return_code": code, "elapsed_s": round(seconds, 1),
                  "total_cells": cells, "messages": found, "last_output_lines": tail[-3:] if passed else tail,
                  "files_created": len(files), "files": files[:6]}
        if passed:
            result["input_contains"] = summary
        elif summary.get("not_flat"):
            result["vents_that_are_not_flat"] = summary["not_flat"][:3]      # FDS gives only a number
        elif m := re.search(r"VENT (.+?) is not attached", console + out):
            result["vent_not_attached"] = loose_vent(m[1], scan(text))
        if timed_out:
            notes.append(f"stopped after {self.cfg.check_timeout_s:g} s: the check did not finish")
        fit(result, self.cfg.tool_output_max_bytes - 500, notes)
        return {"case_chid": chid, "fds_version": version[1] if version else None, "quantity": "set-up check",
                "source_file": path.name, "result": result,
                "warnings": notes + ["a pass means only that FDS accepts the syntax and set-up"]}

    # ── process ──

    def environment(self) -> dict[str, str]:
        """This process's environment after the set-up script of FDS, read once."""
        if self._env is None:
            self._env = system.environment(self.cfg.fdsinit_path) | {"OMP_NUM_THREADS": "1"}
        return self._env

    def _launch(self, folder: Path, chid: str, grace: float = STOP_GRACE_S) -> tuple[int | None, float, bool]:
        """Run the configured command in `folder`: (return code, seconds, timed out)."""
        t0 = time.monotonic()
        with (folder / "console.txt").open("wb") as log, Job() as job:
            proc = job.start([*self.cfg.fds_command, f"{chid}.fds"], cwd=folder, env=self.environment(), stdin=subprocess.DEVNULL, stdout=log,
                             stderr=subprocess.STDOUT)
            timed_out = False
            try:
                proc.wait(self.cfg.check_timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                (folder / f"{chid}.stop").touch()
                try:
                    proc.wait(grace)
                except subprocess.TimeoutExpired:
                    pass
            finally:
                job.kill()
                proc.wait(10)
        return proc.returncode, time.monotonic() - t0, timed_out


def messages(text: str) -> list[str]:
    """The lines with ERROR or WARNING and up to two lines around each, without repeats."""
    lines = [ln.rstrip()[:200] for ln in text.splitlines() if ln.strip()]
    keep = sorted({j for i, ln in enumerate(lines) if re.search(r"\b(ERROR|WARNING)\b", ln)
                   for j in range(max(0, i - 2), min(len(lines), i + 3))})
    return list(dict.fromkeys(lines[i] for i in keep))


def fit(result: dict, limit: int, notes: list[str]) -> None:
    """Shorten the output tail from its start, then the messages from their end, and mark the cuts."""
    def size():
        return len(json.dumps(result, ensure_ascii=False).encode())
    tail, msgs = result["last_output_lines"], result["messages"]
    n_tail, n_msgs = len(tail), len(msgs)
    while size() > limit and len(tail) > 3:
        del tail[0]
    while size() > limit and len(msgs) > 3:
        msgs.pop()
    if len(tail) < n_tail:
        notes.append(f"[truncated] last_output_lines: last {len(tail)} of {n_tail}")
    if len(msgs) < n_msgs:
        notes.append(f"[truncated] messages: first {len(msgs)} of {n_msgs}")
