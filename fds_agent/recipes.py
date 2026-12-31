"""Short recipes cut from the FDS verification and validation inputs: the records that show one feature.

A whole example buries the two records that matter among many others. A recipe keeps those
records, unchanged, and the ones they refer to.
"""

from __future__ import annotations

import re

MAX_CHARS, MAX_RECORDS, PER_FEATURE = 1500, 10, 2
LINKED = {"PROP", "SURF", "MATL", "CTRL", "DEVC", "RAMP", "SPEC", "PART", "HVAC", "VENT", "MULT", "MOVE", "INIT", "REAC", "OBST", "HOLE"}
Record = tuple[str, str]        # group, text
# settings that switch physics off for a test and must not be copied into an ordinary model
TEST_ONLY = re.compile(r"\bHEAT_TRANSFER_COEFFICIENT|\b(EMISSIVITY|IGNITION_TEMPERATURE)\s*=\s*0*\.?0*\s*[,/\n ]|\bTMP_FRONT\b|\bRADIATION\s*=\s*\.?F", re.I)

# title in plain words, words of a request that need it, record that shows it
FEATURES: list[tuple[str, str, str]] = [
    ("Smoke detector or smoke alarm", r"smoke (detector|alarm)", r"&PROP\b.*'CHAMBER OBSCURATION'"),
    ("Aspirating smoke detection", r"aspirat", r"&DEVC\b.*'ASPIRATION'"),
    ("Beam smoke detector", r"beam (smoke )?detector|optical beam", r"&(DEVC|PROP)\b.*'PATH OBSCURATION'"),
    ("Heat detector with RTI and activation temperature", r"heat detector|thermal detector", r"&PROP\b.*'LINK TEMPERATURE'"),
    ("Sprinkler with water spray", r"sprinkler", r"&PROP\b(?=.*\bACTIVATION_TEMPERATURE)(?=.*\bPART_ID).*'SPRINKLER LINK TEMPERATURE'"),
    ("Fan or supply and extract air at a given volume flow", r"\bfan\b|extract|exhaust|supply air|ventilat|m3/s|m³/s", r"&SURF\b.*\bVOLUME_FLOW\s*="),
    ("Air blown in at a given velocity", r"\bfan\b|blow|m/s|inflow|jet", r"&SURF\b.*\bVEL\s*=\s*-"),
    ("Ventilation duct or HVAC network", r"hvac|\bducts?\b|ductwork", r"&HVAC\b.*'DUCT'"),
    ("Leakage through small gaps of a closed compartment", r"leak|airtight|air-tight|small gaps", r"&ZONE\b.*\bLEAK_AREA"),
    ("Wind over open ground", r"\bwind\b", r"&WIND\b.*\bSPEED\s*=\s*[1-9]"),
    ("Whole side of the domain open", r"outdoor|open air|outside|all (four )?sides|tunnel|corridor", r"&VENT\b.*\b[DM]B\s*=.*'OPEN'"),
    ("Symmetry plane, half of a room", r"symmetr|mirror", r"&VENT\b.*'MIRROR'"),
    ("Periodic boundary", r"periodic", r"&VENT\b.*'PERIODIC'"),
    ("Fire that grows with t squared, TAU_Q", r"t-?squared|t²|t2 fire|grow", r"&SURF\b(?=.*\bHRRPUA\s*=).*\bTAU_Q\s*=\s*-?[1-9]"),
    ("Heat release rate that follows a curve over time, RAMP_Q", r"curve|over time|ramp|decay|grow", r"&SURF\b(?=.*\bHRRPUA\s*=).*\bRAMP_Q\s*="),
    ("Fire that spreads over a surface at a given rate", r"spread", r"&(SURF|VENT)\b.*\bSPREAD_RATE\s*="),
    ("Item that ignites at a surface temperature", r"ignit", r"&SURF\b(?=.*\bHRRPUA\s*=).*\bIGNITION_TEMPERATURE\s*="),
    ("Material that pyrolyses into fuel gas", r"pyroly|char|decompos", r"&MATL\b(?=.*\b(NU_SPEC|SPEC_ID)\b).*\bN_REACTIONS\s*="),
    ("Circular burner", r"circular|round|diameter", r"&VENT\b(?=.*\bXYZ\s*=).*\bRADIUS\s*="),
    ("Wall of layers with materials and backing", r"layer|insulat|gypsum|plasterboard|concrete|brick|wall lining|thick", r"&SURF\b(?!.*(MASS_FRACTION|HRRPUA|EXTERNAL_FLUX|TMP_))(?=.*\bMATL_ID[^=]*=\s*'[^']*'\s*,\s*')(?=.*\bTHICKNESS).*\bBACKING\s*="),
    ("Adiabatic surface without heat loss", r"adiabatic|no heat", r"&SURF\b.*\bADIABATIC\s*="),
    ("Obstruction that burns away", r"burn(s|t)? away|consumed", r"&SURF\b.*\bBURN_AWAY\s*="),
    ("Door or window that opens or an object that disappears by a device or at a time", r"opens? (at|when|after)|\bbreaks\b|is removed|disappear|\bcloses\b", r"&(OBST|HOLE|VENT)\b.*\b(DEVC_ID|CTRL_ID)\s*="),
    ("Control logic: any, all, delay or timer", r"\bdelay|both detectors|either|logic|control", r"&CTRL\b.*'(ANY|ALL|TIME_DELAY|ONLY|AT_LEAST|LATCH|KILL)'"),
    ("Heat flux gauge on a surface", r"heat flux|radiation (on|to|at)|radiomet", r"&DEVC\b(?=.*\bIOR\s*=).*'GAUGE HEAT FLUX'"),
    ("Surface temperature device, WALL TEMPERATURE", r"surface temperature|wall temperature", r"&DEVC\b(?=.*\bIOR\s*=).*'WALL TEMPERATURE'"),
    ("Temperature inside a solid at a depth", r"depth|inside the wall|within the wall|through the thickness", r"&DEVC\b(?=.*\bDEPTH\s*=).*'INSIDE WALL TEMPERATURE'|&PROF\b.*'TEMPERATURE'"),
    ("Smoke layer height and layer temperatures", r"layer height|smoke layer|hot layer|interface height|layer temperature", r"&DEVC\b.*'(LAYER HEIGHT|UPPER TEMPERATURE|LOWER TEMPERATURE)'"),
    ("Visibility through smoke", r"visibilit", r"&(DEVC|SLCF)\b.*'VISIBILITY'"),
    ("Mass or volume flow through a door or opening", r"flow (rate )?through|mass flow|volume flow", r"&DEVC\b(?=.*'AREA INTEGRAL').*\bQUANTITY\s*=\s*'([UVW]-VELOCITY|MASS FLUX [XYZ])'"),
    ("Mean, maximum or integral over an area or volume", r"\bmean\b|average|integral|maximum over", r"&DEVC\b.*\bSPATIAL_STATISTIC\s*="),
    ("Thermocouple", r"thermocouple", r"&DEVC\b.*'THERMOCOUPLE'"),
    ("Several equal meshes or repeated objects, MULT", r"meshes|repeat|array|row of|rack", r"&MESH\b.*\bMULT_ID\s*="),
    ("Finer cells in part of a mesh, TRNX, TRNY, TRNZ", r"stretch|finer|non-?uniform", r"&TRN[XYZ]\b"),
    ("Ambient temperature, pressure or humidity", r"ambient|winter|summer|humid|\bcold\b|outside (air )?temperature", r"&MISC\b.*\bTMPA\s*="),
    ("Sloping tunnel, GVEC", r"\bslop(e|ing)|inclin", r"&MISC\b.*\bGVEC\s*=\s*-?\d*\.?\d*[1-9]\d*\.?\d*\s*,.*,\s*-\d"),
    ("Hot volume or gas mixture at the start, INIT", r"initial|at the start|filled with", r"&INIT\b.*\b(TEMPERATURE|MASS_FRACTION|VOLUME_FRACTION)\b"),
    ("Vegetation or grass fire with particles", r"vegetation|\bgrass|\btrees?\b|\bcrown|shrub|wildfire", r"&INIT\b.*\bPART_ID\s*=.*\bMASS_PER_VOLUME\s*="),
    ("Level set wildfire spread over terrain", r"level set|terrain|wildfire", r"&MISC\b.*\bLEVEL_SET_MODE\s*="),
    ("Fuel spray nozzle or water mist", r"spray|nozzle|mist", r"&PROP\b.*\bPARTICLE_VELOCITY\s*="),
    ("Soot and carbon monoxide yields of the fuel", r"soot|carbon monoxide|\bCO\b|yield", r"&REAC\b.*\b(SOOT_YIELD|CO_YIELD)\s*="),
    ("Fire that goes out for lack of oxygen", r"extinct|extinguish|oxygen|under-?ventilated", r"&(REAC|COMB)\b.*\b(LOWER_OXYGEN_LIMIT|EXTINCTION_MODEL)\s*="),
]


# the folder made for a feature shows it better than a short input that only uses it
FOLDER = {"Vegetation": "WUI", "Fire that goes out": "Extinction", "Material that pyro": "Pyrolysis", "Fuel spray": "Sprinklers_and_Sprays",
          "Ventilation duct": "HVAC", "Leakage": "HVAC", "Circular burner": "Fires", "Soot and": "Fires", "Heat release rate that": "Fires", "Obstruction that": "Fires",
          "Wall of layers": "Heat_Transfer", "Heat detector": "Detectors", "Sprinkler": "Sprinklers_and_Sprays", "Visibility": "Detectors"}


def needed(text: str) -> list[str]:
    """Titles of the features that a request in plain words calls for."""
    return [title for title, words, _ in FEATURES if re.search(words, text, re.I)]


def flat(record: str) -> str:
    return " ".join(ln.split("!")[0] if ln.count("'", 0, ln.find("!")) % 2 == 0 else ln for ln in record.splitlines())


def cut(records: list[Record], pattern: str) -> list[str]:
    """The first record that matches, the records it names and those that use it, in file order."""
    rows = [(g, t, flat(t)) for g, t in records if g]
    hit = next((i for i, (_, _, f) in enumerate(rows) if re.search(pattern, f, re.I)), None)
    if hit is None:
        return []

    def own(f):
        m = re.search(r"\bID\s*=\s*'([^']+)'", f)
        return m[1] if m else None

    def names(f):
        return set(re.findall(r"'([^']+)'", re.sub(r"\bID\s*=\s*'[^']*'", "", f)))     # a SURF and its MATL may share a name

    keep = {hit}
    if own(rows[hit][2]):                                       # who uses it
        users = [i for i, (g, _, f) in enumerate(rows) if g in LINKED and own(rows[hit][2]) in names(f)]
        keep |= set(users[:2])
    for _ in range(3):                                          # what these refer to
        wanted = set().union(*(names(rows[i][2]) for i in keep))
        for i, (g, _, f) in enumerate(rows):
            if g in LINKED - {"VENT", "OBST", "HOLE"} and own(f) in wanted and sum(own(rows[k][2]) == own(f) and rows[k][0] == g for k in keep) < 3:
                keep.add(i)
    mesh = next((i for i, (g, _, _) in enumerate(rows) if g == "MESH"), None)
    if mesh is not None:
        keep.add(mesh)
    out = [rows[i][1].strip() for i in sorted(keep)]
    if any(TEST_ONLY.search(rows[i][2]) for i in keep):
        return []
    return out if len(out) <= MAX_RECORDS and sum(map(len, out)) <= MAX_CHARS else []


def pick(files: list[tuple[str, list[Record]]], described: dict[str, str]) -> list[tuple[str, str, str]]:
    """(title, file, records) of the clearest inputs per feature: described in a guide first, then the shortest."""
    out = []
    for title, _, pattern in FEATURES:
        best = next((f"/{v}/" for k, v in FOLDER.items() if title.startswith(k)), None)
        found = []
        for rel, records in files:
            if text := cut(records, pattern):
                folder = rel.rsplit("/", 1)[0]
                size = sum(map(len, text))
                found.append((size + 400 * rel.startswith("Validation") - 300 * (rel in described) - 3000 * bool(best and best in rel), rel, folder, "\n".join(text)))
        used = set()
        for _, rel, folder, text in sorted(found):
            if folder not in used:
                used.add(folder)
                out.append((title, rel, text))
            if len(used) == PER_FEATURE:
                break
    return out
