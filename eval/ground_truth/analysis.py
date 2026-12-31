"""True values for eval/analysis.jsonl, computed from the raw FDS files at run time.

Nothing here is stored in the repository, so results of private cases stay out of it.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

import pandas as pd

from .raw_fds import Case


def _series(case: Case, a: dict):
    """(times, values, unit) of one column within the period; the hottest column if the name has a *."""
    name, df = a["column"], case.csv(a["file"])
    if "*" in name:
        name = hottest(case, name)
    with (case.dir / f"{case.chid}_{a['file']}.csv").open() as f:
        unit = [u.strip() for u in f.readline().split(",")][[c.strip() for c in df.columns].index(name)]
    df.columns = df.columns.str.strip()
    df = df[(df["Time"] >= a.get("start", 0) - 1e-6) & (df["Time"] <= a.get("end", 1e30) + 1e-6)].reset_index(drop=True)
    return df["Time"], df[name], unit


def hottest(case: Case, pattern: str = "*") -> str:
    df = case.csv("devc").drop(columns="Time")
    # Brackets are part of the names here
    names = [c for c in df.columns if fnmatchcase(c.strip(), pattern.replace("[", "[[]"))]
    return df[names].max().idxmax().strip()


def value(case: Case, a: dict) -> tuple[float, str]:
    """The value and unit that an item such as {"fn": "max", "file": "hrr", "column": "HRR"} asks for."""
    fn = a["fn"]
    if fn in ("max", "time_of_max", "mean", "final", "at", "first"):
        t, v, unit = _series(case, a)
        if fn in ("max", "time_of_max"):
            return (float(v.max()), unit) if fn == "max" else (float(t[v.idxmax()]), "s")
        if fn == "mean":
            return float(Case.stats(t.to_numpy(), v.to_numpy())["mean"]), unit
        if fn == "final":
            return float(v.iloc[-1]), unit
        if fn == "at":
            return float(v[(t - a["time"]).abs().idxmin()]), unit
        return float(t[v >= a["level"]].min()), "s"          # NaN when never reached
    if fn == "face_max":
        return max(float(x.max()) for x in case.face_values(a["quantity"], a["box"], a["face"])[1].values()), "C"
    if fn == "slice_max":
        return max(float(x.max()) for x in case.slice_values(a["quantity"], a["axis"], a["position"])[1].values()), "C"
    if fn == "profile_front":
        for f in sorted(Path(case.dir).glob(f"{case.chid}_prof_*.csv")):
            lines = f.read_text().splitlines()
            if lines[1].split(",")[0].strip() == a["profile"]:
                last = [float(x) for x in lines[-1].split(",")]
                return last[2 + int(last[1])], "C"
    if fn == "cells":
        return case.cells(), "cells"
    if fn == "meshes":
        return len(case.nodes), "meshes"
    if fn == "processes":
        return len(pd.read_csv(case.dir / f"{case.chid}_cpu.csv")), "processes"
    if fn == "last_time":
        return float(case.csv("devc")["Time"].iloc[-1]), "s"
    raise ValueError(f"no ground truth for {a}")
