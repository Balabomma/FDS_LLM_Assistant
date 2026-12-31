"""Which parameters each FDS 6 release reads, from the NAMELIST statements of its source.

`python -m fds_agent.versions FOLDER SOURCE` rebuilds versions.json from FOLDER/<release tag>/read.f90 and, for HVAC and
GEOM, which are read elsewhere, from the parameter tables of FOLDER/<release tag>/FDS_User_Guide.tex and SOURCE/*.f90.
The table holds names only: a changed default or meaning of a parameter that kept its name is not in it.
"""

from __future__ import annotations

import difflib
import json
import re
import sys
from functools import lru_cache
from pathlib import Path

from .fds_runner import scan

TABLE = Path(__file__).with_name("versions.json")
NAMED = re.compile(r"\b(?:FDS|version|release|v)[\s\-]*(?:version\s*)?v?(6\.\d{1,2}(?:\.\d{1,2})?)(?![\d.]*\d)", re.I)
ALSO = re.compile(r"\b(?:and|to|with|or|vs\.?|than|until|-)\s+(?:FDS\s*)?v?(6\.\d{1,2}\.\d{1,2})(?![\d.]*\d)", re.I)


def key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def namelists(source: str) -> dict[str, set[str]]:
    """Groups and parameters in the NAMELIST statements of read.f90."""
    out: dict[str, set[str]] = {}
    lines, i = source.splitlines(), 0
    while i < len(lines):
        s = lines[i].split("!")[0].strip()
        if re.match(r"NAMELIST\s*/", s, re.I):
            while s.endswith("&") and i + 1 < len(lines):
                i += 1
                more = lines[i].split("!")[0].strip()
                if more and not more.startswith("#"):
                    s = s[:-1].rstrip() + " " + more.lstrip("&").strip()
            m = re.match(r"NAMELIST\s*/\s*(\w+)\s*/(.*)", s, re.I)
            out.setdefault(m[1].upper(), set()).update(w.upper() for w in re.findall(r"\w+", m[2]))
        i += 1
    return out


def elsewhere(guide: Path, source: Path) -> dict[str, set[str]]:
    """Parameters of the groups that FDS does not read in read.f90, from the tables of that release's User's Guide.

    What only the source of the installed release names is added wherever the group is documented, so that it is not called unknown.
    """
    from .ingest import guide_chunks
    out: dict[str, set[str]] = {}
    tables = guide_chunks("guide", guide, "") if guide.is_file() else []
    for name in ("hvac.f90", "geom.f90"):
        for g, all_ in namelists((source / name).read_text(encoding="utf-8", errors="replace")).items():
            documented = {p.strip() for c in tables if c.group == g for p in c.parameters.split(",") if p.strip()}
            if documented:
                every = {p.strip() for c in guide_chunks("guide", source.parent / "Manuals/FDS_User_Guide/FDS_User_Guide.tex", "")
                         if c.group == g for p in c.parameters.split(",")}
                out[g] = documented | (all_ - every)
    return out


def build(root: Path, source: Path) -> dict:
    """{"versions": [...], "groups": {group: {parameter: [[first, last], ...]}}} with positions in "versions".

    `source` is the Source folder of the installed release, for the groups that are not in read.f90.
    """
    folders = sorted((d for d in root.iterdir() if (d / "read.f90").is_file()), key=lambda d: key(d.name))
    names = [".".join(map(str, key(d.name))) for d in folders]
    groups: dict[str, dict[str, list[list[int]]]] = {}
    for n, d in enumerate(folders):
        for g, params in (namelists((d / "read.f90").read_text(encoding="utf-8", errors="replace")) | elsewhere(d / "FDS_User_Guide.tex", source)).items():
            for p in params:
                spans = groups.setdefault(g, {}).setdefault(p, [])
                if spans and spans[-1][1] == n - 1:
                    spans[-1][1] = n
                else:
                    spans.append([n, n])
    return {"versions": names, "groups": {g: dict(sorted(ps.items())) for g, ps in sorted(groups.items())}}


@lru_cache(1)
def table() -> dict:
    return json.loads(TABLE.read_text(encoding="utf-8"))


def pick(version: str) -> tuple[str | None, str]:
    """The release in the table for a version as the user wrote it, and what to say when it is another one."""
    have = table()["versions"]
    if version in have:
        return version, ""
    k = key(version)
    if len(k) == 2 and (same := [v for v in have if key(v)[:2] == k]):
        return same[-1], f"FDS {version} is taken as its last release in the table, {same[-1]}."
    older = [v for v in have if key(v) < k]
    if not older:
        return None, f"FDS {version} is older than the first release in the table, {have[0]}: its source is not available as a release on GitHub."
    if k > key(have[-1]):
        return None, f"FDS {version} is newer than the last release in the table, {have[-1]}."
    return older[-1], f"FDS {version} is not in the table; the release before it, {older[-1]}, is used."


def asked(text: str) -> list[str]:
    """FDS versions named in a message, in the order of the text."""
    first = NAMED.search(text)
    if not first:
        return []
    found = [(m.start(1), m[1]) for m in NAMED.finditer(text)] + [(m.start(1), m[1]) for m in ALSO.finditer(text)]
    return list(dict.fromkeys(v for _, v in sorted(found)))


def reads(group: str, name: str, version: str) -> bool:
    n = table()["versions"].index(version)
    return any(a <= n <= b for a, b in table()["groups"].get(group, {}).get(name, ()))


def spans(group: str, name: str) -> str:
    """"6.6.0 to 6.7.9", "since 6.8.0", ..."""
    have = table()["versions"]
    out = []
    for a, b in table()["groups"].get(group, {}).get(name, ()):
        last = b == len(have) - 1
        if a == 0:
            out.append("in all releases of the table" if last else f"up to {have[b]}")
        else:
            out.append(f"since {have[a]}" if last else f"only in {have[a]}" if a == b else f"from {have[a]} to {have[b]}")
    return " and ".join(out)


def history(name: str) -> dict[str, str]:
    """{group: when the group reads this parameter}."""
    return {g: spans(g, name.upper()) for g, ps in table()["groups"].items() if name.upper() in ps}


@lru_cache(None)
def _known(group: str, version: str) -> frozenset[str]:
    return frozenset(p for p in table()["groups"].get(group, {}) if reads(group, p, version))


# What took the place of a parameter that newer releases do not read, where the name alone does not tell. Each entry
# was checked in the source (read.f90) and the User's Guide of the release that has the new parameter.
MOVED = {
    ("MISC", "ASSUMED_GAS_TEMPERATURE"): ("SURF", "TMP_GAS_FRONT", "the gas temperature in front of a surface is now set for each surface; without it the surfaces are no longer heated by that gas"),
    ("MISC", "ASSUMED_GAS_TEMPERATURE_RAMP"): ("SURF", "RAMP_TMP_GAS_FRONT", "the ramp of that gas temperature is now given for each surface"),
}


def check(text: str, version: str) -> list[dict]:
    """Groups and parameters of an input that this release does not read: line, group, name, what the table knows."""
    t, out, seen = table(), [], set()
    for r in scan(text):
        g, line = r.group.upper(), text.count("\n", 0, r.start) + 1
        if g == "TAIL":
            continue
        known = _known(g, version)
        if not known:
            when = [spans(g, p) for p in t["groups"].get(g, {})]
            if (g, "") not in seen:
                out.append({"line": line, "group": g, "name": "", "text": f"&{g} is not read by FDS {version}" + (f"; it is read {max(when, key=when.count)}" if when else " or any other release in the table")})
            seen.add((g, ""))
            continue
        for m in re.finditer(r"\b([A-Z]\w*)\s*(?:\([^)]*\)\s*)?=", re.sub(r"'[^']*'|\"[^\"]*\"", lambda q: "'" + " " * (len(q[0]) - 2) + "'", r.body), re.I):
            p = m[1].upper()
            if p in known or (g, p) in seen:
                continue
            seen.add((g, p))
            when = spans(g, p)
            also = [h for h in t["groups"] if h != g and reads(h, p, version)]
            say = f"{p} on &{g} is not read by FDS {version}" + (f"; it is read {when}" if when else "")
            if also and when:
                say += f". FDS {version} has {p} on " + ", ".join("&" + h for h in also[:4])
            elif not when and (near := difflib.get_close_matches(p, known, 2)):
                say += f" or any other release in the table; similar: {', '.join(near)}"
            if (g, p) in MOVED and reads(MOVED[(g, p)][0], MOVED[(g, p)][1], version):
                say += f". FDS {version} has {MOVED[(g, p)][1]} on &{MOVED[(g, p)][0]}: {MOVED[(g, p)][2]}"
            out.append({"line": line, "group": g, "name": p, "text": say})
    return out


def changes(old: str, new: str) -> dict[str, list[str]]:
    """Parameters added, removed and moved to another group between two releases, as GROUP.NAME."""
    groups = table()["groups"]
    a = {(g, p) for g, ps in groups.items() for p in ps if reads(g, p, old)}
    b = {(g, p) for g, ps in groups.items() for p in ps if reads(g, p, new)}
    added, removed = b - a, a - b
    moved = []
    for g, p in sorted(removed):
        to = [h for h, q in added if q == p]
        if len(to) == 1 and sum(q == p for _, q in removed) == 1:
            moved.append((g, p, to[0]))
    gone = {(g, p) for g, p, _ in moved}
    came = {(h, p) for _, p, h in moved}
    return {"added": [f"{g}.{p}" for g, p in sorted(added - came)], "removed": [f"{g}.{p}" for g, p in sorted(removed - gone)],
            "moved": [f"{g}.{p} -> {h}.{p}" for g, p, h in moved]}


# ── in the chat ──

HISTORY = re.compile(r"\b(?:(?:which|what) (?:fds )?(?:versions?|releases?)|when (?:was|were|did)|since when|still (?:valid|exist|read|support|work|available|there)\w*|remov\w+|introduc\w+|added|available|exists?|deprecat\w+|renam\w+|obsolete)\b", re.I)
CHANGED = re.compile(r"\b(?:chang\w*|differ\w*|new|between|upgrad\w*|migrat\w*|compar\w*)\b", re.I)
FITS = re.compile(r"\b(?:check|work|run|read|compatib\w*|valid|convert|upgrad\w*|migrat\w*|port|suit\w*|accept\w*|fit)\b", re.I)
MADE = re.compile(r"\b(?:write|create|make|generate|build|set up)\b", re.I)
LIMITS = "The table holds parameter names from the FDS source. It does not show changed defaults or meanings of names that stayed."


@lru_cache(4)
def quantities(source: Path) -> frozenset[str]:
    """Output quantities in data.f90 of the FDS source, with their old names; empty without the source."""
    f = source / "Source" / "data.f90"
    if not f.is_file():
        return frozenset()
    found = re.findall(r"OUTPUT_QUANTITY\([^)]*\)%(?:OLD_)?NAME\s*=\s*'([^']+)'", f.read_text(encoding="utf-8", errors="replace"))
    return frozenset(q.strip().upper() for q in found) - {"NULL"}


# A record in running text; one that is not closed counts too
_IN_TEXT = re.compile(r"&([A-Z][A-Z0-9]{3})\b((?:'[^'\n]*'|\"[^\"\n]*\"|[^&'\"/`])*)")


def record_faults(text: str, version: str, known_quantities: frozenset[str] = frozenset(), given: str = "") -> list[str]:
    """Names in an answer that this FDS release does not have: groups, parameters and output quantities.

    `given` is the question with the excerpts: a name that stands there was not invented, but a record must still be right.
    """
    groups, out = table()["groups"], []
    every = {p for ps in groups.values() for p in ps}
    now = {g for g in groups if _known(g, version)}

    def near(word, names):
        close = difflib.get_close_matches(word, sorted(names), 3, 0.7)
        return f"; similar: {', '.join(close)}" if close else ""

    for m in _IN_TEXT.finditer(text):
        g, body = m[1], m[2]
        if g not in now:
            when = [spans(g, p) for p in groups.get(g, {})]
            out.append(f"&{g} is not a namelist group of FDS {version}" + (f"; it was read {max(when, key=when.count)}" if when else near(g, now)))
            continue
        for p in re.findall(r"\b([A-Z]\w*)\s*(?:\([^)]*\)\s*)?=", re.sub(r"'[^']*'|\"[^\"]*\"", "''", body), re.I):
            p = p.upper()
            if p not in _known(g, version):
                at = [f"&{x}" for x in sorted(now) if reads(x, p, version)]
                out.append(f"&{g} has no parameter {p} in FDS {version}" + (
                    f"; it was read {spans(g, p)}" if p in groups[g] else f"; it belongs to {', '.join(at[:4])}" if at else near(p, _known(g, version))))
        if known_quantities and g in ("DEVC", "SLCF", "BNDF", "ISOF"):
            for q in re.findall(r"\bQUANTITY\d?\s*(?:\([^)]*\)\s*)?=\s*['\"]([^'\"]+)['\"]", body, re.I):
                if q.strip().upper() not in known_quantities and not re.search(r"[<>.]", q):
                    out.append(f"QUANTITY='{q}' does not exist in FDS" + near(q.strip().upper(), known_quantities))
    for m in re.finditer(r"[`*]{1,3}&?([A-Z][A-Z0-9_]{2,})[`*]{1,3}\s+(?:namelist|group)\b", text):
        if m[1] not in now and not re.search(rf"\b{m[1]}\b", given):
            out.append(f"{m[1]} is not a namelist group")
    for name in re.findall(r"`&?([A-Z][A-Z0-9]*_[A-Z0-9_]*[A-Z0-9])`", text):
        if name not in every and name not in groups and not re.search(rf"\b{name}\b", given) and not re.search(rf"['\"]{name}['\"]", text):
            out.append(f"FDS has no parameter {name}{near(name, every)}")
    return list(dict.fromkeys(out))[:6]


def named(text: str) -> list[str]:
    """Parameters of the table that a message names, in capitals or as words."""
    every = {p for ps in table()["groups"].values() for p in ps}
    capitals = [w for w in re.findall(r"\b[A-Z][A-Z0-9_]{2,}\b", text) if w in every and w != "FDS"]
    # "ground level" means GROUND_LEVEL; single words are too common for this
    words = re.findall(r"[a-z0-9]+", text.lower())
    joined = ["_".join(words[i:i + n]).upper() for n in (3, 2) for i in range(len(words) - n + 1)]
    return list(dict.fromkeys(capitals + [w for w in joined if w in every]))


def script_report(text: str, version: str, note: str = "") -> str:
    found = check(text, version)
    out = [note] if note else []
    if found:
        out.append(f"**FDS {version} does not read {len(found)} name{'s' if len(found) > 1 else ''} in this script:**\n"
                   + "\n".join(f"- line {f['line']}: {f['text']}" for f in found))
    else:
        out.append(f"**FDS {version} reads every group and parameter name in this script.**")
    out.append(LIMITS + " This is no set-up check: only the installed FDS can read the whole file.")
    return "\n\n".join(out)


def _changed(old: str, new: str) -> str:
    d = changes(old, new)
    parts = [f"**From FDS {old} to {new}**: {len(d['added'])} parameters added, {len(d['removed'])} removed, {len(d['moved'])} moved to another group."]
    if d["moved"]:
        parts.append("**Moved:**\n" + "\n".join(f"- {m}" for m in d["moved"]))
    for what in ("removed", "added"):
        by: dict[str, list[str]] = {}
        for name in d[what]:
            g, p = name.split(".")
            by.setdefault(g, []).append(p)
        if by:
            parts.append(f"**{what.capitalize()}:**\n" + "\n".join(f"- &{g}: {', '.join(ps)}" for g, ps in by.items()))
    return "\n\n".join([*parts, LIMITS])


def answer(question: str, script: str = "") -> str | None:
    """What the table alone answers; None leaves the message to the rest of the assistant.

    Args:
        question: The message without a pasted script.
        script: The pasted script, or the one that the message refers to.
    """
    said = asked(question)
    chosen = [pick(v) for v in said]
    notes = " ".join(n for _, n in chosen if n)
    have = [v for v, _ in chosen if v]
    if said and not have:
        return notes + " " + LIMITS if (script and FITS.search(question)) or CHANGED.search(question) or HISTORY.search(question) else None
    if script and have and FITS.search(question) and not MADE.search(question):
        return script_report(script, have[-1], notes)
    if script:
        return None
    words = named(question)
    if words and (said or re.search(r"\b(?:version|release)s?\b", question, re.I)) and HISTORY.search(question):
        lines = []
        for w in words[:6]:
            lines += [f"- `{w}` on `&{g}`: {when}" for g, when in history(w).items()]
            lines += [f"- FDS {v} " + (f"reads `{w}` on " + ", ".join(f"`&{g}`" for g in on) if (on := [g for g in table()["groups"] if reads(g, w, v)]) else f"does not read `{w}`") for v in have]
        t = table()["versions"]
        return "\n\n".join(x for x in (notes, "\n".join(lines), f"The table covers {len(t)} releases from {t[0]} to {t[-1]}. " + LIMITS) if x)
    if len(have) > 1 and CHANGED.search(question) and not words:
        old, new = sorted(have[:2], key=key)
        return (notes + "\n\n" if notes else "") + _changed(old, new)
    return None


@lru_cache(4)
def guide(root: Path, version: str):
    """The User's Guide of a release as excerpts with a word index, or None when it is not on this computer."""
    from rank_bm25 import BM25Okapi

    from .ingest import guide_chunks
    from .retrieval import tokenize
    folder = next((d for d in root.iterdir() if d.is_dir() and key(d.name) == key(version)), None) if root.is_dir() else None
    if not folder or not (folder / "FDS_User_Guide.tex").is_file():
        return None
    chunks = guide_chunks("FDS User's Guide", folder / "FDS_User_Guide.tex", version)
    return chunks, BM25Okapi([tokenize(c.text) for c in chunks])


def excerpts(root: Path | None, version: str, query: str, k: int) -> list:
    """The k excerpts of that release's User's Guide that fit best."""
    from .retrieval import Hit, tokenize
    got = guide(root, version) if root else None
    if not got:
        return []
    chunks, index = got
    scores = index.get_scores(tokenize(query))
    wanted = set(named(query))
    # the table that defines a parameter comes before text that mentions it
    order = sorted(range(len(chunks)), key=lambda i: (-len(wanted & set((chunks[i].parameters or "").split(","))), -scores[i]))
    return [Hit(chunks[i], float(scores[i])) for i in order[:k] if scores[i] > 0]


# ── building the table ──

def main() -> None:
    t = build(Path(sys.argv[1]), Path(sys.argv[2]))
    groups = ",\n".join(f'  {json.dumps(g)}: {json.dumps(ps, separators=(",", ":"))}' for g, ps in t["groups"].items())
    TABLE.write_text(f'{{"versions": {json.dumps(t["versions"])},\n "groups": {{\n{groups}\n}}}}\n', encoding="utf-8", newline="\n")
    print(f"{len(t['versions'])} releases, {len(t['groups'])} groups, {sum(map(len, t['groups'].values()))} parameters -> {TABLE}")


if __name__ == "__main__":
    main()
