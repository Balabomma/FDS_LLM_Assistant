"""Checks of an input file for the model workspace: what the assistant's own rules find, each with its line.

No language model and no FDS run are involved, so the answer comes at once and can follow every change on the page.
"""
from __future__ import annotations

import re

from . import boundary, diagnose, fire, layers, layout, versions
from .fds_runner import mesh_copies, reals, scan
from .geometry import _real, _text, fields, geometry
from .tools import ToolError

_LINE = re.compile(r"\bline (\d+)\b")
_MARK = "**check:** "
MOST = 60


def _line(text: str) -> int:
    """The line that a finding names, 0 if it names none."""
    m = _LINE.search(text)
    return int(m[1]) if m else 0


def _quoted(script: str, sentence: str) -> int:
    """The first line of the script that holds an ID quoted in the sentence."""
    lines = script.split("\n")
    for name in re.findall(r"'([^']{2,})'", sentence):
        for n, ln in enumerate(lines, 1):
            if f"'{name}'" in ln and ln.lstrip().startswith("&"):
                return n
    return 0


def checks(script: str, version: str) -> list[dict]:
    """Findings as {severity, text, line, source}; errors are what FDS will refuse, warnings what it accepts but hardly means."""
    out: list[dict] = []
    seen: set[tuple[int, str]] = set()

    def add(severity: str, text: str, line: int, source: str) -> None:
        text = re.sub(r"\*\*", "", text).strip()
        if text and (line, text) not in seen:
            seen.add((line, text))
            out.append({"severity": severity, "text": text, "line": line, "source": source})

    def each(source: str, work) -> None:
        # one set of rules that cannot read the file must not hide what the others find
        try:
            work()
        except (ToolError, ValueError, KeyError, IndexError, ZeroDivisionError):
            pass

    def mesh() -> None:
        r = diagnose.mesh_report(script)
        for f in r["faults"]:
            add("error", f["text"], f.get("line", 0), "mesh")
        for f in r.get("rules", []):
            add("warning", f["text"][0].upper() + f["text"][1:], f["line"], "mesh")

    each("mesh", mesh)

    def devices() -> None:
        # the name of a device heads a column of the CSV file, so FDS stops at a comma or a plus sign in it
        for r in scan(script):
            if r.group.upper() == "DEVC" and (name := _text(fields(r.body), "ID")) and (bad := [c for c in ",+" if c in name]):
                add("error", f"The device name '{name}' contains {' and '.join('a comma' if c == ',' else 'a plus sign' for c in bad)}: FDS stops with ERROR(899); "
                             "the name heads a column of the device file. Rename it", script.count("\n", 0, r.start) + 1, "names")

    each("devices", devices)
    each("names", lambda: [add("error", f["text"], f["line"], "names") for f in versions.check(script, version)])
    def drawn() -> None:
        scene = geometry(script)
        for p in scene["problems"]:
            add("warning", p["text"], p.get("line", 0), "geometry")
        for note in scene["notes"]:             # only what names a line is about one record
            if m := re.match(r"line (\d+): (.+)", note, re.S):
                add("warning", m[2], int(m[1]), "geometry")

    each("geometry", drawn)
    each("layout", lambda: [add("error" if "FDS stops" in t else "warning", t, _line(t), "layout") for t in layout.faults(script, most=20)])
    each("fire", lambda: [add("warning", t[len(_MARK):], _line(t) or _quoted(script, t), "fire") for t in fire.in_words(script) if t.startswith(_MARK)])
    each("boundary", lambda: [add(f["severity"], f["text"], f["line"], "boundary") for f in boundary.findings(script)])
    def solid() -> None:
        # what the layers of a surface mean for FDS, where a reader of the file would expect something else
        for s in layers.report(script)["surfaces"]:
            for n in s["notes"]:
                if "uses this surface" not in n:
                    add("warning", f"SURF {s['id']}: {n}", s["line"], "layers")

    each("layers", solid)
    # a surface that no &SURF defines is told once, as what FDS makes of it
    stops = {f["line"] for f in out if f["source"] == "boundary" and "no &SURF defines" in f["text"]}
    out = [f for f in out if not (f["source"] == "geometry" and f["line"] in stops and "has no &SURF record" in f["text"])]
    out.sort(key=lambda f: (f["severity"] != "error", f["line"]))
    return out[:MOST]


def plan(script: str, jobs) -> dict:
    """What a run of this input needs and what the computer has free: meshes, MPI processes, cores, and the boundaries."""
    import psutil

    from .jobs import MAX_PROCESSES
    records = scan(script)
    meshes = []
    for n, (r, copies) in enumerate(zip((r for r in records if r.group.upper() == "MESH"), mesh_copies(records)), 1):
        got = fields(r.body)
        ijk, rank = reals(r.body, "IJK", 3), int(_real(got, "MPI_PROCESS", -1))
        meshes.append({"id": _text(got, "ID") or f"mesh {n}", "cells": int(ijk[0] * ijk[1] * ijk[2]) * copies if ijk else 0, "copies": copies,
                       "process": rank if rank >= 0 else None, "line": script.count("\n", 0, r.start) + 1, "mult": "MULT_ID" in got})
    cores = psutil.cpu_count(logical=False) or 1
    busy = sum(1 for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower().startswith("fds"))
    here = [{"chid": j["chid"], "processes": j["processes"], "time_s": j["time_s"], "t_end": j["t_end"]} for j in jobs.list() if j["state"] == "running"]
    free = max(0, cores - busy)
    count = sum(m["copies"] for m in meshes)
    if any(m["mult"] for m in meshes):
        # FDS gives every mesh its own process, or all of them to one: copies made by MULT cannot be numbered one by one (ERROR 115)
        each = 1 < count <= MAX_PROCESSES and all(m["process"] is None for m in meshes)
        choices = [1, count] if each else [1]
        proposed = count if each and count <= free else 1
    else:
        choices = list(range(1, max(1, min(len(meshes), MAX_PROCESSES)) + 1))
        proposed = max(1, min(choices[-1], free))
    out = {"meshes": meshes, "mesh_count": count, "cells": sum(m["cells"] for m in meshes), "cores": cores, "fds_running": busy, "runs_here": here, "free_cores": free,
           "most_processes": choices[-1], "choices": choices, "proposed": proposed, "assigned": all(m["process"] is not None for m in meshes) and bool(meshes)}
    try:
        out["boundaries"] = boundary.report(script)
    except (ToolError, ValueError, ZeroDivisionError):
        out["boundaries"] = {"sides": [], "findings": [], "not_evaluated": "The boundaries could not be read."}
    return out
