"""Check that every number in an answer comes from a cited tool result or excerpt."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterator

REL_TOL, ABS_TOL = 0.01, 1e-3

_FAMILIES = {
    "power": {"MW": 1e6, "kW": 1e3, "W": 1}, "energy": {"MJ": 1e6, "kJ": 1e3, "J": 1},
    "flux": {"MW/m2": 1e6, "kW/m2": 1e3, "W/m2": 1}, "power density": {"MW/m3": 1e6, "kW/m3": 1e3, "W/m3": 1},
    "time": {"hours": 3600, "hour": 3600, "hrs": 3600, "h": 3600, "minutes": 60, "minute": 60, "mins": 60, "min": 60,
             "seconds": 1, "second": 1, "secs": 1, "sec": 1, "s": 1, "ms": 1e-3},
    "length": {"km": 1e3, "metres": 1, "metre": 1, "meters": 1, "meter": 1, "m": 1, "cm": 1e-2, "mm": 1e-3},
    "area": {"m2": 1, "cm2": 1e-4, "mm2": 1e-6}, "volume": {"m3": 1},
    "Celsius": {"°C": 1, "ºC": 1, "degC": 1, "C": 1}, "Kelvin": {"K": 1},
    "speed": {"m/s": 1}, "mass": {"kg": 1, "g": 1e-3}, "mass flow": {"kg/s": 1, "g/s": 1e-3},
    "mass flux": {"kg/m2/s": 1, "g/m2/s": 1e-3}, "density": {"kg/m3": 1, "g/m3": 1e-3},
    "pressure": {"kPa": 1e3, "Pa": 1}, "ratio": {"%": 1e-2, "percent": 1e-2, "per cent": 1e-2},
    "cells": {"cells": 1}, "meshes": {"meshes": 1, "mesh": 1}, "processes": {"processes": 1},
}
UNITS = {u: (family, factor) for family, units in _FAMILIES.items() for u, factor in units.items()}
_UNIT = "|".join(re.escape(u) for u in sorted(UNITS, key=len, reverse=True))
_NUMBER = r"\d{1,3}(?:[, ]\d{3})+(?:\.\d+)?(?!\d)|\d+(?:\.\d*)?|\.\d+"
_ALONE = re.compile(rf"(?<![\w.])(?P<sign>(?<![\w)\]])[-+])?(?P<num>{_NUMBER})(?:[eE](?P<e>[-+]?\d+)|\s*[x×*]\s*10\^?(?P<p>[-+]?\d+))?"
                    rf"(?!\.?\d)(?:[ \-]?(?P<unit>{_UNIT})(?![\w/]))?")
_KEY_UNITS = {"meshes": "meshes", "total_cells": "cells", "mpi_processes": "processes", "communication_share": "share",
              "load_imbalance_max_over_mean": "share"}
_LABELS = {"orientation", "slice_id", "busiest_process", "frames", "count", "return_code"}
DENIAL = re.compile(r"\b(no|none|not|never|cannot|outside|beyond|without|unavailable)\b|n't\b", re.I)
CITED = re.compile(r"\[(?:\w+:)?\s*(t\d+(?:\s*[,;]\s*(?:tool:)?\s*t\d+)*)\s*\]", re.I)
DOC = re.compile(r"\[docs?:?\s*(\d+(?:\s*[,;]\s*(?:doc:)?\s*\d+)*)\s*\]", re.I)


@dataclass
class Number:
    text: str
    value: float
    step: float           # size of the last digit given
    unit: str | None
    start: int


@dataclass
class Fact:
    value: float
    unit: str | None      # None when the source does not say
    loose: bool = False   # free text: accept the value in any unit of the family


def normalise(text: str) -> str:
    """Plain characters for units, signs and mark-up, so that one pattern reads them all."""
    text = re.sub(r"\\(?:text|mathrm|unit)\{([^}]*)\}", r"\1", text)
    text = re.sub(r"\\[,;! ]|[\u00a0\u2009\u202f]|~", " ", text).replace("$", "").replace("^\\circ", "°").replace("° C", "°C")
    text = text.replace("**", "").replace("\u2212", "-").replace("·s⁻¹", "/s").replace("·s^-1", "/s")
    text = text.translate(str.maketrans({"²": "2", "³": "3"}))
    text = re.sub(r"(m)\^\{?([23])\}?", r"\1\2", text)
    return re.sub(r"`([-+]?[\d.,]+(?:\s*[^`\s]{1,6})?)`", r"\1", text)


def normalise_citations(text: str) -> str:
    """[t1, t2] and [doc 1, 2] become [tool:t1][tool:t2] and [doc:1][doc:2]."""
    text = CITED.sub(lambda m: "".join(f"[tool:{i.lower()}]" for i in re.findall(r"t\d+", m[1], re.I)), text)
    return DOC.sub(lambda m: "".join(f"[doc:{i}]" for i in re.findall(r"\d+", m[1])), text)


def numbers(text: str) -> Iterator[Number]:
    """Numbers in normalised text; in "20 to 30 °C" and "20, 30 and 40 °C" the unit applies to all."""
    found = []
    for m in _ALONE.finditer(text):
        power = int(m["e"] or m["p"] or 0)
        digits = re.sub(r"[, ]", "", m["num"])
        decimals = len(digits.partition(".")[2])
        value = float(digits) * 10.0 ** power * (-1 if m["sign"] == "-" else 1)
        found.append((m, Number(m[0].strip(), value, 10.0 ** (power - decimals), m["unit"], m.start())))
    for (m, n), (after, last) in reversed(list(zip(found, found[1:]))):
        if n.unit is None and last.unit and re.fullmatch(r"\s*(?:-|–|—|to|and|or|,|, and)\s*", text[m.end():after.start()]):
            n.unit = last.unit
    return iter(n for _, n in found)


def facts_in_text(text: str) -> list[Fact]:
    return [Fact(n.value, n.unit, True) for n in numbers(normalise(text))]


def facts(result: Any, units: str | None = None, key: str = "") -> list[Fact]:
    """Numbers in a tool result with their units, taken from the key or the nearest `units`."""
    if isinstance(result, dict):
        own = result.get("units", units)
        columns, rows = result.get("columns"), result.get("rows")
        if isinstance(columns, list) and isinstance(rows, list):       # a table: the column gives the key
            cells = [f for row in rows for k, v in zip(columns, row)
                     for f in facts(v, row[columns.index("units")] if "units" in columns else own, k)]
            return cells + facts({k: v for k, v in result.items() if k not in ("columns", "rows")}, own)
        return [f for k, v in result.items() for f in facts(v, own, k)]
    if isinstance(result, list):
        return [f for v in result for f in facts(v, units, key)]
    if isinstance(result, str):
        return facts_in_text(result) if key in ("plane", "last_error", "messages") else []
    if isinstance(result, bool) or result is None or key in _LABELS:
        return []
    if key in _KEY_UNITS:
        return [Fact(float(result), _KEY_UNITS[key])]
    for suffix in ("_mm", "_m2", "_kW", "_m", "_s"):
        if key.endswith(suffix):
            return [Fact(float(result), suffix[1:])]
    unit = normalise(units).replace("^", "") if units else None
    return [Fact(float(result), unit if unit in UNITS else None)]


def matches(n: Number, f: Fact) -> bool:
    """Whether the number is the fact, correctly rounded to the digits shown."""
    if f.unit == "share":
        truths = [f.value / UNITS[n.unit][1]] if n.unit and UNITS[n.unit][0] == "ratio" else [] if n.unit else [f.value]
    elif n.unit is None or f.unit is None:
        truths = [f.value]
        if f.loose and n.unit:
            family, factor = UNITS[n.unit]
            truths += [f.value * x / factor for x in _FAMILIES[family].values()]
    else:
        (a, x), (b, y) = UNITS[n.unit], UNITS[f.unit]
        truths = [f.value * y / x] if a == b else []
    return any(abs(n.value - t) <= 0.5 * n.step * (1 + 1e-6) + 1e-9 and abs(n.value - t) <= max(REL_TOL * abs(t), ABS_TOL)
               for t in truths)


def _names(payloads: list[Any]) -> set[str]:
    """IDs, paths and titles in tool results; digits inside them are not values."""
    out: set[str] = set()

    def walk(v):
        if isinstance(v, dict):
            [walk(x) for x in v.values()]
        elif isinstance(v, list):
            [walk(x) for x in v]
        elif isinstance(v, str) and re.search(r"[A-Za-z]", v) and re.search(r"\d", v) and v not in UNITS:
            out.add(v)
    walk(payloads)
    return out


def check(answer: str, results: dict[str, dict], docs: dict[int, str], given: str = "", *, question: str = "",
          analysis: bool) -> list[str]:
    """Problems with the numbers and citations of an answer; empty when there are none.

    Args:
        answer: The model's text.
        results: Successful tool results of this conversation by id.
        docs: Excerpts of this conversation by number.
        given: Text whose numbers may be repeated without citation, such as the user's request for an input file.
        question: The user's question; its numbers may be repeated in a sentence that denies something.
        analysis: Also check numbers without a unit when they have decimals or stand in a table.
    """
    problems = []
    text = normalise_citations(answer)
    for i in dict.fromkeys(re.findall(r"\[tool:(t\d+)\]", text)):
        if i not in results:
            problems.append(f"[tool:{i}] is not a successful tool result")
    for i in dict.fromkeys(int(x) for x in re.findall(r"\[doc:(\d+)\]", text)):
        if i not in docs:
            problems.append(f"[doc:{i}] does not exist")

    for name in sorted(_names([r.get("result") for r in results.values()]), key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " ", text)
    text = re.sub(r"```[^`]*&[A-Za-z]{4}[^`]*```", "\n", text)                   # FDS input is checked by FDS
    text = re.sub(r"[A-Za-z]:\\\S+|(?<![\w.\]/])~?/(?:[\w.+@-]+/)+[\w.+@-]*|\bFDS[- ]?\d[\w.\-]*|\b[Vv]ersions?\s+\d[\d.]*\d|&\w+[^/\n]*/", " ", text)
    text = re.sub(r"^(\s*)\d+[.)]\s", r"\1", text, flags=re.M)

    by_call = {i: facts(r.get("result"), r.get("units")) for i, r in results.items()}
    by_doc = {i: facts_in_text(t) for i, t in docs.items()}
    free, asked = facts_in_text(given), facts_in_text(question)
    all_docs = {int(x) for x in re.findall(r"\[doc:(\d+)\]", text)}
    for block in re.split(r"\n\s*\n", text):
        cited_calls = set(re.findall(r"\[tool:(t\d+)\]", block if analysis else text))
        cited_docs = {int(x) for x in re.findall(r"\[doc:(\d+)\]", block)} if analysis else all_docs
        for line in block.splitlines():
            plain = normalise(re.sub(r"\[(?:tool|doc):\w+\]", " ", line))
            table = plain.lstrip().startswith("|")
            for n in numbers(plain):
                bare = analysis and (table or "." in n.text)
                if not n.unit and not bare:
                    continue
                calls = {i for i, fs in by_call.items() if any(matches(n, f) for f in fs)}
                pages = {i for i, fs in by_doc.items() if any(matches(n, f) for f in fs)}
                sentence = next(s for s in re.finditer(r".+?(?:[.!?](?=\s)|\Z)", plain, re.S) if s.end() > n.start)[0]
                if DENIAL.search(sentence) and any(matches(n, f) for f in asked):
                    continue
                if n.value == 0 and calls:        # "0 to 30 s"
                    continue
                if any(matches(n, f) for f in free) or calls & cited_calls or pages & cited_docs:
                    continue
                if calls:
                    problems.append(f"{n.text}: cite it with [tool:{sorted(calls, key=lambda c: int(c[1:]))[-1]}]")
                elif pages and not analysis:
                    problems.append(f"{n.text}: cite it with [doc:{min(pages)}]")
                else:
                    problems.append(f"{n.text}: not in any tool result or excerpt")
    return list(dict.fromkeys(problems))
