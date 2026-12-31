"""Rubrics in code: each returns the list of things that are wrong with an answer."""

from __future__ import annotations

import re

from eval.ground_truth import analysis as truth
from eval.ground_truth.raw_fds import Case
from fds_agent import guard
from fds_agent.agent import input_changes
from fds_agent.fds_runner import contents, scan
from fds_agent.fire import cut_off
from fds_agent.layout import tidy
from fds_agent.tools import ToolError

REL_TOL, ABS_TOL = 0.01, 0.05
WARNINGS = ("**Not verified**", "**DOES NOT MATCH", "**FAILING INPUT", "**UNCHECKED INPUT")


def body(text: str) -> str:
    """The model's own words, without citations and the sources added by the program."""
    return re.sub(r"\[(?:tool|doc):\w+\]", " ", text.split("\n\nSources:\n")[0].split("\n\n**Not verified**")[0])


def states(text: str, value: float, unit: str) -> bool:
    """Is this value in the text, in its unit, a multiple of it, or in a table without units?"""
    family, factor = guard.UNITS.get(unit, (unit, 1))
    for n in guard.numbers(guard.normalise(body(text))):
        f, k = guard.UNITS.get(n.unit, (family, factor)) if n.unit else (family, factor)
        if f == family and abs(n.value * k / factor - value) <= max(REL_TOL * abs(value), ABS_TOL):
            return True
    return False


def _said(pattern: str, text: str) -> bool:
    """A pattern written without capitals is a word of the language, which may start a sentence or a heading; FDS names keep their case."""
    plain = not re.search(r"[A-Z]", re.sub(r"\\.|\(\?[a-zA-Z]+\)", "", pattern))
    return bool(re.search(pattern, text, re.I if plain else 0))


def _unindexed(body_: str) -> str:
    """A record with the index of an array left out, so that THICKNESS(1)=0.012 is read like THICKNESS=0.012."""
    return re.sub(r"\b([A-Z][A-Z0-9_]*)\s*\(\s*[\d:,\s]*\)\s*=", r"\1=", body_)


def grade_docs(item: dict, text: str) -> list[str]:
    return [f"lacks {m}" for m in item["must"] if not _said(m, body(text))]


def grade_analysis(item: dict, text: str, case: Case, plots: int) -> tuple[list[str], int, int]:
    """(problems, values found, values expected)."""
    out, found = [], 0
    for t in item["truth"]:
        value, unit = truth.value(case, t)
        if states(text, value, unit):
            found += 1
        else:
            out.append(f"{t['fn']} {value:g} {unit} is not in the answer")
    says = item["says"]
    if says and says.startswith("@hottest:"):
        says = re.escape(truth.hottest(case, f"*{says[9:]}*"))
    if says and not re.search(says, body(text)):
        out.append(f"lacks {says}")
    if item["plot"] and not plots:
        out.append("no plot was made")
    return out, found, len(item["truth"])


def _real(body_: str, name: str) -> float | None:
    m = re.search(rf"\b{name}\s*=\s*([-+.\d][-+.\deE]*)", body_, re.I)
    return float(m[1]) if m else None


def grade_input(item: dict, text: str | None, passed: bool | None) -> list[str]:
    """Is the written file accepted by FDS and does it hold what the specification asks for?"""
    if text is None:
        return ["no file was written"]
    try:
        records = scan(text)
        found = contents(records)
    except (ToolError, ValueError) as e:
        return [f"the file cannot be read: {e}"]
    groups = [r.group.upper() for r in records]
    out = [] if passed is item["check"] else [f"set-up check {passed}, expected {item['check']}"]
    out += [f"fewer than {n} &{g}" for g in sorted(set(item["groups"])) if groups.count(g) < (n := item["groups"].count(g))]
    out += [f"no &{g} with {rx}" for g, rx in item["has"] if not any(r.group.upper() == g and (re.search(rx, r.body) or re.search(rx, _unindexed(r.body))) for r in records)]

    def close(a, b):
        return a is not None and abs(a - b) <= max(0.01 * abs(b), 1e-3)

    if kw := item.get("fire_kW"):
        fire = found["total_fire_kW"]
        if not close(fire, kw):
            out.append(f"the fire is {fire:g} kW, not {kw:g} kW")
    if item["check"]:                   # FDS accepts these without a word
        out += [f'the slash in "{b}" cuts the record off' for b, _ in cut_off(text)]
        out += [f"the VENT of {v['surface']} has no area" for v in found.get("no_area", [])]
        if not item.get("repair_of"):
            out += tidy(text, item.get("specification", ""))[1]
    if (n := item.get("fires")) and (burning := sum("fire_kW" in v for v in found.get("vents", []))) != n:
        out.append(f"{burning} burning surfaces, not {n}")
    if end := item.get("t_end"):
        got = next((_real(r.body, "T_END") for r in records if r.group.upper() == "TIME"), None)
        if not close(got, end):
            out.append(f"T_END is {got}, not {end}")
    if (cell := item.get("cell_m")) and not all(close(c, cell) for c in found.get("cell_m", [0])):
        out.append(f"cells of {found.get('cell_m')} m, not {cell}")
    vents = [v for v in contents_vents(records) if (v["surface"] or "").upper() == "OPEN"]
    for w, h in item.get("openings", []):
        hit = next((v for v in vents if close(v.get("size_z_m"), h) and close(v.get("size_x_m", v.get("size_y_m")), w)
                    and ("sill_m" not in item or close(v["z_m"][0], item["sill_m"]))), None)
        if hit:
            vents.remove(hit)
        else:
            out.append(f"no opening of {w:g} m x {h:g} m")
    if n := item.get("open_sides"):
        several = sum(r.group.upper() == "MESH" for r in records) > 1      # with one mesh, MB is among the vents already
        sides = {v["plane"] for v in vents} | {m[1].upper() for r in records if several and r.group.upper() == "VENT" and "OPEN" in r.body
                                              and (m := re.search(r"\bMB\s*=\s*['\"](\w+)", r.body))}
        if len(sides) < n:
            out.append(f"{len(sides)} open sides, not {n}")
    if item.get("repair_of"):
        # 300. and 300.0 are the same number
        plain = [re.sub(r"(?<![\w'.])\d+\.\d*(?![\w'])", lambda m: f"{float(m[0]):g}", t) for t in (item["repair_of"], text)]
        extra = [ln for ln in input_changes(*plain).splitlines() if ln.strip("+- ")]
        if extra:
            out.append(f"differs from the intended file: {extra}")
    return out


def contents_vents(records) -> list[dict]:
    """All flat vents, with the mesh, so that DB='ZMAX' is found on its plane."""
    return contents(records, full=True).get("vents", [])
