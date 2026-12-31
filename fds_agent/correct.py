"""Puts the corrections that agent.mismatches and setting_mismatches work out into an FDS input.

The model is unreliable at copying coordinates, so the program changes the records itself. Only a problem whose text
gives the exact value is handled; the caller lets FDS read the result and keeps it only if it is closer to the request.
"""

from __future__ import annotations

import re

from .fds_runner import Record, reals, scan, value

NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def _of(text: str, group: str) -> list[Record]:
    return [r for r in scan(text) if r.group.upper() == group]


def _put(text: str, r: Record, new: str) -> str:
    """Replace a record; r.end is the position of its slash."""
    return text[:r.start] + new + text[r.end + 1:]


def _add(text: str, record: str) -> str:
    tail = _of(text, "TAIL")
    at = tail[0].start if tail else len(text.rstrip("\n")) + 1
    text = text if tail else text.rstrip("\n") + "\n"
    return text[:at] + record + "\n" + text[at:]


def _set(text: str, r: Record, name: str, new: str) -> str:
    """Give a parameter of a record a new value, or add it."""
    rec = text[r.start:r.end]
    found = list(re.finditer(rf"\b{name}\s*=\s*{NUMBER}", rec, re.I))
    if len(found) > 1:
        return text
    rec = rec[:found[0].start()] + f"{name}={new}" + rec[found[0].end():] if found else rec.rstrip().rstrip(",") + f", {name}={new} "
    return text[:r.start] + rec + text[r.end:]


def _surf(text: str, name: str) -> Record | None:
    hits = [r for r in _of(text, "SURF") if value(r.body, "ID") == name]
    return hits[0] if len(hits) == 1 else None


def _burner(text: str, vent: str, name: str, kw: str | None) -> str:
    old = [r for r in _of(text, "VENT") if value(r.body, "SURF_ID") == name]
    lines = [r for r in old if (xb := reals(r.body, "XB", 6)) and sum(abs(xb[2 * a + 1] - xb[2 * a]) < 1e-6 for a in range(3)) > 1]
    if len(old) > 1 and len(lines) == len(old):     # none of them has an area: one is enough
        for r in reversed(old[1:]):
            text = _drop(text, r)
        old = [r for r in _of(text, "VENT") if value(r.body, "SURF_ID") == name]
    if len(old) > 1 or not _surf(text, name):
        return text
    text = _put(text, old[0], vent) if old else _add(text, vent)
    return _set(text, _surf(text, name), "HRRPUA", kw) if kw else text


def _opening(text: str, vent: str, problem: str) -> str:
    opens = [(r, xb) for r in _of(text, "VENT") if (value(r.body, "SURF_ID") or "").upper() == "OPEN" and (xb := reals(r.body, "XB", 6))]
    # a door that is a block, which FDS refuses, or a line without area is the one that was meant
    wrong = [r for r, xb in opens if sum(abs(xb[2 * a + 1] - xb[2 * a]) < 1e-6 for a in range(3)) != 1]
    old = wrong[0] if len(wrong) == 1 else None
    if old:
        return _put(text, old, vent)
    if m := re.search(rf"the OPEN vent at ([xyz])=({NUMBER}) is ", problem):
        parts = {m[1]: (float(m[2]), float(m[2]))} | {a: (float(lo), float(hi)) for a, lo, hi in re.findall(rf"\(([xyz]) ({NUMBER}) to ({NUMBER})\)", problem)}
        want = [x for a in "xyz" for x in parts.get(a, (None, None))]
        old = next((r for r, xb in opens if None not in want and all(abs(p - q) < 1e-3 * max(1, abs(q)) for p, q in zip(xb, want))), None)
        if not old:
            return text
    return _put(text, old, vent) if old else _add(text, vent)


def _fan(text: str, problem: str, openings: list[dict]) -> tuple[str, dict | None]:
    """Give the one fan its flow, and an area if its VENT is a line on the ceiling; also the requested opening that is the fan."""
    m = re.search(rf"use a SURF with (VEL|VOLUME_FLOW)=({NUMBER}) ", problem)
    fans = [r for r in _of(text, "SURF") if reals(r.body, "VEL", 1) or reals(r.body, "VOLUME_FLOW", 1)]
    mesh = _of(text, "MESH")
    box = reals(mesh[0].body, "XB", 6) if len(mesh) == 1 else None
    if len(fans) > 1:       # of several, the fan is the one that a VENT uses; the others move no air
        used_by = {value(r.body, "SURF_ID") for r in _of(text, "VENT")}
        fans = [r for r in fans if value(r.body, "ID") in used_by]
    if m and not fans and box and problem.endswith("; it covers one whole end") and m[1] == "VEL":
        # the flow over a whole end of a long room: the OPEN end at the low side becomes the inflow or outflow
        a = 0 if box[1] - box[0] >= box[3] - box[2] else 1
        side = "XY"[a] + "MIN"
        def whole(r):
            if (value(r.body, "MB") or value(r.body, "DB") or "").upper() == side:
                return True
            xb = reals(r.body, "XB", 6)
            return bool(xb) and abs(xb[2 * a] - box[2 * a]) < 1e-6 and abs(xb[2 * a + 1] - box[2 * a]) < 1e-6 and all(abs(xb[i] - box[i]) < 1e-6 for i in range(6) if i // 2 != a)
        names = {value(r.body, "ID") for r in _of(text, "SURF")}
        name = next(x for x in ("WIND_IN" if m[2].startswith("-") else "EXTRACT", "FLOW", "FLOW_1") if x not in names)
        ends = [r for r in _of(text, "VENT") if (value(r.body, "SURF_ID") or "").upper() == "OPEN" and whole(r)]
        if ends:
            r = ends[0]
            text = text[:r.start] + re.sub(r"\bSURF_ID\s*=\s*'[^']*'", f"SURF_ID='{name}'", text[r.start:r.end], count=1, flags=re.I) + text[r.end:]
        else:
            text = _add(text, f"&VENT MB='{side}', SURF_ID='{name}' /")
        first = next(iter(_of(text, "VENT")))
        text = text[:first.start] + f"&SURF ID='{name}', {m[1]}={m[2]} /\n" + text[first.start:]
        for r in _of(text, "WIND"):         # the same wind given once more for the whole domain
            if (v := reals(r.body, "SPEED", 1)) and abs(v[0] - abs(float(m[2]))) < 1e-6:
                text = _drop(text, r)
        return text, None
    place = re.search(rf"; it is ({NUMBER}) m x ({NUMBER}) m in the (ceiling|floor|wall)$", problem)
    if m and not fans and place and box and (n := re.search(r"\bIJK\s*=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", mesh[0].body, re.I)):
        # no fan at all: one of the size and on the face that the request gives, in the first free place from the middle
        cell = [(box[2 * a + 1] - box[2 * a]) / int(n[a + 1]) for a in range(3)]
        w, h = float(place[1]), float(place[2])
        taken = [(reals(r.body, "XB", 6), r) for r in _of(text, "VENT") if reals(r.body, "XB", 6)]
        faces = [(2, 1)] if place[3] == "ceiling" else [(2, 0)] if place[3] == "floor" else [(0, 0), (0, 1), (1, 0), (1, 1)]
        for a, s in faces:
            p, q = [k for k in range(3) if k != a]
            if w > box[2 * p + 1] - box[2 * p] + 1e-9 or h > box[2 * q + 1] - box[2 * q] + 1e-9:
                continue
            for fp in (0.5, 0.25, 0.75):
                for fq in ((0.5, 0.25, 0.75) if a == 2 else (0.75, 0.5)):
                    xb = [0.0] * 6
                    xb[2 * a] = xb[2 * a + 1] = box[2 * a + s]
                    for k, size, f in ((p, w, fp), (q, h, fq)):
                        low = box[2 * k] + round((box[2 * k + 1] - box[2 * k]) * f / cell[k] - size / 2 / cell[k]) * cell[k]
                        low = max(box[2 * k], min(low, box[2 * k + 1] - size))
                        xb[2 * k:2 * k + 2] = [round(low, 4), round(low + size, 4)]
                    if not any(all(abs(o[2 * a + i] - xb[2 * a]) < 1e-6 for i in (0, 1)) and all(min(o[2 * k + 1], xb[2 * k + 1]) - max(o[2 * k], xb[2 * k]) > 1e-6 for k in (p, q)) for o, _ in taken):
                        names = {value(r.body, "ID") for r in _of(text, "SURF")}
                        name = next(x for x in (("SUPPLY" if m[2].startswith("-") else "EXTRACT"), "FAN", "FAN_1") if x not in names)
                        text = _add(_add(text, f"&SURF ID='{name}', {m[1]}={m[2]} /"), "&VENT XB=" + ",".join(f"{v:g}" for v in xb) + f", SURF_ID='{name}' /")
                        used = next((o for o in openings if sorted((o.get("width_m") or 0, o.get("height_m") or 0)) == sorted((w, h))), None)
                        return text, used
        return text, None
    if not m or len(fans) != 1 or not reals(fans[0].body, m[1], 1):
        return text, None
    name = value(fans[0].body, "ID")
    text, used = _set(text, fans[0], m[1], m[2]), None
    vents = [r for r in _of(text, "VENT") if value(r.body, "SURF_ID") == name]
    xb = reals(vents[0].body, "XB", 6) if len(vents) == 1 else None
    flat = [a for a in range(3) if xb and abs(xb[2 * a + 1] - xb[2 * a]) < 1e-6]
    a = flat[0] if len(flat) == 2 and 2 in flat else 0
    # the height of the ceiling can also stand in the place of x or y
    exchanged = bool(box and len(flat) == 2 and 2 in flat and abs(xb[4] - box[5]) > 1e-6 and abs(xb[2 * a] - box[5]) < 1e-6)
    if box and len(flat) == 2 and 2 in flat and (exchanged or abs(xb[4] - box[5]) < 1e-6):
        b = 1 - a
        side = abs(xb[2 * b + 1] - xb[2 * b])
        used = next((o for o in openings if any(abs((o.get(k) or 0) - side) < 1e-3 for k in ("width_m", "height_m"))), None)
        if used:
            other = used["height_m"] if abs(used["width_m"] - side) < 1e-3 else used["width_m"]
            start = (box[2 * a] + box[2 * a + 1] - other) / 2 if exchanged else xb[2 * a]
            low = max(box[2 * a], min(start, box[2 * a + 1] - other))
            xb[4] = xb[5] = box[5]
            xb[2 * a:2 * a + 2] = [round(low, 4), round(low + other, 4)]
            text = text[:vents[0].start] + re.sub(r"\bXB\s*=\s*[-+.\deE,\s]*[\d.]", "XB=" + ",".join(f"{v:g}" for v in xb), text[vents[0].start:vents[0].end], flags=re.I) + text[vents[0].end:]
    return text, used


def _cells(text: str, size: float) -> str:
    for r in reversed(_of(text, "MESH")):
        xb = reals(r.body, "XB", 6)
        n = [(xb[2 * a + 1] - xb[2 * a]) / size for a in range(3)] if xb else [0]
        if any(abs(v - round(v)) > 1e-4 or round(v) < 1 for v in n):
            continue
        rec = text[r.start:r.end]
        text = text[:r.start] + re.sub(r"\bIJK\s*=\s*\d+\s*,\s*\d+\s*,\s*\d+", "IJK=" + ",".join(str(round(v)) for v in n), rec, flags=re.I) + text[r.end:]
    return text


def _close_face(text: str, face: str) -> str:
    """Remove the OPEN VENT that covers a whole outer face."""
    boxes = [reals(r.body, "XB", 6) for r in _of(text, "MESH")]
    if not boxes or not all(boxes):
        return text
    box = [f(b[i] for b in boxes) for i, f in enumerate((min, max) * 3)]
    k = 2 * "XYZ".index(face[0])
    box[k] = box[k + 1] = box[k + face.endswith("MAX")]
    for r in reversed(_of(text, "VENT")):
        xb = reals(r.body, "XB", 6)
        if (value(r.body, "SURF_ID") or "").upper() == "OPEN" and (
                (value(r.body, "DB") or value(r.body, "MB") or "").upper() == face or (xb and all(abs(p - q) < 1e-6 for p, q in zip(xb, box)))):
            end = text.find("\n", r.end)                # with the comment behind the record
            text = text[:r.start] + (text[end + 1:] if end >= 0 else "")
    return text


def _drop(text: str, r: Record) -> str:
    """Remove a record with the comment behind it."""
    end = text.find("\n", r.end)
    return text[:r.start] + (text[end + 1:] if end >= 0 else "")


def _numbers(s: str) -> list[float]:
    return [float(v) for v in re.findall(NUMBER, s)]


def _move(text: str, old: list[float], new: str) -> str:
    """Give the one VENT or OBST with these coordinates other ones."""
    hits = [r for g in ("VENT", "OBST") for r in _of(text, g) if (xb := reals(r.body, "XB", 6)) and all(abs(p - q) < 1e-3 for p, q in zip(xb, old))]
    if len(hits) != 1:
        return text
    rec = text[hits[0].start:hits[0].end]
    if hits[0].group.upper() == "VENT":         # the direction belonged to the old place
        rec = re.sub(r",?\s*\bIOR\s*=\s*[-+]?\d", "", rec, flags=re.I)
    return text[:hits[0].start] + re.sub(r"\bXB\s*=\s*[-+.\deE,\s]*[\d.]", "XB=" + new, rec, count=1, flags=re.I) + text[hits[0].end:]


def _remove_vents(text: str, plane: str, burning: bool) -> str:
    """Remove the VENTs in a plane that burn, or that are OPEN."""
    k, at = 2 * "xyz".index(plane[0]), float(plane[2:])
    fires = {value(s.body, "ID") for s in _of(text, "SURF") if reals(s.body, "HRRPUA", 1)}
    for r in reversed(_of(text, "VENT")):
        name, xb = value(r.body, "SURF_ID") or "", reals(r.body, "XB", 6)
        if xb and abs(xb[k] - at) < 1e-3 and abs(xb[k + 1] - at) < 1e-3 and (name in fires if burning else name.upper() == "OPEN"):
            text = _drop(text, r)
    return text


def _line_walls(text: str, name: str, vents: list[str]) -> str:
    """One VENT of the lining on each outer wall, after all others: of overlapping VENTs FDS takes the first."""
    boxes = [reals(r.body, "XB", 6) for r in _of(text, "MESH")]
    for r in reversed(_of(text, "VENT")):
        xb = reals(r.body, "XB", 6)
        # a flat one on the floor or ceiling was meant for that
        level = xb and abs(xb[5] - xb[4]) < 1e-6 and all(boxes) and any(abs(xb[4] - b[k]) < 1e-6 for b in boxes for k in (4, 5))
        if value(r.body, "SURF_ID") == name and not level:
            end = text.find("\n", r.end)
            text = text[:r.start] + (text[end + 1:] if end >= 0 else "")
    return _add(text, "\n".join(vents))


def _resize(text: str, r: Record, xb: list[float]) -> str:
    """The record with a new XB; a remark behind it described the old one and goes."""
    end = text.find("\n", r.end)
    end = len(text) if end < 0 else end
    rest = text[r.end:end]
    return (text[:r.start] + re.sub(r"\bXB\s*=\s*[-+.\deE,\s]*[\d.]", "XB=" + ",".join(f"{v:g}" for v in xb), text[r.start:r.end], count=1, flags=re.I)
            + (rest[:1] if rest[:1] == "/" else rest) + text[end:])


def _line_fan(text: str, name: str, at: list[float]) -> str:
    """Give area to a VENT that blows or takes air and was written as a line along an outer face of the one mesh.

    A line across the whole of a face becomes that whole face, and so does one opposite an end that is wholly open,
    where the air is to pass through; any other becomes a square. Of two faces that meet at the line, the one without
    another VENT is meant, and not the floor.
    """
    surf, mesh = _surf(text, name), _of(text, "MESH")
    box = reals(mesh[0].body, "XB", 6) if len(mesh) == 1 else None
    if not surf or not box or not (reals(surf.body, "VEL", 1) or reals(surf.body, "VOLUME_FLOW", 1)):
        return text
    vents = [(r, xb) for r in _of(text, "VENT") if (xb := reals(r.body, "XB", 6))]
    mine = [(r, xb) for r, xb in vents if value(r.body, "SURF_ID") == name and all(abs(q - w) < 1e-3 for q, w in zip(xb, at))]
    if len(mine) != 1:
        return text
    r, xb = mine[0]
    flat = [a for a in range(3) if abs(xb[2 * a + 1] - xb[2 * a]) < 1e-6]
    if len(flat) != 2:
        return text
    along = 3 - sum(flat)
    whole = abs(xb[2 * along] - box[2 * along]) < 1e-6 and abs(xb[2 * along + 1] - box[2 * along + 1]) < 1e-6

    def others(a: int) -> int:
        return sum(1 for o, b in vents if o is not r and abs(b[2 * a] - xb[2 * a]) < 1e-6 and abs(b[2 * a + 1] - xb[2 * a]) < 1e-6)

    faces = [a for a in flat if min(abs(xb[2 * a] - box[2 * a]), abs(xb[2 * a] - box[2 * a + 1])) < 1e-6]
    if not faces:
        return text
    face = min(faces, key=lambda a: (others(a), a == 2 and abs(xb[4] - box[4]) < 1e-6))
    grow = next(a for a in flat if a != face)
    far = box[2 * face + 1] if abs(xb[2 * face] - box[2 * face]) < 1e-6 else box[2 * face]
    side = "XYZ"[face] + ("MAX" if far == box[2 * face + 1] else "MIN")
    through = any((value(o.body, "SURF_ID") or "").upper() == "OPEN" and abs(b[2 * face] - far) < 1e-6 and abs(b[2 * face + 1] - far) < 1e-6
                  and all(abs(b[2 * a] - box[2 * a]) < 1e-6 and abs(b[2 * a + 1] - box[2 * a + 1]) < 1e-6 for a in range(3) if a != face)
                  for o, b in vents) or any((value(o.body, "SURF_ID") or "").upper() == "OPEN" and side in ((value(o.body, "MB") or "").upper(), (value(o.body, "DB") or "").upper())
                                            for o in _of(text, "VENT"))
    if whole or through:
        xb[2 * grow:2 * grow + 2] = box[2 * grow:2 * grow + 2]
        xb[2 * along:2 * along + 2] = box[2 * along:2 * along + 2]
    else:
        side = min(xb[2 * along + 1] - xb[2 * along], box[2 * grow + 1] - box[2 * grow])
        low = max(box[2 * grow], min(xb[2 * grow], box[2 * grow + 1] - side))
        xb[2 * grow:2 * grow + 2] = [round(low, 4), round(low + side, 4)]
    return _resize(text, r, xb)


def _open_sides(text: str, missing: int) -> str:
    """OPEN vents that are a line or a part of a side become that whole side, where the request names sides that are completely open.

    Only when just as many sides hold such a vent as are missing, each one vent, so that it is clear which sides are meant.
    """
    mesh = _of(text, "MESH")
    box = reals(mesh[0].body, "XB", 6) if len(mesh) == 1 else None
    if not box or missing < 1:
        return text
    on: dict[tuple[int, float], list] = {}
    for r in _of(text, "VENT"):
        xb = reals(r.body, "XB", 6)
        if (value(r.body, "SURF_ID") or "").upper() != "OPEN" or not xb:
            continue
        flat = [a for a in range(3) if abs(xb[2 * a + 1] - xb[2 * a]) < 1e-6]
        faces = [a for a in flat if abs(xb[2 * a] - box[2 * a + 1]) < 1e-6 or (a != 2 and abs(xb[2 * a] - box[2 * a]) < 1e-6)]     # never the floor
        whole = len(flat) == 1 and all(abs(xb[k] - box[k]) < 1e-6 for k in range(6) if k // 2 != flat[0])
        if len(faces) == 1 and len(flat) in (1, 2) and not whole:
            on.setdefault((faces[0], xb[2 * faces[0]]), []).append(xb)
    if len(on) != missing or any(len(v) != 1 for v in on.values()):
        return text
    for (face, _), (old,) in on.items():
        r = next(r for r in _of(text, "VENT") if reals(r.body, "XB", 6) == old and (value(r.body, "SURF_ID") or "").upper() == "OPEN")
        text = _resize(text, r, [old[k] if k // 2 == face else box[k] for k in range(6)])
    return text


def _without(text: str, group: str, name: str) -> str:
    """The input without a parameter that FDS does not read on this group, in every record of the group."""
    for r in reversed(_of(text, group)):
        body = text[r.start:r.end]
        blank = re.sub(r"'(?:[^']|'')*'|\"[^\"]*\"", lambda q: "'" + "_" * (len(q[0]) - 2) + "'" if len(q[0]) > 1 else q[0], body)
        found = list(re.finditer(r"\b([A-Za-z]\w*)\s*(?:\([^)]*\))?\s*=", blank))
        for m, nxt in reversed(list(zip(found, [*found[1:], None]))):
            if m[1].upper() == name:
                body = body[:m.start()] + (body[nxt.start():] if nxt else "")
        body = re.sub(r"[,\s]*$", "", body) + " " if body != text[r.start:r.end] else body
        text = text[:r.start] + body + text[r.end:]
    return text


def _one(text: str, p: str) -> str:
    """The input with one problem corrected, or unchanged when the problem gives no exact value."""
    vent = re.search(r"use (&VENT XB=[^/]*, SURF_ID='([^']*)' /)", p)
    if vent and vent[2] != "OPEN":
        kw = re.search(rf"and HRRPUA=({NUMBER}) on SURF ", p)
        return _burner(text, vent[1], vent[2], kw and kw[1])
    if vent:
        return _opening(text, vent[1], p)
    if m := re.search(rf"^the cells are .*, requested ({NUMBER}) m:", p):
        return _cells(text, float(m[1]))
    if m := re.search(rf"^the simulation lasts .*, requested ({NUMBER}) s", p):
        times = _of(text, "TIME")
        return text if any(re.search(r"\bT_BEGIN\b", r.body, re.I) for r in times) or len(times) > 1 else (
            _set(text, times[0], "T_END", m[1]) if times else _add(text, f"&TIME T_END={m[1]} /"))
    if m := re.search(rf": set TMPA=({NUMBER}) on &MISC", p):
        misc = _of(text, "MISC")
        return _set(text, misc[0], "TMPA", m[1]) if misc else _add(text, f"&MISC TMPA={m[1]} /")
    if m := re.search(rf": set SPEED=({NUMBER}) on &WIND$", p):
        wind = _of(text, "WIND")
        return _set(text, wind[0], "SPEED", m[1]) if len(wind) == 1 else text if wind else _add(text, f"&WIND SPEED={m[1]} /")
    if m := re.search(rf": set (VOLUME_FLOW|VEL)=({NUMBER}) on SURF (.+?) in place of its flow$", p):
        if not (s := _surf(text, m[3])):
            return text
        old = text[s.start:s.end + 1]
        new = re.sub(rf",?\s*\b(?:VOLUME_FLOW|VEL|MASS_FLUX_TOTAL)\s*=\s*{NUMBER}", "", old, flags=re.I)
        new = re.sub(r"\s*/\s*$", f", {m[1]}={m[2]} /", new, count=1)
        return _put(text, s, new)
    if m := re.search(r"(?:asked for|PROP_ID and a PROP\..*?): add ((?:&(?:SLCF|BNDF|DEVC|PROP) [^/]*/\s*)+)$", p) or re.search(r"; add ((?:&(?:DEVC|PROP) [^/]*/\s*)+)$", p):
        for record in re.findall(r"&\w+ [^/]*/", m[1]):
            i = value(record[5:], "ID")
            if record not in text and (i is None or f"ID='{i}'" not in text):
                text = _add(text, record)
        return text
    if m := re.search(r"; set QUANTITY='([A-Z ]+)' on PROP (.+?) and write no QUANTITY on its DEVC$", p):
        for r in _of(text, "PROP"):
            if value(r.body, "ID") == m[2]:
                text = _put(text, r, re.sub(r"QUANTITY\s*=\s*'[^']*'", f"QUANTITY='{m[1]}'", text[r.start:r.end + 1], count=1))
        for r in _of(text, "DEVC"):
            if value(r.body, "PROP_ID") == m[2] and value(r.body, "QUANTITY"):
                text = _put(text, r, re.sub(r",?\s*QUANTITY\s*=\s*'[^']*'\s*", " ", text[r.start:r.end + 1], count=1))
        return text
    if m := re.match(rf"the request names \w+=\S+: set (\w+)=({NUMBER}) on &(\w+) ?(.*)$", p):
        for r in _of(text, m[3]):
            if (value(r.body, "ID") or value(r.body, "FUEL") or "") == m[4]:
                old = text[r.start:r.end + 1]
                had = re.search(rf"\b{m[1]}\s*(?:\([^)]*\))?\s*=\s*{NUMBER}", old)
                number = m[2] if "." in m[2] or "e" in m[2].lower() else m[2] + "."
                new = old[:had.start()] + f"{m[1]}={number}" + old[had.end():] if had else old[:-1].rstrip().rstrip(",") + f", {m[1]}={number} /"
                return _put(text, r, new)
        return text
    if m := re.search(rf": set THICKNESS\((\d+)\)=({NUMBER}) on SURF (.+)$", p):
        for r in _of(text, "SURF"):
            old = text[r.start:r.end + 1]
            d = re.search(r"\bTHICKNESS\s*=\s*((?:[-+.\d][-+.\deE]*\s*,?\s*)+)", old, re.I)
            if value(r.body, "ID") == m[3] and d:
                parts = [x for x in re.split(r"[\s,]+", d[1].strip(" ,\n\t")) if x]
                if int(m[1]) <= len(parts):
                    parts[int(m[1]) - 1] = m[2]
                    tail = d[1][len(d[1].rstrip(" ,\n\t")):]
                    return _put(text, r, old[:d.start(1)] + ",".join(parts) + tail + old[d.end(1):])
        return text
    if m := re.search(rf": add (.+) with THICKNESS ({NUMBER}) to SURF (.+)$", p):
        for r in _of(text, "SURF"):
            old = text[r.start:r.end + 1]
            a = re.search(r"\bMATL_ID\s*=\s*((?:'[^']*'\s*,?\s*)+)", old, re.I)
            d = re.search(r"\bTHICKNESS\s*=\s*((?:[-+.\d][-+.\deE]*\s*,?\s*)+)", old, re.I)
            if value(r.body, "ID") == m[3] and a and d and m[1] not in re.findall(r"'([^']*)'", a[1]):
                spans = sorted([(a.start(1) + len(a[1].rstrip(" ,\n\t")), f",'{m[1]}'"), (d.start(1) + len(d[1].rstrip(" ,\n\t")), f",{m[2]}")], reverse=True)
                for at, new in spans:
                    old = old[:at] + new + old[at:]
                return _put(text, r, old)
        return text
    if m := re.search(r"is used by no surface: add (&SURF ID='([^']+)'.+/)$", p):
        if any(value(r.body, "ID") == m[2] for r in _of(text, "SURF")):
            return text
        first = next(iter(r for r in _of(text, "SURF")), None) or next(iter(_of(text, "VENT") + _of(text, "OBST")), None)
        return text[:first.start] + m[1] + "\n" + text[first.start:] if first else _add(text, m[1])
    if m := re.match(r"the OBST with XB=(\S+) names MATL_ID='[^']*' but no surface .*: add (&SURF ID='([^']+)', VARIABLE_THICKNESS=T /) and SURF_ID=", p):
        hits = [r for r in _of(text, "OBST") if (xb := reals(r.body, "XB", 6)) and all(abs(a - b) < 1e-3 for a, b in zip(xb, _numbers(m[1])))]
        if len(hits) != 1:
            return text
        r = hits[0]
        text = _put(text, r, text[r.start:r.end].rstrip().rstrip(",") + f", SURF_ID='{m[3]}' /")
        if not any(value(x.body, "ID") == m[3] for x in _of(text, "SURF")):
            first = next(iter(_of(text, "OBST")), None)
            text = text[:first.start] + m[2] + "\n" + text[first.start:]
        return text
    if m := re.match(r"the (?:OBST|VENT) with XB=(\S+) lays SURF ", p):
        hits = [r for r in _of(text, p[4:8]) if (xb := reals(r.body, "XB", 6)) and all(abs(a - b) < 1e-3 for a, b in zip(xb, _numbers(m[1])))]
        return _drop(text, hits[0]) if len(hits) == 1 else text
    if m := re.search(r": write (.+) first in MATL_ID and THICKNESS of SURF (.+)$", p):
        for r in _of(text, "SURF"):
            old = text[r.start:r.end + 1]
            a = re.search(r"\bMATL_ID\s*=\s*((?:'[^']*'\s*,?\s*)+)", old, re.I)
            d = re.search(r"\bTHICKNESS\s*=\s*((?:[-+.\d][-+.\deE]*\s*,?\s*)+)", old, re.I)
            if value(r.body, "ID") == m[2] and a and d:
                names, thick = re.findall(r"'([^']*)'", a[1]), [x for x in re.split(r"[\s,]+", d[1].strip(" ,\n\t")) if x]
                if m[1] in names and len(names) == len(thick):
                    i = names.index(m[1])
                    names, thick = [names[i], *names[:i], *names[i + 1:]], [thick[i], *thick[:i], *thick[i + 1:]]
                    spans = sorted([(a.start(1), a.end(1), ",".join(f"'{x}'" for x in names) + a[1][len(a[1].rstrip(" ,\n\t")):]),
                                    (d.start(1), d.end(1), ",".join(thick) + d[1][len(d[1].rstrip(" ,\n\t")):])], reverse=True)
                    for s, e, new in spans:
                        old = old[:s] + new + old[e:]
                    return _put(text, r, old)
        return text
    if m := re.search(r": set DEFAULT=T on SURF (.+)$", p):
        for r in _of(text, "SURF"):
            if value(r.body, "ID") == m[1]:
                return _put(text, r, text[r.start:r.end].rstrip().rstrip(",") + ", DEFAULT=T /")
        return text
    if m := re.match(r"the OPEN vent with XB=(\S+) was not asked for", p):
        hits = [r for r in _of(text, "VENT") if (value(r.body, "SURF_ID") or "").upper() == "OPEN" and (xb := reals(r.body, "XB", 6))
                and all(abs(a - b) < 1e-3 for a, b in zip(xb, _numbers(m[1])))]
        return _drop(text, hits[0]) if len(hits) == 1 else text
    if m := re.search(rf": set PBZ=({NUMBER}) on &SLCF in place of (PB[XY])=({NUMBER})$", p):
        hits = [r for r in _of(text, "SLCF") if (v := reals(r.body, m[2], 1)) and abs(v[0] - float(m[3])) < 1e-6]
        if len(hits) != 1:
            return text
        r = hits[0]
        return text[:r.start] + re.sub(rf"\b{m[2]}\s*=\s*{NUMBER}", f"PBZ={m[1]}", text[r.start:r.end], count=1, flags=re.I) + text[r.end:]
    if m := re.search(r": on SURF (.+?) write RAMP_Q='(\w+)' in place of TAU_Q and RAMP_Q, with (&RAMP .+ /)$", p):
        if not (s := _surf(text, m[1])) or f"'{m[2]}'" in text:
            return text
        old = text[s.start:s.end + 1]
        was = value(old, "RAMP_Q")
        new = re.sub(rf",?\s*\bTAU_Q\s*=\s*{NUMBER}", "", old, flags=re.I)
        new = re.sub(r",?\s*\bRAMP_Q\s*=\s*'[^']*'", "", new, flags=re.I)
        new = re.sub(r",?\s*/\s*$", f", RAMP_Q='{m[2]}' /", new, count=1)
        text = text[:s.start] + new + "\n" + "\n".join(re.findall(r"&RAMP [^/]*/", m[3])) + text[s.end + 1:]
        if was and not any(re.search(rf"=\s*'{re.escape(was)}'", r.body.replace(f"ID='{was}'", "")) for r in scan(text) if r.group.upper() != "RAMP"):
            for r in reversed(_of(text, "RAMP")):
                if value(r.body, "ID") == was:
                    text = _drop(text, r)
        return text
    if m := re.search(rf": set TAU_Q=({NUMBER}) on SURF (.+)$", p):
        return _set(text, s, "TAU_Q", m[1]) if (s := _surf(text, m[2])) else text
    if m := re.match(r"the (?:VENT|burning OBST|OBST) with XB=(\S+) (?:hangs in the air|has no thickness|has the wrong size).*?: write XB=([-+.\deE,]+?),?(?: |$)", p):
        text = _move(text, _numbers(m[1]), m[2])
        kw = re.search(rf" and HRRPUA=({NUMBER}) on SURF (.+)$", p)
        return _set(text, s, "HRRPUA", kw[1]) if kw and (s := _surf(text, kw[2])) else text
    if m := re.search(r"^the species .+ is not defined: add (&SPEC ID='[^']+' /)", p):
        return text if m[1] in text else _add(text, m[1])
    if m := re.match(r"the fire with XB=(\S+) (?:hangs in the air|is not .* as requested): replace this VENT by (&OBST [^/]*/)", p):
        hits = [r for r in _of(text, "VENT") if (xb := reals(r.body, "XB", 6)) and all(abs(a - b) < 1e-3 for a, b in zip(xb, _numbers(m[1])))]
        return _put(text, hits[0], m[2]) if len(hits) == 1 else text
    if m := re.match(rf"the OPEN vent at (z={NUMBER}) is a hole in the floor", p):
        return _remove_vents(text, m[1], burning=False)
    if re.match(r"the total fire is", p) and (spare := re.search(r"so remove (.+)", p)):
        for plane in re.findall(rf"the one at ([xyz]={NUMBER}) with", spare[1]):
            text = _remove_vents(text, plane, burning=True)
        if (m := re.search(rf"; and HRRPUA=({NUMBER}) on SURF ([^;]+)", p)) and (s := _surf(text, m[2].strip())):
            text = _set(text, s, "HRRPUA", m[1])
        return text
    if m := re.match(r"the fuel (.+?) needs its composition: add (&SPEC .+ /) as in FDS's own examples", p):
        for r in _of(text, "REAC"):
            if value(r.body, "FUEL") == m[1] and not re.search(r"\b(?:C|H|FORMULA)\s*=", r.body) and not any(value(s.body, "ID") == m[1] for s in _of(text, "SPEC")):
                return text[:r.start] + m[2] + "\n" + text[r.start:]
        return text
    if m := re.search(r"has no material, so it cannot warm up to its ignition temperature: add (&MATL .+ /)$", p):
        first = next(iter(_of(text, "SURF")), None)
        return text[:first.start] + m[1] + "\n" + text[first.start:] if first and m[1] not in text else text
    if m := re.search(r"no &REAC names the fuel: add (&REAC .+ /)$", p):
        first = next(iter(_of(text, "SURF")), None)
        return text[:first.start] + m[1] + "\n" + text[first.start:] if first and not _of(text, "REAC") else text
    if m := re.match(r'the record ends at the slash in "(.+)", FDS does not read what follows: write "(.+)"$', p, re.S):
        return text.replace(m[1], m[2], 1)
    if m := re.match(r"the VENT of OPEN with XB=(\S+) is a line without area", p):
        opens = [(r, xb) for r in _of(text, "VENT") if (value(r.body, "SURF_ID") or "").upper() == "OPEN" and (xb := reals(r.body, "XB", 6))]
        lines = [r for r, xb in opens if all(abs(a - b) < 1e-3 for a, b in zip(xb, _numbers(m[1])))]
        real = [r for r, xb in opens if sum(abs(xb[2 * a + 1] - xb[2 * a]) < 1e-6 for a in range(3)) == 1]
        return _drop(text, lines[0]) if lines and real else text        # it lets nothing through; the only opening is left to be corrected
    if m := re.match(r"the VENT of (.+) with XB=(\S+) is a line without area", p):
        return _line_fan(text, m[1], _numbers(m[2]))
    # a name that FDS does not read stops the run; one that is close to a real name is a slip of spelling and is left to be renamed
    if (m := re.match(r"([A-Z]\w*) on &(\w+) is not read by FDS \S+(.*): remove or replace it$", p)) and "similar:" not in m[3]:
        return _without(text, m[2], m[1])
    if m := re.match(r"the device with PROP_ID='(.+?)' names a &PROP that the file does not have: it was not asked for", p):
        for r in reversed([r for r in _of(text, "DEVC") if value(r.body, "PROP_ID") == m[1]]):
            text = _drop(text, r)
        return text
    if m := re.match(r"the device name '(.+)' has a character that FDS refuses: write ID='(.+?)' and the same wherever", p):
        taken = {value(r.body, "ID") for r in _of(text, "DEVC")}
        if m[2] in taken:
            return text
        # every device with such a name stops FDS in turn: all of them are renamed, and so is what refers to them
        for old in sorted({i for i in taken if i and re.search(r"[+,;]", i)} | {m[1]}, key=len, reverse=True):
            new = re.sub(r"[+,;]", "", old)
            if new and new not in taken:
                text = re.sub(rf"(\b(?:ID|DEVC_ID|INPUT_ID|TRIP_DEVC_ID)\s*(?:\([^)]*\))?\s*=\s*(?:'[^']*'\s*,\s*)*)'{re.escape(old)}'", rf"\1'{new}'", text)
        return text
    if m := re.search(r"the fan has no surface: add (&SURF .+ /)$", p):
        first = next(iter(_of(text, "VENT")), None)
        return text[:first.start] + m[1] + "\n" + text[first.start:] if first and m[1] not in text else text
    if m := re.search(r": remove (&VENT .+/)$", p):
        hits = [r for r in _of(text, "VENT") if " ".join(text[r.start:r.end + 1].split()) == m[1]]
        return _drop(text, hits[0]) if hits else text
    if "burning surfaces, requested" in p and (spare := re.findall(r"; remove &VENT XB=([-+.\deE,]+)", p)):
        for xb in spare:
            hits = [r for r in _of(text, "VENT") if (b := reals(r.body, "XB", 6)) and all(abs(q - w) < 1e-3 for q, w in zip(b, _numbers(xb)))]
            text = _drop(text, hits[0]) if hits else text
        return text
    if m := re.match(r"FDS has no QUANTITY '(.+)': write '(.+)'$", p):
        for g in ("DEVC", "SLCF", "BNDF", "ISOF", "PROF"):
            for r in reversed(_of(text, g)):
                text = text[:r.start] + re.sub(rf"(\bQUANTITY\s*=\s*)(['\"]){re.escape(m[1])}\2", rf"\1'{m[2]}'", text[r.start:r.end], flags=re.I) + text[r.end:]
        return text
    if m := re.search(r": replace (&(\w+) .+/) by (&\w+ .+/)$", p):
        for r in _of(text, m[2]):
            if " ".join(text[r.start:r.end + 1].split()) == m[1]:
                return _put(text, r, m[3])
        return text
    if m := re.search(r"is not defined, only the MATL (.+?): add (&SURF .+ /)", p):
        for r in _of(text, "MATL"):
            if value(r.body, "ID") == m[1]:
                return text[:r.end + 1] + "\n" + m[2] + text[r.end + 1:]
        return text
    if m := re.match(r"FDS does not know the fuel (.+?): write FUEL='PROPANE'", p):
        for r in _of(text, "REAC"):
            if value(r.body, "FUEL") == m[1] and not re.search(r"\b(?:C|H|FORMULA|HEAT_OF_COMBUSTION|SPEC_ID_NU|NU)\s*(?:\([^)]*\)\s*)?=", r.body):
                text = text[:r.start] + re.sub(r"\bFUEL\s*=\s*(['\"]).*?\1", "FUEL='PROPANE'", text[r.start:r.end], count=1, flags=re.I) + text[r.end:]
                for s in reversed(_of(text, "MATL")):       # what a material gives off must keep the name of the fuel
                    text = text[:s.start] + re.sub(rf"(\bSPEC_ID\s*(?:\([^)]*\))?\s*=\s*)(['\"]){re.escape(m[1])}\2", r"\1'PROPANE'", text[s.start:s.end], flags=re.I) + text[s.end:]
                return text
        return text
    if m := re.match(r"SURF_IDS of the &OBST on line (\d+) has \d+ names", p):
        for r in _of(text, "OBST"):
            if text.count("\n", 0, r.start) + 1 == int(m[1]):
                return text[:r.start] + re.sub(r"(\bSURF_IDS\s*=\s*(?:'[^']*'\s*,\s*){2}'[^']*')(?:\s*,\s*'[^']*')+", r"\1", text[r.start:r.end], count=1, flags=re.I) + text[r.end:]
        return text
    if m := re.match(r"the outer face ([XYZ]M(?:IN|AX)) is completely open", p):
        return _close_face(text, m[1])
    if m := re.match(r"SURF (.+?) does not cover the walls", p):
        return _line_walls(text, m[1], re.findall(r"&VENT XB=[^/]*/", p))
    if re.search(r"outer faces are completely open", p):
        for rec in re.findall(r"&VENT DB='[XYZ]M(?:IN|AX)', SURF_ID='OPEN' /", p.split("add ")[1] if "add " in p else ""):
            mesh = _of(text, "MESH")
            if len(mesh) == 1 and (xb := reals(mesh[0].body, "XB", 6)):        # DB is not read before FDS 6.7.3
                side = "XYZ".index(rec[10]) * 2
                xb[side] = xb[side + 1] = xb[side + ("MAX" in rec)]
                rec = f"&VENT XB={','.join(f'{x:g}' for x in xb)}, SURF_ID='OPEN' /"
            text = _add(text, rec)
        return text
    if m := re.search(r"^SURF (.+) moves the air the wrong way: change only the sign of its (VEL|VOLUME_FLOW)", p):
        s = _surf(text, m[1])
        v = reals(s.body, m[2], 1) if s else None
        return _set(text, s, m[2], f"{-v[0]:g}") if v else text
    if m := re.search(r"^SURF ID='([A-Z]+)' redefines a surface", p):
        s = _surf(text, m[1])
        return _put(text, s, "") if s else text
    if m := re.fullmatch(rf"the total fire is ({NUMBER}) kW, requested ({NUMBER}) kW", p):
        burning = [r for r in _of(text, "SURF") if reals(r.body, "HRRPUA", 1)]
        if float(m[1]) > 0 and len(burning) == 1:
            return _set(text, burning[0], "HRRPUA", f"{reals(burning[0].body, 'HRRPUA', 1)[0] * float(m[2]) / float(m[1]):g}")
    return text


def _fire_on_opening(text: str, wanted: dict) -> str:
    """A requested door or window that was given the burning surface becomes open, and the burner left as a line gets its area.

    Only where the file itself shows the slip: the upright VENT lies on an outer wall of the one mesh and has the size of a
    requested opening, and another VENT of the same burning surface lies on the floor.
    """
    from .layout import _File
    try:
        box = _File(text).box           # the one mesh, or several of equal cells that make one room
    except (ValueError, IndexError):
        box = None
    fires = {value(r.body, "ID") for r in _of(text, "SURF") if re.search(r"\b(?:HRRPUA|MLRPUA)\s*=", r.body, re.I)}
    if not box or not fires or not wanted.get("openings"):
        return text
    vents = [(r, xb, value(r.body, "SURF_ID")) for r in _of(text, "VENT") if (xb := reals(r.body, "XB", 6))]
    size = lambda xb: [abs(xb[2 * a + 1] - xb[2 * a]) for a in range(3)]
    for r, xb, name in vents:
        s = size(xb)
        flat = [a for a in range(3) if s[a] < 1e-6]
        if name not in fires or len(flat) != 1 or flat[0] == 2 or not any(abs(xb[2 * flat[0]] - box[2 * flat[0] + k]) < 1e-6 for k in (0, 1)):
            continue
        wide = s[1 - flat[0]]
        floor = [v for v in vents if v[0] is not r and v[2] == name and abs(v[1][4] - box[4]) < 1e-6 and abs(v[1][5] - box[4]) < 1e-6]
        if floor and any(abs(o["width_m"] - wide) < 1e-3 and abs(o["height_m"] - s[2]) < 1e-3 for o in wanted["openings"]):
            new = re.sub(r"\bSURF_ID\s*=\s*'[^']*'", "SURF_ID='OPEN'", text[r.start:r.end], count=1, flags=re.I)
            text = text[:r.start] + new + text[r.end:]
            sides = wanted.get("burner_sides_m")
            f, fxb = next((v[0], v[1]) for v in _of_xb(text) if v[2] == name)
            fs = size(fxb)
            thin = [a for a in (0, 1) if fs[a] < 1e-6]
            if sides and len(floor) == 1 and len(thin) == 1 and (other := [x for x in sides if abs(x - fs[1 - thin[0]]) > 1e-3] or sides[:1]):
                a, deep = thin[0], other[0]
                low = max(box[2 * a], min(fxb[2 * a], box[2 * a + 1] - deep))
                fxb[2 * a:2 * a + 2] = [low, low + deep]
                text = text[:f.start] + re.sub(r"\bXB\s*=\s*[-+.\deE,\s]*[\d.]", "XB=" + ",".join(f"{v:g}" for v in fxb), text[f.start:f.end], count=1, flags=re.I) + text[f.end:]
            return text
    return text


def _of_xb(text: str) -> list[tuple]:
    return [(r, xb, value(r.body, "SURF_ID")) for r in _of(text, "VENT") if (xb := reals(r.body, "XB", 6))]


def correct(text: str, problems: list[str], wanted: dict | None = None) -> str:
    """The input with every problem corrected that gives an exact value; the same text if there is none."""
    if wanted and any(p.startswith(("the burner is ", "the total fire is ", "the file has ")) or "is a line without area" in p for p in problems):
        text = _fire_on_opening(text, wanted)
    if fan := next((p for p in problems if p.startswith("no VENT moves air")), None):
        text, opening = _fan(text, fan, (wanted or {}).get("openings") or [])
        if opening:                             # it was asked for as the opening of the fan, not as a door or window
            size = f"no opening is {opening['width_m']:g} m wide and {opening['height_m']:g} m high"
            problems = [p for p in problems if not p.startswith(size)]
    if any(p.startswith("the burner") and " and HRRPUA=" in p for p in problems):
        problems = [p for p in problems if not p.startswith("the total fire")]      # the burner record settles it
    # a line without area can become the door that is asked for, so what is left of them goes after that;
    # the walls come last, so that they lie behind every door that the other corrections add
    if m := next((m for p in problems if (m := re.match(r"(\d+) outer faces are completely open, requested (\d+)", p))), None):
        text = _open_sides(text, int(m[2]) - int(m[1]))
    # a fan written as a line comes after the openings, because an open end opposite it tells how large it is
    for p in sorted(problems, key=lambda p: 2 * (" does not cover the walls " in p) + ("is a line without area" in p) * (1 if p.startswith("the VENT of OPEN ") else 1.5)):
        text = _one(text, p)
    return text
