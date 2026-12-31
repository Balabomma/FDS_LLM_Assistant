"""Why did an FDS run fail, slow down or go unstable? Evidence from all of its files.

The run's .out, console, _steps.csv and _hrr.csv are read together with the script. Cells that FDS names
are turned into positions and script lines, error numbers are looked up in the FDS source and in the error
table of the User's Guide. Everything here is read-only.
"""

from __future__ import annotations

import math
import re
from functools import cache
from itertools import combinations
from pathlib import Path
from typing import Any

from . import fire
from .fds_runner import scan
from .geometry import geometry
from .system import paths
from .tools import ToolError

MAX_MESHES = 300
TOLERANCE = 0.001                    # ALIGNMENT_TOLERANCE of &MISC
TAIL = 400_000


# ── meshes, also of different cell sizes ──

def meshes(text: str) -> list[dict]:
    """All meshes in the order FDS numbers them, with cell sizes and MPI process."""
    out = []
    lines = text.replace("\r\n", "\n").split("\n")
    for o in geometry(text)["objects"]:
        if o["kind"] != "MESH":
            continue
        rank = re.search(r"\bMPI_PROCESS\s*=\s*(\d+)", "\n".join(lines[o["line"] - 1:o["end_line"]]), re.I)
        for b in o["boxes"]:
            d = [(b[2 * a + 1] - b[2 * a]) / max(1, o["ijk"][a]) for a in range(3)]
            out.append({"n": len(out) + 1, "id": o["id"], "line": o["line"], "xb": b, "ijk": o["ijk"], "cell": d,
                        "cells": o["ijk"][0] * o["ijk"][1] * o["ijk"][2], "rank": int(rank[1]) if rank else None})
    return out


def _spans(big: dict, small: dict, a: int, lo: float, hi: float) -> bool:
    """Whether each cell of `big` between lo and hi covers whole cells of `small` along axis a (init.f90, ERROR 431)."""
    dx, d, x0, s0 = big["cell"][a], small["cell"][a], big["xb"][2 * a], small["xb"][2 * a]
    first, last = int(round((lo - x0) / dx - 0.499)), int(round((hi - x0) / dx + 0.499))
    for i in range(max(0, first), min(big["ijk"][a], last)):
        mid = x0 + (i + 0.5) * dx
        if not lo < mid < hi:
            continue
        p, q = (int((mid + s * 0.475 * dx - s0) // d) for s in (-1, 1))
        if p < 0 or q >= small["ijk"][a] or abs((q - p + 1) * d - dx) / d > TOLERANCE:
            return False
    return True


def _touch(p: dict, q: dict) -> tuple[str, list[str], list[float]]:
    """How two meshes meet: (apart, overlap or touch; axes out of alignment; cell size ratios across the face)."""
    common = [(max(p["xb"][2 * a], q["xb"][2 * a]), min(p["xb"][2 * a + 1], q["xb"][2 * a + 1])) for a in range(3)]
    tol = [0.01 * min(p["cell"][a], q["cell"][a]) for a in range(3)]
    thick = [hi - lo > t for (lo, hi), t in zip(common, tol)]
    if all(thick):
        return "overlap", [], []
    faces = [a for a in range(3) if abs(common[a][1] - common[a][0]) <= tol[a]]
    if len(faces) != 1 or sum(thick) != 2:
        return "apart", [], []
    across = [a for a in range(3) if a != faces[0]]
    bad = []
    for a in across:
        big, small = (p, q) if p["cell"][a] >= q["cell"][a] * 0.9999 else (q, p)
        if not _spans(big, small, a, *common[a]):
            bad.append("xyz"[a])
    finer = [p["cell"][a] / q["cell"][a] for a in across]
    if not bad and min(finer) < 0.99 and max(finer) > 1.01:
        bad = ["xyz"[a] for a in across]
    return "touch", bad, finer


def _fitting(ms: list[dict], p: dict, q: dict) -> tuple[dict, list[int]] | None:
    """The smallest change of the cell counts of one of two meshes that fits it to all its neighbours."""
    best = None
    for m, o in ((p, q), (q, p)):
        if sum(x["line"] == m["line"] for x in ms) > 1:
            continue                                    # one record makes several meshes
        near = [x for x in ms if x is not m and _touch(m, x)[0] == "touch"]
        length = [m["xb"][2 * a + 1] - m["xb"][2 * a] for a in range(3)]
        face = next(a for a in range(3) if min(abs(m["xb"][2 * a] - o["xb"][2 * a + 1]), abs(m["xb"][2 * a + 1] - o["xb"][2 * a])) <= 0.01 * m["cell"][a]
                    and min(m["xb"][2 * a + 1], o["xb"][2 * a + 1]) - max(m["xb"][2 * a], o["xb"][2 * a]) < 0.01 * m["cell"][a])
        choices = []
        for a in range(3):
            n, cells = m["ijk"][a], {m["ijk"][a]}
            for k in range(1, 9) if a != face else ():
                for size in (k * o["cell"][a], o["cell"][a] / k):
                    if abs(length[a] / size - round(length[a] / size)) < 1e-4 and n / 3 <= length[a] / size <= 3 * n:
                        cells.add(max(1, round(length[a] / size)))
            choices.append(cells)
        for ijk in ([i, j, k] for i in choices[0] for j in choices[1] for k in choices[2]):
            new = m | {"ijk": ijk, "cell": [length[a] / ijk[a] for a in range(3)]}
            cost = sum(abs(math.log(ijk[a] / m["ijk"][a])) for a in range(3)) + 0.5 * sum(_rest(ijk[a]) > 1 for a in (1, 2))
            cost += 0.3 * sum(max(new["cell"][a] / o["cell"][a], o["cell"][a] / new["cell"][a]) > 2.01 for a in range(3) if a != face)     # steps up to 2:1
            if (best is None or cost < best[0]) and all(not _touch(new, x)[1] for x in near):
                best = (cost, m, ijk)
    return best[1:] if best else None


def mesh_report(text: str) -> dict:
    """Certain faults and remarks about the meshes, including those of different resolution side by side."""
    ms = meshes(text)
    faults, notes = [], []
    if not ms:
        return {"meshes": 0, "faults": [], "notes": [], "sizes": []}
    if len(ms) > MAX_MESHES:
        return {"meshes": len(ms), "faults": [], "notes": [f"{len(ms)} meshes: too many to compare here"], "sizes": []}
    stretched = bool(re.search(r"^\s*&TRN[XYZ]\b", text, re.M | re.I))
    label = lambda m: f"mesh {m['n']}" + (f" ({m['id']})" if m["id"] else "")
    size = lambda m: " x ".join(f"{c * 100:.3g}" for c in m["cell"]) + " cm"
    ratios: dict[str, list[str]] = {}
    for p, q in combinations(ms, 2):
        state, bad, finer = _touch(p, q)
        if state == "overlap":
            notes.append(f"{label(q)} overlaps {label(p)}: the meshes do not exchange data inside the shared volume as neighbours do")
        if state != "touch" or stretched:
            continue
        if bad:
            text_ = (f"{label(p)} ({size(p)}) and {label(q)} ({size(q)}) are not aligned in {' and '.join(bad)}: "
                     "touching cells must have the same size or a whole-number ratio, with one mesh finer in both directions (ERROR 431)")
            fix = _fitting(ms, p, q) if len(faults) < 5 else None
            if fix:
                text_ += f". This fits: IJK={','.join(map(str, fix[1]))} for {label(fix[0])}"
            faults.append({"line": fix[0]["line"] if fix else max(p["line"], q["line"]), "text": text_} | ({"ijk": fix[1]} if fix else {}))
        r = max(max(finer), 1 / min(finer))
        if r > 1.01 and not bad:
            ratios.setdefault(f"{r:.3g}:1", []).append(f"{p['n']}-{q['n']}")
    for k, pairs in sorted(ratios.items()):
        notes.append(f"resolution changes {k} between {len(pairs)} pairs of touching meshes ({', '.join(pairs[:6])}{', …' if len(pairs) > 6 else ''}); aligned")
        if float(k.split(":")[0]) > 2.01:
            notes.append(f"a step of {k} is large: a mesh of intermediate size, away from the fire, usually behaves better")
    odd: dict[str, list[str]] = {}
    for m in ms:
        for a in (1, 2):
            if _rest(m["ijk"][a]) > 1:
                odd.setdefault(f"{'IJK'[a]}={m['ijk'][a]}", []).append(str(m["n"]))
    for k, which in odd.items():
        notes.append(f"{k} (mesh {', '.join(which[:8])}{', …' if len(which) > 8 else ''}) is not a product of 2, 3 and 5, so the pressure solver is slower")
    load: dict[int, int] = {}
    if all(m["rank"] is not None for m in ms):
        for m in ms:
            load[m["rank"]] = load.get(m["rank"], 0) + m["cells"]
        mean = sum(load.values()) / len(load)
        top = max(load, key=load.get)
        if load[top] > 1.3 * mean:
            notes.append(f"MPI process {top} has {load[top]:,} cells, {load[top] / mean:.1f} times the mean: the others wait for it")
    sizes = sorted({size(m) for m in ms})
    # the meshes ranked by cell volume: level 1 is the finest, and meshes of one cell size share a level
    volumes = sorted({round(m["cell"][0] * m["cell"][1] * m["cell"][2], 12) for m in ms})
    level = lambda m: 1 + min(range(len(volumes)), key=lambda k: abs(volumes[k] - m["cell"][0] * m["cell"][1] * m["cell"][2]))
    table = [{"n": m["n"], "id": m["id"], "line": m["line"], "xb": m["xb"], "ijk": m["ijk"], "cell_m": m["cell"], "cells": m["cells"], "process": m["rank"], "level": level(m)}
             for m in ms]
    pairs = []
    for p, q in combinations(ms, 2):
        state, bad, finer = _touch(p, q)
        if state == "apart":
            continue
        one = {"meshes": [p["n"], q["n"]], "state": "overlap" if state == "overlap" else "not aligned" if bad else "aligned"}
        if state == "touch":
            a = next(a for a in range(3) if abs(max(p["xb"][2 * a], q["xb"][2 * a]) - min(p["xb"][2 * a + 1], q["xb"][2 * a + 1])) <= 0.01 * min(p["cell"][a], q["cell"][a]))
            r = max(max(finer), 1 / min(finer))
            one |= {"axis": "xyz"[a], "at_m": min(p["xb"][2 * a + 1], q["xb"][2 * a + 1]), "ratio": round(r, 3),
                    "finer": p["n"] if max(finer) < 0.99 else q["n"] if min(finer) > 1.01 else None}
            if stretched:
                one["state"] = "stretched"
        pairs.append(one)
    kind = "one mesh" if len(ms) == 1 else "several meshes of one cell size" if len(volumes) == 1 else f"hybrid: {len(volumes)} cell sizes"
    return {"meshes": len(ms), "sizes": sizes[:8], "faults": faults[:20], "notes": notes[:40], "cells_per_process": load,
            "rules": [] if stretched else _rules(text, ms, label, size, load), "kind": kind, "levels": len(volumes), "stretched": stretched,
            "table": table[:200], "pairs": pairs[:400]}


def _rules(text: str, ms: list[dict], label, size, load: dict[int, int]) -> list[dict]:
    """Where the meshes leave the rules of thumb of the User's Guide for multiple meshes (sections Multiple Meshes and Mesh Alignment)."""
    out: list[dict] = []
    volume = lambda m: m["cell"][0] * m["cell"][1] * m["cell"][2]
    late, inside, steep, joins = [], [], [], []
    for p, q in combinations(ms, 2):                 # p is listed before q
        state, bad, finer = _touch(p, q)
        if state == "apart":
            continue
        if volume(p) > 1.01 * volume(q):
            late.append((p, q, state))
        if state == "overlap":
            inside.append((p, q))
        elif not bad:
            r = max(max(finer), 1 / min(finer))
            if r > 4.01:
                steep.append((p, q, r))
            joins.append((p, q))
    if late:
        p, q, state = late[0]
        out.append({"line": q["line"], "text": f"{label(q)} ({size(q)}) is finer than {label(p)} ({size(p)}) but is listed after it"
                    + (f", and so are {len(late) - 1} more pairs" if len(late) > 1 else "") + ": enter the meshes from finest to coarsest"
                    + ("; where two overlap, FDS gives the one listed first precedence, here the coarse one" if any(s == "overlap" for _, _, s in late) else "")
                    + " (User's Guide, Multiple Meshes)"})
    for p, q in inside[:3]:
        out.append({"line": q["line"], "text": f"{label(q)} overlaps {label(p)}: meshes exchange data only at their outer boundaries, so the mesh around does not feel what happens "
                    "in the one inside. Let the coarse meshes end at the faces of the fine mesh instead (User's Guide, Mesh Alignment)"})
    for p, q, r in steep[:3]:
        out.append({"line": max(p["line"], q["line"]), "text": f"the cell size changes {r:.3g}:1 between {label(p)} and {label(q)}: "
                    "the guide advises against more than 4:1; put a mesh of intermediate size between them"})
    if load and len(load) > 1:
        mean, top = sum(load.values()) / len(load), max(load, key=load.get)
        if load[top] > 1.3 * mean:
            out.append({"line": ms[0]["line"], "text": f"MPI process {top} has {load[top]:,} cells, {load[top] / mean:.1f} times the mean: the other processes wait for it at every time step; "
                        "give each process a comparable number of cells"})
    # a thin obstruction just beside the face where two meshes meet is seen by one of them only
    thin = [(o["line"], b) for o in geometry(text)["objects"] if o["kind"] == "OBST" for b in o["boxes"]][:2000] if joins else []
    for p, q in joins:
        a = next(a for a in range(3) if abs(max(p["xb"][2 * a], q["xb"][2 * a]) - min(p["xb"][2 * a + 1], q["xb"][2 * a + 1])) <= 0.01 * min(p["cell"][a], q["cell"][a]))
        at = min(p["xb"][2 * a + 1], q["xb"][2 * a + 1])
        for line, b in thin:
            off = b[2 * a] - at
            if abs(b[2 * a + 1] - b[2 * a]) > 1e-9 or not 1e-6 < abs(off) < 0.5 * min(p["cell"][a], q["cell"][a]):
                continue
            if all(min(b[2 * c + 1], p["xb"][2 * c + 1], q["xb"][2 * c + 1]) - max(b[2 * c], p["xb"][2 * c], q["xb"][2 * c]) > 1e-9 for c in range(3) if c != a):
                out.append({"line": line, "text": f"this thin obstruction lies {abs(off) * 1000:.3g} mm beside {'xyz'[a]}={at:g}, where {label(p)} and {label(q)} meet: "
                            f"only one of the two meshes sees it; put it at {'xyz'[a]}={at:g} exactly"})
                break
        if len(out) >= 12:
            break
    return out[:12]


def _rest(n: int) -> int:
    for f in (2, 3, 5):
        while n % f == 0 and n > 1:
            n //= f
    return n


# ── errors in the FDS source and the guide ──

@cache
def _source(folder: Path) -> dict[str, list[str]]:
    return {f.name: f.read_text(encoding="utf-8", errors="replace").splitlines() for f in sorted((folder / "Source").glob("*.f90"))}


def lookup(number: str, folder: Path, message: str = "") -> dict:
    """Where FDS raises an error, the test before it, and the guide's line about it."""
    out: dict[str, Any] = {"number": int(number), "source": []}
    for name, lines in _source(folder).items():
        for i, ln in enumerate(lines):
            if f"ERROR({number})" in ln:
                start = next((k for k in range(i, max(-1, i - 9), -1) if re.match(r"\s*(ELSE ?)?IF\b.*(THEN|&)\s*$", lines[k])), max(0, i - 3))
                out["source"].append({"at": f"{name}:{i + 1}", "code": "\n".join(x.rstrip()[:170] for x in lines[start:i + 1])})
    guide = folder / "Manuals" / "FDS_User_Guide" / "FDS_User_Guide.tex"
    if guide.is_file() and (m := re.search(rf"^{number}\s*\\>\s*\\ct\{{(.+?)\}}\s*\\>\s*\w+~\\ref\{{([^}}]+)\}}", _text_of(guide), re.M)):
        out["guide"] = m[1].replace("\\", "")
        title = re.search(rf"\\(?:sub)*(?:section|chapter)\{{([^\n]*)\}}[^\n]*\n?\s*\\label\{{{re.escape(m[2])}\}}", _text_of(guide))
        out["section"] = re.sub(r"\\ct\{([^}]*)\}|[\\{}]", lambda x: x[1] or "", title[1]) if title else ""
    # some numbers are used in many places: first the one whose words are in the message
    words = set(re.findall(r"[A-Za-z]{3,}", message))
    out["source"] = sorted(out["source"], key=lambda s: -len(words & set(re.findall(r"[A-Za-z]{3,}", s["code"].rsplit("\n", 1)[-1]))))[:3]
    return out


@cache
def _text_of(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


# ── one run ──

def find_run(path: str | Path) -> dict[str, Path]:
    """The files of a run, from its folder, .smv, .out or .fds file."""
    p = Path(path)
    if not p.exists():
        raise ToolError(f"{p} does not exist")
    folder = p if p.is_dir() else p.parent
    outs = [p.with_suffix(".out")] if p.is_file() else []
    outs = [f for f in outs if f.is_file()] or sorted(folder.glob("*.out"), key=lambda f: f.stat().st_mtime, reverse=True)
    stem = outs[0].stem if outs else p.stem if p.is_file() else next((f.stem for f in sorted(folder.glob("*.fds"), key=lambda f: f.stat().st_mtime, reverse=True)), "")
    if not stem:
        raise ToolError(f"no .out or .fds file in {folder}")
    files = {"out": outs[0]} if outs else {}
    for key, name in (("fds", f"{stem}.fds"), ("smv", f"{stem}.smv"), ("steps", f"{stem}_steps.csv"), ("hrr", f"{stem}_hrr.csv"), ("cpu", f"{stem}_cpu.csv")):
        if (folder / name).is_file():
            files[key] = folder / name
    if "fds" not in files and (all_fds := [f for f in folder.glob("*.fds") if re.search(rf"\bCHID\s*=\s*'{re.escape(stem)}'", f.read_text(encoding='utf-8', errors='replace')[:20_000])]):
        files["fds"] = all_fds[0]
    if "fds" not in files and (folder.parent / f"{stem}.fds").is_file():      # results moved into a folder of their own
        files["fds"] = folder.parent / f"{stem}.fds"
    logs = [f for f in folder.iterdir() if f.is_file() and f.suffix in (".err", ".log", ".runlog", ".txt") and not f.name.endswith("_git.txt")
            and (f.name.startswith(stem) or f.name in ("console.txt",) or stem in f.name)]
    for i, f in enumerate(sorted(logs, key=lambda f: f.stat().st_mtime, reverse=True)[:4]):
        files[f"log{i + 1}"] = f
    return files


def _tail(path: Path, size: int = TAIL) -> str:
    with path.open("rb") as fh:
        utf16 = fh.read(2) == b"\xff\xfe"           # logs written by PowerShell's > and Tee-Object
        start = max(0, path.stat().st_size - size)
        fh.seek(start - start % 2)
        text = fh.read().decode("utf-16-le" if utf16 else "utf-8", errors="replace")
        return text.replace("\r\n", "\n").replace("\ufeff", "")


CRASHES = [
    (r"c0000135|-1073741515", "a DLL was not found: the FDS environment (fdsinit.bat, I_MPI_ROOT) was not set before FDS was started"),
    (r"error while loading shared libraries|Library not loaded", "a library was not found: the FDS environment (FDS6VARS.sh) was not set before FDS was started"),
    (r"forrtl: severe \(157\)|access violation|SIGSEGV|segmentation fault", "FDS crashed with a memory access violation: a fault inside the program, not a lack of memory. It is often set off by a combination of features; remove optional ones one at a time in a short run to find it"),
    (r"forrtl: severe \(67\)", "a file, usually .restart, does not fit this input: the meshes, surfaces or species were changed after it was written"),
    (r"forrtl: severe \(24\)|end-of-file", "a file ended too early, for example a .restart file that was being written when the run stopped"),
    (r"forrtl: severe \(3[89]\)|No space left|disk (is )?full", "writing a file failed: check the free disk space"),
    (r"forrtl: severe \(41\)|insufficient virtual memory|Memory allocation failed", "not enough memory: use fewer cells or spread the meshes over more memory"),
    (r"forrtl: severe \((\d+)\)", "the Fortran run-time system stopped FDS"),
    (r"HYD_sock_write|Downstream|window-?CLOSE|control-?[cC] event", "the MPI launcher lost its processes, for example because the window was closed or the computer slept; the input is not the cause"),
    (r"BAD TERMINATION|EXIT STATUS:? ?(-?\d+)", "one MPI process ended abnormally and took the others with it"),
]


def _numbers(pattern: str, text: str) -> list[float]:
    return [float(x) for x in re.findall(pattern, text)]


def report(path: str | Path, source_dir: Path | None = None) -> dict:
    """Everything the files say about how a run went.

    Returns:
        `state`, `facts` (each with the file it comes from), `findings` (certain or likely causes, most
        important first), `records` (script lines concerned) and `search` (words to look up in the manuals).
    """
    files = find_run(path)
    script = files["fds"].read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n") if "fds" in files else ""
    out = _tail(files["out"]) if "out" in files else ""
    logs = {k: _tail(f, 60_000) for k, f in files.items() if k.startswith("log")}
    # a log from before a restart says nothing about how the run is now
    newest = files["out"].stat().st_mtime if "out" in files else 0
    logs = {k: t for k, t in logs.items() if files[k].stat().st_mtime > newest - 3600}
    everything = "\n".join([*logs.values(), out])
    facts: list[str] = []
    fixes: list[str] = []               # changed records worked out here
    findings: list[dict] = []
    records: dict[int, str] = {}
    search: list[str] = []
    say = lambda text, file: facts.append(f"{text} [{files[file].name}]")
    find = lambda text, sure=True: findings.append({"text": text, "certain": sure})
    name = files.get("out", files.get("fds")).name if files else ""

    # the script, as FDS would see it
    ms, geo = [], None
    if script:
        try:
            geo, ms = geometry(script), meshes(script)
            check = mesh_report(script)
            facts.append(f"{check['meshes']} mesh(es), {geo['cells']:,} cells, cell sizes {'; '.join(check['sizes'])} [{files['fds'].name}]")
            for f in check["faults"]:
                find(f"line {f['line']}: {f['text']}")
                part = "\n".join(script.split("\n")[f["line"] - 1:])
                if "ijk" in f and (r := next(iter(scan(part)), None)):
                    new = re.sub(r"\bIJK\s*=\s*\d+\s*,\s*\d+\s*,\s*\d+", "IJK=" + ",".join(map(str, f["ijk"])), part[r.start:r.end + 1], flags=re.I)
                    fixes += [new] if new != part[r.start:r.end + 1] and new not in fixes else []
            for p in geo["problems"][:6]:
                find(f"line {p['line']}: {p['text']}")
            facts += [f"{n} [{files['fds'].name}]" for n in check["notes"][:6]]
        except ToolError as e:
            find(f"the script cannot be read: {e}")
    lines = script.split("\n")
    if not script:
        facts.append("the script (.fds) is not beside the results, so the meshes and records cannot be checked")
    elif "out" in files and files["fds"].parent != files["out"].parent:
        facts.append(f"the script comes from the folder above; it may have been changed since this run [{files['fds'].name}]")
    elif "out" in files and files["fds"].stat().st_mtime > files["out"].stat().st_mtime + 60:
        facts.append(f"the script was changed after the last output, so it may differ from what was run [{files['fds'].name}]")

    def show(n: int) -> None:
        if 0 < n <= len(lines) and len(records) < 10:
            e = n
            while e < len(lines) and e < n + 10 and "/" not in re.sub(r"'[^']*'", "", lines[e - 1]):
                e += 1
            records[n] = " ".join(x.strip() for x in lines[n - 1:e])[:400]

    for f in findings:
        if m := re.match(r"line (\d+)", f["text"]):
            show(int(m[1]))

    # how it ended
    stops = re.findall(r"STOP: ?([^\n(]*)", everything)
    errors = list(dict.fromkeys(re.findall(r"ERROR(?:\(\d+\))?:[^\n]*", everything)))
    times = _numbers(r"(?:Total|Simulation) Time:\s*([-+.\dEe]+)\s*s", out) or _numbers(r"Simulation Time:\s*([-+.\dEe]+)\s*s", everything)
    end = _wanted_end(script)
    if any("success" in s for s in stops):
        state = "completed"
    elif any("stopped by user" in s for s in stops):
        state = "stopped by the user"
    elif any("Set-up only" in s for s in stops):
        state = "set-up check only"
    elif errors:
        state = "stopped with an error"
    else:
        import time
        age = time.time() - newest if newest else 0
        state = "not run yet" if not newest and not logs else "running" if newest and age < 1800 else "ended without a message"
    if times:
        say(f"last simulated time {times[-1]:g} s" + (f" of {end:g} s" if end is not None else ""), "out" if "out" in files else next(iter(logs), "fds"))
    alike: dict[str, list[str]] = {}
    for w in dict.fromkeys(re.findall(r"WARNING[^\n]*", everything)):
        alike.setdefault(re.sub(r"\d+", "#", w), []).append(w)
    warnings = [w[0] + (f" (and {len(w) - 1} like it)" if len(w) > 1 else "") for w in alike.values()][:5]
    facts += [f"{w.strip()[:220]} [{name}]" for w in warnings]
    for e in errors[:5]:
        find(f"FDS says: {re.sub(r' *[(]CHID:[^)]*[)]', '', e).strip()[:300]}")
        for n in re.findall(r"line(?: number)? (\d+)", e):
            show(int(n))
        for what, ident in re.findall(r"\b(SURF|SURF_ID|OBST|VENT|MATL|DEVC|CTRL|RAMP|SPEC|REAC|PROP|PART|MESH|GEOM|HOLE|INIT)\s+(?:ID\s+)?'?([\w.\- ]+?)'?(?= (?:does|is|has|must|needs|on|cannot|not|requires)\b|\s*$)", e):
            for i, ln in enumerate(lines, 1):
                if re.search(rf"['\"]{re.escape(ident.strip())}['\"]", ln):
                    show(i)
    # ERROR(101) names only the group: the parameters on it that newer releases no longer read are the likely cause
    for group in dict.fromkeys(re.findall(r"ERROR\(101\): Problem with (\w+) (?:line|number)", "\n".join(errors))):
        try:
            from . import versions
            for f in [f for f in versions.check(script, versions.table()["versions"][-1]) if f["group"] == group.upper() and f["name"]][:4]:
                find(f["text"] + ": remove it or use its replacement", sure=False)
                show(f["line"])
        except (ToolError, ValueError, KeyError, OSError):
            pass
    numbers = list(dict.fromkeys(re.findall(r"ERROR\((\d+)\)", "\n".join(errors))))
    looked = [lookup(n, source_dir, next(e for e in errors if f"({n})" in e)) for n in numbers[:3]] if source_dir else []
    search += [x.get("section", "") for x in looked] + [e[:120] for e in errors[:2]]
    if not (state in ("completed", "stopped by the user", "set-up check only", "running", "not run yet")):
        for pattern, meaning in CRASHES:
            if m := re.search(pattern, "\n".join(logs.values()) or out, re.I):
                line = next((ln.strip() for ln in everything.split("\n") if m[0] in ln), m[0])[:200]
                find(f"{meaning} (\"{line}\")", sure=False)
                break
        if state == "ended without a message" and "out" in files:
            find(f"the .out file has no STOP line and has not changed for {_ago(age)}: FDS crashed, was killed or hangs", sure=False)
        if re.search(r"SIMULATION_MODE\s*=\s*'SVLES'", script, re.I) and re.search(r"LEVEL_SET_MODE", script, re.I) and re.search(r"^\s*&GEOM\b", script, re.M | re.I) and len(times) <= 3:
            find("SIMULATION_MODE='SVLES' together with GEOM terrain and a level set crashed FDS 6.11.0 at the second time step in local tests; remove SIMULATION_MODE", sure=False)

    # numerical trouble: the time step and where the worst cell is
    if "steps" in files:
        steps = _steps(files["steps"])
        if steps:
            t, dt = [s[0] for s in steps], [s[1] for s in steps]
            top = max(dt)
            say(f"time step: first {dt[0]:.3g} s, largest {top:.3g} s, last {dt[-1]:.3g} s at t={t[-1]:g} s, after {len(dt)} recorded steps", "steps")
            if dt[-1] < 0.05 * top and len(dt) > 5:
                late = next((a for a, b in zip(t, dt) if a > t[dt.index(top)] and b < 0.2 * top), t[-1])
                find(f"the time step fell from {top:.3g} to {dt[-1]:.3g} s, starting near t={late:g} s: the flow speed or the cell-to-cell change became extreme somewhere", sure=False)
    unstable = "374" in numbers or any("time step fell" in f["text"] for f in findings) or any("Unrealizable" in e for e in errors)
    blocks = re.split(r"\n\s*Time Step\s+\d+", out)
    if len(blocks) > 1:
        last = blocks[-1]
        for quantity, unit in (("Maximum Velocity Error", "m/s"), ("Maximum CFL Number", ""), ("Maximum VN Number", ""), ("Maximum Pressure Error", "")):
            if m := re.search(rf"{quantity}\s*:\s*([-+.\dEe]+) on Mesh\s+(\d+) at \((\d+),(\d+),(\d+)\)", last):
                n, ijk = int(m[2]), [int(x) for x in m.groups()[2:]]
                where = _where(ms, n, ijk)
                say(f"{quantity.lower()} {float(m[1]):.3g} {unit}".rstrip() + f" on mesh {n} at cell {tuple(ijk)}" + (f", {where['text']}" if where else ""), "out")
                if unstable and where and quantity != "Maximum Pressure Error":
                    near = _near(geo, where["xyz"], ms[n - 1]["cell"])
                    for o in near[:3]:
                        show(o["line"])
                    if where["interface"] and quantity == "Maximum Velocity Error":
                        find(f"the largest velocity error lies at the boundary of mesh {n} with another mesh ({where['text']}): the pressure solver does not match the flow there. "
                             "Move that mesh boundary away from the fire or plume, or see PRES SOLVER and VELOCITY_TOLERANCE", sure=False)
                    elif near:
                        find(f"the {quantity.lower()} lies next to {', '.join(o['kind'] + ' ' + (o['id'] or 'on line ' + str(o['line'])) for o in near[:3])} ({where['text']})", sure=False)
        iterations = [int(x) for x in re.findall(r"Pressure Iterations:\s*(\d+)", out)]
        if iterations:
            cap = re.search(r"\bMAX_PRESSURE_ITERATIONS\s*=\s*(\d+)", script, re.I)
            limit = int(cap[1]) if cap else 10
            hit = sum(i >= limit for i in iterations)
            say(f"pressure iterations reached the limit of {limit} in {hit} of the last {len(iterations)} recorded steps", "out")
            if hit > 0.5 * len(iterations) and unstable:
                find("the pressure solver used all its iterations in most steps, so the velocity at mesh boundaries was not matched", sure=False)
        dvg = [abs(x) for x in _numbers(r"M(?:ax|in) divergence:\s*([-+.\dEe]+)", last)]
        if dvg and unstable:
            say(f"largest divergence in the last step {max(dvg):.3g} 1/s", "out")
    if unstable:
        search += ["numerical instability", "velocity error at mesh interfaces pressure solver tolerance"]
    if "hrr" in files and (h := _hrr(files["hrr"])):
        say(f"HRR: peak {h['peak']:.4g} kW at {h['at']:g} s, last value {h['last']:.4g} kW at {h['end']:g} s", "hrr")
    facts += fire.in_words(script) if script else []
    return {"run": str(files.get("out", files.get("fds")).with_suffix("")), "state": state, "script": script, "files": [f.name for f in files.values()],
            "facts": facts[:25], "findings": findings[:12], "records": [{"line": n, "text": t} for n, t in sorted(records.items())],
            "stepped": bool(times), "errors": looked, "fixes": fixes, "search": [s for s in dict.fromkeys(search) if s][:4]}


def _ago(s: float) -> str:
    return f"{s / 86400:.0f} days" if s > 172800 else f"{s / 3600:.1f} h"


def _wanted_end(script: str) -> float | None:
    m = re.search(r"^\s*&TIME\b[^/]*?\bT_END\s*=\s*([-+.\dEe]+)", script, re.M | re.I)
    return float(m[1]) if m else None


def _steps(path: Path) -> list[tuple[float, float]]:
    out = []
    for ln in _tail(path, 20_000_000).splitlines()[2:]:
        c = ln.split(",")
        try:
            out.append((float(c[3]), float(c[2])))
        except (IndexError, ValueError):
            continue
    return out


def _hrr(path: Path) -> dict | None:
    rows = []
    for ln in _tail(path, 20_000_000).splitlines():
        c = ln.split(",")
        try:
            rows.append((float(c[0]), float(c[1])))
        except (IndexError, ValueError):
            continue
    if not rows:
        return None
    at, peak = max(rows, key=lambda r: r[1])
    return {"peak": peak, "at": at, "last": rows[-1][1], "end": rows[-1][0]}


def _where(ms: list[dict], n: int, ijk: list[int]) -> dict | None:
    """Position of a cell, and whether it touches a face that this mesh shares with another."""
    if not 0 < n <= len(ms):
        return None
    m = ms[n - 1]
    xyz = [m["xb"][2 * a] + (ijk[a] - 0.5) * m["cell"][a] for a in range(3)]
    shared = []
    for a in range(3):
        for side, close in ((0, ijk[a] <= 1), (1, ijk[a] >= m["ijk"][a])):
            face = m["xb"][2 * a + side]
            if close and any(o is not m and abs(o["xb"][2 * a + 1 - side] - face) < 0.01 * m["cell"][a]
                             and all(o["xb"][2 * b] - 1e-9 <= xyz[b] <= o["xb"][2 * b + 1] + 1e-9 for b in range(3) if b != a) for o in ms):
                shared.append(f"{'xyz'[a]}={face:g}")
    text = f"at x={xyz[0]:.3g}, y={xyz[1]:.3g}, z={xyz[2]:.3g} m" + (f", beside the mesh boundary {' and '.join(shared)}" if shared else "")
    return {"xyz": xyz, "interface": bool(shared), "text": text}


def _near(geo: dict | None, xyz: list[float], cell: list[float]) -> list[dict]:
    """Obstructions and vents within two cells."""
    out = []
    for o in geo["objects"] if geo else []:
        if o["kind"] in ("OBST", "VENT"):
            gap = min((max(max(b[2 * a] - xyz[a], xyz[a] - b[2 * a + 1], 0) / cell[a] for a in range(3)) for b in o["boxes"]), default=99)
            if gap <= 2:
                out.append((gap, o))
    return [o for _, o in sorted(out, key=lambda x: x[0])]


def in_words(r: dict) -> str:
    """The report as Markdown."""
    out = [f"**{Path(r['run']).name}**: {r['state']}. Files read: {', '.join(r['files'])}."]
    if r["findings"]:
        out.append("What the files show:\n" + "\n".join(f"- {f['text']}" + ("" if f["certain"] else " (likely)") for f in r["findings"]))
    if r["facts"]:
        out.append("Facts:\n" + "\n".join(f"- {f}" for f in r["facts"]))
    if r["records"]:
        out.append("Script lines concerned:\n" + "\n".join(f"- line {x['line']}: `{x['text']}`" for x in r["records"]))
    for e in r["errors"]:
        for s in e["source"][:1]:
            out.append(f"FDS raises error {e['number']} in {s['at']}" + (f"; see the User's Guide, \"{e['section']}\"" if e.get("section") else "") + f":\n```\n{s['code']}\n```")
    return "\n\n".join(out)


ASKED = re.compile(r"\b(why|debug|diagnos\w*|fail\w*|crash\w*|unstable|instabilit\w*|went wrong|slow|monitor|watch|check|status|progress|stopp?ed|blew up|error)\b", re.I)
THIS_RUN = re.compile(r"\b(the|my|this|last|that) (last )?(run|simulation|case|calculation)\b", re.I)
WHY = re.compile(r"\b(why|debug|diagnos\w*)\b", re.I)
WENT_WRONG = re.compile(r"\b(fail\w*|crash\w*|unstable|instabilit\w*|stopp?(?:ed)?|slow|wrong|error|debug|diagnos\w*|blew up)\b", re.I)


def request(question: str, agent: Any) -> dict | None:
    """The report on the run that a message asks about: a path in it, else the last run started here or the loaded case."""
    if len(question) > 1500 or re.search(r"^[ \t]*&\w+", question, re.M):
        return None
    folder = agent.cfg.fds_source_dir
    if ASKED.search(question) and (named := paths(question)):
        path = Path(named[0])
        if str(path).startswith(("\\\\", "//")):
            return None
        if path.exists():
            return report(path, folder)
        raise ToolError(f"{path} does not exist")
    if THIS_RUN.search(question) and WHY.search(question) and WENT_WRONG.search(question):
        from .jobs import Jobs
        runs = Jobs(agent.cfg).list()
        if runs and (runs[0]["state"] == "failed" or not agent.analysis.path):
            return report(runs[0]["folder"], folder)
        if agent.analysis.path:
            return report(agent.analysis.path, folder)
    return None


def with_changes(script: str, answer: str) -> tuple[str, list[str]]:
    """The script with the records of an answer in place of those with the same group and ID, and what was replaced."""
    blocks = re.findall(r"```\w*\n(.*?)```", answer, re.S) + re.findall(r"`(&[^`]+/)\s*`", answer)
    done: list[str] = []
    ident = lambda body: (m := re.search(r"\bID\s*=\s*['\"]([^'\"]*)['\"]", body, re.I)) and m[1]
    def same_text(a: str, b: str) -> bool:
        return re.sub(r"[\s,]+", "", a).upper() == re.sub(r"[\s,]+", "", b).upper()

    try:
        for new in (r for b in blocks for r in [(b, x) for x in scan(b)]):
            record, group = new[0][new[1].start:new[1].end + 1], new[1].group.upper()
            old = [r for r in scan(script) if r.group.upper() == group]
            same = [r for r in old if ident(r.body) == ident(new[1].body)] if ident(new[1].body) else old
            if not old and re.search(r"\w\s*=", new[1].body):          # a group that the script lacks, such as REAC
                tail = next((r.start for r in scan(script) if r.group.upper() == "TAIL"), len(script))
                script = script[:tail] + record + "\n" + script[tail:]
                done.append(record)
                continue
            if len(same) != 1 or same_text(script[same[0].start:same[0].end + 1], record):
                continue
            script = script[:same[0].start] + record + script[same[0].end + 1:]
            done.append(record)
    except ToolError:
        return script, []
    return script, done
