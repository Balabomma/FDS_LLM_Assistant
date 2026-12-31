"""Faults in the layout of an input that FDS accepts without an error: what is hidden, buried or filled in.

FDS takes the first of overlapping VENTs and ignores the others there (User's Guide, Trouble-Shooting Vents), so a floor
lining written before the burner leaves no fire. `tidy` puts the faults right in a file that the assistant writes;
`faults` only names them, with their lines, in a file that the user has given.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from math import floor, prod

from .fds_runner import Record, reals, scan, value
from .tools import ToolError

E = 1e-6
GAS = re.compile(r"(?:THERMOCOUPLE|TEMPERATURE|GAS TEMPERATURE|VELOCITY|[UVW]-VELOCITY|VISIBILITY|VOLUME FRACTION|SOOT DENSITY)$", re.I)
POOL = re.compile(r"\b(?:pool|spill|tray|pan|puddle)\b", re.I)
XB = re.compile(r"\bXB\s*=\s*[-+.\dEe]+(?:\s*,\s*[-+.\dEe]+){5}", re.I)


def _flat(b: list[float]) -> int | None:
    """The direction in which a rectangle has no extent; None for a block or a line."""
    thin = [a for a in range(3) if b[2 * a + 1] - b[2 * a] < E]
    return thin[0] if len(thin) == 1 else None


def _shared(a: list[float], b: list[float], along: tuple[int, ...]) -> float:
    return prod(max(0.0, min(a[2 * k + 1], b[2 * k + 1]) - max(a[2 * k], b[2 * k])) for k in along)


def _area(b: list[float], flat: int) -> float:
    return prod(b[2 * k + 1] - b[2 * k] for k in range(3) if k != flat)


def _written(b: list[float]) -> str:
    return "XB=" + ",".join(f"{round(x, 4):g}" for x in b)


class _File:
    def __init__(self, text: str):
        self.text, self.records = text, scan(text)
        self.meshes = [reals(r.body, "XB", 6) for r in self.of("MESH")]
        self.box = self._room()
        self.solids = [(r, b) for r in self.of("OBST") if (b := reals(r.body, "XB", 6))]
        self.vents = [(r, b, value(r.body, "SURF_ID") or "", _flat(b)) for r in self.of("VENT") if (b := reals(r.body, "XB", 6))]
        surfs = {value(r.body, "ID"): r.body for r in self.of("SURF")}
        has = lambda *names: {n for n, b in surfs.items() if n and any(re.search(rf"\b{x}\s*(?:\([^)]*\)\s*)?=", b, re.I) for x in names)}
        boils = {value(r.body, "ID") for r in self.of("MATL") if re.search(r"\bBOILING_TEMPERATURE\s*=", r.body, re.I)}
        self.fires, self.fans = has("HRRPUA", "MLRPUA"), has("VEL", "VOLUME_FLOW", "MASS_FLOW") - has("HRRPUA", "MLRPUA")
        self.liquids = {n for n, b in surfs.items() if n and value(b, "MATL_ID") in boils - {None}}
        self.linings = has("MATL_ID") - self.fires - self.fans - self.liquids

    def of(self, group: str) -> list[Record]:
        return [r for r in self.records if r.group.upper() == group]

    def _room(self) -> list[float] | None:
        """The one box of the domain: the only mesh, or meshes of equal cells that fill a box without gap or overlap."""
        ms = self.meshes
        if not ms or not all(ms):
            return None
        if len(ms) == 1:
            return ms[0]
        cells = []
        for r, m in zip(self.of("MESH"), ms):
            n = re.search(r"\bIJK\s*=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", r.body, re.I)
            if not n or self.of("TRNX") or self.of("TRNY") or self.of("TRNZ"):
                return None
            cells.append([(m[2 * a + 1] - m[2 * a]) / max(1, int(n[a + 1])) for a in range(3)])
        if any(abs(c[a] - cells[0][a]) > 1e-6 for c in cells for a in range(3)):
            return None
        box = [f(m[i] for m in ms) for i, f in enumerate((min, max) * 3)]
        size = lambda b: prod(b[2 * a + 1] - b[2 * a] for a in range(3))
        apart = all(_shared(p, q, (0, 1, 2)) <= E for i, p in enumerate(ms) for q in ms[:i])
        return box if apart and abs(sum(map(size, ms)) - size(box)) <= 1e-6 * size(box) else None

    def with_xb(self, r: Record, b: list[float]) -> str:
        new = re.sub(r",?\s*\bIOR\s*=\s*[-+]?\d", "", XB.sub(_written(b), self.text[r.start:r.end], count=1), flags=re.I)
        return self.text[:r.start] + new + self.text[r.end:]

    def without(self, r: Record) -> str:
        end = self.text.find("\n", r.end)
        return self.text[:r.start] + (self.text[end + 1:] if end >= 0 else "")

    def before(self, r: Record, first: Record) -> str:
        """The file with record r, and the remark behind it, in front of an earlier one."""
        end = self.text.find("\n", r.end)
        end = len(self.text) if end < 0 else end
        moved = self.text[r.start:end]
        rest = self.text[:r.start] + self.text[end + 1:]
        return rest[:first.start] + moved + "\n" + rest[first.start:]

    def cell(self) -> list[float]:
        n = re.search(r"\bIJK\s*=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", self.of("MESH")[0].body, re.I)
        b = self.meshes[0]              # in a room of several meshes they all have these cells
        return [(b[2 * a + 1] - b[2 * a]) / max(1, int(n[a + 1])) if n else 0.1 for a in range(3)]

    def free(self, r: Record, b: list[float], flat: int) -> list[float] | None:
        """The nearest place in the same plane where nothing covers this rectangle."""
        box, cell, (p, q) = self.box or self.meshes[0], self.cell(), [a for a in range(3) if a != flat]
        taken = [v for x, v, name, f in self.vents if x is not r and f == flat and abs(v[2 * flat] - b[2 * flat]) < E and name not in self.linings]
        taken += [o for _, o in self.solids if o[2 * flat] - E <= b[2 * flat] <= o[2 * flat + 1] + E and o[2 * flat + 1] - o[2 * flat] > E]
        size, best = [b[2 * a + 1] - b[2 * a] for a in range(3)], None
        count = [int((box[2 * a + 1] - box[2 * a] - size[a]) / cell[a] + E) for a in (p, q)]
        if min(count) < 0 or count[0] * count[1] > 250_000:
            return None
        for i in range(count[0] + 1):
            for j in range(count[1] + 1):
                new = list(b)
                for a, n in ((p, i), (q, j)):
                    new[2 * a] = box[2 * a] + n * cell[a]
                    new[2 * a + 1] = new[2 * a] + size[a]
                far = abs(new[2 * p] - b[2 * p]) + abs(new[2 * q] - b[2 * q])
                if (best is None or far < best[0] - E) and not any(_shared(new, t, (p, q)) > E for t in taken):
                    best = far, new
        return best and best[1]


_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*m?\s*(?:x|by|×)\s*(\d+(?:\.\d+)?)\s*m?\s*(?:x|by|×)\s*(\d+(?:\.\d+)?)\s*m\b", re.I)
_AGAINST = re.compile(r"\bagainst (?:a|an|the|one|any) (?:\w+ ){0,2}wall\b", re.I)
_ON_IT = re.compile(r"\b(?:burner|fire|flame)\b[^;]*?\bon (?:its (?:seat|top|cushion|surface|mattress)|top of (?:it|the \w+)|the (?:seat|top|cushion|surface|mattress)\b)", re.I)
_MIDDLE = re.compile(r"\b(?:in|at|to) the (?:middle|centre|center)\b(?! of (?:the |a |an |one |each |its )?(?:\w+ )?(?:wall|side|ceiling|roof|door|window|opening)\b)", re.I)
_NO_NAME = {"obst", "surf", "with", "that", "this", "from", "into", "room", "wall", "walls", "against", "stands", "burner", "fire", "high", "wide", "long", "deep"}


_SIZE_HIGH = re.compile(r"(\d+(?:\.\d+)?)\s*m?\s*(?:x|by|×)\s*(\d+(?:\.\d+)?)\s*m\b\s*,?\s*(?:and\s+)?(\d+(?:\.\d+)?)\s*m\s+(?:high|tall)\b", re.I)


def _sizes(sentence: str) -> list[list[float]]:
    """The sizes of objects in a sentence, each as length, width and height: "2 m x 0.9 m x 0.5 m" and "1.2 m x 0.8 m, 0.75 m high"."""
    return [[float(x) for x in m.groups()] for m in [*_SIZE.finditer(sentence), *_SIZE_HIGH.finditer(sentence)]]


def _sentences(said: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.;!?])\s+|\n+", said) if s.strip()]


def _things(f: _File) -> list[tuple[Record, list[float]]]:
    """The objects that stand in the room: blocks, each much smaller than the room."""
    box = f.box
    room = prod(box[2 * a + 1] - box[2 * a] for a in range(3))
    return [(r, b) for r, b in f.solids if all(b[2 * a + 1] - b[2 * a] > E for a in range(3)) and prod(b[2 * a + 1] - b[2 * a] for a in range(3)) < 0.25 * room
            and not re.search(r"\b(?:DEVC_ID|CTRL_ID|MULT_ID)\s*=", r.body, re.I)]


def _spoken(f: _File, sentence: str, sure: bool = False) -> tuple[Record, list[float]] | None:
    """The object that a sentence speaks of: the one of the size it gives, the one whose line shares a word with it, or the only one."""
    things = _things(f)
    sizes = [sorted(s) for s in _sizes(sentence)]
    same = [t for t in things if any(all(abs(p - q) < 1e-3 for p, q in zip(sorted(t[1][2 * a + 1] - t[1][2 * a] for a in range(3)), s)) for s in sizes)]
    if len(same) == 1:
        return same[0]
    said = {w for w in re.findall(r"[a-z]{4,}", sentence.lower())} - _NO_NAME
    def line(r):
        end = f.text.find("\n", r.end)
        return {w for w in re.findall(r"[a-z]{4,}", f.text[r.start:end if end >= 0 else len(f.text)].lower())} - _NO_NAME
    score = sorted(((len(said & line(r)), i) for i, (r, _) in enumerate(same or things)), reverse=True)
    if score and score[0][0] > 0 and (len(score) == 1 or score[1][0] < score[0][0]):
        return (same or things)[score[0][1]]
    return things[0] if len(things) == 1 and not sizes and not sure else None


def _on(f: _File, b: list[float]) -> list[tuple[Record, list[float]]]:
    """The VENTs that lie on the faces of an object, which move with it."""
    out = []
    for r, v, _, flat in f.vents:
        if flat is not None and any(abs(v[2 * flat] - b[2 * flat + s]) < E for s in (0, 1)) and _shared(v, b, tuple(k for k in range(3) if k != flat)) > 0.99 * _area(v, flat) > 0:
            out.append((r, v))
    return out


def _moved(f: _File, pairs: list[tuple[Record, list[float]]]) -> str:
    text = f.text
    for r, b in sorted(pairs, key=lambda x: -x[0].start):
        text = text[:r.start] + XB.sub(_written(b), text[r.start:r.end], count=1) + text[r.end:]
    return text


def _as_said(f: _File, said: str) -> tuple[str, str] | None:
    """Where the request says that something stands, and the file has it elsewhere."""
    box, cell = f.box, f.cell()
    room = sorted(box[2 * a + 1] - box[2 * a] for a in range(3))
    for s in _sentences(said):
        # an object whose size the request gives and whose OBST has no volume: a small model writes the size into XB
        for size in _sizes(s):
            flat = [(r, b) for r, b in f.solids if min(b[2 * a + 1] - b[2 * a] for a in range(3)) < E]
            if len(flat) > 1:           # of several, the first one of a material that the sentence names
                flat = [(r, b) for r, b in flat if any(len(w) > 3 and re.search(rf"\b{re.escape(w)}\b", s, re.I) for n in (value(r.body, "MATL_ID"), value(r.body, "SURF_ID"), value(r.body, "ID"))
                                                       if n for w in re.split(r"[^A-Za-z]+", n))][:1]
            if all(abs(p - q) < 1e-3 for p, q in zip(sorted(size), room)) or len(flat) != 1 or any(size[a] > box[2 * a + 1] - box[2 * a] + E for a in range(3)):
                continue
            if any(all(abs(p - q) < 1e-3 for p, q in zip(sorted(b[2 * a + 1] - b[2 * a] for a in range(3)), sorted(size))) for _, b in f.solids):
                continue
            low = [box[2 * a] + round((box[2 * a + 1] - box[2 * a] - size[a]) / 2 / cell[a]) * cell[a] for a in (0, 1)]
            new = [low[0], low[0] + size[0], low[1], low[1] + size[1], box[4], box[4] + size[2]]
            return f"the OBST with {_written(flat[0][1])} has no volume, and the request gives an object of {size[0]:g} m x {size[1]:g} m x {size[2]:g} m: it gets that size, on the floor", f.with_xb(flat[0][0], new)
        if mid := _MIDDLE.search(s):
            head = s[:mid.start()]
            fire = max((m.start() for m in re.finditer(r"\b(?:burner|fire|flame)\b", head, re.I)), default=-1)
            thing = _spoken(f, head[fire + 1:], sure=True) if (_sizes(head[fire + 1:]) or fire < 0) else None
            fires = [(x, v) for x, v, n, flat in f.vents if n in f.fires and flat == 2 and abs(v[4] - box[4]) < E]
            target = thing if thing else fires[0] if fire >= 0 and len(fires) == 1 else None
            if target:
                r, b = target
                size = [b[2 * a + 1] - b[2 * a] for a in (0, 1)]
                low = [box[2 * a] + round((box[2 * a + 1] - box[2 * a] - size[a]) / 2 / cell[a]) * cell[a] for a in (0, 1)]
                new = [low[0], low[0] + size[0], low[1], low[1] + size[1], b[4], b[5]]
                moved = [(r, new)] + ([(x, [v[i] + (new[i] - b[i] if i < 4 else 0.0) for i in range(6)]) for x, v in _on(f, b)] if thing else [])
                if max(abs(new[i] - b[i]) for i in range(4)) > max(cell[0], cell[1]) + E and not any(x is not r and _shared(new, o, (0, 1, 2)) > E for x, o in f.solids):
                    return f"{'the object' if thing else 'the burner'} with {_written(b)} is to be in the middle of the room: it is moved there", _moved(f, moved)
        if _AGAINST.search(s) and (thing := _spoken(f, s)):
            r, b = thing
            long = 0 if b[1] - b[0] >= b[3] - b[2] else 1
            for a, k in [] if any(abs(b[2 * a + k] - box[2 * a + k]) < E for a in (0, 1) for k in (0, 1)) else sorted(((a, k) for a in (0, 1) for k in (0, 1)), key=lambda w: (w[0] == long, abs(b[2 * w[0] + w[1]] - box[2 * w[0] + w[1]]))):
                d = box[2 * a + k] - b[2 * a + k]
                new = [x + (d if i // 2 == a else 0.0) for i, x in enumerate(b)]
                face = [*new[:2 * a], box[2 * a + k], box[2 * a + k], *new[2 * a + 2:]]
                if any(n.upper() == "OPEN" and flat == a and abs(v[2 * a] - box[2 * a + k]) < E and _shared(v, face, tuple(i for i in range(3) if i != a)) > E for _, v, n, flat in f.vents):
                    continue                    # not in front of a door or a window
                if any(x is not r and _shared(new, o, (0, 1, 2)) > E for x, o in f.solids):
                    continue
                with_it = [(x, [y + (d if i // 2 == a else 0.0) for i, y in enumerate(v)]) for x, v in _on(f, b)]
                return (f"the object with {_written(b)} is to stand against a wall and touches none: it is moved to the wall {'xy'[a]}={box[2 * a + k]:g}"), _moved(f, [(r, new), *with_it])
        if _ON_IT.search(s) and (thing := _spoken(f, s)):
            r, o = thing
            fires = [(x, v) for x, v, n, flat in f.vents if n in f.fires and flat == 2]
            if len(fires) != 1:
                continue
            x, v = fires[0]
            size = [v[1] - v[0], v[3] - v[2]]
            if (abs(v[4] - o[5]) < E and _shared(v, o, (0, 1)) > E) or any(size[a] > o[2 * a + 1] - o[2 * a] + E for a in (0, 1)):
                continue
            low = [o[2 * a] + round((o[2 * a + 1] - o[2 * a] - size[a]) / 2 / cell[a]) * cell[a] for a in (0, 1)]
            new = [low[0], low[0] + size[0], low[1], low[1] + size[1], o[5], o[5]]
            return f"the burner with {_written(v)} is to lie on the object with {_written(o)}: it is put on its top", f.with_xb(x, new)
    return None


def _first(f: _File, said: str, ambient: float | None) -> tuple[str, str] | None:
    """The first fault, with the file in which it is put right."""
    one = f.box is not None             # one mesh, or several that together are one box of equal cells
    box = f.box or f.meshes[0]
    volume = sum(prod(m[2 * a + 1] - m[2 * a] for a in range(3)) for m in f.meshes)
    if not f.of("HOLE"):
        for r, b in f.solids:
            if volume > 0 and sum(_shared(b, m, (0, 1, 2)) for m in f.meshes) > 0.9 * volume:
                name, new = value(r.body, "SURF_ID") or "", f.without(r)
                if one and name in f.linings:
                    walls = [[*box[:2 * k], box[2 * k + s], box[2 * k + s], *box[2 * k + 2:]] for k in (0, 1) for s in (0, 1)]
                    tail = next((t.start for t in scan(new) if t.group.upper() == "TAIL"), len(new))
                    new = new[:tail] + "".join(f"&VENT {_written(w)}, SURF_ID='{name}' /\n" for w in walls) + new[tail:]
                return f"the OBST with {_written(b)} fills the whole room with solid material: line the walls with a VENT on each instead", new
    # a VENT is a plane: one written as a block stops FDS with ERROR 810. It is laid on the face that it stands on
    hull = [g(m[i] for m in f.meshes) for i, g in enumerate((min, max) * 3)]      # the outside of the domain, not the faces where meshes meet
    for r, b, name, flat in f.vents:
        if flat is None and all(b[2 * a + 1] - b[2 * a] > E for a in range(3)) and not re.search(r"\b(?:MB|DB|PBX|PBY|PBZ)\s*=", r.body, re.I):
            faces = [(a, s) for a in (2, 0, 1) for s in (0, 1)
                     if abs(b[2 * a + s] - hull[2 * a + s]) < E or any(abs(b[2 * a + s] - o[2 * a + 1 - s]) < E and _shared(b, o, tuple(k for k in range(3) if k != a)) > E for _, o in f.solids)]
            if name in f.linings:      # a block of a material is a solid object, and that is an &OBST
                old = f.text[r.start:r.end]
                made = re.sub(r",?\s*\bIOR\s*=\s*[-+]?\d", "", re.sub(r"&VENT\b", "&OBST", old, count=1, flags=re.I), flags=re.I)
                return (f"the VENT of {name} with {_written(b)} is a block of the material of that surface: a solid object is an &OBST, "
                        "and a VENT is only a plane (ERROR 810), so it is written as an &OBST"), f.text[:r.start] + made + f.text[r.end:]
            if faces:
                a, s = faces[0]
                new = list(b)
                new[2 * a] = new[2 * a + 1] = b[2 * a + s]
                return f"the VENT of {name or 'INERT'} with {_written(b)} is a block, and FDS reads a VENT as a plane (ERROR 810): it is laid flat at {'xyz'[a]}={b[2 * a + s]:g}", f.with_xb(r, new)
    if not one:
        return None
    if POOL.search(said):
        for r, b, name, flat in f.vents:
            if name in f.liquids and flat in (0, 1):
                m = re.search(r"(\d+(?:\.\d+)?)\s*m\s*(?:x|by|×)\s*(\d+(?:\.\d+)?)\s*m\b(?!\s*(?:x|by|×))", said[POOL.search(said).start():]) if POOL.search(said) else None
                w, d = map(float, m.groups()) if m else sorted(b[2 * a + 1] - b[2 * a] for a in range(3) if a != flat)
                cell = f.cell()
                if w > box[1] - box[0] or d > box[3] - box[2]:
                    continue
                x, y = (box[2 * a] + round((box[2 * a + 1] - box[2 * a] - s) / 2 / cell[a]) * cell[a] for a, s in ((0, w), (1, d)))
                place = [x, x + w, y, y + d, box[4], box[4]]
                return f"the pool {name} stands upright on a wall instead of lying on the floor", f.with_xb(r, f.free(r, place, 2) or place)
    for r, b, name, flat in f.vents:                # a burner that stands upright in the air: FDS stops with ERROR 818
        if name in f.fires and flat in (0, 1) and not re.search(r"\b(?:IOR|MB|PBX|PBY|PBZ)\s*=", r.body, re.I):
            on = [box[2 * flat], box[2 * flat + 1]] + [o[2 * flat + s] for _, o in f.solids for s in (0, 1) if _shared(b, o, tuple(k for k in range(3) if k != flat)) > E]
            if not any(abs(b[2 * flat] - x) < E for x in on):
                cell, along = f.cell(), 1 - flat
                deep = b[5] - b[4]                  # its height becomes its depth on the floor, so its area stays
                low = max(box[2 * flat], min(box[2 * flat + 1] - deep, round((b[2 * flat] - deep / 2 - box[2 * flat]) / cell[flat]) * cell[flat] + box[2 * flat]))
                place = [0.0] * 4 + [box[4], box[4]]
                place[2 * along:2 * along + 2], place[2 * flat:2 * flat + 2] = b[2 * along:2 * along + 2], [low, low + deep]
                if deep > E and deep <= box[2 * flat + 1] - box[2 * flat]:
                    return f"the burner {name} with {_written(b)} stands upright in the air, attached to nothing: it is laid on the floor with the same area", f.with_xb(r, f.free(r, place, 2) or place)
    seen = {}
    for r, b, name, flat in f.vents:                # the same VENT written twice
        key = (tuple(round(x, 4) for x in b), name)
        if key in seen and not re.search(r"\b(?:DEVC_ID|CTRL_ID|MULT_ID|ID)\s*=", r.body, re.I):
            return f"the VENT of {name or 'INERT'} with {_written(b)} is written twice: one is taken out", f.without(r)
        seen[key] = r
    # a burning surface that nothing uses, and OPEN VENTs on the floor: the fire was written with the wrong surface
    used = " ".join(r.body for r in f.of("VENT") + f.of("OBST"))
    idle = [n for n in f.fires if f"'{n}'" not in used]
    if said and len(idle) == 1 and len(f.fires) == 1 and not re.search(r"\b(?:open|grated|raised) (?:floor|bottom|base|ground)\b|\bfloor (?:is|stays|left) open\b|\b(?:opening|hatch|grille|vent|hole)s? in the floor\b", said, re.I):
        for r, b, name, flat in f.vents:
            if name.upper() == "OPEN" and flat == 2 and abs(b[4] - box[4]) < E and _area(b, 2) < 0.5 * _area(box[:4] + [0, 0], 2):
                new = re.sub(r"\bSURF_ID\s*=\s*'[^']*'", f"SURF_ID='{idle[0]}'", f.text[r.start:r.end], count=1, flags=re.I)
                return (f"the VENT with {_written(b)} is an opening in the floor, which was not asked for, and the burning surface {idle[0]} is on nothing: "
                        f"it gets SURF_ID='{idle[0]}'"), f.text[:r.start] + new + f.text[r.end:]
    floor_open = re.search(r"\b(?:open|grated|raised) (?:floor|bottom|base|ground)\b|\bfloor (?:is|stays|left) open\b|\b(?:opening|hatch|grille|vent|hole|inlet|supply|drain)s?\b[^.;]{0,30}\b(?:in|through|at) the floor\b|\bfrom below\b|\bopen on all sides\b", said, re.I)
    for r, b, name, flat in f.vents:
        if said and flat is not None and not re.search(r"\b(?:DEVC_ID|CTRL_ID|MULT_ID)\s*=", r.body, re.I):
            if any(b[2 * a] > box[2 * a + 1] + E or b[2 * a + 1] < box[2 * a] - E for a in range(3)) or _shared(b, box, tuple(k for k in range(3) if k != flat)) <= E:
                return f"the VENT of {name or 'INERT'} with {_written(b)} lies outside the mesh, where FDS has nothing to apply it to: it is taken out", f.without(r)
            if name.upper() == "OPEN" and flat == 2 and abs(b[4] - box[4]) < E and not floor_open and not idle and _area(b, 2) < 0.5 * _area(box[:4] + [0, 0], 2):
                return f"the VENT with {_written(b)} is an opening in the floor, which was not asked for: it is taken out", f.without(r)
    if said and (found := _as_said(f, said)):
        return found
    for r, b in f.solids:                           # an OBST that is a line or a point is nothing: no face, no volume
        if sum(b[2 * a + 1] - b[2 * a] < E for a in range(3)) >= 2 and not re.search(r"\b(?:DEVC_ID|CTRL_ID|MULT_ID)\s*=", r.body, re.I):
            return f"the OBST with {_written(b)} is a line without face or volume, so FDS has nothing to build: it is taken out", f.without(r)
    for j, (r, b, name, flat) in enumerate(f.vents):    # two openings in one place of a wall: a door and a window that run into each other
        for r0, b0, name0, flat0 in f.vents[:j]:
            if said and flat is not None and flat0 == flat and abs(b[2 * flat] - b0[2 * flat]) < E and name.upper() == name0.upper() == "OPEN" and not re.search(r"\b(?:DEVC_ID|CTRL_ID|MULT_ID)\s*=", r.body + r0.body, re.I):
                both = _shared(b, b0, tuple(k for k in range(3) if k != flat))
                if E < both < min(_area(b, flat), _area(b0, flat)) - E and (new := f.free(r, b, flat)):
                    return f"the opening with {_written(b)} runs into the opening with {_written(b0)} in the same wall: it is moved beside it", f.with_xb(r, new)
    for r, b, name, flat in f.vents:                # the burning top of an object given twice: by the object and by a VENT on it
        if name in f.fires and flat == 2:
            for q, o in f.solids:
                ids = re.search(r"\bSURF_IDS\s*=\s*'([^']*)'", q.body, re.I) or re.search(r"\bSURF_ID\s*=\s*'([^']*)'", q.body, re.I)
                if ids and ids[1] == name and abs(b[4] - o[5]) < E and _shared(b, o, (0, 1)) > 0.99 * _area(b, 2) > 0:
                    return (f"the top of the object with {_written(o)} burns by its own surface {name}, and the VENT with {_written(b)} says the same "
                            "again: one burning surface is counted twice, so the VENT is taken out"), f.without(r)
    for r, b, name, flat in f.vents:                # a VENT of the fire on the side of an object whose top burns by that same surface
        if said and name in f.fires and flat in (0, 1) and not re.search(r"\b(?:sides?|all (?:its )?(?:faces|surfaces)|whole surface|every face)\b", said, re.I):
            for q, o in f.solids:
                ids = re.search(r"\bSURF_IDS\s*=\s*'([^']*)'\s*,\s*'([^']*)'", q.body, re.I)
                if ids and ids[1] == name and ids[2] != name and any(abs(b[2 * flat] - o[2 * flat + s]) < E for s in (0, 1)) \
                        and _shared(b, o, tuple(k for k in range(3) if k != flat)) > 0.99 * _area(b, flat) > 0:
                    return (f"the object with {_written(o)} burns on its top by {name}, and the VENT with {_written(b)} lets one of its sides burn as well, "
                            "which was not asked for: the VENT is taken out"), f.without(r)
    for r, b, name, flat in f.vents:                # a burner under or inside an object
        if name in f.fires and flat == 2:
            for _, o in f.solids:
                if o[4] - E <= b[4] < o[5] - E and _shared(b, o, (0, 1)) > E and (new := f.free(r, b, 2)):
                    return f"the burner {name} with {_written(b)} lies under the object with {_written(o)}, which covers it", f.with_xb(r, new)
    def whole(r):                       # the outer face that a VENT covers completely
        side = (value(r.body, "MB") or value(r.body, "DB") or "").upper()
        if re.fullmatch(r"[XYZ]M(?:IN|AX)", side):
            return side
        b = reals(r.body, "XB", 6)
        k = _flat(b) if b else None
        if k is not None and all(abs(b[i] - hull[i]) < E for i in range(6) if i // 2 != k):
            return next(("XYZ"[k] + ("MIN", "MAX")[s] for s in (0, 1) if abs(b[2 * k] - hull[2 * k + s]) < E), None)
        return None
    every = f.of("VENT")
    for j, r in enumerate(every):
        name = value(r.body, "SURF_ID") or ""
        if name in f.fans and (side := whole(r)):
            for r0 in every[:j]:
                if (value(r0.body, "SURF_ID") or "").upper() == "OPEN" and whole(r0) == side:
                    return (f"the face {side} has an OPEN VENT and after it the VENT of the fan {name}: FDS takes the first of two VENTs in one place, "
                            "so the open one, which would leave the fan without effect, is taken out"), f.without(r0)
    for j, r in enumerate(every):                   # a second VENT over a whole face that already has one: FDS takes the first
        if (side := whole(r)) and not re.search(r"\b(?:DEVC_ID|CTRL_ID)\s*=", r.body, re.I):
            for r0 in every[:j]:
                if whole(r0) != side:
                    continue
                if (value(r.body, "SURF_ID") or "") in f.fans and (value(r0.body, "SURF_ID") or "") not in f.fans:
                    return (f"the face {side} has a VENT over the whole of it and after it the VENT of the fan {value(r.body, 'SURF_ID')}: FDS takes the first of two "
                            "VENTs in one place, so the first, which would leave the fan without effect, is taken out"), f.without(r0)
                return f"the face {side} has a VENT over the whole of it and a second one after it, which FDS ignores: the second is taken out", f.without(r)
    speeds = [abs(v[0]) for n in f.fans for s in f.of("SURF") if value(s.body, "ID") == n and (v := reals(s.body, "VEL", 1)) and any(whole(r) and value(r.body, "SURF_ID") == n for r in every)]
    for r in f.of("WIND"):                          # the wind once as the flow through a whole end and once more for the whole domain
        if said and (v := reals(r.body, "SPEED", 1)) and any(abs(v[0] - s) < 1e-6 for s in speeds) and len(re.findall(r"\bwinds?\b", said, re.I)) < 2:
            return f"the wind of {v[0]:g} m/s is given twice, as the flow through a whole end and on &WIND: &WIND is taken out", f.without(r)
    face = lambda v, flat: _area(v, flat) >= 0.99 * prod(box[2 * k + 1] - box[2 * k] for k in range(3) if k != flat)
    for j, (r, b, name, flat) in enumerate(f.vents):
        for r0, b0, name0, flat0 in f.vents[:j]:
            if flat is None or flat0 != flat or abs(b[2 * flat] - b0[2 * flat]) > E or name == name0 or _shared(b, b0, tuple(k for k in range(3) if k != flat)) <= E:
                continue
            fan = next(((x, v, n) for x, v, n in ((r, b, name), (r0, b0, name0)) if n in f.fans), None)
            if fan and "OPEN" in (name.upper(), name0.upper()) and not face(b, flat) and not face(b0, flat):
                if new := f.free(fan[0], fan[1], flat):
                    return f"the fan {fan[2]} lies in the opening, and FDS takes only the first of two VENTs", f.with_xb(fan[0], new)
            elif _area(b, flat) < _area(b0, flat) - E:
                return f"the VENT of {name} with {_written(b)} is hidden: the larger one of {name0} stands before it, and FDS takes the first of two that overlap", f.before(r, r0)
    for r in f.of("DEVC"):                          # a gas temperature inside an object
        at = reals(r.body, "XYZ", 3)
        if at and GAS.match((value(r.body, "QUANTITY") or "").strip()) and not re.search(r"\b(?:IOR|DEPTH|INIT_ID|SPATIAL_STATISTIC)\s*=", r.body, re.I):
            for _, o in f.solids:
                up = [at[0], at[1], o[5] + f.cell()[2] / 2]
                if all(o[2 * k] + E < at[k] < o[2 * k + 1] - E for k in range(3)) and up[2] < box[5] and not any(
                        all(s[2 * k] - E <= up[k] <= s[2 * k + 1] + E for k in range(3)) for _, s in f.solids):
                    rec = re.sub(r"\bXYZ\s*=\s*[-+.\dEe]+(?:\s*,\s*[-+.\dEe]+){2}", "XYZ=" + ",".join(f"{round(x, 4):g}" for x in up), f.text[r.start:r.end], flags=re.I)
                    return f"the device {value(r.body, 'ID') or ''} measures the gas but lies inside the object with {_written(o)}", f.text[:r.start] + rec + f.text[r.end:]
    for r in f.of("MISC"):
        t = reals(r.body, "TMPA", 1)
        if said and ambient is None and t and abs(t[0] - 20) > 0.01 and not re.search(r"°|\bdeg|\bambient|\btemperature of|\bcold\b|\bhot\b|\bwinter|\bsummer|\d\s*C\b", said, re.I):
            return (f"the ambient temperature is {t[0]:g} °C although none was requested: FDS's default is 20 °C",
                    f.text[:r.start] + re.sub(r"\bTMPA\s*=\s*[-+.\dEe]+", "TMPA=20.", f.text[r.start:r.end], flags=re.I) + f.text[r.end:])
    return None


def tidy(text: str, said: str = "", ambient: float | None = None) -> tuple[str, list[str]]:
    """The input with these faults put right, and what they were. `said` is the request, `ambient` its temperature."""
    out: list[str] = []
    for _ in range(12):
        try:
            f = _File(text)
        except (ToolError, ValueError):
            break
        if not f.meshes or not all(f.meshes) or f.of("CATF") or f.of("MULT") or not (found := _first(f, said, ambient)) or found[0] in out:
            break
        out.append(found[0])
        text = found[1]
    return text, out


def faults(text: str, most: int = 6) -> list[str]:
    """The same faults in a given file, also with several meshes, each with its line. The file is not changed."""
    try:
        f = _File(text)
    except (ToolError, ValueError):
        return []
    boxes = [m for m in f.meshes if m]
    if not boxes or f.of("CATF"):
        return []
    breaks = [m.start() for m in re.finditer("\n", text)]
    line = lambda r: bisect_left(breaks, r.start) + 1
    # what is switched, repeated or tied to one object cannot be judged from its coordinates alone
    plain = lambda r: not re.search(r"\b(?:DEVC_ID|CTRL_ID|MULT_ID|OBST_ID|RADIUS)\s*=", r.body, re.I)
    solids = [(r, b) for r, b in f.solids if plain(r) and min(b[2 * a + 1] - b[2 * a] for a in range(3)) > E]
    vents = [(r, b, n, flat) for r, b, n, flat in f.vents if plain(r) and flat is not None]
    holes = [b for r in f.of("HOLE") if (b := reals(r.body, "XB", 6))]
    out = []

    volume = sum(prod(m[2 * a + 1] - m[2 * a] for a in range(3)) for m in boxes)
    if not holes and len(boxes) == len(f.meshes) and not f.of("MULT") and not re.search(r"\b(?:HT3D|SOLID_PHASE_ONLY|TGA_ANALYSIS)\s*=\s*\.?T", text, re.I):
        out += [f"the OBST on line {line(r)} fills the whole domain with solid material, no air is left in it. To line walls use VENTs on them"
                for r, b in solids if volume > 0 and sum(_shared(b, m, (0, 1, 2)) for m in boxes) > 0.9 * volume]

    for r, b, name, flat in vents:
        if name not in f.fires or flat != 2:
            continue
        for ro, o in solids:
            inside = o[4] + E < b[4] < o[5] - E
            stands = abs(o[4] - b[4]) <= E and (any(abs(m[4] - b[4]) <= E for m in boxes) or any(abs(p[5] - b[4]) <= E and _shared(b, p, (0, 1)) > E for _, p in solids))
            part = _shared(b, o, (0, 1)) / _area(b, 2)
            if (inside or stands) and part > 0.5 and not any(h[4] - E <= b[4] <= h[5] + E and _shared(b, h, (0, 1)) > E for h in holes):
                out.append(f"the burning VENT of {name} on line {line(r)} is {'covered' if part > 0.99 else f'{part:.0%} covered'} by the OBST on line {line(ro)}, so it does not burn there")
                break

    # a VENT is a patch on a solid or on the outside of a mesh: one that touches neither stops FDS with ERROR 818
    if not (f.of("GEOM") or f.of("MULT") or f.of("TRNX") or f.of("TRNY") or f.of("TRNZ")) and len(boxes) == len(f.meshes):
        cells = []
        for r, m in zip(f.of("MESH"), f.meshes):
            n = re.search(r"\bIJK\s*=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", r.body, re.I)
            cells.append([(m[2 * a + 1] - m[2 * a]) / max(int(n[a + 1]), 1) for a in range(3)] if n else [0.0] * 3)
        for r, b, name, flat in vents:
            if name.upper() in ("OPEN", "MIRROR", "PERIODIC", "HVAC") or re.search(r"\b(?:MB|DB|PBX|PBY|PBZ|XYZ)\s*=", r.body, re.I):
                continue
            along = tuple(k for k in range(3) if k != flat)
            near = max([c[flat] / 2 for c in cells] + [E])   # FDS moves a VENT to the nearest cell face: within half a cell it touches
            held = any(m[2 * flat] - near <= b[2 * flat] <= m[2 * flat] + near or m[2 * flat + 1] - near <= b[2 * flat] <= m[2 * flat + 1] + near for m in boxes) or \
                any(o[2 * flat] - near <= b[2 * flat] <= o[2 * flat + 1] + near and _shared(b, o, along) > 0 for _, o in f.solids)
            if not held and any(all(m[2 * a] - E <= b[2 * a] and b[2 * a + 1] <= m[2 * a + 1] + E for a in range(3)) for m in boxes + ([f.box] if f.box else [])):
                out.append(f"the VENT of {name or 'INERT'} on line {line(r)} touches no OBST and no outer face of a mesh, so it hangs in the air: "
                           "FDS stops with ERROR 818. Put it on the face of an OBST or on the mesh boundary")

    for r, b, name, flat in f.vents:
        if all(b[2 * a + 1] - b[2 * a] > E for a in range(3)) and not re.search(r"\b(?:MB|DB|PBX|PBY|PBZ)\s*=", r.body, re.I):
            out.append(f"the VENT of {name or 'INERT'} on line {line(r)} is a block with a volume: FDS stops with ERROR 810, because a VENT must be a plane. "
                       "Give two of its XB values in one direction the same number")

    ior = lambda r: re.search(r"\bIOR\s*=\s*([-+]?\d)", r.body, re.I)
    planes: dict[tuple, list] = {}
    for v in vents:
        planes.setdefault((v[3], round(v[1][2 * v[3]], 4)), []).append(v)
    for (flat, _), group in planes.items():
        along = tuple(k for k in range(3) if k != flat)
        for j, (r, b, name, _) in enumerate(group[:400]):
            for r0, b0, name0, _ in group[:j]:
                part = _shared(b, b0, along) / _area(b, flat) if name != name0 else 0
                if part <= 0.01 or _area(b, flat) > _area(b0, flat) + E or (ior(r) and ior(r0) and ior(r)[1].lstrip("+") != ior(r0)[1].lstrip("+")):
                    continue            # a larger one behind smaller ones is how a lining is meant
                out.append(f"the VENT of {name or 'INERT'} on line {line(r)} is {'hidden' if part > 0.99 else f'{part:.0%} hidden'} by the VENT of {name0 or 'INERT'} on line {line(r0)}: "
                           f"FDS takes the first of two that overlap. If {name or 'INERT'} is meant to be there, write it before line {line(r0)}")
                break

    grids = []                          # FDS moves the faces of an OBST to the nearest cell faces
    for r in f.of("MESH"):
        n = re.search(r"\bIJK\s*=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", r.body, re.I)
        if (m := reals(r.body, "XB", 6)) and n and plain(r) and all(int(n[a + 1]) for a in range(3)):
            grids.append((m, [(m[2 * a + 1] - m[2 * a]) / int(n[a + 1]) for a in range(3)]))

    def solid_at(b: list[float], at: list[float]) -> bool:
        for m, d in grids:
            if all(m[2 * a] <= at[a] <= m[2 * a + 1] for a in range(3)):
                return all(floor((b[2 * a] - m[2 * a]) / d[a] + 0.5 + E) <= floor((at[a] - m[2 * a]) / d[a]) < floor((b[2 * a + 1] - m[2 * a]) / d[a] + 0.5 - E) for a in range(3))
        return False

    if not re.search(r"\bHT3D\s*=\s*\.?T", text, re.I) and not (f.of("TRNX") or f.of("TRNY") or f.of("TRNZ")):
        lost: dict[int, list[str]] = {}
        for r in f.of("DEVC"):
            at = reals(r.body, "XYZ", 3)
            if at and GAS.match((value(r.body, "QUANTITY") or "").strip()) and not re.search(r"\b(?:IOR|DEPTH|INIT_ID|SPATIAL_STATISTIC|MATL_ID)\s*=", r.body, re.I):
                within = lambda b: all(b[2 * k] + E < at[k] < b[2 * k + 1] - E for k in range(3))
                if (o := next((o for o, b in solids if within(b) and solid_at(b, at)), None)) and not any(within(h) for h in holes):
                    lost.setdefault(line(o), []).append(value(r.body, "ID") or f"line {line(r)}")
        out += [f"{', '.join(ids[:5])}{f' and {len(ids) - 5} more' if len(ids) > 5 else ''} measure{'s' if len(ids) == 1 else ''} the gas but lie{'s' if len(ids) == 1 else ''} inside the OBST on line {n}" for n, ids in lost.items()]
    return out[:most] + ([f"and {len(out) - most} more faults of this kind in the layout"] if len(out) > most else [])
