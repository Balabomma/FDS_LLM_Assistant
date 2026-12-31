"""Pyrolysis inputs from laboratory data: kinetics from TGA curves, SPyro ramps from cone calorimeter curves.

FireSciPy reads instrument exports and gives the activation energy by the KAS method. Reaction parameters are
then fitted to all curves at once, which is the idea of PyroPython (that package has no licence, so none of its
code is used). The SPyro input follows section "Scaling Pyrolysis" of the FDS User's Guide.
"""

from __future__ import annotations

import contextlib
import io
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .config import Config
from .fds_runner import FdsRunner
from .tools import ToolError, Toolset, check_local_path, num

R = 8.314462618               # J/(mol K)
SUFFIXES = (".csv", ".txt", ".tsv", ".dat")
MAX_BYTES, MAX_FILES = 50_000_000, 10       # FDS takes at most 10 reference curves
E_RANGE, N_RANGE = (40e3, 450e3), (0.5, 4.0)
MAX_REACTIONS = 3
GOOD_FIT = 0.01               # rms error of the mass fraction at which no further reaction is tried
SINGLE_STEP_SPREAD = 0.2      # (max - min)/mean of E above which one reaction is doubtful, ICTAC 2011
PATTERNS = {
    "time": r"^\W*(time|zeit|t\s*[/(\[]\s*(s|min))",
    "temp": r"^\W*(sample\s*)?(temp|ts?\s*[/(\[]\s*(°|deg)?\s*[ck]\b)",
    "mass": r"^\W*(sample\s*|normali[sz]ed\s*|residual\s*)?(mass|weight|tga?)\b(?!.*(loss|rate|flow))",
    "hrr": r"^\W*(hrr|rhr|heat release rate|q\W*dot)(?!.*(total|average|mean))",
}


@dataclass
class Table:
    """Columns in s, °C, fraction of the initial mass, and kW/m2; absent ones are missing."""
    data: dict[str, np.ndarray]
    columns: list[str]
    meta: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


# ── reading ──

def _cells(line: str, sep: str) -> list[str]:
    return [c.strip().strip('"') for c in (line.split(sep) if sep != " " else line.split())]


def _number(cell: str, comma: bool) -> float:
    try:
        return float(cell.replace(",", ".") if comma else cell)
    except ValueError:
        return np.nan


def _generic(text: str) -> tuple[list[str], np.ndarray]:
    """Header and numbers of a delimited file; a row of units below the names is joined to them."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    best = None
    for sep in ("\t", ";", ",", " "):
        for comma in ((False, True) if sep != "," else (False,)):
            rows = [[_number(c, comma) for c in _cells(ln, sep)] for ln in lines]
            good = [i for i, r in enumerate(rows) if np.isfinite(r).sum() >= 2]
            size = sum(int(np.isfinite(rows[i]).sum()) for i in good)
            if good and (best is None or size > best[0]):
                best = (size, sep, good, rows)
    if best is None or len(best[2]) < 5:
        raise ToolError("no table of numbers found")
    _, sep, good, rows = best
    width = max(len(rows[i]) for i in good)
    data = np.array([(rows[i] + [np.nan] * width)[:width] for i in good])
    head = [_cells(ln, sep) for ln in lines[max(0, good[0] - 2):good[0]]]
    head = sorted((h for h in head if len(h) >= 2), key=lambda h: -sum(bool(re.search(r"[A-Za-z]{3}", c)) for c in h))   # names first
    names = [" ".join(dict.fromkeys(h[k] for h in head if k < len(h) and h[k])).strip("# ") for k in range(width)]
    return names, data


def read_table(path: Path, columns: dict[str, str] | None = None) -> Table:
    """Read an instrument export or a delimited table and bring its units to s, °C and kW/m2.

    Args:
        path: The file.
        columns: Names that replace the automatic choice, by quantity.
    """
    if path.stat().st_size > MAX_BYTES:
        raise ToolError(f"{path.name} is larger than {MAX_BYTES // 10**6} MB")
    from firescipy.instruments.reader import detect_file_type, read_instrument_file
    with contextlib.redirect_stdout(io.StringIO()):
        kind = detect_file_type(path)
        meta, frame = read_instrument_file(path, kind)[1:] if kind else ({}, None)
    if kind:
        names, data = [str(c) for c in frame.columns], frame.to_numpy(dtype=float)
    else:
        raw = path.read_bytes()
        code = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
        try:
            text = raw.decode(code)
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
        names, data = _generic(text)
    out = Table({}, names, meta, [f"read as {kind} export"] if kind else [])
    for q, pattern in PATTERNS.items():
        wanted = (columns or {}).get(q)
        if wanted:
            hits = [i for i, n in enumerate(names) if n.lower() == wanted.lower()]
            if not hits:
                raise ToolError(f"{path.name} has no column {wanted}; it has {', '.join(names)}")
        else:
            hits = [i for i, n in enumerate(names) if re.search(pattern, n, re.I)]
        if len(hits) > 1 and not wanted and q in ("mass", "hrr"):
            raise ToolError(f"{path.name} has several {q} columns: {', '.join(names[i] for i in hits)}; say which one")
        if hits:
            v, name = data[:, hits[0]].astype(float), names[hits[0]]
            out.data[q] = _convert(q, name, v, out.notes)
    return out


def _convert(quantity: str, name: str, v: np.ndarray, notes: list[str]) -> np.ndarray:
    unit = re.split(r"[/(\[]", name, maxsplit=1)[1] if re.search(r"[/(\[]", name) else name
    if quantity == "time":
        if re.search(r"\bmin", unit, re.I):
            return v * 60
        if not re.search(r"\bs(ec\w*)?\b", unit, re.I):
            notes.append(f"column {name}: no unit, taken as seconds")
    elif quantity == "temp":
        if re.search(r"\bK\b", unit):
            return v - 273.15
        if not re.search(r"°|\bdeg|\bC\b", unit):
            kelvin = np.nanmin(v) > 250
            notes.append(f"column {name}: no unit, taken as {'K' if kelvin else '°C'}")
            return v - 273.15 if kelvin else v
    elif quantity == "hrr":
        if re.search(r"\bW/m|W m", unit) and not re.search(r"kW", unit):
            return v / 1e3
        if re.search(r"W/g|MW", unit):
            raise ToolError(f"column {name} is not a heat release rate per area in kW/m2")
        if not re.search(r"kW\s*/?\s*m", unit):
            notes.append(f"column {name}: no unit, taken as kW/m2")
    return v


# ── kinetics ──

@dataclass
class Curve:
    name: str
    beta: float               # K/s
    T: np.ndarray             # K, even steps
    m: np.ndarray             # mass / initial mass, never rising
    residue: float


def tga_curve(name: str, table: Table, rate: float | None) -> Curve:
    """Even, monotonic mass curve; the heating rate in K/min comes from the time column or from `rate`."""
    if "temp" not in table.data or "mass" not in table.data:
        raise ToolError(f"{name} needs a temperature and a mass column; it has {', '.join(table.columns)}")
    T, m = table.data["temp"] + 273.15, table.data["mass"]
    ok = np.isfinite(T) & np.isfinite(m)
    t = table.data.get("time")
    if t is not None:
        ok &= np.isfinite(t)
        t = t[ok]
    T, m = T[ok], m[ok]
    if len(T) < 20:
        raise ToolError(f"{name} has only {len(T)} usable rows")
    if t is not None and np.ptp(t) > 0:
        inner = (T > np.quantile(T, 0.15)) & (T < np.quantile(T, 0.85))
        found = float(np.polyfit(t[inner], T[inner], 1)[0]) * 60
        if found <= 0:
            raise ToolError(f"{name}: the temperature does not rise with time")
        if rate and abs(found - rate) > 0.1 * rate:
            raise ToolError(f"{name}: its time column gives {found:.3g} K/min, not {rate:g} K/min; check the time unit")
        rate = rate or float(f"{found:.3g}")
    if not rate:
        raise ToolError(f"{name} has no time column: ask the user for its heating rate in K/min")
    order = np.argsort(T, kind="stable")
    T, m = T[order], m[order]
    grid = np.arange(np.ceil(T[0]), np.floor(T[-1]), 2.0)
    if len(grid) < 50:
        raise ToolError(f"{name} covers only {T[0] - 273.15:.0f} to {T[-1] - 273.15:.0f} °C")
    idx = np.clip(np.rint((T - grid[0]) / 2).astype(int), 0, len(grid) - 1)      # mean of each 2 K step against noise
    count = np.bincount(idx, minlength=len(grid))
    mean = np.bincount(idx, weights=m, minlength=len(grid)) / np.maximum(count, 1)
    m = np.interp(grid, grid[count > 0], mean[count > 0])
    m = m / m[:3].mean()
    up = np.maximum.accumulate(m[::-1])[::-1]                 # the mean of the two monotonic envelopes
    m = (np.minimum.accumulate(m) + up) / 2
    if m[0] - m[-1] < 0.02:
        raise ToolError(f"{name}: the mass falls by less than 2 %")
    return Curve(name, rate / 60, grid, m / m[0], float(m[-1] / m[0]))


def conversion(T: np.ndarray, beta: float, k_peak: float, T_peak: float, E: float, n: float) -> np.ndarray:
    """Converted fraction of an nth-order reaction at a constant heating rate."""
    k = k_peak * np.exp(-E / R * (1 / T - 1 / T_peak))
    x = np.concatenate([[0.0], np.cumsum((k[1:] + k[:-1]) / 2 * np.diff(T))]) / beta
    if abs(n - 1) < 1e-4:
        return 1 - np.exp(-x)
    return 1 - np.maximum(1 + (n - 1) * x, 0) ** (1 / (1 - n))


def predict(reactions: list[dict], T: np.ndarray, beta: float, residue: float) -> np.ndarray:
    """Mass fraction left, from reactions with keys A (1/s, for conversion), E, n and share."""
    fine = np.linspace(T[0], T[-1], 4 * len(T))
    lost = sum(r["share"] * conversion(fine, beta, r["A"] * np.exp(-r["E"] / R / 700), 700.0, r["E"], r["n"]) for r in reactions)
    return np.interp(T, fine, 1 - (1 - residue) * lost)


def fit_reactions(curves: list[Curve], count: int) -> tuple[list[dict], float]:
    """Fit `count` independent parallel reactions to mass and mass loss rate of all curves; returns the rms mass error too."""
    from scipy.optimize import least_squares
    beta0 = float(np.exp(np.mean([np.log(c.beta) for c in curves])))
    rates = [-np.gradient(c.m, c.T) for c in curves]
    lost = [1 - c.residue for c in curves]
    total = np.mean([np.interp(np.arange(300, 1300, 2.0), c.T, r / x, 0, 0) for c, r, x in zip(curves, rates, lost)], axis=0)
    cumulative = np.cumsum(total) / total.sum()

    def unpack(p):
        Tp, E, n = p[:count] * 100, p[count:2 * count] * 1e5, p[2 * count:3 * count]
        w = np.abs(np.append(p[3 * count:], 1.0))
        w = w / w.sum()
        return [(E[i] * beta0 / R / Tp[i] ** 2, Tp[i], E[i], n[i], w[i]) for i in range(count)]

    def errors(p):
        parts, out = unpack(p), []
        for c, r, x in zip(curves, rates, lost):
            m = 1 - x * sum(w * conversion(c.T, c.beta, kp, Tp, E, n) for kp, Tp, E, n, w in parts)
            out += [(m - c.m) / x, 0.5 * (-np.gradient(m, c.T) - r) / r.max()]
        return np.concatenate(out)

    low = [4.0] * count + [E_RANGE[0] / 1e5] * count + [N_RANGE[0]] * count + [0.02] * (count - 1)
    high = [13.0] * count + [E_RANGE[1] / 1e5] * count + [N_RANGE[1]] * count + [50.0] * (count - 1)
    rng, best = np.random.default_rng(0), None
    for start in range(4 if count == 1 else 8 * count):
        q = np.sort(rng.uniform(0.05, 0.95, count)) if start else (np.arange(count) + 0.5) / count
        Tp = np.interp(q, cumulative, np.arange(300, 1300, 2.0)) / 100
        p0 = np.concatenate([Tp, rng.uniform(0.8, 2.5, count), rng.uniform(0.8, 2.0, count), np.ones(count - 1)])
        s = least_squares(errors, np.clip(p0, low, high), bounds=(low, high), max_nfev=60)
        if best is None or s.cost < best.cost:
            best = s
    reactions = [{"A": kp * np.exp(E / R / Tp), "E": E, "n": n, "share": w, "T_peak": Tp} for kp, Tp, E, n, w in unpack(best.x)]
    reactions = sorted(rounded(reactions), key=lambda r: r["T_peak"])
    return reactions, max(rms(reactions, c) for c in curves)


def rounded(reactions: list[dict]) -> list[dict]:
    """Digits as written to the file; A is worked out again so that rounding E and n does not move the reaction."""
    out = []
    shares = [round(r["share"], 3) for r in reactions]
    shares[int(np.argmax(shares))] += round(1 - sum(shares), 3)
    for r, w in zip(reactions, shares):
        E = round(r["E"], -2)
        out.append({"A": float(f"{r['A'] * np.exp((E - r['E']) / R / r['T_peak']):.4g}"), "E": E, "n": round(r["n"], 2),
                    "share": round(w, 3), "T_peak": r["T_peak"]})
    return out


def rms(reactions: list[dict], c: Curve) -> float:
    return float(np.sqrt(np.mean((predict(reactions, c.T, c.beta, c.residue) - c.m) ** 2)))


def kas(curves: list[Curve]) -> dict:
    """Activation energy against conversion by the KAS method of FireSciPy, in kJ/mol."""
    import pandas as pd
    import firescipy.pyrolysis.kinetics as fk
    db = fk.initialize_investigation_skeleton("sample", signal={"name": "Mass", "unit": "-"})
    by_rate: dict[float, list[Curve]] = {}
    for c in curves:
        by_rate.setdefault(c.beta * 60, []).append(c)
    for rate, group in by_rate.items():
        key = f"{rate:g}"
        for i, c in enumerate(group):
            frame = pd.DataFrame({"Time": (c.T - c.T[0]) / c.beta, "Temperature": c.T, "Mass": c.m})
            fk.add_constant_heating_rate_tga(db, key, f"r{i}", frame, "integral", [rate, "K/min"])
        fk.combine_repetitions(db, key)
    fk.compute_conversion(db)
    fk.compute_conversion_levels(db, np.linspace(0.1, 0.9, 17))
    fk.compute_Ea_KAS(db)
    r = db["experiments"]["TGA"]["Ea_results_KAS"]
    E = r["Ea"].to_numpy() / 1e3
    return {"mean": E.mean(), "min": E.min(), "max": E.max(), "spread": np.ptp(E) / E.mean(), "worst_r2": r["R_squared"].min()}


def fds_A(A: float, n: float, share: float, density: float) -> float:
    """A for the MATL line. FDS 6.7.8 and later multiplies it by the component density in kg/m3 to the power N_S."""
    return A * (share * density) ** (1 - n)


# ── cone ──

def cone_curve(name: str, table: Table, ignition: float | None) -> tuple[np.ndarray, np.ndarray, float, bool]:
    """(time since ignition, HRR per area, ignition time, whether that time was estimated)."""
    if "time" not in table.data or "hrr" not in table.data:
        raise ToolError(f"{name} needs a time and an HRR column; it has {', '.join(table.columns)}")
    t, q = table.data["time"], table.data["hrr"]
    ok = np.isfinite(t) & np.isfinite(q)
    t, q = t[ok], np.maximum(q[ok], 0)
    if len(t) < 10 or np.any(np.diff(t) <= 0):
        raise ToolError(f"{name}: at least 10 rows with rising time are needed")
    energy = np.concatenate([[0], np.cumsum((q[1:] + q[:-1]) / 2 * np.diff(t))])
    if energy[-1] <= 0:
        raise ToolError(f"{name} contains no heat release")
    estimated = ignition is None
    if estimated:       # as in the SPyro validation cases of the FDS repository
        ignition = float(t[np.flatnonzero(energy < 1e-3 * energy[-1])[-1]])
    if not t[0] <= ignition < t[-1]:
        raise ToolError(f"{name}: ignition at {ignition:g} s is outside the data, {t[0]:g} to {t[-1]:g} s")
    end = float(t[np.searchsorted(energy, 0.999 * energy[-1])])
    if end <= ignition:
        raise ToolError(f"{name}: almost all heat is released before ignition at {ignition:g} s")
    keep = (t > ignition) & (t <= end)
    ts = np.concatenate([[ignition], t[keep]])
    return ts - ignition, np.concatenate([[np.interp(ignition, t, q)], q[keep]]), ignition, estimated


def thin(t: np.ndarray, q: np.ndarray, tolerance: float) -> tuple[np.ndarray, np.ndarray]:
    """Fewest points that stay within `tolerance` of the curve, scaled to keep its area."""
    keep, todo = {0, len(t) - 1}, [(0, len(t) - 1)]
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        gap = np.abs(q[a + 1:b] - np.interp(t[a + 1:b], [t[a], t[b]], [q[a], q[b]]))
        k = a + 1 + int(gap.argmax())
        if gap.max() > tolerance:
            keep.add(k)
            todo += [(a, k), (k, b)]
    i = sorted(keep)
    return t[i], q[i] * np.trapezoid(q, t) / np.trapezoid(q[i], t[i])


# ── tools ──

class PyrolysisTools(Toolset):
    """Tools on the files of `lab_data_dir`. They write inputs through the scratch folder of `fds`."""

    NAMES = ("list_lab_files", "fit_tga", "cone_to_spyro")
    # Properties and conditions that must come from the user or a file name, not from the model
    MEASURED = ("density_kg_m3", "conductivity_W_mK", "specific_heat_kJ_kgK", "thickness_mm", "ignition_temperature_C",
                "heating_rates_K_min", "heat_fluxes_kW_m2", "ignition_times_s")

    def __init__(self, cfg: Config, fds: FdsRunner):
        super().__init__(cfg)
        self.fds = fds
        self.user_text = ""       # everything the user has written about this task

    def _folder(self) -> Path:
        if not self.cfg.lab_data_dir:
            raise ToolError("lab_data_dir is not set in config.toml")
        base = check_local_path(str(self.cfg.lab_data_dir))
        if not base.is_dir():
            raise ToolError(f"the folder for laboratory data does not exist: {base}")
        return base

    def _paths(self, names: list[str]) -> list[Path]:
        base, out = self._folder(), []
        for n in names:
            p = check_local_path(str(base / n))
            if not p.resolve().is_relative_to(base.resolve()) or p.suffix.lower() not in SUFFIXES or not p.is_file():
                raise ToolError(f"{n} is not a data file of the laboratory folder: call list_lab_files")
            out.append(p)
        if not 1 <= len(out) <= MAX_FILES or len(set(out)) < len(out):
            raise ToolError(f"give 1 to {MAX_FILES} different files")
        return out

    def _stated(self, names: list[str], meta: list[dict] = (), **values) -> None:
        """Refuse values that the user has not given: a model fills gaps with plausible numbers."""
        known = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", self.user_text + " " + " ".join(names))]
        known += [float(v) for m in meta for v in m.values() if isinstance(v, (int, float))]
        for key, v in values.items():
            for x in v if isinstance(v, list) else [v]:
                if x and not any(abs(x - y) <= 1e-3 * abs(x) for k in known for y in (k, k * 1e3, k / 1e3, k - 273.15, k - 273)):
                    raise ToolError(f"{key}={x:g} was not given: do not assume it, ask the user")

    def _plot(self, name: str, draw) -> str:
        from matplotlib.figure import Figure
        fig = Figure(figsize=(7, 4.2), layout="constrained")
        draw(fig.add_subplot())
        self.cfg.plots_dir.mkdir(parents=True, exist_ok=True)
        f = self.cfg.plots_dir / f"{name}_{time.time_ns()}.png"
        fig.savefig(f, dpi=130)
        return str(f)

    def list_lab_files(self) -> dict:
        """List the TGA and cone calorimeter files of the user's laboratory folder with their columns."""
        base = self._folder()
        files = sorted(p for p in base.rglob("*") if p.suffix.lower() in SUFFIXES and p.is_file())
        out = []
        for p in files[:12]:
            try:
                t = read_table(p)
                kind = "cone" if "hrr" in t.data else "TGA" if {"temp", "mass"} <= set(t.data) else "unknown"
                out.append({"file": p.relative_to(base).as_posix(), "kind": kind, "columns": t.columns[:8]})
            except Exception as e:
                out.append({"file": p.relative_to(base).as_posix(), "error": str(e)[:100]})
        return {"quantity": "laboratory files", "source_file": str(base), "result": {"count": len(files), "files": out},
                "warnings": [f"only the first 12 of {len(files)} files are shown"] if len(files) > 12 else []}

    def fit_tga(self, name: str, files: list[str], density_kg_m3: float, heating_rates_K_min: list[float] | None = None,
                reactions: int = 0, mass_column: str = "") -> dict:
        """Fit pyrolysis kinetics (A, E, N_S, residue) to TGA curves and write them as MATL lines in an FDS input for a TGA check.

        Args:
            name: Name of the material and of the input file: letters, digits, _ and -, without a folder.
            files: File names from list_lab_files, all of the same material and atmosphere.
            density_kg_m3: Density of the material as given by the user; FDS needs it to scale A.
            heating_rates_K_min: One rate per file in K/min, only for files without a time column.
            reactions: Number of parallel reactions, 1 to 3; 0 chooses it from the quality of the fit.
            mass_column: Name of the mass column if it is not recognised.
        """
        if density_kg_m3 <= 0 or not 0 <= reactions <= MAX_REACTIONS:
            raise ToolError(f"the density must be positive and reactions 0 to {MAX_REACTIONS}")
        paths, given = self._paths(files), heating_rates_K_min or []
        if given and (len(given) != len(paths) or min(given) <= 0):
            raise ToolError("give one positive heating rate per file")
        self._stated(files, density_kg_m3=density_kg_m3, heating_rates_K_min=given)
        tables = [read_table(p, {"mass": mass_column}) for p in paths]
        curves = [tga_curve(p.name, t, given[i] if given else None) for i, (p, t) in enumerate(zip(paths, tables))]
        notes = [f"{p.name}: {n}" for p, t in zip(paths, tables) for n in t.notes if "no unit" in n]
        rates = sorted({c.beta * 60 for c in curves})
        residue = round(float(np.mean([c.residue for c in curves])), 3)

        iso = kas(curves) if len(rates) > 1 else None
        fits = {k: fit_reactions(curves, k) for k in ([reactions] if reactions else [1])}
        while not reactions and (k := max(fits)) < MAX_REACTIONS and fits[k][1] > GOOD_FIT:
            fits[k + 1] = fit_reactions(curves, k + 1)
            if fits[k + 1][1] > 0.7 * fits[k][1]:          # not worth three more parameters
                del fits[k + 1]
                break
        best, error = fits[max(fits)]

        unused = None
        if len(rates) > 2:            # how well does a fit without the fastest rate predict it?
            fast = [c for c in curves if c.beta * 60 == rates[-1]]
            trial = fit_reactions([c for c in curves if c.beta * 60 < rates[-1]], len(best))[0]
            unused = max(rms(trial, c) for c in fast)

        if len(rates) == 1:
            notes.append("one heating rate only: many pairs of A and E fit equally well; use at least three rates")
        elif len(rates) == 2:
            notes.append("two heating rates only: E is weakly determined; ICTAC recommends three or more")
        if iso and iso["spread"] > SINGLE_STEP_SPREAD:
            notes.append("E varies with conversion by more than 20 %: more than one reaction step takes place")
        if error > 2 * GOOD_FIT:
            notes.append("the fit is poor: look at the plot before using it")
        if np.ptp([c.residue for c in curves]) > 0.05:
            notes.append("the residues of the curves differ by more than 0.05; their mean is used")
        if any(r["E"] <= E_RANGE[0] * 1.01 or r["E"] >= E_RANGE[1] * 0.99 or r["n"] <= N_RANGE[0] + 0.01 or r["n"] >= N_RANGE[1] - 0.01
               for r in best):
            notes.append("a parameter lies at the limit of its allowed range: the fit is not reliable")
        notes.append("TGA gives no heat of reaction, conductivity or specific heat: those lines are placeholders")

        text = tga_input(name, best, residue, density_kg_m3, rates[len(rates) // 2])
        made = self.fds.write_fds(name, text, overwrite=self.fds._file(name) in self.fds.written)

        def draw(ax):
            for i, c in enumerate(curves):
                ax.plot(c.T - 273.15, c.m, color=f"C{i}", label=f"{c.beta * 60:g} K/min, {c.name}")
                ax.plot(c.T - 273.15, predict(best, c.T, c.beta, c.residue), "--", color=f"C{i}")
            ax.set(xlabel="Temperature (°C)", ylabel="Mass / initial mass (-)", title=f"{name}: measured (solid) and fitted (dashed)")
            ax.legend(fontsize=8)

        result = {"file": made["source_file"], "png": self._plot(name, draw), "residue_fraction": residue,
                  "heating_rates_K_min": [num(x) for x in rates], "rms_mass_error": round(error, 4),
                  "reactions": [{"share": r["share"], "A_in_file": f"{fds_A(r['A'], r['n'], r['share'], density_kg_m3):.4E}",
                                 "A_per_s_normalised": f"{r['A']:.4E}", "E_kJ_mol": r["E"] / 1e3, "N_S": r["n"]} for r in best]}
        if unused is not None:
            result["prediction_of_unused_rate"] = {"rate_K_min": num(rates[-1]), "rms_mass_error": round(unused, 4)}
        if iso:
            result["E_by_KAS_kJ_mol"] = {k: round(iso[k], 1) for k in ("mean", "min", "max")} | {"worst_R2": round(iso["worst_r2"], 3)}
        return {"quantity": "pyrolysis kinetics", "source_file": ", ".join(files), "result": result, "warnings": notes}

    def cone_to_spyro(self, name: str, files: list[str], thickness_mm: float, density_kg_m3: float, conductivity_W_mK: float,
                      specific_heat_kJ_kgK: float, ignition_temperature_C: float, heat_fluxes_kW_m2: list[float] | None = None,
                      ignition_times_s: list[float] | None = None, hrr_column: str = "") -> dict:
        """Turn cone calorimeter curves into a SURF with RAMP_Q and REFERENCE_HEAT_FLUX (SPyro model) in an FDS test input.

        Args:
            name: Name of the surface and of the input file: letters, digits, _ and -, without a folder.
            files: File names from list_lab_files, all of the same material and thickness.
            thickness_mm: Thickness of the tested samples as given by the user.
            density_kg_m3: Density as given by the user.
            conductivity_W_mK: Conductivity as given by the user.
            specific_heat_kJ_kgK: Specific heat as given by the user.
            ignition_temperature_C: Ignition temperature as given by the user.
            heat_fluxes_kW_m2: Heat flux of each file, if the files do not contain it.
            ignition_times_s: Time to ignition of each file, if measured.
            hrr_column: Name of the HRR column if it is not recognised.
        """
        if min(thickness_mm, density_kg_m3, conductivity_W_mK, specific_heat_kJ_kgK) <= 0:
            raise ToolError("thickness, density, conductivity and specific heat must be positive")
        paths = self._paths(files)
        tables = [read_table(p, {"hrr": hrr_column}) for p in paths]
        meta = [t.meta for t in tables]
        for key, v in (("heat_fluxes_kW_m2", heat_fluxes_kW_m2), ("ignition_times_s", ignition_times_s)):
            if v and (len(v) != len(paths) or min(v) < 0):
                raise ToolError(f"{key}: give one value per file")
        in_name = [re.search(r"(\d+(?:\.\d+)?)[ _-]?kW", p.name, re.I) for p in paths]
        fluxes = heat_fluxes_kW_m2 or [m.get("Heat flux (kW/m²)") or (float(n[1]) if n else None) for m, n in zip(meta, in_name)]
        if not all(isinstance(x, (int, float)) and x > 0 for x in fluxes):
            raise ToolError("the heat flux of each file is needed: ask the user")
        self._stated(files, meta, thickness_mm=thickness_mm, density_kg_m3=density_kg_m3, conductivity_W_mK=conductivity_W_mK,
                     specific_heat_kJ_kgK=specific_heat_kJ_kgK, ignition_temperature_C=ignition_temperature_C,
                     heat_fluxes_kW_m2=list(fluxes), ignition_times_s=ignition_times_s or [])
        if len(set(fluxes)) < len(fluxes):
            raise ToolError("two files have the same heat flux: give one representative curve per flux")
        ignition = ignition_times_s or [m.get("Time to ignition (s)") for m in meta]
        notes = [f"{p.name}: {n}" for p, t in zip(paths, tables) for n in t.notes if "no unit" in n]
        curves = []
        for p, t, flux, start in sorted(zip(paths, tables, fluxes, ignition), key=lambda x: x[2]):
            ts, q, start, estimated = cone_curve(p.name, t, start if isinstance(start, (int, float)) else None)
            if estimated:
                notes.append(f"{p.name}: ignition taken at {start:g} s, where 0.1 % of the heat was released")
            curves.append((float(flux), ts, q, *thin(ts, q, 0.02 * q.max()), start))
        if len(curves) == 1:
            notes.append("one heat flux only: FDS scales it to all others, and nothing here tests that")
        notes.append("the scaling depends on HEAT_OF_COMBUSTION, soot yield and radiative fraction of REAC: use the fuel of your model")

        text = cone_input(name, curves, thickness_mm / 1e3, density_kg_m3, conductivity_W_mK, specific_heat_kJ_kgK, ignition_temperature_C)
        made = self.fds.write_fds(name, text, overwrite=self.fds._file(name) in self.fds.written)

        def draw(ax):
            for i, (flux, ts, q, tr, qr, _) in enumerate(curves):
                ax.plot(ts, q, color=f"C{i}", alpha=0.5, label=f"{flux:g} kW/m²")
                ax.plot(tr, qr, "o--", ms=3, lw=1, color=f"C{i}")
            ax.set(xlabel="Time since ignition (s)", ylabel="HRR per area (kW/m²)", title=f"{name}: measured (line) and RAMP_Q (points)")
            ax.legend(fontsize=8)

        rows = [[flux, num(start), num(q.max()), num(np.trapezoid(q, ts) / 1e3), len(tr)] for flux, ts, q, tr, _, start in curves]
        mass = density_kg_m3 * thickness_mm / 1e3
        return {"quantity": "SPyro surface", "source_file": ", ".join(files), "warnings": notes, "result": {
            "file": made["source_file"], "png": self._plot(name, draw),
            "curves": {"columns": ["heat_flux_kW/m2", "ignition_s", "peak_HRR_kW/m2", "heat_released_MJ/m2", "ramp_points"], "rows": rows},
            "heat_released_per_sample_mass_MJ_kg": num(max(r[3] for r in rows) / mass)}}


def summary(out: dict) -> str:
    """The values of a fit_tga or cone_to_spyro result as text for the user, so that no model has to copy them."""
    r, cite = out["result"], f"[tool:{out['tool_call_id']}]"
    if "reactions" in r:
        lines = [f"Fitted to {', '.join(f'{x:g}' for x in r['heating_rates_K_min'])} K/min {cite}:", "",
                 "| Reaction | Mass share | A in the file | A, normalised (1/s) | E (kJ/mol) | N_S |", "|---|---|---|---|---|---|"]
        lines += [f"| {i} | {x['share']:g} | {x['A_in_file']} | {x['A_per_s_normalised']} | {x['E_kJ_mol']:g} | {x['N_S']:g} |"
                  for i, x in enumerate(r["reactions"], 1)]
        lines += ["", f"- Residue: {r['residue_fraction']:g} of the initial mass", f"- Error of the mass fraction (rms, worst curve): {r['rms_mass_error']:g}"]
        if p := r.get("prediction_of_unused_rate"):
            lines.append(f"- Error at {p['rate_K_min']:g} K/min when that rate is left out of the fit: {p['rms_mass_error']:g}")
        if k := r.get("E_by_KAS_kJ_mol"):
            lines.append(f"- E by the KAS method (FireSciPy), 10 to 90 % conversion: mean {k['mean']:g}, range {k['min']:g} to {k['max']:g} kJ/mol")
        lines.append("- \"A in the file\" already contains the density term of FDS and holds only for the DENSITY given")
    else:
        lines = [f"Cone curves {cite}:", "", "| Heat flux (kW/m²) | Ignition (s) | Peak HRR (kW/m²) | Heat released (MJ/m²) | Points on the ramp |", "|---|---|---|---|---|"]
        lines += ["| " + " | ".join(f"{x:.4g}" for x in row) + " |" for row in r["curves"]["rows"]]
        lines += ["", f"- Heat released per mass of sample, highest curve: {r['heat_released_per_sample_mass_MJ_kg']:.3g} MJ/kg"]
    return "\n".join([*lines, *(f"- **Note:** {w}" for w in out["warnings"]), "", f"Plot: {r['png']}"])


# ── FDS inputs ──

def _records(kind: str, *parts: str) -> str:
    return f"&{kind} " + ",\n      ".join(parts) + " /"


def tga_input(name: str, reactions: list[dict], residue: float, density: float, rate: float) -> str:
    """Input whose only purpose is FDS's own TGA calculation with the fitted MATL lines."""
    ids = [f"{name}_{i}" for i in range(1, len(reactions) + 1)] if len(reactions) > 1 else [name]
    out = [f"&HEAD CHID='{name}', TITLE='TGA check of fitted kinetics' /",
           "&MESH IJK=3,3,3, XB=0.0,0.3,0.0,0.3,0.0,0.3 /", "&TIME T_END=1. /", "&REAC FUEL='PROPANE' /", "",
           "! A is scaled for the reaction rate of FDS 6.7.8 and later, A*rho_s**N_S*exp(-E/RT): it holds only for this DENSITY.",
           "! PLACEHOLDERS, to be replaced by measured values: CONDUCTIVITY, SPECIFIC_HEAT, HEAT_OF_REACTION and the fuel SPEC_ID."]
    for i, r in zip(ids, reactions):
        parts = [f"ID='{i}'", f"DENSITY={density:g}", "CONDUCTIVITY=0.2", "SPECIFIC_HEAT=1.5", "N_REACTIONS=1",
                 f"A={fds_A(r['A'], r['n'], r['share'], density):.4E}", f"E={r['E']:.4E}", f"N_S={r['n']:g}", "HEAT_OF_REACTION=0.",
                 f"NU_SPEC={1 - residue:.3f}", "SPEC_ID='PROPANE'"]
        if residue > 0:
            parts += [f"NU_MATL={residue:.3f}", f"MATL_ID='{name}_RESIDUE'"]
        out.append(_records("MATL", *parts))
    if residue > 0:
        out.append(_records("MATL", f"ID='{name}_RESIDUE'", f"DENSITY={density * residue:.4g}", "CONDUCTIVITY=0.2", "SPECIFIC_HEAT=1.5"))
    n = len(ids)
    out += ["", _records("SURF", "ID='SAMPLE'", f"MATL_ID(1,1:{n})=" + ",".join(f"'{i}'" for i in ids),
                         f"MATL_MASS_FRACTION(1,1:{n})=" + ",".join(f"{r['share']:g}" for r in reactions), "THICKNESS(1)=0.001",
                         "TGA_ANALYSIS=T", f"TGA_HEATING_RATE={rate:g}", "TGA_FINAL_TEMPERATURE=800."),
            "&VENT XB=0.1,0.2,0.1,0.2,0.0,0.0, SURF_ID='SAMPLE' /", "&TAIL /"]
    return "\n".join(out)


def cone_input(name: str, curves: list[tuple], thickness: float, density: float, k: float, cp: float, t_ign: float) -> str:
    """The SPyro surface, and one sample per tested flux that is predicted from the other curves."""
    ramps = [f"{name}_{c[0]:g}".replace(".", "p") for c in curves]
    end = max(c[1][-1] for c in curves)

    def surf(surface: str, use: list[int], *more: str) -> str:
        return _records("SURF", f"ID='{surface}'", "HRRPUA=1.", *more, "RAMP_Q=" + ",".join(f"'{ramps[i]}'" for i in use),
                        "REFERENCE_HEAT_FLUX=" + ",".join(f"{curves[i][0]:g}" for i in use),
                        "REFERENCE_THICKNESS=" + ",".join([f"{thickness:g}"] * len(use)), f"MATL_ID='{name}_MATL'", f"THICKNESS={thickness:g}")

    n = len(curves)
    out = [f"&HEAD CHID='{name}', TITLE='SPyro surface from cone data, with solid-phase test' /",
           f"&MESH IJK={n + 1},3,3, XB=0.0,{(n + 1) / 10:g},0.0,0.3,0.0,0.3 /", f"&TIME T_END={end:.0f}., DT=1. /",
           "&MISC SOLID_PHASE_ONLY=T /", "&REAC FUEL='PROPANE' /  replace by the fuel of the material", "",
           "! For your model: copy the next two records and the RAMP lines.",
           _records("MATL", f"ID='{name}_MATL'", f"DENSITY={density:g}", f"CONDUCTIVITY={k:g}", f"SPECIFIC_HEAT={cp:g}"),
           surf(name, list(range(n)), f"IGNITION_TEMPERATURE={t_ign:g}")]
    for ramp, (_, _, _, t, q, _) in zip(ramps, curves):
        out += [f"&RAMP ID='{ramp}', T={a:.2f}, F={b:.1f} /" for a, b in zip(t, q)] + [f"&RAMP ID='{ramp}', T={t[-1] + 1:.2f}, F=0. /"]
    out += ["", "! Test only: samples burn from t=0 at each tested flux" + (", predicted from the other curves." if n > 1 else "."),
            "! HEAT_TRANSFER_COEFFICIENT=0 belongs to this test and must not go into your model."]
    for i, c in enumerate(curves):
        others = [j for j in range(n) if j != i] or [0]
        out += [surf(f"TEST_{c[0]:g}", others, "IGNITION_TEMPERATURE=-273.", f"EXTERNAL_FLUX={c[0]:g}", "HEAT_TRANSFER_COEFFICIENT=0."),
                f"&VENT XB={i / 10:g},{(i + 1) / 10:g},0.1,0.2,0.0,0.0, SURF_ID='TEST_{c[0]:g}' /",
                f"&DEVC ID='HRRPUA_{c[0]:g}', XYZ={i / 10 + 0.05:g},0.15,0.0, IOR=3, QUANTITY='HRRPUA' /"]
    out += [f"&VENT XB={n / 10:g},{(n + 1) / 10:g},0.1,0.2,0.0,0.0, SURF_ID='{name}' /", "&TAIL /"]
    return "\n".join(out)
