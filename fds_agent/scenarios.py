"""Scenarios: copies of one input in which a few named parameters differ, made by the program and not by the model.

A scenario is a name and a list of edits. Each edit names what it changes, so that everything else in the copy is the
base input character for character, apart from CHID, which must be different for every run.
"""
from __future__ import annotations

import re

from .fds_runner import Record, scan, value
from .tools import ToolError

MAX_SCENARIOS = 24
# what makes a surface a conducting solid; none of it may stay on a surface with a prescribed heat flux (FDS ERROR 306)
SOLID = ("MATL_ID", "MATL_MASS_FRACTION", "THICKNESS", "BACKING", "CELL_SIZE_FACTOR", "CELL_SIZE", "STRETCH_FACTOR", "N_LAYER_CELLS_MAX",
         "TMP_INNER", "TMP_BACK", "TMP_GAS_BACK", "RAMP_TMP_GAS_BACK", "HT3D", "VARIABLE_THICKNESS", "BURN_AWAY", "LAYER_DIVIDE", "MOISTURE_FRACTION",
         "SURFACE_VOLUME_RATIO", "PACKING_RATIO", "INTERNAL_HEAT_SOURCE")
FLUX = ("ADIABATIC", "NET_HEAT_FLUX", "CONVECTIVE_HEAT_FLUX", "TMP_FRONT", "RAMP_T", "TMP_FRONT_INITIAL")
# what makes a material react
REACTION = ("N_REACTIONS", "A", "E", "N_S", "N_T", "N_O2", "REFERENCE_TEMPERATURE", "REFERENCE_RATE", "HEATING_RATE", "PYROLYSIS_RANGE", "NU_SPEC", "SPEC_ID",
            "NU_MATL", "MATL_ID", "HEAT_OF_REACTION", "HEAT_OF_COMBUSTION", "GAS_DIFFUSION_DEPTH", "BOILING_TEMPERATURE", "MAX_REACTION_RATE",
            "NU_PART", "PART_ID", "ALLOW_SHRINKING", "ALLOW_SWELLING", "X_O2_PYRO")
BACKINGS = ("EXPOSED", "INSULATED", "VOID")
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*$")


def _spans(text: str, r: Record) -> list[tuple[str, int, int]]:
    """Name, start and end of every parameter of a record, as positions in the text; the end is where the next one begins."""
    body = text[r.start:r.end]
    blank = re.sub(r"'(?:[^']|'')*'|\"[^\"]*\"", lambda q: "'" + "_" * (len(q[0]) - 2) + "'" if len(q[0]) > 1 else q[0], body)
    blank = re.sub(r"!.*", lambda q: " " * len(q[0]), blank)
    found = list(re.finditer(r"\b([A-Za-z]\w*)\s*(?:\([^)]*\))?\s*=", blank))
    return [(m[1].upper(), r.start + m.start(), r.start + (nxt.start() if nxt else len(body))) for m, nxt in zip(found, [*found[1:], None])]


def _named(text: str, group: str, name: str) -> Record:
    hits = [r for r in scan(text) if r.group.upper() == group.upper() and (value(r.body, "ID") or "").strip() == name]
    if len(hits) != 1:
        raise ToolError(f"the input has {len(hits) or 'no'} &{group.upper()} with ID='{name}'" + ("; a scenario needs exactly one" if hits else ""))
    return hits[0]


def remove(text: str, r: Record, names: tuple[str, ...] | list[str]) -> str:
    """A record without the named parameters."""
    for name, a, b in reversed(_spans(text, r)):
        if name in names:
            text = text[:a] + text[b:]
    r = next(x for x in scan(text) if x.start == r.start)
    body = text[r.start:r.end]
    tidy = re.sub(r"[,\s]*$", "", body) + " "
    return text[:r.start] + tidy + text[r.end:] if tidy != body else text


def put(text: str, r: Record, name: str, raw: str) -> str:
    """A record with a parameter set to the given text, in its place if it is there and at the end if not."""
    name = name.upper()
    mine = [(a, b) for n, a, b in _spans(text, r) if n == name]
    if len(mine) > 1:
        raise ToolError(f"{name} stands {len(mine)} times in this record, with indices: change it in the Record view")
    if mine:
        a, b = mine[0]
        old = text[a:b]
        tail = re.search(r"[,\s]*$", old)[0]
        return text[:a] + f"{name}={raw}" + (tail or " ") + text[b:]
    body = text[r.start:r.end]
    end = r.start + len(body.rstrip())
    sep = "" if body.rstrip().endswith(",") else ","
    return text[:end] + f"{sep} {name}={raw} " + text[r.end:]


def _raw(v) -> str:
    """A value as FDS text. Strings that are not numbers, logicals or already quoted are quoted."""
    s = str(v).strip()
    if not s or "/" in s or "&" in s or "\n" in s:
        raise ToolError("a value may not be empty or hold / or &")
    if re.fullmatch(r"\.?(?:TRUE|FALSE|T|F)\.?", s, re.I):
        return "T" if s.strip(".").upper() in ("T", "TRUE") else "F"
    parts = [p.strip() for p in re.split(r",(?=(?:[^']*'[^']*')*[^']*$)", s)]
    out = []
    for p in parts:
        if re.fullmatch(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[EeDd][-+]?\d+)?", p) or (p.startswith("'") and p.endswith("'") and len(p) > 1):
            out.append(p)
        else:
            out.append("'" + p.replace("'", "") + "'")
    return ",".join(out)


def _swap(text: str, groups: tuple[str, ...], names: tuple[str, ...], old: str, new: str) -> tuple[str, int]:
    count = 0
    for r in reversed(scan(text)):
        if r.group.upper() not in groups:
            continue
        for name, a, b in reversed(_spans(text, r)):
            if name in names:
                part, n = re.subn(rf"'{re.escape(old)}'", f"'{new}'", text[a:b])
                text, count = text[:a] + part + text[b:], count + n
    return text, count


def apply(text: str, edit: dict) -> tuple[str, str]:
    """The input after one edit, and a remark for the user about it ('' if there is none)."""
    do = str(edit.get("do", ""))
    if do == "adiabatic":
        r = _named(text, "SURF", str(edit.get("surf", "")))
        burns = any(n in ("HRRPUA", "MLRPUA") for n, _, _ in _spans(text, r))
        text = remove(text, r, SOLID + FLUX)
        text = put(text, _named(text, "SURF", str(edit["surf"])), "ADIABATIC", "T")
        return text, ("no heat goes into the solid, and its materials and pyrolysis are gone. The FDS guide calls ADIABATIC a boundary condition for testing only"
                      + ("; the prescribed burning rate of this surface stays" if burns else ""))
    if do == "ambient":
        r = _named(text, "SURF", str(edit.get("surf", "")))
        return remove(text, r, SOLID + FLUX), "the surface stays at ambient temperature: no conduction, no materials, no pyrolysis"
    if do == "backing":
        r = _named(text, "SURF", str(edit.get("surf", "")))
        kind = str(edit.get("value", "")).strip().strip("'").upper()
        if kind not in BACKINGS:
            raise ToolError(f"BACKING is one of {', '.join(BACKINGS)}")
        if not any(n == "MATL_ID" for n, _, _ in _spans(text, r)):
            raise ToolError(f"SURF '{edit['surf']}' has no MATL_ID: without a material there is no conduction, and BACKING means nothing")
        text = remove(text, r, ("HT3D", "ADIABATIC", "NET_HEAT_FLUX", "CONVECTIVE_HEAT_FLUX"))
        return put(text, _named(text, "SURF", str(edit["surf"])), "BACKING", f"'{kind}'"), {
            "EXPOSED": "one-dimensional conduction; the back of the solid exchanges heat with the gas behind it",
            "INSULATED": "one-dimensional conduction; no heat leaves at the back",
            "VOID": "one-dimensional conduction; the back faces ambient air whatever is behind the solid"}[kind]
    if do == "inert":
        r = _named(text, "MATL", str(edit.get("matl", "")))
        return remove(text, r, REACTION), "the material conducts heat as before but does not react or burn"
    if do in ("set", "remove"):
        group, name = str(edit.get("group", "")).upper(), str(edit.get("name", "")).upper()
        if not _NAME.match(group) or not _NAME.match(name):
            raise ToolError("give the group and the parameter by name")
        if name == "ID":
            raise ToolError("ID is how the record is found, so a scenario leaves it alone")
        r = _named(text, group, str(edit.get("id", "")))
        if do == "remove":
            if not any(n == name for n, _, _ in _spans(text, r)):
                raise ToolError(f"&{group} '{edit.get('id')}' has no {name}")
            return remove(text, r, (name,)), ""
        return put(text, r, name, _raw(edit.get("value", ""))), ""
    if do == "swap":
        what, old, new = str(edit.get("what", "")).upper(), str(edit.get("old", "")), str(edit.get("new", ""))
        if what not in ("SURF_ID", "MATL_ID") or not old or not new or "'" in old + new:
            raise ToolError("a swap names SURF_ID or MATL_ID, the old ID and the new one")
        target = "SURF" if what == "SURF_ID" else "MATL"
        _named(text, target, new)
        groups, names = (("OBST", "VENT", "GEOM", "PART", "INIT"), ("SURF_ID", "SURF_IDS", "SURF_ID6")) if what == "SURF_ID" else (("SURF",), ("MATL_ID",))
        text, n = _swap(text, groups, names, old, new)
        if not n:
            raise ToolError(f"nothing in the input uses {what}='{old}'")
        return text, f"{n} uses of '{old}' now name '{new}'"
    raise ToolError(f"unknown kind of change: {do or 'none given'}")


def _chid(text: str) -> tuple[Record | None, str]:
    head = next((r for r in scan(text) if r.group.upper() == "HEAD"), None)
    return head, ((value(head.body, "CHID") or "").strip() if head else "")


def _diff(old: str, new: str) -> list[dict]:
    """The records that differ, each as it was and as it is."""
    a, b = scan(old), scan(new)
    out = []
    if len(a) == len(b):
        for x, y in zip(a, b):
            p, q = old[x.start:x.end + 1], new[y.start:y.end + 1]
            if p != q:
                out.append({"line": old.count("\n", 0, x.start) + 1, "before": " ".join(p.split()), "after": " ".join(q.split())})
    return out


def build(text: str, scenarios: list[dict]) -> dict:
    """Copies of an input, one for each scenario.

    Args:
        text: The base input.
        scenarios: Each with ``name`` and ``edits``, a list of changes: ``{"do": "adiabatic" | "ambient", "surf": ID}``,
            ``{"do": "backing", "surf": ID, "value": "EXPOSED" | "INSULATED" | "VOID"}``, ``{"do": "inert", "matl": ID}``,
            ``{"do": "set", "group", "id", "name", "value"}``, ``{"do": "remove", "group", "id", "name"}`` and
            ``{"do": "swap", "what": "SURF_ID" | "MATL_ID", "old", "new"}``.

    Returns:
        ``base`` (the CHID of the base input) and ``scenarios``, each with ``name``, ``chid``, ``text``, ``changes``
        (records before and after), ``remarks`` and, if an edit could not be made, ``error`` in place of the text.
    """
    text = text.replace("\r\n", "\n")
    head, base = _chid(text)
    if not head or not base:
        raise ToolError("the input needs a &HEAD with a CHID before scenarios can be made from it")
    if not scenarios:
        raise ToolError("no scenario was given")
    if len(scenarios) > MAX_SCENARIOS:
        raise ToolError(f"at most {MAX_SCENARIOS} scenarios at a time")
    out, taken = [], {base.lower()}
    for s in scenarios:
        name = re.sub(r"[^A-Za-z0-9_-]+", "_", str(s.get("name", "")).strip()).strip("_")[:24]
        if not name:
            raise ToolError("every scenario needs a name of letters and digits")
        chid = f"{base}_{name}"[:50]
        if chid.lower() in taken:
            raise ToolError(f"two scenarios would have the CHID {chid}: give them different names")
        taken.add(chid.lower())
        one = {"name": name, "chid": chid, "remarks": []}
        try:
            new = text
            edits = s.get("edits") or []
            if not edits:
                raise ToolError("the scenario changes nothing")
            for e in edits:
                new, remark = apply(new, e)
                if remark:
                    one["remarks"].append(remark)
            changes = _diff(text, new)
            if not changes:
                raise ToolError("the scenario leaves the input as it is")
            head_now, _ = _chid(new)
            new = put(new, head_now, "CHID", f"'{chid}'")
            one |= {"text": new, "changes": changes}
        except ToolError as e:
            one["error"] = str(e)
        out.append(one)
    return {"base": base, "scenarios": out}
