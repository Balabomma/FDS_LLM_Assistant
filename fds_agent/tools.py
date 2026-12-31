"""Analysis tools over the webapp's loaded case. Every result is a small JSON object.

The model never sees arrays: each tool returns extremes, means and values at requested times.
"""

from __future__ import annotations

import base64
import inspect
import json
import math
import os
import re
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Any, Callable, get_type_hints

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

import fdsreader.settings as _fds_settings

# As app.py does: without this fdsreader writes CHID.pickle into every case folder it opens.
_fds_settings.ENABLE_CACHING = os.environ.get("FDSVIEWER_CACHE", "0") == "1"

import fds_extra  # noqa: E402
import fds_utils  # noqa: E402

from .config import Config  # noqa: E402

RUNNING_IF_WRITTEN_WITHIN_S = 900
MAX_AT_TIMES = 5
MAX_FULL_DEVICES = 6       # more are returned as a table


class Direction(str, Enum):
    above = "above"
    below = "below"


class OutputKind(str, Enum):
    devices = "devices"
    slices = "slices"
    boundaries = "boundaries"
    profiles = "profiles"
    hrr_columns = "hrr_columns"


class PlotKind(str, Enum):
    hrr = "hrr"
    devices = "devices"
    slice = "slice"
    boundary = "boundary"
    cpu = "cpu"
    steps = "steps"


class ToolError(ValueError):
    """A request the case cannot answer; the message goes to the model."""


def num(v: Any) -> Any:
    """Six significant digits; NaN and infinity become None."""
    v = float(v)
    return float(f"{v:.6g}") if math.isfinite(v) else None


def shrink(payload: dict, limit: int) -> dict:
    """Drop entries from the longest list in `result` until the JSON fits, and say so."""
    def size():
        return len(json.dumps(payload, ensure_ascii=False).encode())

    def lists(node, name="result"):
        if isinstance(node, dict):
            for k, v in node.items():
                yield from lists(v, k)
        elif isinstance(node, list):
            yield name, node
            for v in node:
                yield from lists(v, name)

    cut: dict[int, tuple[str, int, list]] = {}
    while size() > limit:
        name, longest = max(lists(payload["result"]), key=lambda x: len(x[1]), default=("", []))
        if len(longest) < 2:
            texts = [(node, k) for node in [payload["result"], *[x for _, v in lists(payload["result"]) for x in v]] if isinstance(node, dict) for k, v in node.items() if isinstance(v, str)]
            node, k = max(texts, key=lambda x: len(x[0][x[1]]), default=(None, ""))
            if node is not None and len(node[k]) > 400:         # one long text: its start is worth more than nothing
                node[k] = node[k][:max(300, len(node[k]) * 3 // 4)] + " ..."
                if not any("shortened" in w for w in payload["warnings"]):
                    payload["warnings"] = [*payload["warnings"], "[truncated] a long text was shortened"]
                continue
            payload["result"] = None
            payload["ok"] = False
            payload["error"] = "[truncated] the result is too large: ask for fewer items"
            break
        cut.setdefault(id(longest), (name, len(longest), longest))
        del longest[-max(1, len(longest) // 8):]
        payload["warnings"] = [w for w in payload["warnings"] if not w.startswith("[truncated]")] + [
            f"[truncated] {n}: first {len(x)} of {total} shown" for n, total, x in cut.values()]
    return payload


def check_times(asked: list[float], t: np.ndarray) -> None:
    """Refuse times outside the data instead of answering with its first or last sample."""
    slack = float(np.diff(t).max()) / 2 if len(t) > 1 else 0.0
    for x in asked:
        if not t[0] - slack <= x <= t[-1] + slack:
            raise ToolError(f"{x:g} s is outside the data, which covers {t[0]:g} to {t[-1]:g} s")


def series_stats(t: np.ndarray, v: np.ndarray, t_start: float | None, t_end: float | None,
                 at_times: list[float] | None = None) -> dict:
    """Extremes, time-weighted mean, last value and nearest samples of one time series."""
    mask = fds_utils._time_mask(t, [t_start, t_end])
    ts, vs = t[mask], v[mask]
    good = np.isfinite(vs)
    ts, vs = ts[good], vs[good]
    if not len(ts):
        raise ToolError("no valid samples in this time range")
    mean = np.trapezoid(vs, ts) / (ts[-1] - ts[0]) if len(ts) > 1 and ts[-1] > ts[0] else vs.mean()
    out = {"min": num(vs.min()), "max": num(vs.max()), "time_of_max_s": num(ts[vs.argmax()]),
           "mean": num(mean), "final": num(vs[-1]), "from_s": num(ts[0]), "to_s": num(ts[-1])}
    if at_times:
        check_times(at_times, ts)
        near = [int(np.abs(ts - x).argmin()) for x in at_times[:MAX_AT_TIMES]]
        out["at_times"] = [{"asked_s": num(x), "sample_s": num(ts[i]), "value": num(vs[i])}
                           for x, i in zip(at_times, near)]
    return out


def same_unit(a: str, b: str) -> bool:
    def norm(u):
        return re.sub(r"[\s^°]|deg", "", u).replace("²", "2").replace("³", "3").lower()
    return norm(a) == norm(b)


def check_local_path(path: str) -> Path:
    """Reject network paths and links; the case must be a plain local path."""
    raw = fds_utils.normalise_case_path(path)
    if raw.startswith(("\\\\", "//")):
        raise ToolError("network (UNC) paths are not allowed")
    p = Path(os.path.abspath(raw))
    for q in (p, *p.parents):
        if q.is_symlink() or q.is_junction():
            raise ToolError(f"links are not allowed: {q}")
    return p


class Toolset:
    """Checked calls to the methods listed in NAMES.

    Args:
        cfg: Settings.
        lock: Held while a tool runs.
    """

    NAMES: tuple[str, ...] = ()
    max_bytes: int | None = None        # of a result; None takes tool_output_max_bytes

    def __init__(self, cfg: Config, lock: Any = None):
        self.cfg = cfg
        self.lock = lock or threading.RLock()
        self.calls = 0
        self.models = {n: _argument_model(getattr(self, n)) for n in self.NAMES}

    def schemas(self, names: tuple[str, ...] | None = None) -> list[dict]:
        """Tool definitions in the form Ollama expects."""
        return [{"type": "function", "function": {
            "name": n, "description": inspect.getdoc(getattr(self, n)).split("\n\nArgs:")[0],
            "parameters": _plain_schema(self.models[n])}} for n in names or self.NAMES]

    def context(self) -> dict:
        """Fields every result carries unless the tool sets them."""
        return {}

    def call(self, name: str, args: dict | None = None, call_id: str | None = None) -> dict:
        """Validate the arguments, run one tool and return its JSON-ready result; never raises."""
        self.calls += 1
        call_id = call_id or f"t{self.calls}"
        out: dict[str, Any] = {"ok": False, "tool_call_id": call_id}
        if name not in self.models:
            return out | {"error": f"unknown tool {name}"[:200]}
        try:
            a = self.models[name].model_validate(args or {})
        except ValidationError as e:
            msg = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
            return out | {"error": f"invalid arguments: {msg}"[:600]}
        with self.lock:
            try:
                r = getattr(self, name)(**{k: getattr(a, k) for k in type(a).model_fields})
                out |= {"ok": True, "case_chid": None, "fds_version": None, "quantity": None, "units": None,
                        "result": None, "source_file": None, "warnings": []} | self.context() | r
                return shrink(out, self.max_bytes or self.cfg.tool_output_max_bytes)
            except Exception as e:
                return {"ok": False, "tool_call_id": call_id, "error": f"{type(e).__name__}: {e}"[:600]}


class Tools(Toolset):
    """Analysis tools and the case they work on. The webapp passes its own API lock."""

    NAMES = ("set_case", "case_info", "list_outputs", "hrr_summary", "device_stats", "time_to_threshold",
             "slice_stats", "boundary_peak", "device_activations", "wall_profile", "performance", "make_plot")

    def __init__(self, cfg: Config, lock: Any = None):
        super().__init__(cfg, lock)
        self.path: str | None = None

    def context(self) -> dict:
        sim = self._sim()
        return {"case_chid": sim.chid, "fds_version": sim.fds_version}

    def _sim(self):
        if not self.path:
            raise ToolError("no case is loaded: call set_case first")
        return fds_utils.load_simulation(self.path)

    def _series(self, sim, device_id: str) -> tuple[np.ndarray, np.ndarray, str]:
        fds_utils._require_devc_rows(sim)
        d = fds_utils.get_device(sim, device_id)
        v = np.asarray(d.data, dtype=float)
        t = np.asarray(fds_utils.get_device(sim, "Time").data, dtype=float)
        if v.shape != t.shape:
            raise ToolError(f"{device_id} has no time series")
        return t, v, fds_utils.csv_units(sim, "devc").get(device_id) or d.unit or ""

    def set_case(self, path: str) -> dict:
        """Load an FDS case and describe it.

        Args:
            path: Case folder or CHID.smv file on this computer.
        """
        p = Path(fds_utils.resolve_case_path(str(check_local_path(path))))
        fds_utils.load_simulation(str(p))
        self.path = str(p)
        return self.case_info()

    def case_info(self) -> dict:
        """Status, end time, last output time, mesh size and available outputs of the loaded case."""
        sim = self._sim()
        info = fds_extra.simulation_overview(sim)
        out, inv, warn = info["out"], info["inventory"], []
        stop = out.get("stop_message") or ""
        root = Path(info["root_path"])
        newest = max((f.stat().st_mtime for f in root.glob(f"{sim.chid}*") if f.suffix in (".out", ".csv")), default=0)
        if out.get("completed"):
            status = "completed"
        elif re.search(r"ERROR|instability|improperly", stop, re.I):
            status = "error"
        elif stop:
            status = "stopped"
        elif time.time() - newest < RUNNING_IF_WRITTEN_WITHIN_S:
            status = "running"
            warn.append("figures cover the output read when the case was loaded")
        else:
            status = "stopped"
            warn.append("no STOP line in the .out file: the run was interrupted")
        last, end = fds_extra._last_output_time(sim), info["time_range"][-1] if info["time_range"] else None
        if end is not None and last < 0.99 * end:
            warn.append(f"output ends at {last:g} s, before T_END = {end:g} s")
        if info["load_errors"]:
            warn.append(f"{len(info['load_errors'])} output(s) could not be read")
        return {"quantity": "case description", "warnings": warn,
                "source_file": Path(out.get("path") or info["smv_file"]).name,
                "result": {"title": info["title"][:120], "status": status,
                           "last_error": stop[:300] if status == "error" else None,
                           "t_end_s": num(end) if end is not None else None, "last_output_s": num(last),
                           "meshes": len(info["meshes"]), "total_cells": info["total_cells"],
                           "outputs": {k: {"count": v["count"], "quantities": v["quantities"][:8]}
                                       for k, v in inv.items() if v["count"] and k not in ("cpu", "steps", "hrr columns")}}}

    def list_outputs(self, kind: OutputKind, contains: str = "") -> dict:
        """List the IDs needed by the other tools: devices, slices, boundary obstructions, profiles or HRR columns.

        Args:
            kind: Which output to list.
            contains: Only entries whose ID or quantity contains this text; omit to see all.
        """
        sim = self._sim()
        if kind is OutputKind.devices:
            units = fds_utils.csv_units(sim, "devc")
            rows = [[k, d.quantity_name, units.get(k, "")] for k, d in fds_utils.device_index(sim).items() if k != "Time"]
            head = ["device_id", "quantity", "units"]
        elif kind is OutputKind.slices:
            rows = [[m["index"], m["id"], m["quantity"], m["unit"], f"{m['normal']}={m['position']}"]
                    for m in fds_utils.get_slice_metadata(sim)]
            head = ["slice_id", "name", "quantity", "units", "plane"]
        elif kind is OutputKind.boundaries:
            meta = fds_utils.get_obstruction_metadata(sim)
            quantities = sorted({q for m in meta for q in m["quantities"]})
            rows = [[m["id"], m["orientations"]] for m in meta]
            head = ["obstruction_id", "orientations", "quantities found: " + ", ".join(quantities)]
        elif kind is OutputKind.profiles:
            rows = [[p["id"], num(p["max_depth"] or 0)] for p in fds_extra.profile_list(sim)]
            head = ["profile_id", "max_depth_m"]
        else:
            m = fds_utils.get_hrr_metadata(sim)
            rows, head = [[c, m["units"][c]] for c in m["columns"] if c != "Time"], ["column", "units"]
        found = [r for r in rows if contains.lower() in json.dumps(r).lower()]
        warnings = []
        if rows and not found:
            # An empty list reads as "the case has none"
            found = rows
            warnings = [f"no ID or quantity contains '{contains}': all {len(rows)} entries are listed instead"]
        rows = found
        if kind is OutputKind.devices and rows:
            try:
                fds_utils._require_devc_rows(sim)
            except ValueError as e:         # the devices are in the input, but nothing was recorded for them
                warnings.append(f"{e}. No value of any device is known: say so, and give none")
        return {"quantity": kind.value, "warnings": warnings, "source_file": f"{sim.chid}.smv",
                "result": {"count": len(rows), "columns": head, "rows": rows}}

    def hrr_summary(self, t_start: float | None = None, t_end: float | None = None, column: str = "HRR",
                    at_times: list[float] | None = None) -> dict:
        """Minimum, maximum, time of maximum, time-weighted mean and final value of the heat release rate.

        Args:
            t_start: Start of the period in seconds; omit for the start of the run.
            t_end: End of the period in seconds; omit for the end of the run.
            column: Column of the HRR file, such as HRR or Q_RADI.
            at_times: Up to 5 times in seconds at which to also give the value.
        """
        sim = self._sim()
        hrr = sim.hrr or {}
        if column not in hrr:
            raise ToolError(f"no column {column}; available: {', '.join(k for k in hrr if k != 'Time')}"[:500])
        r = series_stats(np.asarray(hrr["Time"], float), np.asarray(hrr[column], float), t_start, t_end, at_times)
        return {"quantity": column, "units": fds_utils.csv_units(sim, "hrr").get(column, ""), "result": r,
                "source_file": f"{sim.chid}_hrr.csv"}

    def device_stats(self, device_ids: list[str] | None = None, quantity: str | None = None,
                     t_start: float | None = None, t_end: float | None = None,
                     at_times: list[float] | None = None) -> dict:
        """Minimum, maximum, time of maximum, time-weighted mean and final value of devices such as thermocouples.

        Give device_ids or quantity. Results are sorted by maximum, highest first.

        Args:
            device_ids: Device IDs.
            quantity: Use every device measuring this quantity, such as TEMPERATURE.
            t_start: Start of the period in seconds; omit for the start of the run.
            t_end: End of the period in seconds; omit for the end of the run.
            at_times: Up to 5 times in seconds at which to also give the value.
        """
        sim = self._sim()
        if not device_ids and not quantity:
            raise ToolError("give either device_ids or quantity")
        if not device_ids:
            wanted = quantity.upper().replace("_", " ")
            device_ids = [k for k, d in fds_utils.device_index(sim).items()
                          if k != "Time" and d.quantity_name.upper().replace("_", " ") == wanted]
            if not device_ids:
                raise ToolError(f"no device measures {quantity}")
        else:
            quantity = None          # the IDs are more specific
        rows, skipped = [], []
        for i in dict.fromkeys(device_ids):
            try:
                t, v, unit = self._series(sim, i)
            except ToolError:
                if not quantity:
                    raise
                skipped.append(i)
                continue
            rows.append({"device_id": i, "units": unit} | series_stats(t, v, t_start, t_end, at_times))
        rows.sort(key=lambda r: -r["max"])
        units = {r["units"] for r in rows}
        names = {fds_utils.get_device(sim, r["device_id"]).quantity_name for r in rows}
        if len(units) == 1:
            for r in rows:
                del r["units"]
        result: dict[str, Any] = {"count": len(rows)}
        if len(rows) > 1 and len(units) == 1:
            # Stated separately: the end of a long list may be cut
            result |= {"highest_max": {"device_id": rows[0]["device_id"], "value": rows[0]["max"]},
                       "lowest_max": {"device_id": rows[-1]["device_id"], "value": rows[-1]["max"]}}
        if len(rows) > MAX_FULL_DEVICES:
            head = [k for k in rows[0] if k not in ("from_s", "to_s", "at_times")]
            result |= {"from_s": rows[0]["from_s"], "to_s": rows[0]["to_s"], "columns": head,
                       "rows": [[r[k] for k in head] + [x["value"] for x in r.get("at_times", [])] for r in rows]}
            if at_times:
                result["columns"] = head + [f"value at {x['sample_s']:g} s" for x in rows[0]["at_times"]]
        else:
            result["devices"] = rows
        return {"quantity": names.pop() if len(names) == 1 else "mixed",
                "units": units.pop() if len(units) == 1 else "see each device",
                "result": result, "source_file": f"{sim.chid}_devc.csv",
                "warnings": [f"{len(skipped)} device(s) without a time series left out"] if skipped else []}

    def time_to_threshold(self, device_id: str, threshold: float, units: str,
                          direction: Direction = Direction.above) -> dict:
        """First sample at which a device reaches a threshold.

        Args:
            device_id: Device ID.
            threshold: Threshold value.
            units: Units of the threshold; must be those of the device, such as C or kW/m2.
            direction: above for a rise to the threshold, below for a fall to it.
        """
        sim = self._sim()
        t, v, unit = self._series(sim, device_id)
        if not same_unit(units, unit):
            raise ToolError(f"{device_id} is in {unit}, not {units}")
        hit = np.flatnonzero(v >= threshold if direction is Direction.above else v <= threshold)
        i = int(hit[0]) if len(hit) else None
        r = {"device_id": device_id, "threshold": threshold, "direction": direction.value, "reached": i is not None,
             "time_s": num(t[i]) if i is not None else None, "value": num(v[i]) if i is not None else None,
             "previous_sample_s": num(t[i - 1]) if i else None,
             "extreme": num(np.nanmax(v) if direction is Direction.above else np.nanmin(v))}
        warn = ["the threshold was already met at the first sample"] if i == 0 else []
        return {"quantity": fds_utils.get_device(sim, device_id).quantity_name, "units": unit, "result": r,
                "source_file": f"{sim.chid}_devc.csv", "warnings": warn}

    def slice_stats(self, slice_id: int, t_start: float | None = None, t_end: float | None = None) -> dict:
        """Highest and lowest value on a slice, with place and time, and the mean over plane and period.

        Args:
            slice_id: Slice number from list_outputs.
            t_start: Start of the period in seconds; omit for the start of the run.
            t_end: End of the period in seconds; omit for the end of the run.
        """
        sim = self._sim()
        slc = fds_utils._resolve_slice(sim, slice_id)
        data, ca, cb, da, db, cut = fds_extra.slice_frames(slc, masked=True)
        t = np.asarray(slc.times, float)[:len(data)]
        mask = fds_utils._time_mask(t, [t_start, t_end])
        data, t = data[mask], t[mask]
        if not np.isfinite(data).any():
            raise ToolError("the slice has no values outside solids in this period")

        def place(i):
            k, a, b = np.unravel_index(i, data.shape)
            return {"value": num(data[k, a, b]), "time_s": num(t[k]), f"{da}_m": num(ca[a]), f"{db}_m": num(cb[b])}
        meta = fds_utils.get_slice_metadata(sim)[slice_id]
        warn = ["cells inside solids are left out"]
        if cut is not None:
            warn.append(f"3-D slice: only its middle plane at {num(cut)} m was used")
        return {"quantity": meta["quantity"], "units": meta["unit"], "warnings": warn, "source_file": f"{sim.chid}_*.sf",
                "result": {"slice": meta["id"], "plane": f"{meta['normal']}={meta['position']}",
                           "max": place(np.nanargmax(data)), "min": place(np.nanargmin(data)),
                           "mean": num(np.nanmean(data)), "frames": len(t), "from_s": num(t[0]), "to_s": num(t[-1])}}

    def boundary_peak(self, obstruction_id: str, quantity: str, orientation: int | None = None,
                      t_start: float | None = None, t_end: float | None = None) -> dict:
        """Highest value of a boundary quantity on an obstruction's faces, with place and time.

        Args:
            obstruction_id: Obstruction ID from list_outputs.
            quantity: Boundary quantity, such as WALL TEMPERATURE.
            orientation: Face normal: 1, 2, 3 for +x, +y, +z and -1, -2, -3 for the opposite faces; omit for all faces.
            t_start: Start of the period in seconds; omit for the start of the run.
            t_end: End of the period in seconds; omit for the end of the run.
        """
        sim = self._sim()
        obst = fds_utils._resolve_obst(sim, obstruction_id)
        q = next((q for q in obst.quantities if q.name.upper() == quantity.upper()), None)
        if q is None:
            raise ToolError(f"no {quantity} here; available: {', '.join(q.name for q in obst.quantities)}")
        faces = sorted({int(o) for o in obst.orientations})
        if orientation is not None:
            if orientation not in faces:
                raise ToolError(f"no face {orientation}; available: {faces}")
            faces = [orientation]
        rows, empty = [], []
        for f in faces:
            data = np.asarray(fds_utils._get_bndf_arr(obst, q.name, f), float)
            t = np.asarray(obst.times, float)[:len(data)]
            mask = fds_utils._time_mask(t, [t_start, t_end])
            data, t = data[mask], t[mask]
            if not np.isfinite(data).any():
                empty.append(f)
                continue
            k, a, b = np.unravel_index(np.nanargmax(data), data.shape)
            ca, cb = fds_utils._bndf_coords(obst, q.name, f)
            da, db = (d for d in "xyz" if d != "xyz"[abs(f) - 1])
            rows.append({"orientation": f, "max": num(data[k, a, b]), "time_s": num(t[k]),
                         f"{da}_m": num(ca[a]), f"{db}_m": num(cb[b])})
        if not rows:
            raise ToolError("no boundary values in this period")
        rows.sort(key=lambda r: -r["max"])
        return {"quantity": q.name, "units": q.unit, "source_file": f"{sim.chid}_*.bf",
                "result": {"obstruction_id": str(obst.id), "peak_by_face": rows},
                "warnings": [f"faces without values: {empty}"] if empty else []}

    def device_activations(self) -> dict:
        """When sprinklers, detectors and other switching devices turned on or off."""
        sim = self._sim()
        rows = [{"device_id": r["id"], "quantity": r["quantity"], "first_on_s": r["first_on"], "first_off_s": r["first_off"]}
                for r in fds_extra.device_activations(sim)]
        return {"quantity": "device activation", "units": "s", "result": {"count": len(rows), "devices": rows},
                "source_file": f"{sim.chid}.smv", "warnings": [] if rows else ["no device changed state"]}

    def wall_profile(self, profile_id: str, times: list[float], depths_mm: list[float] | None = None) -> dict:
        """Values inside a solid from a PROF output, at the nearest output times and nearest nodes.

        Args:
            profile_id: Profile ID from list_outputs.
            times: Up to 5 times in seconds.
            depths_mm: Up to 5 depths from the exposed surface in mm; omit for front, middle and back.
        """
        sim = self._sim()
        p = fds_extra._profile(sim, profile_id)
        pt = np.asarray(p.times, float)
        if not len(pt) or not times:
            raise ToolError("no profile rows, or no times given")
        check_times(times, pt)
        rows = []
        for x in times[:MAX_AT_TIMES]:
            i = int(np.abs(pt - x).argmin())
            d, v = np.asarray(p.depths[i], float) * 1000, np.asarray(p.values[i], float)
            want = depths_mm[:5] if depths_mm else [0.0, d[-1] / 2, d[-1]]
            idx = [int(np.abs(d - w).argmin()) for w in want]
            rows.append({"asked_s": num(x), "sample_s": num(pt[i]),
                         "depth_mm": [num(d[j]) for j in idx], "value": [num(v[j]) for j in idx]})
        label = fds_extra._prof_quantity(sim, profile_id)
        m = re.fullmatch(r"(.*) \((.*)\)", label)
        known = m and "not found" not in m[2]
        return {"quantity": m[1] if known else label, "units": m[2] if known else None, "result": {"profile": rows},
                "source_file": f"{sim.chid}_prof_*.csv", "warnings": [] if known else ["the units are not known"]}

    def performance(self) -> dict:
        """Wall-clock time per simulated second, time step size and load balance between MPI processes."""
        sim = self._sim()
        r, warn, files = {}, [], []
        if sim.steps:
            t, cols = fds_utils._steps_series(sim.steps)
            wall = cols.get("Wall-clock time (s)")
            if wall is not None and len(t) > 1 and t[-1] > t[0]:
                r |= {"wall_clock_s": num(wall[-1]), "simulated_s": num(t[-1] - t[0]),
                      "wall_s_per_simulated_s": num(wall[-1] / (t[-1] - t[0]))}
            if "Step Size" in cols:
                r |= {"min_step_s": num(np.nanmin(cols["Step Size"])), "last_step_s": num(cols["Step Size"][-1])}
            files.append(f"{sim.chid}_steps.csv")
        if sim.cpu:
            total = np.atleast_1d(np.asarray(sim.cpu["Total T_USED (s)"], float))
            busy = total - np.atleast_1d(np.asarray(sim.cpu.get("COMM", 0.0), float))
            r |= {"mpi_processes": len(total), "busiest_process": int(busy.argmax()),
                  "load_imbalance_max_over_mean": num(busy.max() / busy.mean()),
                  "communication_share": num(1 - busy.sum() / total.sum())}
            files.append(f"{sim.chid}_cpu.csv")
        else:
            warn.append("no CPU file: it is written when the run ends")
        if not r:
            raise ToolError("this case has no steps or CPU output")
        return {"quantity": "run performance", "units": "s where the name ends in _s", "result": r,
                "source_file": ", ".join(files), "warnings": warn}

    def make_plot(self, kind: PlotKind, ids: list[str] | None = None, time_s: float | None = None,
                  quantity: str | None = None, orientation: int | None = None) -> dict:
        """Draw a plot and return the path of the PNG file.

        Args:
            kind: What to plot.
            ids: HRR columns, device IDs, one slice number, one obstruction ID, or CPU or steps columns.
            time_s: Time in seconds, for slice and boundary.
            quantity: Boundary quantity, for boundary.
            orientation: Face normal (1, 2, 3, -1, -2 or -3), for boundary.
        """
        sim = self._sim()
        if kind in (PlotKind.slice, PlotKind.boundary) and (not ids or time_s is None):
            raise ToolError(f"{kind.value} needs one id and time_s")
        if kind is PlotKind.hrr:
            r = fds_utils.render_hrr(sim, ids or ["HRR"])
        elif kind is PlotKind.devices:
            if not ids:
                raise ToolError("devices needs ids")
            r = fds_utils.render_devices(sim, ids)
        elif kind is PlotKind.slice:
            check_times([time_s], np.asarray(fds_utils._resolve_slice(sim, ids[0]).times, float))
            r = fds_utils.render_slice(sim, ids[0], time_s)
        elif kind is PlotKind.boundary:
            if not quantity or orientation is None:
                raise ToolError("boundary needs quantity and orientation")
            check_times([time_s], np.asarray(fds_utils._resolve_obst(sim, ids[0]).times, float))
            r = fds_utils.render_boundary(sim, ids[0], quantity.upper(), orientation, time_s)
        elif kind is PlotKind.cpu:
            r = fds_utils.render_cpu(sim, ids or fds_utils.get_cpu_metadata(sim)["columns"])
        else:
            r = fds_utils.render_steps(sim, ids or ["Step Size"])
        self.cfg.plots_dir.mkdir(parents=True, exist_ok=True)
        name = re.sub(r"[^\w-]", "_", sim.chid)[:60]
        f = self.cfg.plots_dir / f"{name}_{kind.value}_{time.time_ns()}.png"
        f.write_bytes(base64.b64decode(r["image_b64"].split(",", 1)[-1]))
        res = {"png": str(f)}
        if r.get("actual_time") is not None:
            res["shown_time_s"] = num(r["actual_time"])
        return {"quantity": f"{kind.value} plot", "result": res, "source_file": f"{sim.chid}.smv"}


def _argument_model(fn: Callable) -> type[BaseModel]:
    """A strict pydantic model from a tool's signature and the Args part of its docstring."""
    hints = get_type_hints(fn)
    doc = inspect.getdoc(fn)
    text = dict(re.findall(r"^    (\w+): (.+)$", doc.split("Args:")[1], re.M)) if "Args:" in doc else {}
    fields = {n: (hints[n], Field(... if p.default is p.empty else p.default, description=text[n]))
              for n, p in inspect.signature(fn).parameters.items()}
    return create_model(f"{fn.__name__}_args", __config__=ConfigDict(extra="forbid", allow_inf_nan=False), **fields)


def _plain_schema(model: type[BaseModel]) -> dict:
    """JSON schema without $ref, null branches and titles, which small models handle badly."""
    s = model.model_json_schema()
    props = {}
    for n, p in s.get("properties", {}).items():
        branch = next((b for b in p.get("anyOf", []) if b.get("type") != "null"), p)
        if "$ref" in branch:
            branch = s["$defs"][branch["$ref"].rsplit("/", 1)[1]]
        q = {k: v for k, v in branch.items() if k in ("type", "items", "enum")}
        q["description"] = p.get("description", "")
        props[n] = q
    return {"type": "object", "properties": props, "required": s.get("required", [])}
