"""A repair of the user's own input changes what was faulted, and nothing else.

A language model that is given a whole input to repair tends to rewrite lines that nobody objected to: a door cut
with &HOLE becomes an OPEN &VENT, a comment disappears. These functions take from its version only the changes at the
places that FDS or the assistant's own checks named.
"""
from __future__ import annotations

import difflib
import re

from . import model
from .fds_runner import scan, value
from .tools import ToolError

_NUMBER = re.compile(r"\bline (?:number )?(\d+)\b", re.I)


def _spans(script: str) -> list[tuple[int, int, str]]:
    """First line, last line and ID of every record."""
    out = []
    try:
        records = scan(script)
    except (ToolError, ValueError):
        return out
    for r in records:
        first = script.count("\n", 0, r.start) + 1
        out.append((first, first + script.count("\n", r.start, r.end), (value(r.body, "ID") or "").strip()))
    return out


def faulted_lines(script: str, messages: list[str], version: str) -> set[int]:
    """Lines of the records that the messages of FDS or the assistant's checks are about."""
    spans, lines = _spans(script), set()
    errors = [m for m in messages if "ERROR" in m or "WARNING" in m]
    for m in errors:
        lines |= {int(n) for n in _NUMBER.findall(m)}
        # FDS often names the record by its ID instead of its line: "VENT Fire is not attached to a solid"
        lines |= {a for a, _, name in spans if len(name) > 1 and re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", m)}
    try:
        lines |= {f["line"] for f in model.checks(script, version) if f["line"]}
    except (ToolError, ValueError):
        pass
    whole = set()
    for a, b, _ in spans:               # a number inside a record of several lines means the record
        if any(a <= n <= b for n in lines):
            whole |= set(range(a, b + 1))
    return whole


def only_where_faulted(old: str, new: str, lines: set[int]) -> tuple[str, list[str]]:
    """The new input with the user's lines put back wherever nothing was faulted: (text, lines put back).

    Added lines stay, because a repair may need a record that was missing. With no faulted line there is nothing to
    go by, and the new input is returned as it is.
    """
    if not lines:
        return new, []
    a, b = old.split("\n"), new.split("\n")
    key = lambda x: " ".join(x.split())
    out, kept = [], []
    for kind, i, j, k, m in difflib.SequenceMatcher(None, [key(x) for x in a], [key(x) for x in b], autojunk=False).get_opcodes():
        if kind == "equal":
            out += a[i:j]
        elif kind == "insert":
            out += b[k:m]
        elif not any(n + 1 in lines for n in range(i, j)):
            out += a[i:j]
            kept += [x.strip() for x in a[i:j] if x.strip()]
        else:
            part, left = _block(a[i:j], b[k:m], [n + 1 in lines for n in range(i, j)])
            out += part
            kept += left
    return "\n".join(out), kept


def _block(a: list[str], b: list[str], faulted: list[bool]) -> tuple[list[str], list[str]]:
    """A changed stretch that holds faulted and other lines: each new line goes with the old line it resembles most."""
    key = lambda x: " ".join(x.split())
    owner: list[int | None] = []
    for y in b:
        score, n = max(((difflib.SequenceMatcher(None, key(x), key(y), autojunk=False).ratio(), n) for n, x in enumerate(a)), default=(0.0, 0))
        owner.append(n if score >= 0.5 and key(y) else None)
    # a line that resembles none of the old ones is new: it stays, before the old line that the next placed line belongs to
    place: dict[int, list[str]] = {}
    for p, y in enumerate(b):
        if owner[p] is None:
            place.setdefault(next((o for o in owner[p + 1:] if o is not None), len(a)), []).append(y)
    out, kept = [], []
    for n, x in enumerate(a):
        out += place.get(n, [])
        theirs = [y for p, y in enumerate(b) if owner[p] == n]
        if faulted[n]:
            out += theirs
        else:
            out.append(x)
            if x.strip() and [key(y) for y in theirs] != [key(x)]:
                kept.append(x.strip())
    return out + place.get(len(a), []), kept
