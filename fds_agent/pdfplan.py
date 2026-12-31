"""Floor plans from a PDF or a picture, as outlines in the shape that ``drawing.read_dxf`` gives.

A PDF that a CAD program wrote holds the lines themselves: they are taken as they are. A scan or a photograph holds
only pixels: its long dark bands along the axes are traced. Each page of a PDF is one storey. Nothing here knows what a
wall is; it keeps the heavy straight lines along the axes and says what it left out, and the floor-plan page lets the
user correct the result.
"""
from __future__ import annotations

import re
from typing import Any

from .tools import ToolError
from .pdfread import open_pages

MAX_BYTES = 50 * 1024 * 1024      # of a PDF or picture
MAX_PAGES = 40                    # storeys read from one document
MAX_LINES = 20000                 # straight pieces kept of one page
MAX_SIDE = 3000                   # pixels of the longer side when a picture is traced
WALL_M = 0.6                      # two parallel lines closer than this are the two faces of one wall
ASSUMED_M = 10.0                  # size given to a plan whose scale is not written on it

_SCALE = re.compile(r"(?<![\d.:])1\s*[:/]\s*(\d{2,4})(?![\d.:])")
_POINT_M = 0.0254 / 72            # one PDF point in metres


def _heavy(lines: list[tuple], notes: list[str]) -> list[tuple]:
    """The lines drawn with the heavier pens, where the page uses several: walls are heavier than dimensions and hatching."""
    widths = sorted({round(w, 2) for *_, w in lines if w > 0})
    if len(widths) < 2:
        return lines
    kept = [l for l in lines if l[4] >= 0.5 * widths[-1]]
    if len(kept) >= 4 and len(kept) < len(lines):
        notes.append(f"{len(lines) - len(kept)} thin lines (dimensions, hatching, furniture) are left out; the heavy lines are kept")
        return kept
    return lines


def _walls(lines: list[tuple], gap: float) -> tuple[list[list[float]], list[list[float]]]:
    """Pairs of parallel lines not further apart than the gap as rectangles, and the lines that have no partner.

    Args:
        lines: (u0, v0, u1, v1, width) along an axis.
        gap: The largest distance between the two faces of one wall, in the units of the lines.

    Returns:
        Rectangles [u0, u1, v0, v1] and loose lines [u0, v0, u1, v1].
    """
    rects, loose = [], []
    for axis in (0, 1):                                   # 0: lines along u, 1: lines along v
        own = []
        for u0, v0, u1, v1, _ in lines:
            if (abs(v1 - v0) <= abs(u1 - u0)) == (axis == 0):
                a, b, c = (min(u0, u1), max(u0, u1), (v0 + v1) / 2) if axis == 0 else (min(v0, v1), max(v0, v1), (u0 + u1) / 2)
                own.append([a, b, c, False])
        own.sort(key=lambda l: l[2])
        for i, one in enumerate(own):
            if one[3]:
                continue
            for other in own[i + 1:]:
                if other[2] - one[2] > gap:
                    break
                over = min(one[1], other[1]) - max(one[0], other[0])
                if not other[3] and other[2] - one[2] > 1e-6 and over >= 0.5 * min(one[1] - one[0], other[1] - other[0]) and over > gap:
                    a, b = max(one[0], other[0]), min(one[1], other[1])
                    rects.append([a, b, one[2], other[2]] if axis == 0 else [one[2], other[2], a, b])
                    one[3] = other[3] = True
                    break
        for a, b, c, used in own:
            if not used and b - a > gap:                  # shorter pieces are the ends of walls already taken as rectangles
                loose.append([a, c, b, c] if axis == 0 else [c, a, c, b])
    return rects, loose


def _gaps(rects: list[list[float]], thin: list[tuple], low: float, high: float) -> tuple[list[list[float]], dict[str, list[list[float]]]]:
    """Doors and windows as the gaps between two pieces of one wall.

    Two wall rectangles in one line, of one thickness, with a gap of a door's or window's width between their ends are
    one wall with an opening. The gap is a window if a thin line runs along it (the glass), a door otherwise.

    Args:
        rects: Walls as [u0, u1, v0, v1].
        thin: The thin lines of the page, (u0, v0, u1, v1, width).
        low: The smallest opening, in the units of the rectangles.
        high: The largest.

    Returns:
        The walls with the pieces of one wall joined over their openings, and the openings by kind, 'door' and 'window'.
    """
    found: dict[str, list[list[float]]] = {"door": [], "window": []}
    for axis in (0, 1):
        a0, a1, c0, c1 = (0, 1, 2, 3) if axis == 0 else (2, 3, 0, 1)     # along and across the wall
        while True:
            best = None
            walls = [r for r in rects if (r[a1] - r[a0]) >= (r[c1] - r[c0])] if axis == 0 else [r for r in rects if (r[a1] - r[a0]) > (r[c1] - r[c0])]
            for one in walls:
                for other in walls:
                    gap = other[a0] - one[a1]
                    tol = 0.35 * (one[c1] - one[c0])
                    if one is other or not low <= gap <= high or abs(one[c0] - other[c0]) > tol or abs(one[c1] - other[c1]) > tol:
                        continue
                    if any(r is not one and r is not other and r[a0] < other[a0] and r[a1] > one[a1] and r[c0] < one[c1] and r[c1] > one[c0] for r in rects):
                        continue                          # another wall stands in the gap or crosses it
                    if best is None or gap < best[0]:
                        best = (gap, one, other)
            if best is None:
                break
            gap, one, other = best
            hole = [0.0] * 4
            hole[a0], hole[a1], hole[c0], hole[c1] = one[a1], other[a0], min(one[c0], other[c0]), max(one[c1], other[c1])
            glass = any((abs(l[1] - l[3]) < abs(l[0] - l[2])) == (axis == 0)
                        and min(l[2 * 0 + (0 if axis == 0 else 1)], l[2 + (0 if axis == 0 else 1)]) <= hole[a0] + 0.2 * gap
                        and max(l[0 if axis == 0 else 1], l[2 if axis == 0 else 3]) >= hole[a1] - 0.2 * gap
                        and hole[c0] - 1e-6 <= (l[1] if axis == 0 else l[0]) <= hole[c1] + 1e-6 for l in thin)
            found["window" if glass else "door"].append(hole)
            joined = [0.0] * 4
            joined[a0], joined[a1], joined[c0], joined[c1] = one[a0], other[a1], min(one[c0], other[c0]), max(one[c1], other[c1])
            rects = [r for r in rects if r is not one and r is not other] + [joined]
    return rects, found


_WALL_LAYER = re.compile(r"wall|column|mauer|wand|mur\b", re.I)
_NOT_WALL = re.compile(r"hatch|dim|text|elev|sec\b|section|furn", re.I)
_GLASS_LAYER = re.compile(r"window|glaz|fenster", re.I)
_DOOR_LAYER = re.compile(r"door|t(?:ü|ue)r|porte", re.I)
GLAZED_M = 0.1                    # thickness given to a glazed side that is drawn as one line


def _vector(page: Any, notes: list[str]) -> dict:
    """Straight lines along the axes and filled rectangles of a PDF page, with y upwards.

    A PDF written by a CAD program keeps the layers of the drawing. Where it has layers named as walls or columns, these
    are the walls, and lines on a layer named as windows are the glass; otherwise the pens decide (see ``_heavy``).

    Returns:
        ``lines`` (u0, v0, u1, v1, pen) of the whole page; ``filled`` rectangles [u0, u1, v0, v1]; ``walls``, the lines on
        the wall layers, or None if the page names none; ``glass``, the lines on the window layers, or None.
    """
    h, w = page.height, page.width
    lines, filled, sloped, curved = [], [], 0, 0
    short = 0.015 * max(w, h)
    light = lambda c: c is not None and sum(c[:3]) / max(1, len(c[:3])) > 0.8      # white paint that covers something
    drawings = page.drawings()
    names = {d.get("layer") or "" for d in drawings}
    wall_layers = sorted(n for n in names if _WALL_LAYER.search(n) and not _NOT_WALL.search(n))
    glass_layers = sorted(n for n in names if _GLASS_LAYER.search(n))
    door_layers = {n for n in names if _DOOR_LAYER.search(n) and not _NOT_WALL.search(n)}
    walls, glass, solid = [], [], []
    swings, sills = [], []                                 # of the doors: the box of each arc, and the straight lines

    def line(x0, y0, x1, y1, pen, layer):
        nonlocal sloped
        if abs(x1 - x0) < 0.3 or abs(y1 - y0) < 0.3:
            one = (x0, h - y0, x1, h - y1, pen)
            if layer in glass_layers:
                glass.append(one)                          # glass may be short
            if max(abs(x1 - x0), abs(y1 - y0)) >= (0.004 * max(w, h) if layer in wall_layers else short):
                lines.append(one)
                if layer in wall_layers:
                    walls.append(one)
        elif max(abs(x1 - x0), abs(y1 - y0)) >= short and (not wall_layers or layer in wall_layers):
            sloped += 1

    for d in drawings:
        pen, layer = float(d.get("width") or 0), d.get("layer") or ""
        if light(d.get("fill")) or (d.get("fill") is None and light(d.get("color"))):
            continue
        if layer in door_layers:
            if any(it[0] == "c" for it in d["items"]):
                r = d["rect"]
                swings.append([r.x0, r.x1, h - r.y1, h - r.y0])
            sills += [(it[1].x, h - it[1].y, it[2].x, h - it[2].y) for it in d["items"]
                      if it[0] == "l" and (abs(it[1].x - it[2].x) < 0.3 or abs(it[1].y - it[2].y) < 0.3)]
        for it in d["items"]:
            if it[0] == "l":
                line(it[1].x, it[1].y, it[2].x, it[2].y, pen, layer)
            elif it[0] == "re":
                r = it[1]
                if r.width >= 0.92 * w and r.height >= 0.92 * h:
                    continue                              # the frame of the sheet
                if d.get("fill") is not None and min(r.width, r.height) < 0.08 * max(w, h):
                    if max(r.width, r.height) >= short:
                        box = [r.x0, r.x1, h - r.y1, h - r.y0]
                        filled.append(box)
                        if layer in wall_layers:
                            solid.append(box)
                else:
                    for a, b in ((r.tl, r.tr), (r.tr, r.br), (r.br, r.bl), (r.bl, r.tl)):
                        line(a.x, a.y, b.x, b.y, pen, layer)
            elif not wall_layers or layer in wall_layers:
                curved += 1
            if len(lines) > MAX_LINES:
                raise ToolError("the page has too many lines to read here: export only the plan, without hatching")
    if sloped:
        notes.append(f"{sloped} sloped lines are left out: an obstruction is a box along the axes")
    if curved:
        notes.append(f"{curved} curves (door swings, arcs) are left out")
    if wall_layers and len(walls) + len(solid) >= 4:
        notes.append("the walls are the lines of the layer" + ("s " if len(wall_layers) > 1 else " ") + ", ".join(wall_layers)
                     + "; furniture, dimensions and the frame of the sheet are left out")
        return {"lines": lines, "filled": solid, "walls": walls, "glass": glass if glass_layers else None, "swings": swings, "sills": sills}
    return {"lines": lines, "filled": filled, "walls": None, "glass": None, "swings": [], "sills": []}


def _doors(rects: list[list[float]], holes: dict[str, list[list[float]]], swings: list[list[float]], sills: list[tuple], metre: float) -> int:
    """Doors that the drawing shows with their swing on a layer of doors, where the walls leave no gap of their own.

    A door at the corner of a room has a wall on one side only, so no gap between two pieces of one wall marks it. The
    straight line of the door layer along one side of the swing's box is its opening; the wall beside it is drawn on
    over the opening, as for every other door.

    Returns:
        The number of doors added; ``rects`` and ``holes['door']`` are changed in place.
    """
    added = 0
    for box in swings:
        side = max(box[1] - box[0], box[3] - box[2])
        if not 0.5 <= side * metre <= 1.6 or min(box[1] - box[0], box[3] - box[2]) < 0.7 * side:
            continue                                      # not the quarter circle of a door
        tol, best = 0.15 * side, None
        for u0, v0, u1, v1 in sills:
            axis = 0 if abs(v1 - v0) < abs(u1 - u0) else 1
            lo, hi, c = (min(u0, u1), max(u0, u1), v0) if axis == 0 else (min(v0, v1), max(v0, v1), u0)
            a0, a1, c0, c1 = (box[0], box[1], box[2], box[3]) if axis == 0 else (box[2], box[3], box[0], box[1])
            if 0.9 * side <= hi - lo <= 1.5 * side and lo <= a0 + tol and hi >= a1 - tol and min(abs(c - c0), abs(c - c1)) <= tol:
                if best is None or hi - lo < best[2] - best[1]:
                    best = (axis, lo, hi, c)
        if best is None:
            continue
        axis, lo, hi, c = best
        a0, a1, c0, c1 = (0, 1, 2, 3) if axis == 0 else (2, 3, 0, 1)
        if any(h[a0] < hi - 0.5 * (hi - lo) and h[a1] > lo + 0.5 * (hi - lo) and h[c0] - tol <= c <= h[c1] + tol for kind in holes for h in holes[kind]):
            continue                                      # the gap in the wall was found already
        beside = [r for r in rects if r[a1] - r[a0] >= r[c1] - r[c0] and r[c0] - tol <= c <= r[c1] + tol and r[a0] <= hi + tol and r[a1] >= lo - tol]
        if any(r[a0] <= lo + tol and r[a1] >= hi - tol for r in beside):
            continue                                      # the wall runs through: a door drawn over it, which the lines do not show open
        thick = sorted(min(r[1] - r[0], r[3] - r[2]) for r in rects)
        half = (thick[len(thick) // 2] if thick else 0.2 / metre) / 2
        low, high = (min(r[c0] for r in beside), max(r[c1] for r in beside)) if beside else (c - half, c + half)
        hole, wall = [0.0] * 4, [0.0] * 4
        hole[a0], hole[a1], hole[c0], hole[c1] = lo, hi, low, high
        wall[a0], wall[a1], wall[c0], wall[c1] = min([lo, *(r[a0] for r in beside)]), max([hi, *(r[a1] for r in beside)]), low, high
        rects[:] = [r for r in rects if not any(r is b for b in beside)] + [wall]
        holes["door"].append(hole)
        added += 1
    return added


def _glazed(rects: list[list[float]], holes: dict[str, list[list[float]]], glass: list[tuple], metre: float) -> int:
    """Outer sides that are drawn as glass alone, on a layer of windows, with no wall lines: a wall with a window over its length.

    Only a line with nothing of the building beyond it counts: inside the plan a line of that layer may be a lintel or
    a track, and a wall put there would close a room that is open.

    Returns:
        The number of sides added; ``rects`` and ``holes['window']`` are changed in place.
    """
    if not rects:
        return 0
    least, near, added = 1.0 / metre, 0.3 / metre, 0
    for axis in (0, 1):
        a0, a1, c0, c1 = (0, 1, 2, 3) if axis == 0 else (2, 3, 0, 1)
        own = sorted((min(l[axis], l[axis + 2]), max(l[axis], l[axis + 2]), l[1 - axis]) for l in glass
                     if (abs(l[3] - l[1]) < abs(l[2] - l[0])) == (axis == 0))
        runs: list[list[float]] = []                      # lines in one line joined: [from, to, lowest, highest]
        for lo, hi, c in sorted(own, key=lambda x: (round(x[2] / near), x[0])):
            if runs and abs(c - runs[-1][2]) <= near and c - runs[-1][2] >= -near and lo <= runs[-1][1] + 0.05 / metre and abs(c - runs[-1][3]) <= near:
                runs[-1][1], runs[-1][2], runs[-1][3] = max(runs[-1][1], hi), min(runs[-1][2], c), max(runs[-1][3], c)
            else:
                runs.append([lo, hi, c, c])
        for lo, hi, low, high in runs:
            if hi - lo < least:
                continue
            if high - low < 0.02 / metre:                 # one line: the glass itself
                low, high = low - GLAZED_M / metre / 2, high + GLAZED_M / metre / 2
            mid = (low + high) / 2
            across = [r for r in rects if r[a0] < hi and r[a1] > lo]
            if any(r[c1] < low - near for r in across) and any(r[c0] > high + near for r in across):
                continue                                  # the building goes on on both sides of it
            free = [(lo, hi)]                             # what no wall covers yet
            for r in rects:
                if r[c0] - near <= mid <= r[c1] + near:
                    free = [p for f0, f1 in free for p in ((f0, min(f1, r[a0])), (max(f0, r[a1]), f1)) if p[1] - p[0] > 0]
            for f0, f1 in free:
                if f1 - f0 < least:
                    continue
                side = [0.0] * 4
                side[a0], side[a1], side[c0], side[c1] = f0, f1, low, high
                rects.append(side)
                holes["window"].append(list(side))
                added += 1
    return added


def _names(page: Any) -> list[tuple[str, float, float]]:
    """The names written on a page, each with the middle of its place, y upwards.

    Words in one line that stand a letter's height or more apart are two names ("LOBBY" and, further on, "POOJA"), and a
    name written in two lines one under the other is one ("POOJA" over "ROOM"), also where the text is turned upright.
    """
    h = page.height
    words = []
    for x0, y0, x1, y1, text, *_ in page.words():
        if text.isascii() and not re.search(r"\d", text) and not re.fullmatch(r"[Mm]\W?|\W+", text):
            upright = (y1 - y0) > 1.5 * (x1 - x0) and len(text) > 1       # text that runs up the sheet
            words.append({"t": text, "u0": x0, "u1": x1, "v0": h - y1, "v1": h - y0, "up": upright})
    lines: list[dict] = []
    for w in sorted(words, key=lambda w: (w["up"], round((w["u0"] if w["up"] else -w["v1"]) / 2), w["v0"] if w["up"] else w["u0"])):
        size = (w["u1"] - w["u0"]) if w["up"] else (w["v1"] - w["v0"])
        last = lines[-1] if lines else None
        if last and last["up"] == w["up"] and abs(last["size"] - size) < 0.4 * size and (
                (abs(last["u0"] - w["u0"]) < 0.5 * size and 0 <= w["v0"] - last["v1"] < size) if w["up"]
                else (abs(last["v0"] - w["v0"]) < 0.5 * size and 0 <= w["u0"] - last["u1"] < size)):
            last["t"] += " " + w["t"]
            last["u1"], last["v1"] = max(last["u1"], w["u1"]), max(last["v1"], w["v1"])
        else:
            lines.append(dict(w, size=size))
    names: list[dict] = []
    for ln in sorted(lines, key=lambda x: (x["up"], x["u0"] if x["up"] else -x["v1"])):
        for n in names:
            if n["up"] != ln["up"] or abs(n["size"] - ln["size"]) > 0.4 * ln["size"]:
                continue
            if ln["up"]:                                  # the next line stands to the right of the one before
                under = 0 <= ln["u0"] - n["u1"] + 0.5 * ln["size"] < ln["size"] and abs((n["v0"] + n["v1"]) - (ln["v0"] + ln["v1"])) < max(n["v1"] - n["v0"], ln["v1"] - ln["v0"])
            else:
                under = 0 <= n["v0"] - ln["v1"] + 0.5 * ln["size"] < ln["size"] and abs((n["u0"] + n["u1"]) - (ln["u0"] + ln["u1"])) < max(n["u1"] - n["u0"], ln["u1"] - ln["u0"])
            if under:
                n["t"] += " " + ln["t"]
                n["u0"], n["u1"], n["v0"], n["v1"] = min(n["u0"], ln["u0"]), max(n["u1"], ln["u1"]), min(n["v0"], ln["v0"]), max(n["v1"], ln["v1"])
                break
        else:
            names.append(dict(ln))
    return [(n["t"], (n["u0"] + n["u1"]) / 2, (n["v0"] + n["v1"]) / 2) for n in names]


def _traced(page: Any, notes: list[str]) -> tuple[list[tuple], list[list[float]], float]:
    """Long dark bands along the axes of a page that is a picture, in pixels with y upwards; and the pixels per PDF point."""
    import numpy as np
    from scipy import ndimage

    zoom = min(300 / 72, MAX_SIDE / max(page.width, page.height))
    grey = page.grey(zoom)
    high, wide = grey.shape
    zoom = wide / page.width                               # as the picture came out
    dark = grey < min(128, 0.6 * float(grey.mean()))
    if dark.mean() > 0.5:
        raise ToolError("the picture is mostly dark: a plan with dark lines on a light sheet is needed")
    long = max(12, int(0.04 * max(grey.shape)))
    solid = ndimage.binary_opening(dark, structure=np.ones((5, 5), bool))     # what is thicker than a drawn line
    lines, filled = [], []
    faint = grey < 0.85 * float(grey.mean())             # thin lines come out grey, not black
    for mask, thick in ((solid, True), (faint & ~ndimage.binary_dilation(solid, iterations=2), False)):
        for axis in (0, 1):
            shape = np.ones((1, long), bool) if axis == 0 else np.ones((long, 1), bool)
            bands, _ = ndimage.label(ndimage.binary_opening(mask, structure=shape))
            for rows, cols in ndimage.find_objects(bands)[:MAX_LINES]:
                u0, u1, v0, v1 = cols.start, cols.stop, high - rows.stop, high - rows.start
                if u1 - u0 >= 0.92 * wide or v1 - v0 >= 0.92 * high:
                    continue                              # the frame of the sheet
                across = (v1 - v0) if axis == 0 else (u1 - u0)
                if across > 0.08 * max(grey.shape):
                    continue                              # a dark area, not a wall
                if thick:                                 # a wall drawn solid
                    filled.append([float(u0), float(u1), float(v0), float(v1)])
                elif across <= 6:                         # a drawn line: its middle, with its thickness as the pen
                    lines.append((u0, (v0 + v1) / 2, u1, (v0 + v1) / 2, across) if axis == 0 else ((u0 + u1) / 2, v0, (u0 + u1) / 2, v1, across))
    notes.append("the page is a picture: its long dark bands along the axes were traced, so check the walls against the drawing")
    return lines, filled, zoom


def _picture(page: Any) -> tuple[bytes, int, int]:
    """The page as a PNG for a vision model, its longer side about 1000 pixels and both sides multiples of 28, as such models cut pictures."""
    w, h = page.width, page.height
    k = 1008 / max(w, h)
    pw, ph = max(28, round(w * k / 28) * 28), max(28, round(h * k / 28) * 28)
    return page.png(pw, ph)


def read_plan(data: bytes, names: Any = None) -> dict:
    """Outlines of the floor plans in a PDF or a picture (PNG, JPEG, TIFF, BMP, WebP), each page as one storey.

    Args:
        data: The content of the file.
        names: For a page that is a picture, where the program reads no text: a function that takes the PNG of the page
            with its width and height in pixels and returns the room names written on it as (name, x, y), the place as
            fractions from the left and from the top. None reads no names from pictures.

    Returns:
        ``kind`` '2d'; ``unit``; ``metres_per_unit`` and ``scale_found`` (False when no scale such as 1:100 is written on the
        plan and it was given a size of 10 m, to be corrected by the user); ``bounds`` [u0, u1, v0, v1]; ``layers``, one
        for each page with a plan, each with ``name``, ``rects`` [u0, u1, v0, v1] and loose ``lines`` [u0, v0, u1, v1];
        ``traced`` (True if any page was a picture); and ``notes`` on what was left out.
    """
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ToolError("the file is empty")
    if len(data) > MAX_BYTES:
        raise ToolError("the file is too large to read here")
    opened, count = open_pages(data, MAX_PAGES)
    notes: list[str] = []
    if count > MAX_PAGES:
        notes.append(f"only the first {MAX_PAGES} of {count} pages are read")
    pages, scale, traced_any = [], None, False
    for number, page in enumerate(opened, start=1):
        own: list[str] = []
        got = _vector(page, own)
        lines, filled, walls, glass = got["lines"], got["filled"], got["walls"], got["glass"]
        per_point, traced = 1.0, False
        if len(lines) + len(filled) < 4:                  # no drawing in the page itself: a scan
            lines, filled, per_point = _traced(page, own)
            traced = True
        if len(lines) + len(filled) < 3:
            notes.append(f"page {number} has no plan that could be read")
            continue
        if scale is None and (m := _SCALE.search(page.text() or "")):
            scale = int(m[1])
        words = [] if traced else _names(page)
        if traced and names is not None:                  # the walls are measured above; only the names are asked for
            try:
                words = [(str(w), float(x) * page.width, (1 - float(y)) * page.height) for w, x, y in names(*_picture(page))]
            except Exception as e:                        # the plan is of use without its names
                own.append(f"the vision model gave no room names ({type(e).__name__})")
            else:
                own.append(f"{len(words)} room names were read from the picture by the vision model: check them" if words else "the vision model found no room names")
        # where the walls are drawn solid, the lines are glass, dimensions and furniture, not walls
        heavy = walls if walls is not None else ([] if len(filled) >= 4 else _heavy(lines, own))
        pages.append((number, heavy, filled, per_point, glass if glass is not None else lines, words,
                      (got["swings"], got["sills"], glass) if walls is not None and not traced else None))
        traced_any |= traced
        notes += [f"page {number}: {n}" for n in own] if count > 1 else own
    if not pages:
        raise ToolError("no plan was found: the pages hold no straight lines along the axes")

    def span(items):                                      # the size of what is drawn, in points
        us = [u / p for _, lines, filled, p, *_ in items for l in lines for u in (l[0], l[2])] + [u / p for _, _, filled, p, *_ in items for r in filled for u in r[:2]]
        vs = [v / p for _, lines, filled, p, *_ in items for l in lines for v in (l[1], l[3])] + [v / p for _, _, filled, p, *_ in items for r in filled for v in r[2:]]
        return min(us), max(us), min(vs), max(vs)

    u0, u1, v0, v1 = span(pages)
    if scale:
        metre = _POINT_M * scale
    else:
        metre = ASSUMED_M / max(u1 - u0, v1 - v0, 1e-9)
        notes.append(f"no scale such as 1:100 is written on the plan: it was made {ASSUMED_M:g} m across, so select a wall and give its true length")
    layers = []
    for k, (number, lines, filled, p, every, words, layered) in enumerate(pages, start=1):
        lines = [(a / p, b / p, c / p, d / p, w) for a, b, c, d, w in lines]
        heavy = {l[:4] for l in lines}
        thin = [l for l in ((a / p, b / p, c / p, d / p, w) for a, b, c, d, w in every) if l[:4] not in heavy]
        rects, loose = _walls(lines, WALL_M / metre)
        rects, holes = _gaps(rects + [[x / p for x in r] for r in filled], thin, 0.5 / metre, 3.0 / metre)
        if layered:                                       # what the layers of a CAD drawing say beyond the lines of the walls
            swings, sills, glass = layered
            if n := _doors(rects, holes, swings, sills, metre):
                notes.append(f"{n} door{'s' if n > 1 else ''} at the end of a wall {'were' if n > 1 else 'was'} read from the layer of the doors")
            if glass and (n := _glazed(rects, holes, glass, metre)):
                notes.append(f"{n} outer side{'s' if n > 1 else ''} drawn as glass alone {'were' if n > 1 else 'was'} taken as a wall with a window over its length: check them")
        name = f"Floor {k}" if len(pages) > 1 else "Plan"
        # words that are not numbers or the scale are the names written in the rooms
        inside = [min(r[0] for r in rects), max(r[1] for r in rects), min(r[2] for r in rects), max(r[3] for r in rects)] if rects else [u0, u1, v0, v1]
        labels = []
        for w, u, v in words:                             # the names written in the rooms, without their areas
            if re.search(r"[A-Za-z]{3}", w) and len(w) <= 40 and inside[0] <= u <= inside[1] and inside[2] <= v <= inside[3]:
                labels.append({"text": w, "u": round(u, 3), "v": round(v, 3)})
        layers.append({"name": name, "page": number, "rects": [[round(x, 3) for x in r] for r in rects],
                       "lines": [[round(x, 3) for x in l] for l in loose], "labels": labels})
        for kind in ("door", "window"):
            if holes[kind]:
                layers.append({"name": f"{name} {kind}", "page": number, "rects": [[round(x, 3) for x in r] for r in holes[kind]], "lines": []})
    return {"kind": "2d", "unit": "pt", "metres_per_unit": metre, "scale_found": bool(scale), "scale": scale,
            "bounds": [round(u0, 3), round(u1, 3), round(v0, 3), round(v1, 3)], "layers": layers, "traced": traced_any, "notes": notes}
