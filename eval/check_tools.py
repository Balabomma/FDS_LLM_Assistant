"""Compare every numeric analysis tool with values read straight from the FDS files.

python -m eval.check_tools CASE.smv --obstruction ID --box X1 X2 Y1 Y2 Z1 Z2 --face 3 [--slice 0]
"""

from __future__ import annotations

import argparse
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from eval.ground_truth.raw_fds import Case
from fds_agent.config import ROOT, load_config
from fds_agent.tools import Tools

REL_TOL, ABS_TOL = 0.01, 1e-3


@dataclass
class Check:
    what: str
    tool: float | None
    truth: float | None

    @property
    def ok(self) -> bool:
        if self.tool is None or self.truth is None:
            return self.tool is self.truth
        return abs(self.tool - self.truth) <= max(REL_TOL * abs(self.truth), ABS_TOL)


def compare(smv: str, obstruction: str, box: list[float], face: int, slice_id: int = 0,
            quantity: str = "WALL TEMPERATURE") -> list[Check]:
    truth, out = Case(smv), []
    with tempfile.TemporaryDirectory() as tmp:
        cfg_file = ROOT / "config.toml" if (ROOT / "config.toml").is_file() else ROOT / "config.example.toml"
        tools = Tools(load_config(cfg_file).model_copy(update={"plots_dir": Path(tmp)}))

        def run(name, **args):
            r = tools.call(name, args)
            if not r["ok"]:
                raise AssertionError(f"{name}: {r['error']}")
            return r["result"]

        def add(what, result, want):
            out.extend(Check(f"{what} {k}", result[k], float(v)) for k, v in want.items())

        info = run("set_case", path=smv)
        hrr, devc = truth.csv("hrr"), truth.csv("devc")
        add("case", info, {"total_cells": truth.cells(), "meshes": len(truth.nodes), "last_output_s": devc["Time"].iloc[-1]})
        t = hrr["Time"].to_numpy()
        for col in ("HRR", "Q_RADI"):
            add(col, run("hrr_summary", column=col), Case.stats(t, hrr[col].to_numpy()))
        w = (t >= t[-1] / 3) & (t <= t[-1] / 2)
        add("HRR part of run", run("hrr_summary", t_start=t[-1] / 3, t_end=t[-1] / 2),
            Case.stats(t[w], hrr["HRR"].to_numpy()[w]))
        td = devc["Time"].to_numpy()
        for d in devc.columns[1:]:
            v = devc[d].to_numpy()
            res = run("device_stats", device_ids=[d], at_times=[td[-1] / 2])["devices"][0]
            add(d, res, Case.stats(td, v))
            i = min(range(len(td)), key=lambda k: abs(td[k] - td[-1] / 2))
            out.append(Check(f"{d} at mid-run", res["at_times"][0]["value"], v[i]))
            level = (v.min() + v.max()) / 2
            unit = (truth.dir / f"{truth.chid}_devc.csv").open().readline().strip().split(",")[list(devc.columns).index(d)]
            got = run("time_to_threshold", device_id=d, threshold=level, units=unit)
            out.append(Check(f"{d} time to {level:.4g}", got["time_s"], next(a for a, b in zip(td, v) if b >= level)))

        s = next(r for r in run("list_outputs", kind="slices")["rows"] if r[0] == slice_id)
        axis, pos = "xyz".index(s[4][0]), float(s[4][2:])
        times, values = truth.slice_values(s[2], axis, pos)
        got = run("slice_stats", slice_id=slice_id)
        a, b = (c for c in "xyz" if c != "xyz"[axis])
        from fds_agent.tools import fds_extra, fds_utils      # only for which nodes are solid
        data, ca, cb, *_ = fds_extra.slice_frames(fds_utils._resolve_slice(tools._sim(), slice_id), masked=True)
        fluid = [values[round(x, 4), round(y, 4)] for i, x in enumerate(ca.tolist()) for j, y in enumerate(cb.tolist())
                 if np.isfinite(data[0, i, j])]
        peak = max(values, key=lambda c: values[c].max())
        k = int(values[peak].argmax())
        add("slice max", got["max"], {"value": values[peak][k], "time_s": times[k], f"{a}_m": peak[0], f"{b}_m": peak[1]})
        out.append(Check("slice min", got["min"]["value"], float(np.min(fluid))))
        out.append(Check("slice mean", got["mean"], float(np.mean(fluid))))

        times, values = truth.face_values(quantity, box, face)
        got = run("boundary_peak", obstruction_id=obstruction, quantity=quantity, orientation=face)["peak_by_face"][0]
        a, b = (c for c in "xyz" if c != "xyz"[abs(face) - 1])
        peak = max(values, key=lambda c: values[c].max())
        k = int(values[peak].argmax())
        add("boundary", got, {"max": values[peak][k], "time_s": times[k], f"{a}_m": peak[0], f"{b}_m": peak[1]})

        for r in run("device_activations")["devices"]:
            out.append(Check(f"{r['device_id']} first on", r["first_on_s"], truth.first_activation(r["device_id"])))

        for pid, _ in run("list_outputs", kind="profiles")["rows"]:
            f = next(f for f in truth.dir.glob(f"{truth.chid}_prof_*.csv") if f.open().read().splitlines()[1].split(",")[0].strip() == pid)
            row = [float(x) for x in f.read_text().splitlines()[-1].split(",")]
            n = int(row[1])
            got = run("wall_profile", profile_id=pid, times=[row[0]], depths_mm=[0.0, row[1 + n] * 1000])["profile"][0]
            out += [Check(f"{pid} front", got["value"][0], row[2 + n]), Check(f"{pid} back", got["value"][1], row[1 + 2 * n])]

        perf, steps = run("performance"), truth.csv("steps")
        cpu = pd.read_csv(truth.dir / f"{truth.chid}_cpu.csv")
        cpu.columns = cpu.columns.str.strip()
        wall = pd.to_datetime(steps["Wall Time"].str.strip())
        busy = cpu["Total T_USED (s)"] - cpu["COMM"]
        add("performance", perf, {
            "wall_s_per_simulated_s": (wall.iloc[-1] - wall.iloc[0]).total_seconds()
            / (steps["Simulation Time"].iloc[-1] - steps["Simulation Time"].iloc[0]),
            "mpi_processes": len(cpu), "load_imbalance_max_over_mean": busy.max() / busy.mean(),
            "communication_share": cpu["COMM"].sum() / cpu["Total T_USED (s)"].sum()})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("smv")
    ap.add_argument("--obstruction", required=True)
    ap.add_argument("--box", type=float, nargs=6, required=True)
    ap.add_argument("--face", type=int, required=True)
    ap.add_argument("--slice", type=int, default=0)
    a = ap.parse_args()
    checks = compare(a.smv, a.obstruction, a.box, a.face, a.slice)
    for c in checks:
        if not c.ok:
            print(f"DIFFERS  {c.what}: tool {c.tool}, truth {c.truth}")
    print(f"{sum(c.ok for c in checks)}/{len(checks)} values within {REL_TOL:.0%}")
    return int(not all(c.ok for c in checks))


if __name__ == "__main__":
    raise SystemExit(main())
