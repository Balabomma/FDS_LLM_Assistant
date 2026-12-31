"""Build the search index: `python -m fds_agent.ingest [--no-embed]`.

Guides come from the LaTeX sources; the released PDFs only supply page numbers.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

from . import recipes
from .config import OLLAMA_HOST, ROOT, Config, load_config

MAX_CHARS = 2600          # about 500-900 tokens; nomic-embed-text reads at most 2,048
OVERLAP_CHARS = 300       # prose only
KEEP_RUN = 3              # records kept from a long run of one namelist group in an example
COLLECTION = "fds"
GUIDES = {
    "FDS User's Guide": ("FDS_User_Guide", "FDS_User_Guide.pdf"),
    "FDS Technical Reference Guide": ("FDS_Technical_Reference_Guide", "FDS_Technical_Reference_Guide.pdf"),
    "FDS Verification Guide": ("FDS_Verification_Guide", "FDS_Verification_Guide.pdf"),
    "FDS Validation Guide": ("FDS_Validation_Guide", "FDS_Validation_Guide.pdf"),
    "FDS Configuration Management Plan": ("FDS_Config_Management_Plan", "FDS_Config_Management_Plan.pdf"),
}
SMV_GUIDES = {"Smokeview User's Guide": "SMV_User_Guide.pdf", "Smokeview Technical Reference Guide": "SMV_Technical_Reference_Guide.pdf",
              "Smokeview Verification Guide": "SMV_Verification_Guide.pdf"}
OWN = "your own copy, for private use only"
SPOKEN = "transcript by speech recognition, words can be misheard"
NIST = "NIST, not subject to copyright in the US"


@dataclass
class Chunk:
    text: str
    source: str
    doc_type: str                 # guide | example | code | notes
    section_path: str
    page_or_lines: str
    fds_version: str
    licence: str
    source_sha256: str
    parameters: str = ""          # comma-separated keywords defined in a parameter table
    group: str = ""               # the namelist group of that table
    id: str = ""


# ── LaTeX ────────────────────────────────────────────────────────────────

_VERB = re.compile(r"^([^%\n]*)\\begin\{(lstlisting|verbatim)\}(?:\[[^\]\n]*\])?(.*?)\\end\{\2\}", re.S | re.M)
_TABLE = re.compile(r"\\begin\{(?P<env>xltabular|longtable|tabularx|tabular)\}(?P<body>.*?)\\end\{(?P=env)\}", re.S)
_LEVEL = {"chapter": 0, "section": 1, "subsection": 2, "subsubsection": 3}


def brace_arg(s: str, i: int) -> tuple[str, int]:
    """Content of the {...} group opening at s[i], and the index after it."""
    depth = 0
    for j in range(i, len(s)):
        if s[j] == "{" and s[j - 1] != "\\":
            depth += 1
        elif s[j] == "}" and s[j - 1] != "\\":
            depth -= 1
            if depth == 0:
                return s[i + 1:j], j + 1
    raise ValueError(f"unbalanced brace at {i}: {s[i:i + 60]!r}")


def read_tex(main: Path) -> str:
    """The guide body with its own chapter files inlined, comments removed and listings stashed."""
    def load(p: Path) -> str:
        s = p.read_text(encoding="utf-8", errors="replace")
        s = _VERB.sub(lambda m: f"{m[1]}\n\n\x01{m[3].encode().hex()}\x02\n\n", s)
        s = re.sub(r"(?<!\\)%[^\n]*", "", s)

        def inline(m):
            f = p.parent / (m[1] if m[1].endswith(".tex") else m[1] + ".tex")
            return load(f) if f.is_file() and f.parent == p.parent else ""
        return re.sub(r"\\(?:include|input)\{([^}]*)\}", inline, s)
    s = load(main)
    return modern(s[s.index("\\mainmatter"):])


def modern(s: str) -> str:
    r"""Guides before FDS 6.10 write {\ct NAME\_X} where later ones write \ct{NAME_X}."""
    if len(re.findall(r"\{\\ct\s", s)) <= s.count(r"\ct{"):
        return s
    s = re.sub(r"\{\\ct\s+", r"\\ct{", s)
    # their parameter tables have no row that names the columns
    return re.sub(r"(\\multicolumn\{5\}\{\|c\|\}[^\n]*\\\\\s*\\hline\s*(?:\\hline\s*)?)(\\endfirsthead)", r"\1Keyword & Type & Description & Units & Default \\\\ \\hline\n\2", s)


def clean(s: str, labels: dict[str, str]) -> str:
    """Readable text from a LaTeX fragment; maths is left as LaTeX."""
    s = re.sub(r"\\(?:eq)?ref\{([^}]*)\}", lambda m: labels.get(m[1], f"[{m[1]}]"), s)
    s = re.sub(r"~?\\cite\w*\{[^}]*\}|\\label\{[^}]*\}|\\rule\{[^}]*\}\{[^}]*\}|\\index\{[^}]*\}", "", s)
    s = re.sub(r"\\(hfill|centering|noindent|clearpage|newpage|linebreak(\[\d\])?|hline|endhead|endfirsthead"
               r"|endfoot|endlastfoot|toprule|midrule|bottomrule|normalsize|small|footnotesize|scriptsize)(?![A-Za-z])", " ", s)
    s = re.sub(r"\\num\{([^}]*)\}", r"\1", s)
    s = s.replace("\\degreeCelsius", "°C").replace("\\Delta t", "Δt").replace("\\times", "×")
    s = re.sub(r"\\texorpdfstring\s*\{((?:[^{}]|\{[^{}]*\})*)\}\s*\{([^{}]*)\}", r"\2", s)
    s = re.sub(r"\{\\(?:tt|em|bf|it|rm)\s+([^{}]*)\}", r"\1", s)
    for _ in range(4):
        s = re.sub(r"\\(?:ct|tct|unit|texttt|textbf|textit|emph|text|mbox|url|path)\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\textcolor\{[^{}]*\}\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:underline|textsc|textsuperscript|textsubscript)\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\footnote\{([^{}]*)\}", r" (\1)", s)
    s = re.sub(r"\\(?:tiny|large|Large|bf|em|it|tt|rm|raggedright)(?![A-Za-z])", " ", s)
    s = re.sub(r"\\href\{([^{}]*)\}\{([^{}]*)\}", r"\2 (\1)", s)
    s = re.sub(r"\\(?:paragraph|subparagraph)\*?\{([^{}]*)\}", r"\1: ", s)
    s = re.sub(r"\\item\b\s*", "\n- ", s)
    s = re.sub(r"\\(?:begin|end)\{(?:itemize|enumerate|description|center|table|figure|minipage|quote|flushleft)\*?\}"
               r"(?:\[[^\]]*\])?(?:\{[^{}]*\})?", " ", s)
    s = re.sub(r"\\(?:vspace|hspace|needspace|setlength|includegraphics|addcontentsline)\*?(?:\[[^\]]*\])?(?:\{[^{}]*\})+", " ", s)
    s = s.replace("``", '"').replace("''", '"').replace("~", " ").replace("$", "")
    s = re.sub(r"\\([_%&#$])", r"\1", s)
    return "\n".join(t for t in (re.sub(r"[ \t]+", " ", ln).strip() for ln in s.split("\n")) if t)


def table_rows(body: str, labels: dict[str, str]) -> tuple[str, list[list[str]]]:
    """(caption, rows) of a tabular-like environment; repeated page headers appear once."""
    i = 0                                         # skip [pos] and the width and column arguments
    while m := re.compile(r"\s*(?:\[[^\]]*\]\s*)?(?=\{)").match(body, i):
        arg, end = brace_arg(body, m.end())
        if not re.fullmatch(r"[\s|lcrXpmbS@><{}\d.\\a-z*!]*", arg):
            break
        i = end
    body = body[i:]
    cap = ""
    m = re.search(r"\\caption(?:\[((?:[^\[\]]|\[[^\]]*\])*)\])?\s*(?=\{)", body)
    if m:
        full, _ = brace_arg(body, m.end())
        cap = clean(m[1] or full, labels)
    if "\\endhead" in body and "\\endfirsthead" in body:
        body = body.split("\\endfirsthead")[0] + "\\\\" + body.split("\\endhead", 1)[1]
    body = re.sub(r"\\caption(?:\[(?:[^\[\]]|\[[^\]]*\])*\])?\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}", "", body)
    body = re.sub(r"\\multicolumn\{\d+\}\{[^{}]*\}\s*(?=\{)", "", body)
    rows = []
    for r in re.split(r"\\\\(?:\[[^\]]*\])?|\\tabularnewline", body):
        cells = [clean(c, labels).replace("\n", " ").strip("{} ") for c in re.split(r"(?<!\\)&", r)]
        if any(cells):
            rows.append(cells)
    return cap, rows


@dataclass
class Section:
    number: str
    path: list[str]
    body: str


def split_sections(src: str) -> tuple[list[Section], dict[str, str]]:
    """Sections in order with the printed numbers (fourth-level headings are unnumbered)."""
    counts, appendix, number = [0, 0, 0], False, ""
    path: list[str] = []
    labels: dict[str, str] = {}
    marks: list[tuple[int, int, str, list[str]]] = []
    pat = re.compile(r"\\(chapter|section|subsection|subsubsection)(\*?)(?:\[[^\]]*\])?\s*(?=\{)"
                     r"|\\label\{([^}]*)\}|\\appendix(?![A-Za-z])")
    for m in pat.finditer(src):
        if m[3]:
            if not re.match(r"(tbl|tab|table|fig|figure|eq)[:_]", m[3], re.I):
                labels[m[3]] = number
            continue
        if not m[1]:
            appendix, counts = True, [0, 0, 0]
            continue
        title, end = brace_arg(src, m.end())
        lvl = _LEVEL[m[1]]
        if lvl < 3 and not m[2]:
            counts[lvl] += 1
            counts[lvl + 1:] = [0] * (2 - lvl)
            top = chr(64 + counts[0]) if appendix else str(counts[0])
            number = ".".join([top] + [str(c) for c in counts[1:lvl + 1]])
            title = f"{number} {clean(title, {})}"
        else:
            title = clean(title, {})
        path = path[:lvl] + [""] * (lvl - len(path)) + [title.replace("\n", " ")]
        marks.append((m.start(), end, number, list(path)))
    ends = [s for s, *_ in marks[1:]] + [len(src)]
    return [Section(n, [p for p in pth if p], src[e:stop])
            for (_, e, n, pth), stop in zip(marks, ends)], labels


def section_blocks(body: str, labels: dict[str, str]):
    """Yield ('prose' | 'code' | 'table', payload) in reading order."""
    pos = 0
    pat = re.compile(r"\x01([0-9a-f]*)\x02|" + _TABLE.pattern, re.S)
    for m in list(pat.finditer(body)) + [None]:
        chunk = body[pos:m.start() if m else len(body)]
        for para in re.split(r"\n\s*\n", chunk):
            t = clean(re.sub(r"\\caption(?:\[(?:[^\[\]]|\[[^\]]*\])*\])?\{", r"{Figure: ", para), labels)
            t = re.sub(r"\{Figure: (.*)\}", r"Figure: \1", t, flags=re.S)
            if len(re.sub(r"\W", "", t)) > 2:
                yield "prose", t
        if m is None:
            return
        pos = m.end()
        if m[1] is not None:
            yield "code", bytes.fromhex(m[1]).decode().strip("\n")
        else:
            yield "table", table_rows(m["body"], labels)


def _split_long(t: str, limit: int) -> list[str]:
    """Pieces of at most `limit` characters, cut after sentences, else lines, else words."""
    out = []
    while len(t) > limit:
        w = t[:limit]
        cut = max(w.rfind(". ") + 1, w.rfind("\n"))
        if cut < limit // 3:
            cut = w.rfind(" ")
        if cut <= 0:
            cut = limit
        out.append(t[:cut].strip())
        t = t[cut:].strip()
    return out + ([t] if t else [])


def guide_chunks(name: str, main: Path, version: str) -> list[Chunk]:
    """Chunks of one guide. Tables that exceed the limit are cut between rows, header repeated."""
    src = read_tex(main)
    sha = hashlib.sha256(src.encode()).hexdigest()
    sections, labels = split_sections(src)
    out: list[Chunk] = []
    for sec in sections:
        where = " > ".join(sec.path)
        head = f"{name} {version} | {where}\n"
        room = MAX_CHARS - len(head)
        buf: list[tuple[str, str]] = []

        def emit(text, params="", group=""):
            out.append(Chunk(head + text, name, "guide", where, "", version, NIST, sha, params, group))

        def flush(overlap=False):
            nonlocal buf
            if buf:
                emit("\n".join(t for _, t in buf))
            tail = buf[-1] if buf else ("", "")
            buf = []
            if overlap and tail[0] == "prose":
                cut = tail[1][-OVERLAP_CHARS:]
                cut = cut[cut.find(". ") + 2:] if ". " in cut else ""
                if cut:
                    buf = [("overlap", cut)]

        for kind, val in section_blocks(sec.body, labels):
            if kind == "table":
                cap, rows = val
                if not rows:
                    continue
                k = next((i for i, r in enumerate(rows[:4]) if r[0] == "Keyword"), None)
                hdr = rows[k] if k is not None else rows[0]
                data = rows[k + 1:] if k is not None else rows[1:]
                g = re.match(r"([A-Z][A-Z0-9]{2,3})\b", sec.path[-1].split(" ", 1)[-1]) if k is not None else None
                if any(b[0] != "overlap" for b in buf):
                    flush()
                buf = []
                top = (f"Table: {cap}\n" if cap else "") + " | ".join(hdr) + "\n"
                lines, names, size = [], [], len(top)
                for r in data:
                    ln = " | ".join(r)[:room - len(top) - 1]
                    if lines and size + len(ln) + 1 > room:
                        emit(top + "\n".join(lines), ",".join(names), g[1] if g else "")
                        lines, names, size = [], [], len(top)
                    lines.append(ln)
                    size += len(ln) + 1
                    if k is not None:
                        names.append(re.sub(r"\(.*", "", r[0]).strip())
                if lines:
                    emit(top + "\n".join(lines), ",".join(names), g[1] if g else "")
                continue
            pieces = _split_long(val, room - OVERLAP_CHARS - 20)
            for p in pieces:
                p = f"```\n{p}\n```" if kind == "code" else p
                if buf and sum(len(t) + 1 for _, t in buf) + len(p) > room:
                    flush(overlap=True)
                buf.append((kind, p))
        if any(b[0] != "overlap" for b in buf):
            flush()
    return out


def pdf_pages(pdf: Path, cache_dir: Path) -> list[str]:
    """Letters and digits of every page, for matching chunks to pages. Cached: extraction is slow."""
    st = pdf.stat()
    cache = cache_dir / f"{pdf.stem}_{st.st_size}_{st.st_mtime_ns}.json"
    if cache.is_file():
        return json.loads(cache.read_text(encoding="utf-8"))
    import pypdf
    pages = [re.sub(r"[^A-Za-z0-9]", "", p.extract_text() or "") for p in pypdf.PdfReader(str(pdf)).pages]
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(pages), encoding="utf-8")
    return pages


def add_pages(chunks: list[Chunk], pages: list[str]) -> None:
    """Set 'PDF p. N' where a distinctive run of the chunk's text occurs on exactly one page."""
    for c in chunks:
        body = c.text.split("\n", 1)[1]
        for ln in sorted((s for s in re.split(r"\n|(?<=\.) ", body) if not re.search(r"[\\{}^]", s)), key=len, reverse=True)[:6]:
            key = re.sub(r"[^A-Za-z0-9]", "", ln)[:70]
            if len(key) < 18:
                break
            hits = [i for i, p in enumerate(pages) if key in p]
            if len(hits) == 1:
                c.page_or_lines = f"PDF p. {hits[0] + 1}"
                break


# ── FDS inputs ───────────────────────────────────────────────────────────

def fds_records(text: str) -> list[tuple[str, str, int]]:
    """(group, text, first line) for each &NAMELIST record; text between records has group ''."""
    out, i, line = [], 0, 1
    for m in re.finditer(r"^[ \t]*&(\w+)", text, re.M):
        if m.start() < i:
            continue
        j, quote = m.end(), ""
        while j < len(text):
            ch = text[j]
            if quote:
                quote = "" if ch == quote else quote
            elif ch in "'\"":
                quote = ch
            elif ch == "/":
                break
            j += 1
        nl = text.find("\n", j)
        j = len(text) if nl < 0 else nl
        gap = text[i:m.start()]
        if gap.strip():
            out.append(("", gap.strip("\n"), line))
        line += gap.count("\n")
        rec = text[m.start():j]
        out.append((m[1].upper(), rec.strip("\n"), line))
        line += rec.count("\n")
        i = j
    if text[i:].strip():
        out.append(("", text[i:].strip("\n"), line))
    return out


def example_key(text: str) -> str:
    """Equal for inputs that differ only in numbers, CHID and TITLE."""
    t = re.sub(r"\b(CHID|TITLE)\s*=\s*'[^']*'", "", text)
    t = re.sub(r"[-+]?\d*\.?\d+(?:[EeDd][-+]?\d+)?", "#", t)
    return hashlib.sha256(re.sub(r"\s+", " ", t).encode()).hexdigest()


def described(chunks: list[Chunk], names: dict[str, str]) -> dict[str, str]:
    """What the guides say about an example input, by its path: the section and the sentence naming it."""
    out: dict[str, str] = {}
    order = ["FDS Verification Guide", "FDS User's Guide", "FDS Validation Guide"]
    for c in sorted((c for c in chunks if c.source in order), key=lambda c: order.index(c.source)):
        body = c.text.split("\n", 1)[-1]
        for w in re.findall(r"[A-Za-z0-9_\-]+", body):
            # short names such as "couch" are also ordinary words
            if w in names and ("_" in w or len(w) > 9) and names[w] not in out:
                sentence = next((s for s in re.split(r"(?<=[.:])\s+", body) if w in s and "|" not in s), "")
                out[names[w]] = " | ".join(p for p in (c.section_path.split(" > ")[-1], " ".join(sentence.split())[:260]) if p)
    return out


def example_chunks(rel: str, text: str, version: str, similar: int = 0, about: str = "") -> list[Chunk]:
    """A short input is one chunk; a long one is cut between records and long runs are shortened."""
    sha = hashlib.sha256(text.encode()).hexdigest()
    parts, run = [], []

    def end_run():
        if len(run) > KEEP_RUN + 2:
            parts.extend(run[:KEEP_RUN])
            parts.append((run[0][0], f"! [{len(run) - KEEP_RUN} more &{run[0][0]} records not shown]", run[KEEP_RUN][2]))
        else:
            parts.extend(run)
        run.clear()

    whole = len(text) <= MAX_CHARS - 300
    for r in fds_records(text):
        if whole or (run and r[0] != run[0][0]):
            end_run()
        run.append(r)
    end_run()
    title = re.search(r"TITLE\s*=\s*'([^']*)'", text)
    head = (f"FDS example input {rel}" + (f" | {title[1].strip()}" if title else "")
            + (f" | {similar} similar inputs differ only in numbers" if similar else "") + (f" | {about}" if about else ""))[:560] + "\n"
    out, buf, size, start = [], [], 0, 1
    last = 1

    def flush():
        if any("&" in b for b in buf):          # not a piece of a long list of numbers
            out.append(Chunk(head + "\n".join(buf), rel, "example", rel, f"lines {start}-{last}", version, NIST, sha))

    for _, rec, line in parts:
        for piece in _split_long(rec, MAX_CHARS - 600):
            if buf and size + len(piece) > MAX_CHARS - len(head):
                flush()
                buf, size = [], 0
            if not buf:
                start = line
            buf.append(piece)
            size += len(piece) + 1
            last = line + rec.count("\n")
    flush()
    return out


# ── Webapp ───────────────────────────────────────────────────────────────

def webapp_chunks() -> list[Chunk]:
    """README sections and Python functions of this repository."""
    out = []

    def add(src, kind, where, lines, text, sha):
        head = f"FDSReader webapp {src} | {where}\n"
        for p in _split_long(text, MAX_CHARS - len(head)):
            out.append(Chunk(head + p, src, kind, where, lines, "n/a", "MIT", sha))

    t = (ROOT / "README.md").read_text(encoding="utf-8")
    sha = hashlib.sha256(t.encode()).hexdigest()
    line = 1
    for part in re.split(r"^(?=#{1,3} )", t, flags=re.M):
        n = part.count("\n")
        if part.strip():
            add("README.md", "notes", part.split("\n", 1)[0].strip("# "), f"lines {line}-{line + n}", part, sha)
        line += n
    for f in ("app.py", "fds_utils.py", "fds_extra.py", "smokeview.py"):
        t = (ROOT / f).read_text(encoding="utf-8")
        sha = hashlib.sha256(t.encode()).hexdigest()
        src = t.splitlines()
        for node in ast.parse(t).body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                a = min([node.lineno] + [d.lineno for d in node.decorator_list])
                add(f, "code", node.name, f"lines {a}-{node.end_lineno}", "\n".join(src[a - 1:node.end_lineno]), sha)
    return out


# ── Lecture (Jupyter Book) ───────────────────────────────────────────────

LECTURE = "Fire Simulation lecture (FireDynamics)"
LECTURE_URL = "https://firedynamics.github.io/LectureFireSimulation/"


def book_pages(book: Path) -> list[str]:
    """The published pages, in order, from _toc.yml."""
    import yaml
    toc = yaml.safe_load((book / "_toc.yml").read_text(encoding="utf-8"))
    pages = [toc["root"]]

    def walk(node):
        for item in node if isinstance(node, list) else [node]:
            if "file" in item:
                pages.append(item["file"])
            for key in ("parts", "chapters", "sections"):
                walk(item.get(key) or [])
    walk({k: v for k, v in toc.items() if k != "root"})
    return pages


def page_markdown(book: Path, page: str) -> str:
    """Page source as Markdown: notebook code fenced, outputs dropped, included files inlined."""
    f = book / f"{page}.ipynb"
    if f.is_file():
        cells = json.loads(f.read_text(encoding="utf-8"))["cells"]
        text = "\n\n".join(f"```\n{''.join(c['source'])}\n```" if c["cell_type"] == "code" else "".join(c["source"])
                           for c in cells if "".join(c["source"]).strip())
    else:
        f = book / f"{page}.md"
        text = f.read_text(encoding="utf-8")

    def include(m):
        target = (book / m[1].lstrip("/") if m[1].startswith("/") else f.parent / m[1]).resolve()
        ok = target.is_relative_to(book.resolve()) and target.is_file()
        return f"```\n{target.read_text(encoding='utf-8', errors='replace').strip()}\n```" if ok else ""
    text = re.sub(r"^[ \t]*(`{3,}|:{3,})\{literalinclude\}[ \t]*(\S+).*?^[ \t]*\1[ \t]*$",
                  lambda m: include((None, m[2])), text, flags=re.S | re.M)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)|<img[^>]*>|<!--.*?-->|^\([\w-]+\)=\s*$", "", text, flags=re.S | re.M)
    text = re.sub(r"\{cite(?::\w+)?\}`[^`]*`", "", text)
    text = re.sub(r"\{(?:numref|ref|eq)\}`(?:([^`<]*)<)?([^`>]*)>?`", lambda m: (m[1] or f"[{m[2]}]").strip(), text)
    text = re.sub(r"\{download\}`([^`<]*)(?:<[^`]*>)?`", r"\1", text)
    text = re.sub(r"^[ \t]*:{3,}(?:\{[\w-]+\}[^\n]*)?$|^[ \t]*`{3,}\{[\w-]+\}[^\n]*$|^:\w[\w-]*:[^\n]*$", "", text, flags=re.M)
    return text.replace("\\mf ", "")


def lecture_chunks(root: Path, version: str) -> list[Chunk]:
    """Chunks of every published lecture page, cut at headings and paragraphs, code kept whole if it fits."""
    book = root / "book"
    out: list[Chunk] = []
    for page in book_pages(book):
        text = page_markdown(book, page)
        sha = hashlib.sha256(text.encode()).hexdigest()
        path: list[str] = []
        buf: list[str] = []

        def flush():
            if any(re.search(r"\w{3}", re.sub(r"^#+ .*", "", b)) for b in buf):
                where = " > ".join(p for p in path if p)
                out.append(Chunk(f"{LECTURE} | {where}\n" + "\n\n".join(buf), LECTURE, "notes", where,
                                 f"{LECTURE_URL}{page}.html", version, "CC BY-SA 4.0", sha))
            buf.clear()

        for part in re.split(r"(^```.*?^```[ \t]*$)|\n\s*\n", text, flags=re.S | re.M):
            if not part or not part.strip():
                continue
            for block in [part] if part.startswith("```") else re.split(r"^(?=#{1,4} )", part, flags=re.M):
                if h := re.match(r"(#{1,4}) (.+)", block):
                    flush()
                    lvl = len(h[1]) - 1
                    path = path[:lvl] + [""] * (lvl - len(path)) + [h[2].strip()]
                room = MAX_CHARS - len(LECTURE) - len(" > ".join(path)) - 10
                for piece in _split_long(block.strip(), room):
                    if buf and sum(len(b) + 2 for b in buf) + len(piece) > room:
                        flush()
                    buf.append(piece)
        flush()
    return out


# ── Build ────────────────────────────────────────────────────────────────

def build_chunks(cfg: Config, log=print) -> list[Chunk]:
    manuals = cfg.fds_source_dir / "Manuals"
    pdfs = {name: cfg.fds_pdf_dir / pdf for name, (_, pdf) in GUIDES.items()}
    chunks: list[Chunk] = []
    with ProcessPoolExecutor(4) as pool:          # pypdf is slow; the guides are independent
        pages = {n: pool.submit(pdf_pages, p, cfg.index_dir / "pdf_pages") for n, p in pdfs.items()}
        for name, (folder, _) in GUIDES.items():
            cs = guide_chunks(name, manuals / folder / f"{folder}.tex", cfg.fds_doc_version)
            add_pages(cs, pages[name].result())
            log(f"{name}: {len(cs)} chunks, {sum(bool(c.page_or_lines) for c in cs)} with a PDF page")
            chunks += cs
    # the Smokeview guides come with the FDS installation as PDF only; their LaTeX is in another repository
    from . import own
    for name, pdf in SMV_GUIDES.items():
        f = cfg.fds_pdf_dir / pdf
        if not f.is_file():
            log(f"{name}: {f} not found, left out (optional)")
            continue
        data = f.read_bytes()
        cs = own.page_chunks(name, own._pdf(data), hashlib.sha256(data).hexdigest())
        for c in cs:
            c.doc_type, c.licence = "guide", NIST
        log(f"{name}: {len(cs)} chunks from the PDF")
        chunks += cs
    files = sorted((cfg.fds_source_dir / "Verification").glob("*/*.fds")) + \
        sorted((cfg.fds_source_dir / "Validation").glob("*/FDS_Input_Files/*.fds"))
    with ThreadPoolExecutor(4) as ex:
        texts = list(ex.map(lambda f: f.read_text(encoding="utf-8", errors="replace"), files))
    groups: dict[str, list[int]] = {}
    for i, t in enumerate(texts):
        groups.setdefault(example_key(t), []).append(i)
    n = len(chunks)
    rel = {idx[0]: files[idx[0]].relative_to(cfg.fds_source_dir).as_posix() for idx in groups.values()}
    about = described(chunks, {Path(r).stem: r for r in reversed(list(rel.values()))})
    for idx in groups.values():
        r = rel[idx[0]]
        chunks += example_chunks(r, texts[idx[0]], cfg.fds_doc_version, len(idx) - 1, about.get(r, ""))
    short = [(r, [x[:2] for x in fds_records(texts[i])]) for i, r in rel.items() if len(texts[i]) < 40_000]
    found = recipes.pick(short, about)
    for title, r, text in found:
        head = f"{title}. Records from the FDS example input {r}" + (f" | {about[r]}" if r in about else "")
        chunks.append(Chunk(head + "\n" + text, r, "recipe", title, "", cfg.fds_doc_version, NIST, hashlib.sha256(text.encode()).hexdigest()))
    log(f"recipes: {len(found)} for {len({t for t, _, _ in found})} of {len(recipes.FEATURES)} features; {len(about)} examples described by the guides")
    log(f"examples: {len(files)} files, {len(groups)} distinct, {len(chunks) - n} chunks")
    n = len(chunks)
    chunks += webapp_chunks()
    log(f"webapp: {len(chunks) - n} chunks")
    if cfg.lecture_dir and not (cfg.lecture_dir / "book").is_dir():
        log(f"lecture: {cfg.lecture_dir} not found, left out (optional)")
    elif cfg.lecture_dir:
        n = len(chunks)
        chunks += lecture_chunks(cfg.lecture_dir, cfg.lecture_fds_version)
        log(f"lecture: {len(chunks) - n} chunks from {len(book_pages(cfg.lecture_dir / 'book'))} pages")
    if cfg.own_material:
        from . import own
        n = len(chunks)
        chunks += own.chunks(cfg.own_material, cfg.fds_doc_version, log)
        log(f"own material: {len(chunks) - n} chunks")
    unique = {}
    for c in chunks:
        c.id = hashlib.sha256(f"{c.source}|{c.section_path}|{c.text}".encode()).hexdigest()[:20]
        unique[c.id] = c
    return list(unique.values())


def embedder(cfg: Config):
    """nomic-embed-text with its task prefixes (OllamaEmbedding adds none by itself)."""
    from llama_index.embeddings.ollama import OllamaEmbedding
    return OllamaEmbedding(model_name=cfg.embed_model, base_url=OLLAMA_HOST, embed_batch_size=32,
                           text_instruction="search_document:", query_instruction="search_query:",
                           ollama_additional_kwargs={"num_ctx": 2048}, keep_alive=cfg.keep_alive)


def open_store(cfg: Config, reset: bool = False):
    """The vector store; it is emptied when it was built with another embedding set-up."""
    import chromadb
    from chromadb.config import Settings
    from llama_index.vector_stores.chroma import ChromaVectorStore
    client = chromadb.PersistentClient(str(cfg.index_dir / "chroma"), Settings(anonymized_telemetry=False))
    setup = f"{cfg.embed_model}, search_document/search_query prefixes"
    if COLLECTION in [c.name for c in client.list_collections()]:
        if reset or (client.get_collection(COLLECTION, embedding_function=None).metadata or {}).get("setup") != setup:
            client.delete_collection(COLLECTION)
    return ChromaVectorStore(chroma_collection=client.get_or_create_collection(
        COLLECTION, embedding_function=None, metadata={"hnsw:space": "cosine", "setup": setup}))


def embed_chunks(cfg: Config, chunks: list[Chunk], rebuild: bool = False, log=print) -> None:
    """Embed chunks the store does not hold yet and drop those that no longer exist."""
    from llama_index.core.schema import TextNode
    model, store = embedder(cfg), open_store(cfg, reset=rebuild)
    have = set(store.client.get(include=[])["ids"])
    stale = sorted(have - {c.id for c in chunks})
    for i in range(0, len(stale), 500):
        store.client.delete(ids=stale[i:i + 500])
    new = [c for c in chunks if c.id not in have]
    log(f"{len(have) - len(stale)} vectors kept, {len(stale)} removed, {len(new)} to embed")
    t0 = time.time()
    for i in range(0, len(new), 512):
        part = new[i:i + 512]
        vectors = model.get_text_embedding_batch([c.text for c in part])
        store.add([TextNode(id_=c.id, text=c.text, embedding=v,
                            metadata={"doc_type": c.doc_type, "source": c.source, "fds_version": c.fds_version})
                   for c, v in zip(part, vectors)])
        log(f"embedded {i + len(part)}/{len(new)} in {time.time() - t0:.0f} s")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--no-embed", action="store_true", help="write chunks.jsonl only")
    ap.add_argument("--rebuild", action="store_true", help="embed every chunk again")
    args = ap.parse_args()
    cfg = load_config()
    from .config import sources_missing
    if missing := sources_missing(cfg):
        raise SystemExit(missing)
    cfg.index_dir.mkdir(parents=True, exist_ok=True)
    chunks = build_chunks(cfg)
    by_words = args.no_embed or cfg.compute == "none"
    if not by_words:
        try:
            embed_chunks(cfg, chunks, args.rebuild)
        except Exception as e:
            if "Connect" not in type(e).__name__:
                raise
            by_words = True
            print("Ollama does not answer, so no embeddings were made.")
    if by_words:
        print("The index is built for the search by words. For the search by meaning as well, start Ollama, run\n"
              f"  ollama pull {cfg.embed_model}\nand build the index again.")
    with (cfg.index_dir / "chunks.jsonl").open("w", encoding="utf-8") as fh:
        for c in chunks:
            fh.write(json.dumps(asdict(c), ensure_ascii=False) + "\n")
    print(f"{len(chunks)} chunks written to {cfg.index_dir}")


if __name__ == "__main__":
    main()
