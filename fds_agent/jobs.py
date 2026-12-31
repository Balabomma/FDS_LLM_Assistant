"""Full FDS runs that the user starts.

The language model has no way to start one: a run begins only from the Run button or from a message that
asks for it, and after the user has agreed to the question shown. FDS runs on when the webapp is closed.
Runs are stopped with FDS's own CHID.stop file, so the results up to then stay usable.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

import psutil

from . import system
from .config import Config
from .fds_runner import FdsRunner, mesh_copies, refuse_file_access, scan, total_cells
from .geometry import _real, _text, fields
from .tools import ToolError

MAX_PROCESSES = 64
WANTED = re.compile(r"^\W*(?:ok(?:ay)?|yes|now|then|please|and|can you|could you|\W)*\s*(run|start|launch|simulate|execute)\b(?![^.?!]{0,40}\bcheck\b)"
                    r"[^.?!]{0,60}?(?:\b(it|this|that|fds|simulation|script|file|input|case|deck|run)\b|$)", re.I)
STATUS = re.compile(r"\b(how far|progress|status)\b[^.?!]{0,40}\b(runs?|simulations?|fds|it)\b|\b(is|are) (the|my) (runs?|simulations?) (finished|done|still running|ready)\b", re.I)
STOP = re.compile(r"^\W*(?:please\s+)?(stop|cancel|end) (the|my|this) (run|simulation|fds run)\b", re.I)


def _plan(text: str) -> dict:
    """What the input asks for: name, times, cells and MPI processes."""
    records = scan(text)
    one = lambda g: next((fields(r.body) for r in records if r.group.upper() == g), {})
    time_, chid = one("TIME"), _text(one("HEAD"), "CHID") or "fds_run"
    if not re.fullmatch(r"[A-Za-z0-9][\w.-]{0,49}", chid) or ".." in chid:
        raise ToolError("CHID must be letters, digits, _ and -: it names the result files")
    ranks = [int(_real(fields(r.body), "MPI_PROCESS", -1)) for r in records if r.group.upper() == "MESH"]
    n = max(ranks, default=0) + 1 if max(ranks, default=-1) >= 0 else 1
    if n > MAX_PROCESSES:
        raise ToolError(f"the input asks for {n} MPI processes; the limit is {MAX_PROCESSES}")
    begin = _real(time_, "T_BEGIN", 0.0)
    return {"chid": chid, "t_begin": begin, "t_end": _real(time_, "T_END", 1.0), "cells": total_cells(records), "processes": n,
            "restart": str(one("MISC").get("RESTART", ["F"])[0]).strip(".").upper().startswith("T")}


class Jobs:
    """The runs in `scratch_dir/runs`, one folder each."""

    def __init__(self, cfg: Config, detached: bool = True):
        self.cfg, self.detached = cfg, detached
        self.root = cfg.scratch_dir.resolve() / "runs"
        self.fds = FdsRunner(cfg)

    # ── starting ──

    def question(self, plan: dict) -> str:
        """What the user agrees to, with what the computer is already doing."""
        others = [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower().startswith("fds")]
        cores = psutil.cpu_count(logical=False) or 1
        free = shutil.disk_usage(next(p for p in (self.root, *self.root.parents) if p.exists())).free / 1e9
        n = plan["processes"]
        q = (f"Run FDS on {plan['chid']}: {plan['t_begin']:g} to {plan['t_end']:g} s, {plan['cells']:,} cells, "
             f"{n} MPI process{'es' if n > 1 else ''}, {free:.0f} GB free on {self.root.drive or 'the disk'}")
        mine = [j for j in self.list() if j["state"] == "running"]
        if mine:                    # the user decides whether the computer can carry another one
            q += ". Still running from here: " + ", ".join(f"{j['chid']} ({j['processes']} process{'es' if j['processes'] > 1 else ''})" for j in mine)
        if others:
            q += f". {len(others)} FDS processes are already running on {cores} cores"
            if len(others) + n > cores:
                q += ", so this run would slow them down"
        return q

    def start(self, text: str, approve: Callable[[str], bool], companions: list[Path] = (), processes: int | None = None) -> dict:
        """Ask, then start FDS and return at once.

        Args:
            text: The input file.
            approve: Puts the question to the user; the run starts only when it returns True.
            companions: Files the input refers to, such as terrain; they are copied beside it.
            processes: One process per mesh for an input that sets no MPI_PROCESS; FDS takes no other number there.
        """
        text = text.replace("\r\n", "\n").rstrip("\n") + "\n"
        refuse_file_access(text, {p.name for p in companions})
        plan = _plan(text)
        if processes and processes != plan["processes"]:
            records = scan(text)
            count = sum(mesh_copies(records))
            if any(re.search(r"\bMPI_PROCESS\b", r.body, re.I) for r in records if r.group.upper() == "MESH") or processes != count:
                raise ToolError(f"{processes} MPI processes do not fit this input: without MPI_PROCESS on its MESH lines FDS runs it on 1 process or on {count}, one per mesh")
            if processes > MAX_PROCESSES:
                raise ToolError(f"the input has {count} meshes; the limit is {MAX_PROCESSES} MPI processes")
            plan["processes"] = processes
        if plan["restart"]:
            raise ToolError("RESTART=T needs the restart files of an earlier run, which are not copied here")
        if plan["t_end"] <= plan["t_begin"]:
            raise ToolError("T_END is not after T_BEGIN: use the set-up check instead")
        if not approve(self.question(plan)):
            raise ToolError("the run was not approved, so nothing was started")
        return self._launch(text, plan, companions)

    def _launch(self, text: str, plan: dict, companions: list[Path] = ()) -> dict:
        chid = plan["chid"]
        name = f"{chid}_{time.strftime('%Y%m%d_%H%M%S')}"
        folder, n = self.root / name, 1
        while folder.exists():
            n += 1
            folder = self.root / f"{name}_{n}"
        name = folder.name
        folder.mkdir(parents=True)
        (folder / f"{chid}.fds").write_text(text, encoding="utf-8", newline="\n")
        for p in companions:
            shutil.copyfile(p, folder / p.name)
        command = list(self.cfg.fds_command)
        if "-n" in command:
            command[command.index("-n") + 1] = str(plan["processes"])
        elif plan["processes"] > 1:
            raise ToolError("fds_command in config.toml has no -n, so it cannot start several MPI processes")
        env = self.fds.environment()
        env = env | {"I_MPI_PIN": "0"}          # two pinned runs would share the same cores
        # Without a console and outside the webapp's job object, closing either does not end the run
        with (folder / "console.txt").open("wb") as log:
            proc = subprocess.Popen([*command, f"{chid}.fds"], cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT, **system.apart(self.detached))
        self._proc = proc
        try:
            born = psutil.Process(proc.pid).create_time()
        except psutil.NoSuchProcess:
            born = 0.0
        (folder / "run.json").write_text(json.dumps(plan | {"pid": proc.pid, "born": born, "started": time.time()}), encoding="utf-8")
        return self.status(name)

    # ── following ──

    def _folder(self, name: str) -> Path:
        folder = self.root / name
        if not re.fullmatch(r"[\w.-]{1,90}", name) or not folder.resolve().is_relative_to(self.root) or not (folder / "run.json").is_file():
            raise ToolError("there is no such run")
        return folder

    def status(self, name: str) -> dict:
        """State, simulated time and remaining time of a run."""
        folder = self._folder(name)
        d = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        chid = d["chid"]
        try:
            alive = psutil.Process(d["pid"]).create_time() == d["born"] and psutil.Process(d["pid"]).status() != psutil.STATUS_ZOMBIE
        except psutil.Error:
            alive = False
        out, console = _tail(folder / f"{chid}.out"), _tail(folder / "console.txt")
        times = re.findall(r"Total Time:\s*([-+.\dEe]+)\s*s", out) or re.findall(r"Simulation Time:\s*([-+.\dEe]+)\s*s", console)
        now = float(times[-1]) if times else None
        end = re.findall(r"STOP: ?([^\r\n]*)", console + "\n" + out)
        errors = re.findall(r"ERROR[^\r\n]*", console + "\n" + out)
        if alive:
            state = "stopping" if (folder / f"{chid}.stop").exists() else "running"
        elif any("completed successfully" in e for e in end):
            state = "finished"
        elif any("stopped by user" in e.lower() for e in end):
            state = "stopped"
        else:
            state = "failed"
        r: dict[str, Any] = {"name": name, "chid": chid, "state": state, "time_s": now, "t_begin": d["t_begin"], "t_end": d["t_end"],
                             "processes": d["processes"], "folder": str(folder), "started": d["started"],
                             "smv": str(folder / f"{chid}.smv") if (folder / f"{chid}.smv").is_file() else None}
        if state == "running" and now is not None and now > d["t_begin"]:
            share = (now - d["t_begin"]) / (d["t_end"] - d["t_begin"])
            r["left_s"] = round((time.time() - d["started"]) * (1 - share) / share) if share < 1 else 0
        if state == "failed":
            r["error"] = (errors or [ln for ln in console.splitlines() if ln.strip()][-1:] or ["FDS ended without a message"])[0][:300]
        return r

    def list(self) -> list[dict]:
        """The latest runs, newest first."""
        found = sorted(self.root.glob("*/run.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:20] if self.root.is_dir() else []
        return [self.status(p.parent.name) for p in found]

    def outside(self) -> list[dict]:
        """FDS processes of this computer that were not started here, by the folder they work in. They are only looked at."""
        mine = {str(Path(j["folder"]).resolve()).lower() for j in self.list() if j["state"] == "running" and j.get("folder")}
        found: dict[str, dict] = {}
        for p in psutil.process_iter(["name"]):
            if not (p.info["name"] or "").lower().startswith("fds"):
                continue
            try:
                folder, args = p.cwd() or "", p.cmdline()
            except (psutil.Error, OSError):         # of another user, or it has just ended
                folder, args = "", []
            if folder and str(Path(folder).resolve()).lower() in mine:
                continue
            d = found.setdefault(folder, {"folder": folder, "processes": 0, "input": ""})
            d["processes"] += 1
            d["input"] = d["input"] or next((Path(a).name for a in args[1:] if a.lower().endswith(".fds")), "")
        return list(found.values())

    def curves(self, names: list[str], column: str = "HRR") -> dict:
        """One column of the heat release file (CHID_hrr.csv) of several runs, to lay them over each other.

        Args:
            names: Names of runs started here, at most 12.
            column: Name of the column, as in the second line of the file.

        Returns:
            ``column``, ``unit``, ``columns`` (those that every file has) and ``series``, each with ``name``, ``chid``,
            ``t`` and ``v`` (about 400 points), ``peak``, or ``note`` if the run has no such file yet.
        """
        if not names or len(names) > 12:
            raise ToolError("give between 1 and 12 runs to compare")
        series, unit, shared = [], "", None
        for name in names:
            folder, d = self._folder(name), self.status(name)
            path = folder / f"{d['chid']}_hrr.csv"
            one = {"name": name, "chid": d["chid"], "state": d["state"]}
            try:
                rows = path.read_text(encoding="utf-8", errors="replace").splitlines()
                units, heads = [x.strip() for x in rows[0].split(",")], [x.strip().strip('"') for x in rows[1].split(",")]
                shared = heads[1:] if shared is None else [h for h in shared if h in heads]
                k = heads.index(column)
                t, v = [], []
                for row in rows[2:]:
                    cells = row.split(",")
                    try:
                        t.append(float(cells[0]))
                        v.append(float(cells[k]))
                    except (ValueError, IndexError):
                        continue
                step = max(1, len(t) // 400)
                one |= {"t": t[::step], "v": v[::step], "peak": max(v) if v else None}       # the peak of the whole file, not of the points kept
                unit = units[k] if k < len(units) else unit
            except OSError:
                one["note"] = "no heat release file yet"
            except (ValueError, IndexError):
                one["note"] = f"its heat release file has no column {column}"
            series.append(one)
        return {"column": column, "unit": unit, "columns": shared or [], "series": series}

    def stop(self, name: str) -> dict:
        """Ask FDS to stop after the current time step and write its results."""
        folder, d = self._folder(name), self.status(name)
        if d["state"] == "running":
            (folder / f"{d['chid']}.stop").touch()
        return self.status(name)


def _tail(path: Path, size: int = 60_000) -> str:
    if not path.is_file():
        return ""
    with path.open("rb") as fh:
        fh.seek(max(0, path.stat().st_size - size))
        return fh.read().decode("utf-8", errors="replace")


def duration(s: float) -> str:
    return f"{s / 86400:.1f} days" if s > 172800 else f"{s / 3600:.1f} h" if s > 5400 else f"{s / 60:.0f} min" if s > 90 else f"{s:.0f} s"


def describe(r: dict) -> str:
    """One run in words."""
    at = f"{r['time_s']:g} of {r['t_end']:g} s" if r["time_s"] is not None else f"no time step yet, end at {r['t_end']:g} s"
    text = f"**{r['chid']}** {r['state']}: {at}"
    if r.get("left_s"):
        text += f", about {duration(r['left_s'])} left"
    if r.get("error"):
        text += f". FDS says: {r['error']}"
    return text + f"\n\n    {r['folder']}"


def command(question: str, agent: Any) -> str | None:
    """Answer a message that starts, follows or stops a run; None if it is about something else.

    This is decided by fixed rules, not by the language model.
    """
    from .agent import pasted_at
    pasted = pasted_at(question)
    words = question[:pasted.start()] if pasted else question
    if len(words) > 200 or not (WANTED.search(words) or STATUS.search(words) or STOP.search(words)):
        return None
    jobs = Jobs(agent.cfg)
    if STOP.search(words):
        going = [r for r in jobs.list() if r["state"] == "running"]
        return "FDS stops after the current time step and keeps the results.\n\n" + describe(jobs.stop(going[0]["name"])) if going else "No run started here is going."
    if STATUS.search(words):
        runs = jobs.list()
        if not runs and agent.analysis.path:
            return None
        return "\n\n".join(describe(r) for r in runs[:5]) if runs else "No run was started here. For a run started elsewhere, write: check the run, and its folder."
    text = re.sub(r"\n```\s*$", "\n", question[pasted.start():]) if pasted else agent.last_input
    if not text:
        return None
    try:
        r = jobs.start(text, agent.fds.approve or (lambda q: False))
    except ToolError as e:
        return f"Nothing was started: {e}."
    return ("FDS has started. It runs on when this page or the webapp is closed.\n\n" + describe(r)
            + "\n\nAsk \"how far is the run\" for its progress, or \"stop the run\" to end it.")
