"""Runs the tools of the FDS repository (Utilities) and the programs installed with FDS and Smokeview.

A message names a tool; the program, not the language model, decides what is started. The model only reads values from the
message, and a value that the message does not contain is dropped. Python tools run on a copy in the scratch folder in
which only numbers were changed, so neither the FDS repository nor a case folder is written to.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Config
from . import system
from .fds_runner import FdsRunner
from .tools import ToolError

TIME_LIMIT = 180.0
MAX_COPY = 2_000_000_000
MAX_SHOWN = 6000
NO_FOLDER = re.compile(r"Cannot save file into a non-existent directory: '([^'{}\n]+)'")
MISSING = re.compile(r"(?:No such file or directory|cannot find the (?:path|file) specified|does not exist|not found)[^'\"\n]*['\"]([^'\"\n]+)['\"]"
                     r"|Input file '([^'\n]+)' not found")                      # the second form is Cantera's


@dataclass
class Tool:
    about: str
    words: str                                  # pattern of the message that means this tool
    script: str = ""                            # under Utilities
    program: str = ""                           # an installed program
    constants: dict[str, tuple[str, str]] = field(default_factory=dict)    # name in the script: (JSON type, meaning)
    options: dict[str, tuple[str, str]] = field(default_factory=dict)      # command line options of the script
    cases: int = 0                              # result folders it needs
    files: tuple[str, ...] = ()                 # extensions of files the message must name


N, I, B = "number", "integer", "boolean"
TOOLS = {
    "fds_simple_chemistry": Tool(
        "stoichiometry, lumped species, heat of combustion and EPUMO2 of a simple chemistry REAC line", r"simple[ _-]chemistry|stoichiometr\w+|lumped species|\bepumo2\b",
        "Input_File_Tools/fds_simple_chemistry.py", constants={
            "m": (N, "carbon atoms of the fuel"), "n": (N, "hydrogen atoms of the fuel"), "a": (N, "oxygen atoms of the fuel"), "b": (N, "nitrogen atoms of the fuel"),
            "HoC": (N, "heat of combustion in kJ/kg"), "EPUMO2": (N, "energy per mass of oxygen in kJ/kg"), "y_CO": (N, "CO yield in kg/kg"),
            "y_Soot": (N, "soot yield in kg/kg"), "Soot_H_fraction": (N, "hydrogen fraction of the soot atoms"), "y_HCN": (N, "HCN yield in kg/kg"),
            "chem_steps": (I, "1 or 2 reaction steps"), "soot_separate": (B, "soot tracked as its own species"), "T_amb": (N, "ambient temperature in °C"), "Humidity": (N, "relative humidity in %")}),
    "vegetation_chemistry": Tool(
        "pyrolysate formula, char oxidation and heat of combustion of vegetation", r"vegetation[ _-]chemistry|pyroly[sz]ate (?:formula|composition)",
        "Input_File_Tools/vegetation_chemistry.py", constants={
            "Y_C": (N, "carbon mass fraction of the dry vegetation"), "Y_H": (N, "hydrogen mass fraction"), "Y_O": (N, "oxygen mass fraction"),
            "Y_C_char": (N, "carbon mass fraction of the char"), "Y_O_char": (N, "oxygen mass fraction of the char"), "nu_char": (N, "char yield"), "nu_ash": (N, "ash yield"),
            "E": (N, "energy per mass of oxygen in kJ/kg"), "W_pyr": (N, "molecular weight of the pyrolysate in g/mol")}),
    "pan_with_lip": Tool(
        "OBST lines of a round pan with a lip", r"pan[ _-]with[ _-](?:a )?lip|(?:round|circular) (?:pool|pan)",
        "Input_File_Tools/pan_with_lip.py", constants={
            "X0": (N, "x of the centre in m"), "Y0": (N, "y of the centre in m"), "Z1": (N, "height of the pan bottom in m"), "Z2": (N, "height of the pan surface in m"),
            "RAD": (N, "RADIUS of the pan surface in m; half of a diameter"), "PAN_THICKNESS": (N, "thickness of the lip in m"), "LIP_HEIGHT": (N, "height of the lip above the surface in m"),
            "IBAR": (I, "cells in x"), "JBAR": (I, "cells in y"), "XS": (N, "low x of the mesh"), "XF": (N, "high x"), "YS": (N, "low y"), "YF": (N, "high y")}),
    "mesh_quad_stretch": Tool(
        "TRNX, TRNY or TRNZ lines of a stretched mesh", r"mesh[ _-]quad[ _-]stretch|stretch(?:ed|ing)? (?:the |a )?(?:mesh|grid)|(?:mesh|grid) stretching",
        "Input_File_Tools/mesh_quad_stretch.py", options={
            "trn": ("string", "TRNX, TRNY or TRNZ"), "xs": (N, "start of the mesh in m"), "lx": (N, "length of the mesh in m"), "m": (I, "number of uniform cells at the low side"),
            "dxs": (N, "width of the uniform cells in m"), "nx": (I, "total number of cells")}),
    "swaps": Tool(
        "many input files from one template and a table (.csv) of values", r"\bswaps\b|from (?:a |the |this |my )?template|parameter (?:table|study)|mass[- ]produc\w+", "Input_File_Tools/swaps.py", files=(".csv",)),
    "cantera_yaml_2_fds": Tool(
        "a Cantera mechanism (.yaml) as SPEC and REAC lines", r"cantera[ _-]yaml|(?:convert|cantera|mechanism)[^.]*\.ya?ml", "Python/scripts/cantera_yaml_2_fds.py",
        options={"background": ("string", "formula of the background species, for example N2")}, files=(".yaml",)),
    "fds2ascii": Tool("a slice as a table (.csv), averaged over a time", r"fds2ascii|slices? (?:to|as|into) (?:a )?(?:csv|ascii|table|text|spreadsheet)|export (?:the |a )?slices?", program="fds2ascii", cases=1,
                      options={"index": (I, "number of the slice"), "t_begin": (N, "start of the averaging time in s"), "t_end": (N, "end of the averaging time in s")}),
    "smokediff": Tool("the difference of two cases, to open in Smokeview", r"smokediff|(?:subtract|difference (?:of|between)|compare) (?:the )?(?:two )?(?:cases|runs)", program="smokediff", cases=2),
    "smokezip": Tool("a compressed copy of a case for Smokeview", r"smokezip|compress (?:the |my |this )?(?:case|results|run)", program="smokezip", cases=1),
    "fds2fed": Tool("FED slices from CO, CO2 and O2 slices", r"fds2fed|\bfed slices?\b", program="fds2fed", cases=1),
    "wind2fds": Tool("wind measurements (.csv) for Smokeview", r"wind2fds", program="wind2fds", files=(".csv",)),
    "pnginfo": Tool("the FDS and Smokeview versions stored in a picture", r"pnginfo", program="pnginfo", files=(".png",)),
    "test_mpi": Tool("a test of the MPI installation with four processes", r"test[ _-]mpi|\bmpi (?:test|works?|installation)", program="test_mpi"),
}
NOT_HERE = {
    "Scripts (qfds.sh, qkill.sh, runsmv.sh, make_movie.sh and others)": "for a Linux cluster with a job queue",
    "Structural_Interaction (fds2ftmi and the ANSYS examples)": "need ANSYS or MATLAB, or a build with a Fortran compiler",
    "CAD_Converters (stl2fds.m, stlread.m)": "need MATLAB",
    "openmpi, fds2ascii and test_mpi (source)": "build files for Linux; the built Windows programs are used instead",
}
FUELS = {"methane": "CH4", "ethane": "C2H6", "ethylene": "C2H4", "acetylene": "C2H2", "propane": "C3H8", "propylene": "C3H6", "butane": "C4H10", "n-heptane": "C7H16", "heptane": "C7H16",
         "methanol": "CH4O", "ethanol": "C2H6O", "acetone": "C3H6O", "benzene": "C6H6", "toluene": "C7H8", "hydrogen": "H2", "pmma": "C5H8O2", "polyethylene": "C2H4", "polystyrene": "C8H8"}
LISTING = re.compile(r"\b(?:which|what|list|show)\b[^.?]{0,40}\b(?:utilit\w+|fds tools|tools (?:can|do|are|of|in)|fds scripts)\b", re.I)
WANTS = re.compile(r"\b(?:run|use|start|execute|make|create|generate|write|calculate|compute|work out|give|convert|export|compress|compare|subtract|test|plot|draw|get|do)\b", re.I)


HOW = re.compile(r"^\W*(?:how (?:do|can|could|should|would|to|does|is|are)|what|which|when|where|why)\b", re.I)


def figures(cfg: Config) -> dict[str, Path]:
    """The scripts of the FDS manuals, by name."""
    folder = cfg.fds_source_dir / "Utilities" / "Python"
    own = {Path(t.script).stem for t in TOOLS.values()}
    return {p.stem: p for p in [*sorted((folder / "scripts").glob("*.py")), *folder.glob("FDS_*_script.py")] if p.stem not in own}


def catalogue(cfg: Config) -> str:
    parts = ["**FDS tools that run on this computer**\n" + "\n".join(f"- `{n}`: {t.about}" for n, t in TOOLS.items())]
    if names := list(figures(cfg)):
        parts.append(f"**Scripts for the figures of the FDS manuals** ({len(names)}). Write \"run\" and the name. Most need the results of the verification or validation case.\n\n"
                     + ", ".join(f"`{n}`" for n in names))
    parts.append("**Not usable on this computer**\n" + "\n".join(f"- {n}: {why}" for n, why in NOT_HERE.items()))
    parts.append("The material libraries and training cases of the repository are under *Cases* in the input editor.")
    return "\n\n".join(parts)


def choose(question: str, cfg: Config) -> str | None:
    """The tool that a message asks for: its name, or its purpose together with a verb."""
    low = question.lower()
    every = [*TOOLS, *figures(cfg)]
    named = [n for n in every if re.search(rf"(?<![\w\\/.]){re.escape(n.lower())}(?:\.py|\.exe)?(?![\w\\/])", low) and ("_" in n or n in TOOLS or re.search(rf"\b(?:run|use|script)\b[^.]*\b{re.escape(n.lower())}", low))]
    if named:
        return max(named, key=len) if WANTS.search(question) else None
    if HOW.search(question):
        return None                             # "how do I ..." asks for an explanation, not for a run
    if not WANTS.search(question) or (re.search(r"\binput (?:file )?for\b|\bfds input\b", question, re.I) and not any(re.search(TOOLS[n].words, question, re.I) for n in ("swaps", "cantera_yaml_2_fds"))):
        return None
    if re.search(r"\bcompare\b", question, re.I) and not system.paths(question):
        return None                             # two values or devices of one case, not two cases
    return next((n for n, t in TOOLS.items() if re.search(t.words, question, re.I)), None)


def formula(question: str) -> dict[str, float]:
    """Atoms of a fuel written as C3H8 or by a common name."""
    text = next((f for name, f in FUELS.items() if re.search(rf"\b{re.escape(name)}\b", question, re.I)), "")
    if m := re.search(r"\b(C\d*(?:\.\d+)?H\d*(?:\.\d+)?(?:O\d*(?:\.\d+)?)?(?:N\d*(?:\.\d+)?)?)\b", question):
        text = m[1]
    if not text:
        return {}
    atoms = {e: float(n or 1) for e, n in re.findall(r"([CHON])(\d*(?:\.\d+)?)", text)}
    return {"m": atoms.get("C", 0.0), "n": atoms.get("H", 0.0), "a": atoms.get("O", 0.0), "b": atoms.get("N", 0.0)}


def values(tool: Tool, question: str, chat: Any) -> dict[str, Any]:
    """Values for the tool that the message states; the model reads them, the program checks them."""
    wanted = tool.constants | tool.options
    if not wanted:
        return {}
    schema = {"type": "object", "required": list(wanted), "properties": {n: {"type": [k, "null"], "description": d} for n, (k, d) in wanted.items()}}
    r = chat([{"role": "system", "content": "Read the values that the message gives for these parameters. Convert to the unit named. Give null for every value the message does not state; never guess.\n"
               + "\n".join(f"{n}: {d}" for n, (_, d) in wanted.items())}, {"role": "user", "content": question[:2000]}], format=schema, options={"num_predict": 500, "temperature": 0})
    try:
        found = json.loads(r.message.content)
    except (ValueError, TypeError):
        found = {}
    stated = [float(x) for x in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", question)]
    out = {}
    for n, (kind, meaning) in wanted.items():
        v = found.get(n) if isinstance(found, dict) else None
        if v is None:
            continue
        if kind in (N, I) and isinstance(v, (int, float)) and not isinstance(v, bool):
            # as written, or converted between m, cm and mm, % and a fraction, MJ and kJ, a diameter and a radius
            half = (0.5,) if "RADIUS" in meaning else ()
            if any(abs(abs(v) - abs(s) * f) <= 1e-6 * max(1.0, abs(v)) for s in stated for f in (1, 0.01, 0.001, 1000, *half, *(h * u for h in half for u in (0.01, 0.001)))):
                out[n] = int(v) if kind == I else v
        elif kind == B and isinstance(v, bool) and v:
            out[n] = v
        elif kind == "string" and isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_ ]{1,30}", v) and v.lower() in question.lower():
            out[n] = v
    return out


def same(a: Path, b: Path) -> bool:
    """Whether a file in the sandbox is an unchanged copy; one that a script wrote again counts as made."""
    return b.is_file() and a.stat().st_size == b.stat().st_size and a.read_bytes() == b.read_bytes()


def filled(source: str, new: dict[str, Any]) -> str:
    """A script with new numbers for constants that it sets at the start of a line."""
    for name, v in new.items():
        if not isinstance(v, (bool, int, float)):
            raise ToolError(f"{name} must be a number")
        source, n = re.subn(rf"^{re.escape(name)}(\s*)=(\s*)[^#\n]*?(\s*(?:#.*)?)$", lambda m: f"{name}{m[1]}={m[2]}{v!r}{m[3]}", source, count=1, flags=re.M)
        if not n:
            raise ToolError(f"the script does not set {name}")
    return source


class Utilities:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.home = cfg.fds_source_dir / "Utilities"
        self.fds = FdsRunner(cfg)

    def _folder(self, name: str) -> Path:
        folder = self.cfg.scratch_dir / "tools" / f"{name}_{time.strftime('%Y%m%d_%H%M%S')}_{time.time_ns() % 1_000_000:06d}"
        folder.mkdir(parents=True)
        return folder

    def program(self, name: str) -> Path:
        fds = (self.cfg.fdsinit_path or Path(self.cfg.fds_command[-1])).parent
        smv = fds.parent.parent / "SMV6"
        return system.program(name, [fds, smv, smv / "bin"], self.fds.environment())

    def run(self, args: list[str], cwd: Path, given: str = "") -> tuple[int | None, str]:
        """Start one program without a shell; its processes end with it or at the time limit."""
        env = self.fds.environment() | {"MPLBACKEND": "Agg", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        with system.Job() as job:
            p = job.start(args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                out, _ = p.communicate(given.encode(), TIME_LIMIT)
            except subprocess.TimeoutExpired:
                job.kill()
                out, _ = p.communicate()
                return None, out.decode("utf-8", "replace")
        return p.returncode, out.decode("utf-8", "replace")

    def script(self, path: Path, new: dict[str, Any] | None = None, args: list[str] | None = None, beside: list[Path] = []) -> dict:
        """Run a copy of a Python tool. Files of the repository that it asks for are copied to it one by one."""
        repo = self.cfg.fds_source_dir.resolve()
        folder = self._folder(path.stem)
        root = folder / "fds"
        is_figure = "Python" in path.parts
        work = root / "Utilities" / ("Python" if is_figure else "Input_File_Tools")
        copy = root / path.resolve().relative_to(repo)
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_text(filled(path.read_text(encoding="utf-8", errors="replace"), new or {}), encoding="utf-8")
        # Cantera 3.2 renamed this argument; the repository still has the old name. Only the copy is changed
        copy.write_text(copy.read_text(encoding="utf-8").replace("Reactor(contents=", "Reactor("), encoding="utf-8")
        if is_figure:
            for p in (self.home / "Python").glob("*.*"):
                if p.is_file() and p.resolve() != path.resolve():
                    shutil.copyfile(p, work / p.name)
            for p in (self.home / "Python" / "scripts").glob("*.py"):
                if p.resolve() != path.resolve():
                    shutil.copyfile(p, copy.parent / p.name)
        for p in beside:
            shutil.copyfile(p, work / p.name)
        for text in re.findall(r"['\"](\.\./[^'\"]+)['\"]", copy.read_text(encoding="utf-8")):    # folders that it writes figures to
            target = (work / text).resolve()
            if target.is_relative_to(folder) and "Manuals" in target.parts:
                (target.parent if target.suffix else target).mkdir(parents=True, exist_ok=True)
        start, copied, missing = time.time(), 0, ""
        # -P keeps Python from importing whatever lies in the folder of the script; its own folders are named instead
        paths = f"import sys, runpy; sys.path[:0] = {[str(work), str(copy.parent)]!r}; sys.argv = {[str(copy), *(args or [])]!r}; runpy.run_path(sys.argv[0], run_name='__main__')"
        for _ in range(60):
            code, out = self.run([sys.executable, "-P", "-c", paths], work)
            if code and (m := NO_FOLDER.search(out)) and (target := (work / m[1]).resolve()).is_relative_to(root) and not target.exists():
                target.mkdir(parents=True)          # it writes there; in the repository the folder exists
                continue
            hit = MISSING.search(out) if code else None
            if not hit:
                break
            wanted = (work / (hit[1] or hit[2])).resolve()
            missing = wanted.relative_to(root).as_posix() if wanted.is_relative_to(root) else hit[1] or hit[2]
            source = repo / wanted.relative_to(root) if wanted.is_relative_to(root) else None
            if not source or not source.is_file() or wanted.exists() or copied + source.stat().st_size > MAX_COPY:
                break
            copied += source.stat().st_size
            wanted.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, wanted)
            missing = ""
        made = [p for p in sorted(folder.rglob("*")) if p.is_file() and p.stat().st_mtime >= start - 1 and p.suffix.lower() in (".png", ".pdf", ".csv", ".txt", ".dat", ".fds", ".tex", ".mp4", ".gif")
                and not same(p, repo / p.relative_to(root))] if root.exists() else []
        # some scripts print an error and still end with code 0
        return {"ok": code == 0 and not re.search(r"^\s*ERROR\b", out, re.M), "output": out, "files": [p for p in made if p not in [work / b.name for b in beside]], "folder": folder, "missing": missing if code else "", "timed_out": code is None}

    # ── programs that read results ──

    def _case(self, path: str) -> Path:
        """The .smv file of a case given by its folder or one of its files."""
        p = Path(path)
        if str(path).startswith(("\\\\", "//")) or not p.exists():
            raise ToolError(f"{path} does not exist")
        found = [p] if p.suffix.lower() == ".smv" else [p.with_suffix(".smv")] if p.is_file() else sorted(p.glob("*.smv"))
        found = [f for f in found if f.is_file()]
        if len(found) != 1:
            raise ToolError(f"{path} holds {len(found)} .smv files: name the one to use")
        return found[0]

    def slice_table(self, case: str, new: dict[str, Any], question: str) -> dict:
        smv, exe, folder = self._case(case), self.program("fds2ascii"), self._folder("fds2ascii")
        begin, end = new.get("t_begin", 0.0), new.get("t_end", 1e9)
        head = f"{smv.stem}\n2\n1\nn\n{begin:g} {end:g}\n"
        _, out = self.run([str(exe)], smv.parent, head)
        slices = re.findall(r"^\s*(\d+) (.+?)\s+(\S+\.sf)\s*\n\s*slice bounds:\s*(.+)$", out, re.M)
        if not slices:
            raise ToolError("this case has no slice files that fds2ascii can read")
        pick = [s for s in slices if int(s[0]) == new.get("index")] or [s for s in slices if re.search(rf"\b{re.escape(s[1].strip())}\b", question, re.I)]
        if len(pick) != 1:
            rows = "\n".join(f"{n}: {q.strip()}, x {b[0]} to {b[1]}, y {b[2]} to {b[3]}, z {b[4]} to {b[5]} m" for n, q, _, bounds in (pick or slices)[:60] if len(b := bounds.split()) == 6)
            return {"ok": True, "ask": "Which slice? Write \"export slice\" with its number, and the averaging time if you want one:\n\n" + rows}
        target = folder / f"{smv.stem}_slice_{pick[0][0]}.csv"
        code, out = self.run([str(exe)], smv.parent, f"{head}1\n{pick[0][0]}\n{target}\n")
        time_note = f"averaged from {begin:g} s to " + (f"{end:g} s" if end < 1e9 else "the end")
        return {"ok": code == 0 and target.is_file(), "output": f"{pick[0][1].strip()}, slice {pick[0][0]}, {time_note}.\n" + out[-600:], "files": [target] if target.is_file() else [], "folder": folder}

    def results_program(self, name: str, cases: list[str]) -> dict:
        exe, smv, folder = self.program(name), [self._case(c) for c in cases], self._folder(name)
        if name == "smokediff":
            args = ["-s1", str(smv[0].parent), "-s2", str(smv[1].parent), "-d", str(folder), smv[0].stem, smv[1].stem]
        elif name == "smokezip":
            size = sum(p.stat().st_size for p in smv[0].parent.iterdir() if p.is_file())
            if size > shutil.disk_usage(folder).free / 2:
                raise ToolError("there is not enough free disk space for a compressed copy")
            args = ["-s", str(smv[0].parent), "-d", str(folder), smv[0].stem]
        else:                                   # fds2fed writes beside the case, so it gets a copy
            files = [p for p in smv[0].parent.glob(f"{smv[0].stem}*") if p.suffix.lower() in (".smv", ".sf", ".bnd", ".xyz", ".fds")]
            if sum(p.stat().st_size for p in files) > MAX_COPY:
                raise ToolError("the slices of this case are larger than 2 GB, too large to copy")
            for p in files:
                shutil.copyfile(p, folder / p.name)
            args = [smv[0].stem]
        before = {p: p.stat().st_mtime_ns for p in folder.iterdir()}
        code, out = self.run([str(exe), *args], folder)
        made = [p for p in sorted(folder.iterdir()) if before.get(p) != p.stat().st_mtime_ns]
        return {"ok": code == 0, "output": out, "files": made, "folder": folder, "timed_out": code is None}

    def small_program(self, name: str, files: list[Path]) -> dict:
        exe, folder = self.program(name), self._folder(name)
        for p in files:
            shutil.copyfile(p, folder / p.name)
        if name == "test_mpi":
            first = Path(self.cfg.fds_command[0])
            mpi = first if first.stem in ("mpiexec", "mpirun") else system.program("mpiexec", [], self.fds.environment())
            code, out = self.run([str(mpi), "-n", "4", str(exe)], folder)
        else:
            code, out = self.run([str(exe), files[0].name], folder)
        return {"ok": code == 0, "output": out, "files": [p for p in sorted(folder.iterdir()) if p.name not in {f.name for f in files}], "folder": folder}


def request(question: str, agent: Any) -> str | None:
    """Answer a message that asks for a tool of the FDS repository; None if it is about something else."""
    from .agent import _FDS_TEXT
    if len(question) > 1500 or _FDS_TEXT.search(question):
        return None
    if LISTING.search(question):
        return catalogue(agent.cfg)
    name = choose(question, agent.cfg)
    if not name:
        return None
    box, tool = Utilities(agent.cfg), TOOLS.get(name)
    paths = system.paths(question)
    try:
        if tool is None:
            r, used = box.script(figures(agent.cfg)[name]), {}
        else:
            used = values(tool, question, agent._chat)
            if name == "fds_simple_chemistry":
                used |= formula(question)
                if not {"m", "n"} <= used.keys():
                    return "Which fuel? Give its formula, for example C3H8, with the soot and CO yields if you know them."
                if "HoC" in used:
                    used["EPUMO2"] = -1
            files = [Path(p) for p in paths if Path(p).suffix.lower() in tool.files]
            if tool.files and not files:
                return f"`{name}` makes {tool.about}. Give the full path of the {' or '.join(tool.files)} file."
            for p in files:
                if str(p).startswith(("\\\\", "//")) or not p.is_file():
                    raise ToolError(f"{p} does not exist")
            cases = [p for p in paths if Path(p) not in files]
            if tool.cases and len(cases) < tool.cases and agent.analysis.path:
                cases = [str(agent.analysis.path), *cases]
            if len(cases) < tool.cases:
                return f"`{name}` needs {'the folders of two cases' if tool.cases == 2 else 'a case'}: write the full path" + ("s." if tool.cases == 2 else ", or load the case on Home.")
            if name == "fds2ascii":
                r = box.slice_table(cases[0], used, question)
            elif tool.cases:
                r = box.results_program(name, cases[:tool.cases])
            elif tool.program:
                r = box.small_program(name, files)
            elif name == "swaps":
                table = files[0].read_text(encoding="utf-8-sig", errors="replace")
                template = files[0].parent / table.split(",")[0].strip()
                outputs = [ln.split(",")[0].strip() for ln in table.splitlines()[1:] if ln.strip()]
                if not template.is_file() or template.resolve().parent != files[0].resolve().parent:
                    raise ToolError(f"the first column of the table must be named after the template beside it; {template.name} is not there")
                if bad := [o for o in outputs if not re.fullmatch(r"[\w\-]+\.fds", o) or o == template.name]:
                    raise ToolError(f"the first column must hold new file names such as case_1.fds, not {bad[0]}")
                # swaps.py takes the longest column name for the template, so the template gets a longer name than any parameter
                head, _, rest = table.partition("\n")
                staged = box._folder("swaps_input") / "paramfile.csv"
                long = staged.with_name("template_" + "x" * max(map(len, head.split(","))) + ".fds")
                shutil.copyfile(template, long)
                staged.write_text(",".join([long.name, *head.split(",")[1:]]) + "\n" + rest, encoding="utf-8")
                r = box.script(box.home / tool.script, beside=[staged, long])
            elif name == "cantera_yaml_2_fds":
                if "background" not in used:
                    return "Which species is the background? For air this is usually N2."
                r = box.script(box.home / tool.script, args=["--background", used["background"], "--yaml_file", files[0].name],
                               beside=[files[0], *(p for p in [files[0].with_name(files[0].name.split(".")[0] + ".spec")] if p.is_file())])
            elif tool.options:
                r = box.script(box.home / tool.script, args=[*(x for k, v in used.items() for x in (f"--{k}", str(v))), "--print-trn"])
            else:
                r = box.script(box.home / tool.script, used)
    except ToolError as e:
        return f"`{name}` was not run: {e}."
    return told(name, tool, used, r)


def told(name: str, tool: Tool | None, used: dict[str, Any], r: dict) -> str:
    if "ask" in r:
        return r["ask"]
    out = [f"**{name}** " + ("finished." if r["ok"] else "was stopped at the time limit." if r.get("timed_out") else "failed.")]
    if r.get("missing"):
        case = r["missing"].replace("\\", "/").replace("../", "").strip("/")
        out.append(f"It needs `{case}`, which is not in the FDS repository on this computer. This is usually a result: run the verification or validation case first.")
    elif not r["ok"] and "Missing parentheses in call to 'print'" in r["output"]:
        out.append("This script of the FDS repository is written for Python 2 and does not run with a current Python.")
    elif not r["ok"] and (m := re.search(r"No module named '(\w+)'", r["output"])):
        out.append(f"It needs the Python package {m[1]}, which is not installed.")
    if tool and (wanted := tool.constants | tool.options) and name != "fds2ascii":
        if used:
            out.append("From your message: " + ", ".join(f"{wanted[k][1].split(';')[0]} {v:g}" if isinstance(v, (int, float)) and not isinstance(v, bool) and k in wanted and v != -1 else f"{k} {v}"
                                                              for k, v in used.items() if v != -1) + ".")
        if left := [d.split(";")[0] for k, (_, d) in wanted.items() if k not in used and not (k == "EPUMO2" and "HoC" in used)]:
            out.append("**Defaults of the script** were used for: " + ", ".join(left) + ".")
    text = r["output"].strip()
    if r["ok"] or not r.get("missing"):
        out.append("```\n" + (text if len(text) <= MAX_SHOWN else text[:MAX_SHOWN // 2] + "\n...\n" + text[-MAX_SHOWN // 2:]) + "\n```" if text else "It printed nothing.")
    for p in r["files"]:
        if p.suffix.lower() in (".txt", ".dat", ".fds") and p.stat().st_size < 4000:
            out.append(f"{p.name}:\n```\n{p.read_text(encoding='utf-8', errors='replace').rstrip()}\n```")
    if r["files"]:
        out.append(f"Files in {r['files'][0].parent}:\n" + "\n".join(f"- {p.name}" for p in r["files"][:30]) + (f"\n- and {len(r['files']) - 30} more" if len(r["files"]) > 30 else ""))
    return "\n\n".join(out)
