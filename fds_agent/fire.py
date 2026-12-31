"""How the fire of an FDS input is defined, and which objects can burn; worked out from the file without the model.

FDS (read.f90, "Determine if the surface is combustible/burning") lets a surface burn in two ways: its SURF has HRRPUA or
MLRPUA, or one of its MATLs has a reaction that yields the FUEL of a REAC line. Gas can also be blown in as fuel.
"""
from __future__ import annotations

import re
from bisect import bisect_left

from . import layout
from .fds_runner import Record, reals, scan, value
from .tools import ToolError

ITEMS = re.compile(r"\b(bed|mattress|sofa|couch|settee|armchair|chair|table|desk|worktop|bench|shelf|shelving|wardrobe|cupboard|cabinet|bookcase|curtain|crib|pallet|"
                   r"crate|box|car|vehicle|cladding|insulation|furniture|kitchen unit|bin|rack)s?\b", re.I)
NAMES = {"prescribed": "prescribed heat release rate", "pyrolysis": "pyrolysis", "liquid": "evaporating liquid fuel", "gas": "fuel gas blown in"}


def _strings(body: str, name: str) -> list[tuple[str, list[str]]]:
    """Each assignment of strings to a parameter, as (index, values)."""
    return [(re.sub(r"\s", "", m[1] or ""), re.findall(r"['\"]([^'\"]*)['\"]", m[2]))
            for m in re.finditer(rf"\b{name}\s*(\([^)]*\))?\s*=\s*((?:['\"][^'\"]*['\"]\s*,?\s*)+)", body, re.I)]


def _reals(body: str, name: str) -> list[tuple[str, list[float]]]:
    out = []
    for m in re.finditer(rf"\b{name}\s*(\([^)]*\))?\s*=\s*((?:[-+.\d][-+.\deE]*(?:\s*,\s*|\s+|$))+)", body + " ", re.I):
        try:
            out.append((re.sub(r"\s", "", m[1] or ""), [float(x) for x in re.split(r"[\s,]+", m[2].strip(" ,\t\n")) if x]))
        except ValueError:              # such as 3*1.0
            continue
    return out


def _yields(body: str) -> list[str]:
    """The gas species that the reactions of a MATL give off."""
    amounts = dict(_reals(body, "NU_SPEC"))
    out = []
    for index, names in _strings(body, "SPEC_ID"):
        given = amounts.get(index)
        for i, name in enumerate(names):
            if (given is None and any(x > 0 for v in amounts.values() for x in v)) or (given and i < len(given) and given[i] > 0):
                out.append(name)
    return list(dict.fromkeys(out))


def _positive(body: str, name: str) -> float | None:
    return next((x for _, v in _reals(body, name) for x in v if x > 0), None)


def surfaces(records: list[Record]) -> dict[str, dict]:
    """For each SURF how it burns: `kind` is a key of NAMES or None, `why` the reason in words."""
    fuels = {(value(r.body, "FUEL") or "").upper() for r in records if r.group.upper() == "REAC"} - {""}
    reacting = any(r.group.upper() == "REAC" for r in records)
    materials = {value(r.body, "ID"): r.body for r in records if r.group.upper() == "MATL"}
    out: dict[str, dict] = {}
    for r in records:
        if r.group.upper() != "SURF" or not (name := value(r.body, "ID")):
            continue
        used = [m for _, names in _strings(r.body, "MATL_ID") for m in names]
        s = {"kind": None, "why": "", "materials": list(dict.fromkeys(used)), "faults": []}
        out[name] = s
        fuel_from, other_gas = [], []
        becomes = list(s["materials"])          # with what is left of them after each reaction, which can react in turn
        for m in becomes:
            if m in materials:
                becomes += [n for _, names in _strings(materials[m], "MATL_ID") for n in names if n not in becomes]
        for m in becomes:
            if m not in materials:
                continue
            gases = _yields(materials[m])
            if burns := [g for g in gases if g.upper() in fuels]:
                fuel_from.append((m, burns[0], _positive(materials[m], "BOILING_TEMPERATURE")))
            elif gases := [g for g in gases if g.upper() != "WATER VAPOR"]:
                other_gas.append((m, gases[0]))
        rate = next(((n, u, x) for n, u in (("HRRPUA", "kW/m²"), ("MLRPUA", "kg/m²/s")) if (x := _positive(r.body, n))), None)
        if rate:
            s["kind"] = "prescribed"
            s["why"] = f"{rate[0]}={rate[2]:g} {rate[1]}"
            if _positive(r.body, "REFERENCE_HEAT_FLUX"):
                s["why"] += ", scaled from cone calorimeter data with the heat flux in the simulation (S-Pyro)"
            if (t := _positive(r.body, "IGNITION_TEMPERATURE")) and t < 5000:
                s["why"] += f", starting when its surface reaches {t:g} °C"
            if fuel_from:
                s["faults"].append(f"SURF {name} has {rate[0]} and also MATL {fuel_from[0][0]} with its own reaction; FDS refuses that (ERROR 357): "
                                   f"keep {rate[0]} for a prescribed fire, or remove it for pyrolysis")
            if not reacting:
                s["faults"].append(f"SURF {name} burns, but there is no &REAC line with the fuel (ERROR 314)")
        elif fuel_from:
            m, gas, boils = fuel_from[0]
            s["kind"] = "liquid" if boils and boils < 50000 else "pyrolysis"
            s["why"] = f"MATL {m} " + (f"boils at {boils:g} °C and gives off {gas}" if s["kind"] == "liquid" else f"decomposes when it is heated and gives off {gas}")
        else:
            gas = next((g for _, names in _strings(r.body, "SPEC_ID") for g in names if g.upper() in fuels), None)
            blown = _positive(r.body, "MASS_FLUX") or (_positive(r.body, "MASS_FRACTION") and any(v < 0 for n in ("VEL", "VOLUME_FLOW", "MASS_FLUX_TOTAL") for _, x in _reals(r.body, n) for v in x))
            if gas and blown:
                s["kind"], s["why"] = "gas", f"{gas} flows out of the surface at a given rate"
        if rate and "starting when" in s["why"] and not s["materials"] and not re.search(r"\b(?:ADIABATIC|TMP_FRONT\w*|TMP_INNER|NET_HEAT_FLUX|CONVECTIVE_HEAT_FLUX|E_COEFFICIENT|HEAT_TRANSFER_MODEL)\s*=", r.body, re.I):
            s["faults"].append(f"SURF {name} has IGNITION_TEMPERATURE but no MATL_ID: its surface keeps the ambient temperature, so it never ignites and does not burn")
        if not s["kind"] and other_gas and reacting:
            m, gas = other_gas[0]
            s["faults"].append(f"MATL {m} on SURF {name} gives off {gas}, which is not the FUEL of a &REAC line ({', '.join(sorted(fuels)) or 'none named'}): FDS accepts this, "
                               "but the surface does not burn. If it is meant to burn, use the same name")
    return out


# Liquid fuels as FDS's own inputs give them: ethanol from the User's Guide, "Liquid Fuels", the others from Validation (Pool_Fires).
# kJ/kg, W/m/K, kJ/kg/K, kg/m3, degrees C
LIQUIDS = {
    "ETHANOL": {"HEAT_OF_REACTION": 837, "CONDUCTIVITY": 0.17, "SPECIFIC_HEAT": 2.44, "DENSITY": 794, "BOILING_TEMPERATURE": 78.5},
    "METHANOL": {"HEAT_OF_REACTION": 1099, "CONDUCTIVITY": 0.2, "SPECIFIC_HEAT": 2.48, "DENSITY": 796, "BOILING_TEMPERATURE": 64.65},
    "ACETONE": {"HEAT_OF_REACTION": 501, "CONDUCTIVITY": 0.2, "SPECIFIC_HEAT": 2.13, "DENSITY": 791, "BOILING_TEMPERATURE": 56.15},
    "BENZENE": {"HEAT_OF_REACTION": 393, "CONDUCTIVITY": 0.14, "SPECIFIC_HEAT": 1.74, "DENSITY": 874, "BOILING_TEMPERATURE": 80.15},
    "N-HEPTANE": {"HEAT_OF_REACTION": 317, "CONDUCTIVITY": 0.14, "SPECIFIC_HEAT": 2.24, "DENSITY": 675, "BOILING_TEMPERATURE": 98.35}}
REACTS = re.compile(r"\b(?:A|E|REFERENCE_TEMPERATURE|PYROLYSIS_RANGE|BOILING_TEMPERATURE|NU_SPEC|N_REACTIONS|HEAT_OF_REACTION)\s*(?:\([^)]*\))?\s*=", re.I)
MOST_HEAT = 5000            # kJ/kg; the largest HEAT_OF_REACTION in the Verification and Validation inputs is 3000


SOLIDS = {
    "wood": ("Verification/WUI/hot_rods.fds", """&SPEC ID='CELLULOSE', FORMULA='C6H10O5' /
&REAC FUEL='CELLULOSE', SOOT_YIELD=0.015 /
&MATL ID='WOOD', DENSITY=440., CONDUCTIVITY=0.1, SPECIFIC_HEAT=1.0, REFERENCE_TEMPERATURE=300., NU_MATL=0.08, MATL_ID='CHAR', NU_SPEC=0.92, SPEC_ID='CELLULOSE', HEAT_OF_COMBUSTION=15000., HEAT_OF_REACTION=1000. /
&MATL ID='CHAR', DENSITY=70., CONDUCTIVITY=0.1, SPECIFIC_HEAT=1.0 /
&SURF ID='OBJECT', MATL_ID='WOOD', THICKNESS=0.02 /"""),
    "foam": ("Verification/Fires/couch.fds", """&SPEC ID='POLYURETHANE', FORMULA='C6.3H7.1N1.0O2.1' /
&REAC FUEL='POLYURETHANE', SOOT_YIELD=0.01, HEAT_OF_COMBUSTION=22700. /
&MATL ID='FOAM', DENSITY=40., CONDUCTIVITY=0.1, SPECIFIC_HEAT=1.0, NU_SPEC=1., SPEC_ID='POLYURETHANE', REFERENCE_TEMPERATURE=280., HEAT_OF_REACTION=800. /
&SURF ID='OBJECT', MATL_ID='FOAM', THICKNESS=0.1 /""")}


# Heat transfer data of the foam in Fires/couch.fds, without its reaction
STUFF = "&MATL ID='STUFF', DENSITY=40., CONDUCTIVITY=0.1, SPECIFIC_HEAT=1.0 /"


def example(question: str) -> str:
    """The lines with which FDS's own inputs define the fire that the user asks for, when FDS is to work it out; else ''."""
    if (at := ignition(question)) and not PREDICTED.search(question):
        return ("[Lines from the User's Guide, \"Thermally-Thick Solids that Burn at a Specified Rate\", for an object that starts to burn when its surface is hot. Use them with the user's sizes and burning rate, "
                "on the faces of an &OBST. A burner that heats the object is a second SURF with HRRPUA and no IGNITION_TEMPERATURE, on a VENT beside it. The material data are example values: tell the user to replace them.]\n"
                f"{STUFF}\n&SURF ID='OBJECT', MATL_ID='STUFF', THICKNESS=0.1, HRRPUA=..., IGNITION_TEMPERATURE={at:g} /")
    if not PREDICTED.search(question):
        return ""
    liquid = next((n for n in LIQUIDS if re.search(rf"(?<![\w-]){n.removeprefix('N-')}\b", question, re.I)), None)
    if liquid or re.search(r"\bevaporat|\bliquid\b|\bpool\b", question, re.I):
        name = liquid or "ETHANOL"
        source = "the User's Guide and the Validation inputs"
        lines = (f"&REAC FUEL='{name}', SOOT_YIELD=0.01 /\n&MATL ID='{name} LIQUID', EMISSIVITY=1., NU_SPEC=1., SPEC_ID='{name}', "
                 + ", ".join(f"{k}={v:g}" for k, v in LIQUIDS[name].items()) + f" /\n&SURF ID='POOL', MATL_ID='{name} LIQUID', THICKNESS=0.05 /\n&VENT XB=..., SURF_ID='POOL' /")
        return f"[Lines from {source} for a liquid whose evaporation FDS works out. Use them with the user's sizes; no HRRPUA on this SURF.]\n{lines}"
    source, lines = SOLIDS["wood" if re.search(r"\bwood|\btimber|\bpine|\bspruce|\bplywood|\bcrib", question, re.I) else "foam"]
    return (f"[Lines from {source} for an object that burns by pyrolysis. Use them with the user's sizes, on the faces of an &OBST. This SURF has no HRRPUA, IGNITION_TEMPERATURE or "
            f"REFERENCE_HEAT_FLUX. A burner that ignites the object is a second SURF with HRRPUA on a VENT beside it. These are example values: tell the user to replace them with those of the real material.]\n{lines}")


DIVIDED = re.compile(r"/\s*\(?\s*[\d.][\d.eE*/()+\-\t ]*(?=\s*,\s*[A-Za-z_]\w*\s*(?:\([^)]*\))?\s*=)")
LAST_NUMBER = re.compile(r"[A-Za-z_]\w*\s*(?:\([^)]*\))?\s*=\s*[-+.\d][-+.\deE]*\s*$")


def cut_off(text: str) -> list[tuple[str, str]]:
    """Sums such as HRRPUA=500/3.0 in a record: the slash ends the record. Pairs of what stands there and the same without the division."""
    out = []
    for r in scan(text):
        if (rest := DIVIDED.match(text, r.end)) and (start := LAST_NUMBER.search(text[r.start:r.end])):
            out.append((start[0] + rest[0], start[0].rstrip()))
    return out


def _without(record: str, *names: str) -> str:
    for n in names:
        record = re.sub(rf"\s*,?\s*\b{n}\s*(?:\([^)]*\))?\s*=\s*(?:'[^']*'|[-+.\dEe]+)", "", record, flags=re.I)
    return record


def _with(record: str, name: str, new: str) -> str:
    return _without(record, name)[:-1].rstrip().rstrip(",") + f", {name}={new} /"


def ignition(message: str) -> float | None:
    """The surface temperature in degrees C at which something is to start burning, if a message gives one."""
    if not re.search(r"\bignit\w*|\b(?:starts?|begins?) (?:to burn|burning)|\bcatch(?:es)? fire|\bburns? (?:once|when|after|as soon as|only)", message, re.I):
        return None
    m = re.search(r"(?:\b(?:reach\w*|attain\w*|exceed\w*|above|at|of|hits?)\s+|temperature\s*(?:=|is)?\s*)(\d{3})\s*(?:°\s*|deg(?:rees?)?\s*)?C\b", message)
    return float(m[1]) if m else None


def repairs(text: str, predicted: bool = False, high: float | None = None, said: str = "", lit_at: float | None = None) -> list[str]:
    """What the program can put right by itself in a file that it is writing: each is "...: replace <record> by <record>".
    `predicted`: the user asked for a fire that FDS works out; `high`: the height of what burns; `said`: the request, whose own numbers stay."""
    records = scan(text)
    known = surfaces(records)
    fuels = [f for r in records if r.group.upper() == "REAC" and (f := value(r.body, "FUEL"))]
    floor = min((xb[4] for r in records if r.group.upper() == "MESH" and (xb := reals(r.body, "XB", 6))), default=0.0)
    line = lambda r: " ".join(text[r.start:r.end + 1].split())
    boxes = [xb for r in records if r.group.upper() == "OBST" and (xb := reals(r.body, "XB", 6))]
    lit = [xb for r in records if r.group.upper() == "VENT" and (known.get(value(r.body, "SURF_ID") or "") or {}).get("kind") and (xb := reals(r.body, "XB", 6))]
    reacting = {value(r.body, "ID"): r for r in records if r.group.upper() == "MATL" and REACTS.search(r.body)}
    given = lambda x: re.search(rf"(?<![\d.]){re.escape(f'{x:g}')}(?!\.?\d)", said)
    out = []

    for before, after in cut_off(text):
        out.append(f'the record ends at the slash in "{before}", FDS does not read what follows: write "{after}"')
    unused = [n for n, s in known.items() if s["kind"] in ("liquid", "pyrolysis") and not any(value(r.body, "SURF_ID") == n or any(n in v for _, v in _strings(r.body, "SURF_IDS") + _strings(r.body, "SURF_ID6"))
                                                                                                for r in records if r.group.upper() != "SURF")]
    instead = [r for r in records if r.group.upper() in ("VENT", "OBST") and (known.get(value(r.body, "SURF_ID") or "") or {}).get("kind") == "prescribed"]

    reac = [r for r in records if r.group.upper() == "REAC"]
    defined = {(value(r.body, "ID") or "").upper() for r in records if r.group.upper() == "SPEC"}
    if any(r.group.upper() == "CATF" for r in records):     # what looks missing can stand in the other files
        return []
    if not reac and any(s["kind"] == "prescribed" for s in known.values()):
        out.append("a SURF has a heat release rate but no &REAC names the fuel: add &REAC FUEL='PROPANE', SOOT_YIELD=0.02 /")
    elif len(reac) == 1 and not defined and (names := _strings(reac[0].body, "SPEC_ID_NU")) and not re.search(r"\bstoichiom|\bSPEC_ID_NU\b|\bNU\b|\breaction\b", said, re.I):
        soot = _positive(reac[0].body, "SOOT_YIELD")
        fuel = value(reac[0].body, "FUEL") or names[0][1][0]
        out.append(f"&REAC writes out the reaction with species that no &SPEC defines, simple chemistry does the same from the fuel: replace {line(reac[0])} by "
                   f"&REAC FUEL='{fuel}', SOOT_YIELD={soot or 0.02:g} /")

    def swap(r, why, new):
        if new != line(r):
            out.append(f"{why}: replace {line(r)} by {new}")
    if predicted and len(unused) == 1 and len(instead) == 1 and said and not re.search(r"\d\s*[kM]W\b", said):
        swap(instead[0], f"FDS is to work out the burning, but a given heat release rate is used and SURF {unused[0]} is not",
             re.sub(r"\bSURF_ID\s*=\s*'[^']*'", f"SURF_ID='{unused[0]}'", line(instead[0]), flags=re.I))
        return out
    # a fan that the request puts in the ceiling, with the size of its grille
    moving = {value(r.body, "ID") for r in records if r.group.upper() == "SURF" and re.search(r"\b(?:VEL|VOLUME_FLOW)\s*=", r.body, re.I)}
    fans = [r for r in records if r.group.upper() == "VENT" and value(r.body, "SURF_ID") in moving]
    asked = [s for s in re.split(r"[.;](?!\d)", said) if re.search(r"\b(?:fans?|supply|extract\w*|exhaust|inlet|grilles?|hood)\b", s, re.I)]
    meshes = [xb for r in records if r.group.upper() == "MESH" and (xb := reals(r.body, "XB", 6))]
    flat = lambda r: (xb := reals(r.body, "XB", 6)) and sum(abs(xb[2 * a + 1] - xb[2 * a]) < 1e-6 for a in range(3)) == 1
    if len(asked) == 1 and not re.search(r"\b(?:two|three|four|both|each|several|\d+) (?:\w+ )?fans\b|\bfans\b", said, re.I):
        flows = re.findall(r"(\d+(?:\.\d+)?)\s*m(?:3|³|\^3)\s*/\s*s", asked[0])
        nameless = [r for r in records if r.group.upper() == "VENT" and (n := value(r.body, "SURF_ID")) and n not in known and n.upper() not in ("OPEN", "MIRROR", "PERIODIC", "INERT", "HVAC", "PERIODIC FLOW ONLY")
                    and n not in {value(s.body, "ID") for s in records if s.group.upper() == "SURF"} and re.search(r"FAN|SUPPLY|EXTRACT|EXHAUST|INLET|GRILLE|BLOW|VENT", n, re.I)]
        if not moving and len(flows) == 1 and len(nameless) == 1:
            inward = re.search(r"\b(?:supply|supplies|blows?|blown|brings?|inlet|into)\b", asked[0], re.I) and not re.search(r"\b(?:extracts?|exhausts?|removes?|sucks?|out of)\b", asked[0], re.I)
            out.append(f"the fan has no surface: add &SURF ID='{value(nameless[0].body, 'SURF_ID')}', VOLUME_FLOW={'-' if inward else ''}{float(flows[0]):g} /")
        if len(fans) > 1 and sum(bool(flat(r)) for r in fans) == 1:
            out += [f"one fan was requested and this second one has no area: remove {line(r)}" for r in fans if not flat(r)]
    if len(fans) == 1 and len(asked) == 1 and len(meshes) == 1:
        above = re.search(r"\b(?:in|on|through) the (?:ceiling|roof)\b", asked[0], re.I)
        sizes = re.findall(r"(\d+(?:\.\d+)?)\s*m\s*(?:x|by|×)\s*(\d+(?:\.\d+)?)\s*m\b(?!\s*(?:x|by|×))\s*(?:grille|opening|vent|duct|inlet|outlet|hole|hood)", asked[0], re.I) or re.findall(
            r"\b(?:grille|opening|vent|duct|inlet|outlet|hole) (?:of |is )?(\d+(?:\.\d+)?)\s*m\s*(?:x|by|×)\s*(\d+(?:\.\d+)?)\s*m\b", asked[0], re.I)
        box, xb = meshes[0], reals(fans[0].body, "XB", 6)
        if len(sizes) == 1 and xb:
            w, d = map(float, sizes[0])
            now = sorted((round(xb[1] - xb[0], 3), round(xb[3] - xb[2], 3)))
            thin = [a for a in range(3) if abs(xb[2 * a + 1] - xb[2 * a]) < 1e-6]
            wall = next((a for a in (0, 1) if a in thin and any(abs(xb[2 * a] - x) < 1e-6 for x in box[2 * a:2 * a + 2])), None)
            if not above and len(thin) > 1 and wall is not None:
                b, middle = 1 - wall, (xb[2 * (1 - wall)] + xb[2 * (1 - wall) + 1]) / 2
                start = max(box[2 * b], min(round(middle - w / 2, 1), box[2 * b + 1] - w))
                low = round((box[4] + box[5] - d) / 2, 1)
                new = [0.0] * 6
                new[2 * wall:2 * wall + 2] = [xb[2 * wall]] * 2
                new[2 * b:2 * b + 2], new[4:] = [start, start + w], [low, low + d]
                swap(fans[0], "the grille of the fan has no area, so nothing flows", re.sub(
                    r"\bXB\s*=\s*[-+.\dEe]+(?:\s*,\s*[-+.\dEe]+){5}", "XB=" + ",".join(f"{round(x, 4):g}" for x in new), line(fans[0]), flags=re.I))
            elif not above:
                pass
            elif abs(xb[4] - box[5]) > 1e-6 or abs(xb[5] - box[5]) > 1e-6 or max(abs(p - q) for p, q in zip(now, sorted((w, d)))) > 0.011:
                cells = re.search(r"\bIJK\s*=\s*(\d+)\s*,\s*(\d+)", next(r.body for r in records if r.group.upper() == "MESH"), re.I)
                place = []
                for a, size in ((0, w), (1, d)):
                    step = (box[2 * a + 1] - box[2 * a]) / int(cells[a + 1]) if cells else 0.1
                    start = box[2 * a] + round(((box[2 * a + 1] - box[2 * a] - size) / 2) / step) * step
                    place += [start, start + size]
                swap(fans[0], "the fan was requested in the ceiling", _without(re.sub(
                    r"\bXB\s*=\s*[-+.\dEe]+(?:\s*,\s*[-+.\dEe]+){5}", "XB=" + ",".join(f"{round(x, 4):g}" for x in (*place, box[5], box[5])), line(fans[0]), flags=re.I), "IOR"))
    if lit_at:
        on = {n for r in records if r.group.upper() == "OBST" for _, n in _names(r, "")}
        late = [r for r in records if r.group.upper() == "SURF" and value(r.body, "ID") in on and (known.get(value(r.body, "ID")) or {}).get("kind") == "prescribed"]
        if len(late) == 1:
            r, new = late[0], line(late[0])
            if value(r.body, "IGNITION_TEMPERATURE") is None:
                new = _with(new, "IGNITION_TEMPERATURE", f"{lit_at:g}")
            if not known[value(r.body, "ID")]["materials"]:
                if "STUFF" in {value(m.body, "ID") for m in records if m.group.upper() == "MATL"}:
                    new = _with(_with(new, "MATL_ID", "'STUFF'"), "THICKNESS", "0.1")
                else:
                    out.append(f"SURF {value(r.body, 'ID')} has no material, so it cannot warm up to its ignition temperature: add {STUFF}")
            if new != line(r):
                swap(r, f"the object is to start burning at {lit_at:g} °C and not at once", new)
    for r in records:
        group, xb = r.group.upper(), reals(r.body, "XB", 6)
        if group == "SURF" and predicted and any(m in reacting for m in (known.get(value(r.body, "ID") or "") or {}).get("materials", [])):
            if re.search(r"\b(?:HRRPUA|MLRPUA|REFERENCE_HEAT_FLUX|IGNITION_TEMPERATURE)\s*=", r.body, re.I):
                swap(r, "a SURF has a given burning rate and a material that reacts, FDS takes only one", _without(
                    line(r), "HRRPUA", "MLRPUA", "RAMP_Q", "TAU_Q", "IGNITION_TEMPERATURE", "REFERENCE_HEAT_FLUX", "REFERENCE_THICKNESS"))
        elif group == "MATL" and predicted and REACTS.search(r.body) and len(set(fuels)) == 1:
            fuel, new, why = fuels[0], line(r), ""
            single = (_positive(r.body, "N_REACTIONS") or 1) == 1
            used = any(value(r.body, "ID") in s["materials"] for s in known.values())
            if single and used and not _yields(r.body) and not re.search(r"\bNU_(?:MATL|PART)\b", r.body, re.I):
                new, why = _with(_with(new, "NU_SPEC", "1."), "SPEC_ID", f"'{fuel}'"), "the material reacts but gives off no fuel"
            liquid = LIQUIDS.get(fuel.upper())
            if liquid and single and used and fuel in _yields(new) and sum(fuel in _yields(m.body) for m in reacting.values()) <= 1:
                if re.search(r"\bREFERENCE_TEMPERATURE\s*=", new, re.I):
                    new = _without(new, "REFERENCE_TEMPERATURE", "PYROLYSIS_RANGE", "HEATING_RATE")
                for name, right in liquid.items():
                    has = _positive(new, name)
                    off = has is None or (name == "BOILING_TEMPERATURE" and abs(has - right) > 10) or (name == "HEAT_OF_REACTION" and not right / 3 < has < right * 3)
                    if off and not (has and given(has)) and not re.search(rf"\b{name}_RAMP\b", new, re.I):
                        new = _with(new, name, f"{right:g}")
                if new != line(r) and not why:
                    why = f"the values of liquid {fuel} differ from those in FDS's own inputs"
            if why:
                swap(r, why, new)
        elif group == "OBST" and any(not index and len(v) == 3 for index, v in _strings(r.body, "SURF_ID")):
            swap(r, "SURF_ID takes one name, three names for the top, the sides and the bottom are SURF_IDS", re.sub(r"\bSURF_ID\s*=", "SURF_IDS=", line(r), flags=re.I))
        elif group == "OBST" and xb and high and abs(xb[5] - floor - high) < 1e-6 and not _strings(r.body, "SURF_IDS") and not _strings(r.body, "SURF_ID6") and (
                known.get(value(r.body, "SURF_ID") or "") or {}).get("kind") == "prescribed" and re.search(r"\b(?:on|over|across) (?:its |the |the whole |its whole |the entire )?(?:top|upper)\b|\btop (?:face|surface|side)\b", said, re.I):
            swap(r, "only the top was asked to burn", re.sub(r"\bSURF_ID\s*=\s*('[^']*')", r"SURF_IDS=\1,'INERT','INERT'", line(r), flags=re.I))
        elif group == "OBST" and xb and (names := next((v for _, v in _strings(r.body, "SURF_IDS")), None)) and len(names) == 3:
            burns = [bool((known.get(n) or {}).get("kind")) for n in names]
            soft = re.search(r"\b(?:bed|mattress|sofa|couch|settee|armchair|box|crate|stack|pallet)\b", said, re.I)
            if burns[0] and high and soft and abs(xb[5] - floor - high) < 1e-6 and xb[4] > floor + 1e-6 and not any(b != xb and abs(b[5] - xb[4]) < 1e-6 for b in boxes):
                swap(r, f"the {soft[0].lower()} is {high:g} m high and stands on the floor, but the OBST floats {xb[4] - floor:g} m above it", re.sub(
                    r"\bXB\s*=\s*[-+.\dEe]+(?:\s*,\s*[-+.\dEe]+){5}", "XB=" + ",".join(f"{x:g}" for x in (*xb[:4], floor, xb[5])), line(r), flags=re.I))
                continue
            if burns[2] and not burns[0] and abs(xb[4] - floor) < 1e-6:
                above = any(abs(v[4] - xb[5]) < 1e-6 and v[0] < xb[1] and v[1] > xb[0] and v[2] < xb[3] and v[3] > xb[2] for v in lit)
                names = [names[0], names[1], names[0]] if above else [names[2], names[1], names[0]]
                swap(r, "the third name of SURF_IDS is the underside, which stands on the floor and cannot burn", re.sub(
                    r"\bSURF_IDS\s*=\s*'[^']*'\s*,\s*'[^']*'\s*,\s*'[^']*'", "SURF_IDS=" + ",".join(f"'{n}'" for n in names), line(r), flags=re.I))
        elif group == "VENT" and re.search(r"\b(?:VEL|VOLUME_FLOW|HRRPUA|MLRPUA|TAU_[QV]|RAMP_[QV])\s*=", r.body, re.I):
            swap(r, "these parameters belong to SURF and not to VENT", _without(line(r), "VEL", "VOLUME_FLOW", "HRRPUA", "MLRPUA", "TAU_Q", "TAU_V", "RAMP_Q", "RAMP_V"))
        elif group == "VENT" and xb and (kind := (known.get(value(r.body, "SURF_ID") or "") or {}).get("kind")) and abs(xb[5] - xb[4]) < 1e-6 and xb[1] - xb[0] > 1e-6 and xb[3] - xb[2] > 1e-6:
            put = lambda box: re.sub(r"\bXB\s*=\s*[-+.\dEe]+(?:\s*,\s*[-+.\dEe]+){5}", "XB=" + ",".join(f"{round(x, 4):g}" for x in box), line(r), flags=re.I)
            under = [b for b in boxes if abs(b[5] - xb[4]) < 1e-6]
            if kind == "pyrolysis" and predicted and high and not under:
                name = value(r.body, "SURF_ID")
                swap(r, f"the object that burns is {high:g} m high, but SURF {name} lies flat on the floor",
                     f"&OBST XB={','.join(f'{x:g}' for x in (*xb[:5], xb[4] + high))}, SURF_IDS='{name}','INERT','INERT' /")
            elif len(under) == 1 and xb[4] > floor + 1e-6:
                b, new = under[0], list(xb)
                touches = all(xb[2 * a] < b[2 * a + 1] and xb[2 * a + 1] > b[2 * a] for a in (0, 1))
                for a in (0, 1):
                    size = xb[2 * a + 1] - xb[2 * a]
                    if size <= b[2 * a + 1] - b[2 * a] + 1e-6:
                        new[2 * a] = max(b[2 * a], min(xb[2 * a], b[2 * a + 1] - size))
                        new[2 * a + 1] = new[2 * a] + size
                if touches and max(abs(x - y) for x, y in zip(new, xb)) > 1e-6:
                    swap(r, "the burner reaches beyond the object that it lies on", put(new))
    return out


def _names(r: Record, default: str) -> list[tuple[str, str]]:
    """(face, SURF) of an OBST."""
    for name, faces in (("SURF_ID6", ("side", "side", "side", "side", "bottom", "top")), ("SURF_IDS", ("top", "sides", "bottom"))):
        if found := [n for _, v in _strings(r.body, name) for n in v]:
            return list(zip(faces, found))
    return [("all faces", value(r.body, "SURF_ID") or default)]


def _label(text: str, r: Record) -> str:
    """The everyday word for an OBST, from its ID or the remark beside or above it."""
    end = text.find("\n", r.end)
    beside = text[r.end + 1:end if end >= 0 else len(text)]
    above = text[max(0, r.start - 300):r.start].rstrip(" \t").rstrip("\n").rsplit("\n", 1)[-1]
    for words in (value(r.body, "ID") or "", beside, "" if above.lstrip().startswith("&") else above, *[n.replace("_", " ") for _, n in _names(r, "")]):
        if m := ITEMS.search(words.replace("_", " ")):
            return m[1].lower()
    return ""


def fire(text: str) -> dict:
    """`kinds` of fire in the file, `burning` surfaces, `objects` with whether they can burn, and `faults`."""
    records = scan(text)
    known = surfaces(records)
    default = next((n for r in records if r.group.upper() == "SURF" and re.search(r"\bDEFAULT\s*=\s*\.?T", r.body, re.I) and (n := value(r.body, "ID"))), None)
    default = default or next((n for r in records if r.group.upper() == "MISC" and (n := value(r.body, "SURF_DEFAULT"))), "INERT")
    materials = {value(r.body, "ID") for r in records if r.group.upper() == "MATL"} - {None}
    missing: dict[str, float] = {}      # a MATL used where a SURF belongs, with the depth of the object
    breaks = [m.start() for m in re.finditer("\n", text)]
    at = lambda r: bisect_left(breaks, r.start) + 1
    applied, objects, vents, flat = {default}, [], [], []
    for r in records:
        group = r.group.upper()
        applied |= {n for key in ("SURF_ID", "SURF_IDS", "SURF_ID6") if group != "SURF" for _, v in _strings(r.body, key) for n in v}
        if group == "VENT" and (known.get(value(r.body, "SURF_ID") or "") or {}).get("kind") and (xb := reals(r.body, "XB", 6)):
            vents.append((xb, value(r.body, "SURF_ID")))
    for r in records:
        if r.group.upper() != "OBST":
            continue
        faces, xb, label = _names(r, default), reals(r.body, "XB", 6), _label(text, r)
        burning = [(f, n, known[n]) for f, n in faces if n in known and known[n]["kind"]]
        if xb and "MULT_ID" not in r.body.upper():
            size = [abs(xb[2 * a + 1] - xb[2 * a]) for a in range(3)]
            for _, n in faces:
                if n in materials and n not in known and min(size) > 0:
                    missing[n] = min(missing.get(n, 1e9), *size)
            area = {"top": size[0] * size[1], "bottom": size[0] * size[1], "sides": (size[0] + size[1]) * size[2], "all faces": max(size[0] * size[1], (size[0] + size[1]) * size[2])}
            if burning and all(area.get(face, 1) < 1e-9 for face, _, _ in burning):
                flat.append(f"the {label or 'OBST'} on line {at(r)} does not burn: its {burning[0][0]} ({burning[0][1]}) has no area, "
                            f"because XB is {size[0]:g} m x {size[1]:g} m x {size[2]:g} m. Give it its full length, width and height")
        on = [n for v, n in vents if xb and all(v[2 * a] >= xb[2 * a] - 1e-6 and v[2 * a + 1] <= xb[2 * a + 1] + 1e-6 for a in range(3))]
        if label or burning or on:
            objects.append({"name": label or value(r.body, "ID") or "OBST", "line": at(r), "burning": burning, "vents": on,
                            "inert": [(f, n) for f, n in faces if not (n in known and known[n]["kind"])]})
    burning = {n: s for n, s in known.items() if s["kind"]}
    kinds = list(dict.fromkeys(s["kind"] for n, s in burning.items() if n in applied))
    volume = any(r.group.upper() == "INIT" and _positive(r.body, "HRRPUV") for r in records)
    if volume and "prescribed" not in kinds:
        kinds.append("prescribed")
    partial = any(r.group.upper() == "CATF" for r in records)
    faults = [f for s in known.values() for f in s["faults"]]
    faults += [f'the record ends at the slash in "{b}": FDS does not read the rest of the line, write the result as one number' for b, _ in cut_off(text)]
    faults += flat + [f"SURF {n} is not defined, only the MATL {n}: add &SURF ID='{n}', MATL_ID='{n}', THICKNESS={d:g} / (ERROR 605; the thickness is taken from the object)" for n, d in missing.items()]
    for r in records:
        if r.group.upper() == "MATL":
            name, boils, heat = value(r.body, "ID"), _positive(r.body, "BOILING_TEMPERATURE"), _positive(r.body, "HEAT_OF_REACTION")
            liquid = next((LIQUIDS[g.upper()] for g in _yields(r.body) if g.upper() in LIQUIDS), None)
            if boils and liquid and abs(boils - 273.15 - liquid["BOILING_TEMPERATURE"]) < 10:
                faults.append(f"MATL {name}: BOILING_TEMPERATURE={boils:g} looks like kelvin, FDS reads °C (about {liquid['BOILING_TEMPERATURE']:g})")
            if heat and heat > MOST_HEAT:
                faults.append(f"MATL {name}: HEAT_OF_REACTION={heat:g} kJ/kg is very high, FDS's own inputs have at most 3000; it is the heat to turn the material into gas, not the heat of combustion")
    faults += [f"SURF {n} can burn, but no VENT, OBST, GEOM or PART uses it" for n in burning if n not in applied]
    heated = volume or any(s["kind"] in ("prescribed", "gas", "liquid") for n, s in burning.items() if n in applied) or re.search(
        r"\b(?:TMP_FRONT|TMP_INNER|TMP_FRONT_INITIAL|EXTERNAL_FLUX|RAMP_EF|NET_HEAT_FLUX|CONVECTIVE_HEAT_FLUX|TGA_ANALYSIS|SOLID_PHASE_ONLY|TMPA|HRRPUV|TEMPERATURE\s*=\s*\d)", text, re.I)
    if "pyrolysis" in kinds and not heated:
        faults.append("the material burns only once something heats it, and the file has no burner, hot surface or external heat flux to ignite it")
    if partial:                     # REAC, MATL or the VENT can stand in the other files
        faults = [f for f in faults if "ERROR 357" in f]
    return {"partial": partial, "kinds": kinds, "burning": {n: s for n, s in burning.items() if n in applied}, "objects": objects, "faults": faults, "volume": volume}


def in_words(text: str, objects: int = 6, called: str = "") -> list[str]:
    """The same as short lines for the user; empty when the file cannot be read. `called` is what the user wrote: an
    object without a name in the file gets the one word for an object in it, if there is just one of each."""
    try:
        f = fire(text)
    except ToolError:
        return []
    lines = []
    if f["partial"]:
        lines.append("&CATF reads further files that are not looked at here, so the lines about the fire can be incomplete")
    if not f["kinds"]:
        lines.append("fire: none, no surface in this file burns")
    else:
        lines.append("fire: " + " and ".join(NAMES[k] for k in f["kinds"]) + ("" if len(f["kinds"]) > 1 else {
            "prescribed": ", you set how much burns; FDS does not work it out from the material",
            "pyrolysis": ", FDS works out how much burns from the material and the heat it receives",
            "liquid": ", FDS works out how much evaporates and burns",
            "gas": ", you set the flow of fuel"}[f["kinds"][0]]))
        lines += [f"SURF {n}: {NAMES[s['kind']]}, {s['why']}" for n, s in list(f["burning"].items())[:6]]
    words = {m[1].lower() for m in ITEMS.finditer(called)}
    unnamed = [o for o in f["objects"] if o["name"] == "OBST"]
    if len(words) == 1 and len(unnamed) == 1 and not words & {o["name"] for o in f["objects"]}:
        unnamed[0]["name"] = next(iter(words))
    seen: dict[tuple[str, str], list[str]] = {}
    for o in f["objects"]:
        predicted = [(face, n) for face, n, s in o["burning"] if s["kind"] in ("pyrolysis", "liquid")]
        given = [(face, n, s) for face, n, s in o["burning"] if s["kind"] in ("prescribed", "gas")]
        if predicted:
            said = f"combustible, its material burns when it is heated ({', '.join(f'{face}: {n}' for face, n in predicted)})"
        elif lit := [(face, n) for face, n, s in given if "starting when" in s["why"]]:
            said = f"combustible as you set it: it burns at the given rate once its surface is hot enough ({', '.join(f'{face}: {n}' for face, n in lit)})"
        elif given:
            said = f"its material is not combustible in this file; it only burns as set on {', '.join(f'{face} ({n})' for face, n, _ in given)}"
        elif o["vents"]:
            said = f"not combustible in this file; only the burner on it burns ({', '.join(dict.fromkeys(o['vents']))})"
        else:
            said = "not combustible in this file, it cannot catch fire"
        if o["burning"] and o["inert"]:
            said += f"; {', '.join(face for face, _ in o['inert'])} cannot burn"
        seen.setdefault((o["name"], said), []).append(str(o["line"]))
    alike = [f"{name} (line{'s' if len(at) > 1 else ''} {', '.join(at[:8])}{' ...' if len(at) > 8 else ''}): {said}" for (name, said), at in seen.items()]
    lines += alike[:objects] + ([f"and {len(alike) - objects} more kinds of objects"] if len(alike) > objects else [])
    return lines + [f"**check:** {x}" for x in f["faults"] + layout.faults(text)]


ASKED = re.compile(r"\bprescribed\b|\bcombustib\w+|\bcombustab\w+|\bflammab\w+|\b(?:kind|type|sort) of (?:a )?fire\b|\bfire (?:kind|type|model|source)\b|\bfuel fire\b|\bpyrolysis (?:or|fire)\b|"
                   r"\b(?:use|uses|using|has|have|is it|is this)\b[^.?]{0,30}\bpyrolysis\b|\bcan\b[^.?]{0,40}\b(?:burn|catch fire)\b", re.I)
CHANGES = re.compile(r"\b(?:make|change|turn|convert|add|write|create|build|fix|repair|correct|replace|give|set|how (?:do|can|to|should))\b", re.I)
PREDICTED = re.compile(r"\bpyrolys\w*|\bdecompos\w+|\bburning rate\b[^.;]{0,40}\b(?:predict|calculat|comput)\w*|\b(?:predict|calculat|comput)\w*[^.;]{0,30}\bburning rate\b|\bevaporat\w+", re.I)


def answer(text: str, name: str = "", called: str = "") -> str:
    """A reply to a question about the fire of a script, for the user."""
    lines = in_words(text, 12, called)
    if not lines:
        return "The script cannot be read: check quotes and closing slashes."
    said = f"**The fire in {name or 'this script'}**, worked out from its lines:\n\n" + "\n".join(f"- {x}" for x in lines)
    if any("combustible in this file" in x for x in lines):
        said += ("\n\nWhat is not combustible here may well burn in reality. FDS lets an object catch fire only if its SURF has HRRPUA with IGNITION_TEMPERATURE "
                 "(burning rate given, ignition worked out), or a MATL with a reaction that gives off the FUEL of &REAC (pyrolysis).")
    return said
