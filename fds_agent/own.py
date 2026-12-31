"""Your own teaching material and simulations as search entries: slides, papers, transcripts, FDS inputs and their results.

Everything is only read, and the entries stay in the local index: slides and papers are usually protected by copyright.
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import re
import zipfile
from functools import lru_cache
from pathlib import Path, PurePosixPath

from . import versions
from .ingest import MAX_CHARS, OWN, SPOKEN, Chunk, _split_long, example_chunks, example_key, fds_records

TEXT = {".txt", ".md", ".srt", ".vtt"}
MAX_BYTES = 100_000_000
MAX_INPUT = 2_000_000
SLOT_S = 120                    # a transcript is cut into pieces of this length
PACK = 1500                     # short slides are joined up to this length
BOILERPLATE = re.compile(r"copyright laws|all rights reserved|written\s+permission of the presenter", re.I)
FOLDED = {ord(a): b for a, b in {"\u2010": "-", "\u2011": "-", "\u2013": "-", "\u2212": "-", "\u2018": "'", "\u2019": "'",
                                 "\u201c": '"', "\u201d": '"', "\u00a0": " ", "\ufb01": "fi", "\ufb02": "fl"}.items()}


def files(entries: list[Path]) -> list[tuple[str, Path]]:
    """(name to show, file) for every file, folder or pattern in the list; links are not followed."""
    out: dict[Path, str] = {}
    for e in entries:
        if "*" in e.name:
            found, base = [f for x in sorted(e.parent.glob(e.name)) for f in ([x] if x.is_file() else sorted(x.rglob("*")))], e.parent
        elif e.is_dir():
            found, base = sorted(e.rglob("*")), e.parent
        else:
            found, base = [e], e.parent
        for f in found:
            if f.is_file() and not f.is_symlink() and f.suffix.lower() in TEXT | {".pdf", ".fds", ".zip"} and f.stat().st_size <= MAX_BYTES:
                out.setdefault(f.resolve(), f.relative_to(base).as_posix())
    return [(name, f) for f, name in out.items()]


@lru_cache(4)
def _runs(entries: tuple[Path, ...]) -> dict[str, Path]:
    """Name of each own simulation that has results: its .smv file."""
    out = {}
    for _, f in files(list(entries)):
        for smv in (f.with_suffix(".smv"), f.parent / f.stem / f"{f.stem}.smv") if f.suffix.lower() == ".fds" else ():
            if smv.is_file():
                out.setdefault(f.stem.lower(), smv)
    return out


def run_named(entries: list[Path], text: str) -> Path | None:
    """The .smv file of the one own simulation that a message names; None if it names none or several."""
    # only names that are no ordinary word: with an underscore, a hyphen or a digit
    words = {w.lower() for w in re.findall(r"(?<![\w\\/.-])[A-Za-z][\w-]*\w(?![\\/])", text) if re.search(r"[_\d-]", w)}
    found = {smv for name, smv in _runs(tuple(entries)).items() if name in words} if words and entries else set()
    return found.pop() if len(found) == 1 else None


def _pdf(data: bytes) -> list[str]:
    import pypdf
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    return [(p.extract_text() or "").translate(FOLDED) for p in pypdf.PdfReader(io.BytesIO(data)).pages]


def page_chunks(name: str, pages: list[str], sha: str, unit: str = "page", version: str = "") -> list[Chunk]:
    """Neighbouring pages joined to entries of a useful length; each names its pages."""
    out, buf, first, at = [], [], 1, 1

    def flush(last: int):
        if buf:
            title = "spoken" if unit == "minutes" else next((ln.strip() for ln in buf[0].splitlines() if re.search(r"[A-Za-z]{3}", ln)), "")[:90]
            where = f"minutes {SLOT_S // 60 * (first - 1)} to {SLOT_S // 60 * last}" if unit == "minutes" else f"{unit} {first}" if first == last else f"{unit}s {first}-{last}"
            text = "\n\n".join(buf)
            # slides are older than the installed FDS: say which names of their records it no longer has
            old = [f for f in versions.record_faults(text, version) if "it was read" in f][:2] if version in versions.table()["versions"] else []
            out.append(Chunk(f"{name} | {title}" + (f" | outdated here: {'; '.join(old)}" if old else "") + f"\n{text}", name, "notes", title, where, "n/a", OWN, sha))
            buf.clear()

    for n, page in enumerate(pages, 1):
        text = "\n".join(" ".join(ln.split()) for ln in page.splitlines() if ln.strip())
        if len(re.findall(r"[A-Za-z]{2,}", text)) < 5 or BOILERPLATE.search(text):
            continue
        for piece in _split_long(text, MAX_CHARS - len(name) - 300):
            if buf and sum(map(len, buf)) + len(piece) > PACK:
                flush(at)
            if not buf:
                first = n
            buf.append(piece)
            at = n
    if buf:
        flush(at)
    return out


def spoken(text: str) -> list[str]:
    """A transcript as one text per SLOT_S: from .srt or .vtt times, or [hh:mm:ss] marks; else as it is."""
    parts: dict[int, list[str]] = {}
    slot = 0
    for ln in text.splitlines():
        t = re.match(r"\s*\[?(\d{1,2}):(\d\d):(\d\d)(?:[.,]\d+)?\]?\s*(?:-->.*)?(.*)", ln)
        if t:
            slot, ln = (int(t[1]) * 3600 + int(t[2]) * 60 + int(t[3])) // SLOT_S, t[4]
        if ln.strip() and not re.fullmatch(r"\s*(?:\d+|WEBVTT.*)\s*", ln):
            parts.setdefault(slot, []).append(ln.strip())
    return [" ".join(parts.get(i, [])) for i in range(max(parts, default=-1) + 1)]


def results(inp: Path, title: str = "") -> str:
    """What the devices of a finished run show: mean over the last fifth of the time, lowest and highest value."""
    folder = next((d for d in (inp.parent / inp.stem, inp.parent) if (d / f"{inp.stem}_devc.csv").is_file()), None)
    if not folder:
        return ""
    with (folder / f"{inp.stem}_devc.csv").open(encoding="utf-8", errors="replace", newline="") as fh:
        rows = list(csv.reader(fh))
    if len(rows) < 4:
        return ""
    units, names = [u.strip() for u in rows[0]], [n.strip() for n in rows[1]]
    data = [[float(v) for v in r] for r in rows[2:] if len(r) == len(names)]
    end = data[-1][0]
    late = [r for r in data if r[0] >= data[0][0] + 0.8 * (end - data[0][0])]
    out = folder / f"{inp.stem}.out"
    done = out.is_file() and "FDS completed successfully" in out.read_text(encoding="utf-8", errors="replace")[-3000:]
    what = {}
    for _, rec, _ in fds_records(inp.read_text(encoding="utf-8", errors="replace")):
        if rec.lstrip().upper().startswith("&DEVC") and (i := re.search(r"\bID\s*=\s*'([^']*)'", rec)) and (q := re.search(r"\bQUANTITY\s*=\s*'([^']*)'", rec)):
            at = re.search(r"\bXYZ\s*=\s*([-+.\d,\s]+)", rec)
            z = [v for v in at[1].replace(" ", "").split(",") if v] if at else []
            what[i[1]] = f" ({q[1]}{f' at z={float(z[2]):g} m' if len(z) == 3 else ''})"
    lines = [f"Results of the simulation {inp.stem}{f' ({title})' if title else ''}: {'completed' if done else 'not completed'}, last output at {end:g} s. "
             f"Mean over {late[0][0]:g} to {end:g} s, then lowest and highest value of the whole run:"]
    for i in range(1, len(names)):
        v = [r[i] for r in data]
        lines.append(f"{names[i]}{what.get(names[i], '')}: mean {sum(r[i] for r in late) / len(late):.4g} {units[i]}, {min(v):.4g} to {max(v):.4g}")
    return "\n".join(lines)


def _inputs(name: str, f: Path) -> list[tuple[str, str, Path | None]]:
    """(name, text, file) of an input or of the inputs in an archive, which is not unpacked."""
    if f.suffix.lower() == ".fds":
        return [(name, f.read_text(encoding="utf-8", errors="replace"), f)] if f.stat().st_size <= MAX_INPUT else []
    with zipfile.ZipFile(f) as z:
        return [(f"{name}/{i.filename}", z.read(i).decode("utf-8", errors="replace"), None) for i in z.infolist()
                if i.filename.lower().endswith(".fds") and i.file_size <= MAX_INPUT]


def chunks(entries: list[Path], version: str, log=print) -> list[Chunk]:
    out: list[Chunk] = []
    seen: dict[str, int] = {}
    decks: list[tuple[str, str, Path | None]] = []
    for name, f in files(entries):
        kind = f.suffix.lower()
        try:
            if kind in (".fds", ".zip"):
                decks += _inputs(name, f)
                pdfs = []
                if kind == ".zip":
                    with zipfile.ZipFile(f) as z:
                        pdfs = [(f"{name}/{i.filename}", z.read(i)) for i in z.infolist() if i.filename.lower().endswith(".pdf") and i.file_size <= MAX_BYTES]
            else:
                pdfs = [(name, f.read_bytes())] if kind == ".pdf" else []
            for n, data in pdfs:
                out += page_chunks(str(PurePosixPath(n).with_suffix("")), _pdf(data), hashlib.sha256(data).hexdigest(), "slide" if "slides" in n.lower() or "session" in n.lower().rsplit("/", 1)[-1] else "page", version)
            if kind in TEXT:
                text = f.read_text(encoding="utf-8", errors="replace")
                timed = kind in (".srt", ".vtt")
                out += page_chunks(str(PurePosixPath(name).with_suffix("")) + (f" ({SPOKEN})" if timed else ""), spoken(text), hashlib.sha256(text.encode()).hexdigest(), "minutes" if timed or re.search(r"^\s*\[\d+:\d\d:\d\d\]", text, re.M) else "part")
        except Exception as e:                      # one unreadable file must not stop the others
            log(f"own material: {name} left out, {type(e).__name__}: {e}")
    for name, text, _ in decks:
        seen[example_key(text)] = seen.get(example_key(text), 0) + 1
    done = set()
    for name, text, f in decks:
        intro = text[:text.find("&")].strip().splitlines()[:1]
        title = " ".join(intro)[:160] or (m[1] if (m := re.search(r"\bTITLE\s*=\s*'([^']*)'", text)) else "")
        if f and (table := results(f, title)):
            sha = hashlib.sha256(table.encode()).hexdigest()
            head, *rows = table.split("\n")
            for i, piece in enumerate(_split_long("\n".join(rows), MAX_CHARS - len(head) - 60), 1):
                out.append(Chunk(f"{head}\n{piece}", f"Results of {name}", "notes", f"device results, part {i}", "", "n/a", OWN, sha))
        k = example_key(text)
        if k in done:
            continue
        done.add(k)
        old = [x["text"] for x in versions.check(text, version)][:3] if version in versions.table()["versions"] else []
        about = " | ".join([*intro, *(["not for this release: " + "; ".join(old)] if old else [])])[:400]
        for c in example_chunks(name, text, "n/a", seen[k] - 1, about):
            c.licence = OWN
            out.append(c)
    return out
