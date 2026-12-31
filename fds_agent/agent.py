"""The conversation loop. `python -m fds_agent.agent [--case CASE]` starts a chat."""

from __future__ import annotations

from collections import Counter

import argparse
import difflib
import json
import math
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import ollama

from . import diagnose, fire, guard, jobs, layout, own, prompts, tracing, utilities, versions
from .ingest import OWN, SPOKEN
from .system import paths
from .config import OLLAMA_HOST, Config, load_config
from .correct import correct
from .fds_runner import FdsRunner, contents, reals, scan, settings, total_cells, value
from .pyrolysis import PyrolysisTools, summary
from .model import checks as model_checks
from .repair import faulted_lines, only_where_faulted
from .tools import ToolError, Tools, Toolset

MODES = ("doc_qa", "generate", "analyse")
MAX_REPAIR = 10_000         # characters of a script that leave room for its corrected version
MAX_CORRECTIONS = 2
PROPERTIES = ("conductivity", "density", "specific_heat", "thickness_m")
PROPERTY_UNITS = {"conductivity": "W/m/K", "density": "kg/m3", "specific_heat": "kJ/kg/K"}
COUNTS = {1: "one|single", 2: "two|both|halves", 3: "three", 4: "four", 5: "five", 6: "six", 8: "eight"}
MAX_ANSWER_TOKENS = 8192
THINK_TOKENS = 700          # for the notes made before an answer
AGAIN_WITHIN_S = 240        # no fresh draft of a refused file is started once the answer has taken this long
SMALL_MODEL = 10 * 2**30    # a model file below this is a small model: it gains from notes before an input file, a large one loses
CHARS_PER_TOKEN = 3          # cautious: FDS text and JSON run at 3 to 4
SEARCH_HITS, SEARCH_CHARS = 3, 9000
DOC_HITS = 12                # the right excerpt is often found but ranks 6th to 12th
# "an open door" says nothing about the sides of the domain
OPEN_SIDES = re.compile(r"outdoor|outside|in the open|open[- ]air|\bopen (?:on|at|to|ends?|sides?|top|bound)|\b(?:sides?|ends?|top|roof)\b(?!\s+(?:vents?|hatch|hatches|lights?|windows?|openings?)\b)[^.]{0,40}\bopen\b", re.I)
RECORD = re.compile(r"&[A-Z][A-Z0-9]{3}\b[^&]*?/", re.S)


class DocTools(Toolset):
    """Documentation search. Excerpts keep their number for the whole conversation."""

    NAMES = ("search_docs",)
    max_bytes = 16_000          # excerpts are text to read, not values

    def __init__(self, cfg: Config, retriever: Any = None):
        super().__init__(cfg)
        self._retriever = retriever
        self.hits: list[Any] = []

    @property
    def loaded(self) -> Any:
        """The retriever if it has been needed so far, to share it between conversations."""
        return self._retriever

    @property
    def retriever(self) -> Any:
        if self._retriever is None:
            from .retrieval import Retriever
            self._retriever = Retriever(self.cfg)
        return self._retriever

    def find(self, query: str, k: int, doc_types: set[str] | None = None, source: str = "") -> list[int]:
        """Search and return excerpt numbers, starting at 1; `source` limits it to one document."""
        hits = self.retriever.search(query, 40 if source else k, doc_types)
        return self._number([h for h in hits if h.chunk.source.startswith(source)][:k])

    def _number(self, hits: list[Any]) -> list[int]:
        out = []
        for h in hits:
            known = next((i for i, x in enumerate(self.hits, 1) if x.chunk.id == h.chunk.id), None)
            if known is None:
                self.hits.append(h)
                known = len(self.hits)
            out.append(known)
        return out

    def recipes(self, request: str) -> list[int]:
        """Numbers of the recipes from the FDS verification and validation inputs that fit the request."""
        return self._number(self.retriever.recipes(request))

    def own_results(self, run: str, question: str) -> list[int]:
        """Numbers of the device results of an own simulation, if the index holds them."""
        try:
            return self._number(self.retriever.own_results(run, question))
        except Exception:                       # the results can still be read with the tools
            return []

    def excerpt(self, n: int, limit: int | None = None) -> str:
        text = self.hits[n - 1].chunk.text
        cut = text if not limit or len(text) <= limit else text[:limit] + " [truncated]"
        return f"[doc:{n}] {self.hits[n - 1].citation}\n{cut}"

    def only_heard(self, text: str) -> list[str]:
        """Numbers of an answer that stand in a transcript it cites and in no written source it cites: they can be misheard."""
        plain = lambda t: set(re.findall(r"(?<![\w.:-])\d+(?:\.\d+)?(?![\w.]*\d)", re.sub(r"\[(?:doc|tool):[^\]]*\]", " ", t)))
        cited = {int(n) for n in re.findall(r"doc:(\d+)", text)}
        talks = [h.chunk.text for i, h in enumerate(self.hits, 1) if SPOKEN in h.chunk.source and i in cited]
        if not talks:
            return []
        written = set().union(*(plain(h.chunk.text) for i, h in enumerate(self.hits, 1) if SPOKEN not in h.chunk.source and i in cited), set())
        return sorted((plain(text) & set().union(*map(plain, talks))) - written - {"0", "1", "2"}, key=float)

    def undocumented(self, text: str) -> list[str]:
        """Parameters in an FDS input that the guide's table for their group does not list."""
        tables: dict[str, set[str]] = {}
        for name, ids in self.retriever.tables.items():
            for i in ids:
                tables.setdefault(self.retriever.by_id[i].group, set()).add(name)
        out = []
        for r in scan(text):
            known = tables.get(r.group.upper(), set())
            for name in re.findall(r"\b([A-Z]\w*)\s*(?:\([^)]*\)\s*)?=", re.sub(r"'[^']*'|\"[^\"]*\"", "''", r.body), re.I):
                if known and name.upper() not in known:
                    near = difflib.get_close_matches(name.upper(), known, 2)
                    out.append(f"{name} on &{r.group}" + (f"; similar: {', '.join(near)}" if near else ""))
        return list(dict.fromkeys(out))[:5]

    def quantities(self, section: str = "Output Quantities") -> set[str]:
        """Output quantities in the tables of the guide."""
        return {m for c in self.retriever.chunks if c.source == "FDS User's Guide" and section in c.section_path
                for m in re.findall(r"^\|?\s*([A-Z][A-Z0-9_\- /]{2,}[A-Z0-9])\s*(?:\^\S+)?\s*\|", c.text, re.M)}

    def quantity_hint(self, message: str) -> str:
        """What to write instead of an output quantity that FDS does not know."""
        m = re.search(r"QUANTITY (.+?) not found", message)
        if not m:
            return ""
        if re.search(r"SMOKE|DETECT|ALARM|SPRINK|OBSCUR", m[1], re.I):
            return prompts.DETECTORS
        near = difflib.get_close_matches(m[1].upper().replace("_", " "), self.quantities(), 3, 0.5)
        return f"{m[1]} does not exist; similar: {', '.join(near)}" if near else ""

    def search_docs(self, query: str) -> dict:
        """Search the FDS guides, example inputs and lecture notes.

        Args:
            query: Words to look for; use exact parameter names if known.
        """
        return {"quantity": "documentation", "result": {"excerpts": [
            self.excerpt(n, SEARCH_CHARS // SEARCH_HITS) for n in self.find(query, SEARCH_HITS)]}}


# ── choosing the mode and the tools ──

_FDS_TEXT = re.compile(r"^\s*&(HEAD|MESH|TIME|SURF|OBST|VENT|REAC|DEVC)\b", re.M | re.I)


class _At:
    """Where the pasted input begins in a message."""

    def __init__(self, at: int) -> None:
        self.at = at

    def start(self) -> int:
        return self.at


def pasted_at(question: str) -> _At | None:
    """Where a pasted FDS input begins: at its first record, or at the fence around it.

    An input file may open with lines of description before its first record. Inside a fenced block they belong to the
    file and are not the user's words.
    """
    m = _FDS_TEXT.search(question)
    if not m:
        return None
    head = question[:m.start()]
    if head.count("```") % 2:
        line = question.find("\n", head.rfind("```"))
        if 0 <= line < m.start():
            return _At(line + 1)
    return _At(m.start())
_RULES = {
    "generate": re.compile(r"\b(write|create|draft|generate|make|build|set up|prepare|give me|need)\b[^.?]{0,60}\b(input|deck|\.?fds file|\.fds|simulation|scenario|model|case)\b"
                           r"|\b(fix|repair|correct|debug|check)\b[^.?]{0,40}\b(input|deck|\.fds|file|records?)\b|\b\w+\.fds\b", re.I),
    "analyse": re.compile(r"\b(this|the|my|loaded) (case|run|simulation|results?)\b|\.smv\b|\b(plot|draw|graph)\b"
                          r"|\b(peak|maximum|max|minimum|mean|average|highest|hottest|lowest|final|total)\b[^?]{0,60}\b(hrr|heat release|temperatures?|flux|value|slice|thermocouples?|devices?|time)\b"
                          r"|\bwhen (did|does|was)\b|\b(did|has|have|is) (it|the run|the case|the simulation)\b[^?]{0,20}\b(finish|complete|crash|stop|running)"
                          r"|\bactivat(e|ed|ion time)\b|\bload (im)?balance\b|\b(how (hot|high|long))\b", re.I),
    "doc_qa": re.compile(r"\b(how (do|can|should|to)|what (do|should|must) i (write|put|enter|set|use|add|give)|which (line|record)s?|what (does|is) (the )?(meaning|default|purpose|difference|parameter|namelist)|what does|which (parameter|namelist|group|quantity)"
                         r"|explain|define|definition|documentation|user'?s guide|manual|syntax|can fds|does fds|in fds)\b", re.I),
}
_LAB_DATA = re.compile(r"\b(tga|thermogravimetr\w*|cone (calorimeter|data|curves?|tests?)|kinetics?|s-?pyro|lab(oratory)? (data|files?)|firescipy|pyropython)\b", re.I)
_LAB_VERB = re.compile(r"\b(fit|derive|extract|determine|calculate|estimate|identify|convert|turn|make|build|create|use|list|show|which)\b", re.I)
_TOOL_WORDS = {
    "hrr_summary": r"hrr|heat release|q_radi|fire size|burn",
    "device_stats": r"device|thermocouple|\btcs?\b|sensor|temperature|flux|hottest|gauge|_",
    "time_to_threshold": r"reach|exceed|threshold|above|below|when|first|cross|criteri",
    "slice_stats": r"slice|plane|field",
    "boundary_peak": r"boundary|surface|wall|face|obstruction|panel|cladding",
    "device_activations": r"activat|sprinkler|detector|alarm|switch|trigger",
    "wall_profile": r"profile|depth|inside|through|in-depth|thickness|solid",
    "performance": r"performance|wall.?clock|load|balance|cpu|speed|slow|process|step",
    "make_plot": r"plot|graph|draw|figure|chart|picture|image",
}
_REFERS_BACK = re.compile(r"\b(it|its|that|this|they|them|those|these|same|instead|and)\b", re.I)
_USUAL = ("hrr_summary", "device_stats", "make_plot", "time_to_threshold")


def route_by_rules(text: str, loaded: bool) -> str | None:
    """The mode when exactly one rule applies; None leaves the choice to the model."""
    if _FDS_TEXT.search(text):
        return "generate"
    if re.search(r"\w\.(csv|tsv|txt|dat)\b", text, re.I) or (_LAB_DATA.search(text) and _LAB_VERB.search(text) and not _RULES["doc_qa"].search(text)):
        return "pyrolysis"
    hits = [m for m, rule in _RULES.items() if rule.search(text)]
    if hits == ["analyse"] and not loaded and ".smv" not in text.lower() and not paths(text):
        return None
    return hits[0] if len(hits) == 1 else None


def analysis_tools(text: str, loaded: bool) -> tuple[str, ...]:
    """At most six tools: case and IDs always, then those whose subject the question names."""
    first = "case_info" if loaded and ".smv" not in text and not paths(text) else "set_case"
    score = {n: len(re.findall(w, text, re.I)) for n, w in _TOOL_WORDS.items()}
    named = sorted((n for n in score if score[n]), key=lambda n: -score[n])
    return (first, "list_outputs", *dict.fromkeys([*named, *_USUAL]))[:6]


# ── tool calls ──

def recover_calls(text: str, schemas: list[dict]) -> list[tuple[str, dict]]:
    """Tool calls written as text, in Qwen's XML-like form or as JSON.

    Strict: the calls must end the message, name an offered tool and use only its parameters.
    """
    params = {s["function"]["name"]: s["function"]["parameters"]["properties"] for s in schemas}
    block = r"(?:<tool_call>\s*)?<function=(\w+)>\s*((?:<parameter=\w+>.*?</parameter>\s*)*)</function>\s*(?:</tool_call>)?"
    m = re.search(rf"(?:{block}\s*)+\Z", text, re.S)
    if m:
        calls = [(b[1], {k: v.strip("\n") for k, v in re.findall(r"<parameter=(\w+)>(.*?)</parameter>", b[2], re.S)})
                 for b in re.finditer(block, m[0], re.S)]
    else:
        raw = re.findall(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", text, re.S)
        if not raw and (whole := re.fullmatch(r"\s*(?:```(?:json)?\s*)?(\{.*\})\s*(?:```)?\s*", text, re.S)):
            raw = [whole[1]]
        try:
            objects = [json.loads(r) for r in raw]
        except json.JSONDecodeError:
            return []
        calls = [(o.get("name"), o.get("arguments", o.get("parameters", {}))) for o in objects]
    ok = calls and all(isinstance(a, dict) and n in params and set(a) <= set(params[n]) for n, a in calls)
    return calls if ok else []


REPAIR = re.compile(r"\b(?:fix|repair|correct|debug|error|fails?|wrong|(?:not|n't) (?:run|work|start))\b", re.I)
CHANGE = re.compile(r"\d|\b(?:chang\w*|add|remov\w*|delet\w*|mov\w*|set|increas\w*|decreas\w*|reduc\w*|replac\w*|updat\w*|convert|refin\w*|improv\w*|bigger|smaller|instead|should|must|but|also)\b", re.I)

# words that ask for no change, and numbers that name a release, an error or a line, are no request to change the input
_NO_CHANGE = re.compile(r"\b(?:chang\w*|alter\w*|touch\w*|modif\w*|edit\w*)\s+(?:nothing|no\s+\w+|none)(?:\s+(?:else|more|other))?"
                        r"|\b(?:do\s+not|don'?t|never|without|not|no)\s+(?:\w+\s+){0,2}?(?:chang\w*|alter\w*|touch\w*|modif\w*|edit\w*|remov\w*|delet\w*|mov\w*|replac\w*|add\w*)(?:\s+(?:anything|any\w*|the rest|else|other\w*))*"
                        r"|\b(?:nothing|no\s+\w+)\s+else\b|\b(?:leave|keep)\s+(?:the\s+rest|everything\s+else|all\s+else)[^.;!?]*"
                        r"|\bFDS\s*\d[\d.]*|\bERROR\s*\(?\d+\)?|\bline\s+(?:number\s+)?\d+|\bversion\s+\d[\d.]*", re.I)


def asks_change(words: str) -> bool:
    """Whether the words before a pasted input ask for more than a repair."""
    return bool(CHANGE.search(_NO_CHANGE.sub(" ", words)))


# a question about a pasted script that asks for no change to it
CHECKING = re.compile(r"\b(?:check|review|inspect|look (?:over|through|at)|mistakes?|problems?|issues?|faults?|errors?|anything wrong|something wrong|what(?:'s| is) wrong)\b"
                      r"|\bis\b[^.?]{0,40}\b(?:correct|right|ok(?:ay)?|valid|fine)\b"
                      r"|\bwhy\b[^.?]{0,60}(?:\b(?:no|not|never|nothing)\b|n't\b)[^.?]{0,40}\b(?:fires?|burn\w*|flames?|ignit\w*|hrr|heat|flow\w*|fan|air)\b", re.I)
MENDING = re.compile(r"\b(?:fix|repair|mend|debug|make|chang\w*|add|convert|replac\w*|remov\w*|set|extend|double|halve|increas\w*|reduc\w*|improve|rewrite|write|create|turn)\b"
                     r"|\b(?:please|and|then|to) correct\b|^\s*correct\b|\bcorrect (?:it|this|the|my|any|all)\b", re.I)


def needless_changes(old: str, new: str) -> list[tuple[str, str]]:
    """Complete one-line records of the user that were changed, each with its new form."""
    a, b = ([ln.strip() for ln in t.splitlines() if ln.strip()] for t in (old, new))
    out = []
    for kind, i, j, k, m in difflib.SequenceMatcher(None, [" ".join(x.split()) for x in a], [" ".join(x.split()) for x in b], autojunk=False).get_opcodes():
        if kind != "replace":
            continue
        if j - i == m - k:
            pairs = list(zip(a[i:j], b[k:m]))
        else:       # a record was added or removed beside the changed one: the same group with the same ID is the same record
            name = lambda x: (x.split()[0].upper(), (re.search(r"\bID\s*=\s*'([^']*)'", x) or [None, None])[1])
            left = list(b[k:m])
            pairs = []
            for x in a[i:j]:
                if name(x)[1] is not None and (y := next((y for y in left if name(y) == name(x)), None)) is not None:
                    left.remove(y)
                    pairs.append((x, y))
        out += [(x, y) for x, y in pairs if RECORD.fullmatch(x.split(" /")[0].rstrip("/") + "/") and x.split()[0].upper() == y.split()[0].upper()
                and "".join(x.split()).rstrip("/") != "".join(y.split()).rstrip("/")]
    return out


def without_line(text: str, line: str) -> str:
    """The text without the first line that reads `line`."""
    lines = text.splitlines(keepends=True)
    for n, ln in enumerate(lines):
        if " ".join(ln.split()) == " ".join(line.split()):
            return "".join(lines[:n] + lines[n + 1:])
    return text


def input_changes(old: str, new: str) -> str:
    """Records that differ between two inputs, old with -, new with +; spacing and the remark after a record's closing / are ignored."""
    def record(ln):                             # "&VENT ... / the door" is the same record as "&VENT ... /"
        m = re.match(r"(&.*/)(?=[^'\"/]*$)", ln)
        return m[1].rstrip() if m else ln
    a, b = ([" ".join(ln.split()) for ln in t.splitlines() if ln.strip()] for t in (old, new))
    whole = {(s, record(ln)): ln for s, part in (("-", a), ("+", b)) for ln in part}
    lines = [f"{ln[0]} {whole.get((ln[0], ln[2:]), ln[2:])}" for ln in difflib.ndiff([record(x) for x in a], [record(x) for x in b]) if ln[0] in "+-"]
    return "\n".join(lines[:30] + (["[truncated]"] if len(lines) > 30 else []))


def added_records(old: str, new: str) -> list[str]:
    """Geometry and devices in the new input beyond the number the old one had of that kind."""
    groups = ("VENT", "OBST", "HOLE", "DEVC", "MESH", "SURF", "MISC", "RAMP", "PROP", "CTRL", "INIT", "ZONE", "DUMP", "BNDF", "SLCF")
    plain = "".join(old.split())
    before = [" ".join(m.split()) for m in RECORD.findall(old)]
    after = [" ".join(m.split()) for m in RECORD.findall(new)]
    out = []
    for g in groups:
        a, b = ([r for r in x if r.startswith(f"&{g} ")] for x in (before, after))
        had = len(re.findall(rf"^[ \t]*&{g}\b", old, re.M))         # also those without a closing /
        if len(b) > had:
            # a record that only lacked its closing / was there before
            out += [r for r in b if r not in a and "".join(r.rstrip("/").split()) not in plain][-(len(b) - had):]
    return out


def table_rows(question: str, excerpts: dict[int, str]) -> str:
    """The rows of the parameter tables among the excerpts for the parameters that the question names, written out.

    A table of a hundred rows is read badly: a model answers what a parameter does when it is left out without looking
    at the default in its row.
    """
    out = []
    for name in dict.fromkeys(re.findall(r"\b[A-Z][A-Z0-9_]{2,}\b", question)):
        for n, text in excerpts.items():
            head = re.search(r"^Keyword \|.*$", text, re.M)
            row = re.search(rf"^{re.escape(name)}(?:\([^)|]*\))? \|.*$", text, re.M)
            if not head or not row:
                continue
            columns, cells = [c.strip() for c in head[0].split("|")], [c.strip() for c in row[0].split("|")]
            if len(columns) != len(cells):
                continue
            row_of = dict(zip((c.lower() for c in columns[1:]), cells[1:]))
            pairs = [f"{c} {v}" for c, v in row_of.items() if v]
            default, unit = row_of.get("default"), row_of.get("units") or ""
            out.append(f"{name} in the table of [doc:{n}]: " + ", ".join(pairs) + ". "
                       + (f"So an input that leaves {name} out is read as if it said {name}={default}{' (' + unit + ')' if unit else ''}: answer with that value, "
                          "not as if the parameter had no effect." if default else f"The row gives no default, so {name} is not set where the input leaves it out."))
            break
    return "".join("\n\n" + line for line in out[:4])


def added_parameters(old: str, new: str) -> list[str]:
    """Parameters that a record with the same ID did not have before."""
    def table(text):
        out = {}
        for part in re.split(r"^[ \t]*&", text, flags=re.M)[1:]:
            if m := re.search(r"\bID\s*=\s*'([^']*)'", part):
                out[part.split()[0], m[1]] = set(re.findall(r"\b([A-Z][A-Z0-9_]+)\s*(?:\([^)]*\))?\s*=", re.sub(r"'[^']*'", "''", part)))
        return out
    a, b = table(old), table(new)
    return [f"{p} on &{g} ID='{i}'" for (g, i), names in b.items() if (g, i) in a for p in sorted(names - a[g, i])]


_OPENING = r"(?:door(?:way)?|window|entrance|gate|opening|hatch|skylight|vent)"
_PAIR = r"(\d+(?:\.\d+)?)\s*m?\s*(?:x|×|by)\s*(\d+(?:\.\d+)?)\s*m\b(?!\s*(?:x|×|by)\s*\d)"
_HOW_MANY = r"(?:(?<![\d.])\b(two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s+)?"
_WORD = r"(?:(roof|ceiling)\s+|(?!(?:m|mm|cm|s)\b)[a-z-]+\s+)?"
_MOVED_AIR = re.compile(r"\bfans?\b|\bblow|\bextract|\bexhaust|\bsuppl|m3/s|m³/s|m\^3/s|\bgrilles?\b", re.I)


def openings_said(message: str) -> list[dict]:
    """The openings that a message names with their size, such as "two doors of 1 m x 2 m each".

    The model that reads the request overlooks a plural or takes the number of doors for a width, so here the words
    decide. An opening that a fan blows through is left out: that is a flow, not a hole.
    """
    out, used = [], []

    def add(w, h, many, roof, noun, start, end):
        if any(a < end and start < b for a, b in used):
            return
        cut = max((m.end() for m in re.finditer(r"[.;](?!\d)", message[:start])), default=0)
        lead = message[max(cut, start - 60):start]
        tail = re.split(r"[,.;](?!\d)|\b(?:and|with|for)\b", message[end:end + 60])[0]
        top = bool(roof or re.search(r"\b(?:in|on|through)\s+the\s+(?:ceiling|roof)\b", tail, re.I))
        if _MOVED_AIR.search(lead) or _MOVED_AIR.search(tail) or (noun.lower() == "vent" and not top):
            return
        own = re.split(rf"[.;](?!\d)|\b(?:{_OPENING}|burner|fire)s?\b", message[end:end + 60], flags=re.I)[0]     # up to the next thing that is named
        sill = re.search(r"\bsill\b[^.;\d]{0,20}(\d+(?:\.\d+)?)\s*m\b", own, re.I)
        used.append((start, end))
        out.append({"width_m": float(w), "height_m": float(h), "sill_m": float(sill[1]) if sill else None,
                    "count": (_COUNTS.get(many.lower()) or int(many)) if many else 1, "ceiling": top})

    for m in re.finditer(_HOW_MANY + _WORD + rf"\b({_OPENING})s?\b\s*(?:of\s+|measuring\s+|,\s*)?(?:each\s+)?{_PAIR}", message, re.I):
        add(m[4], m[5], m[1], m[2], m[3], m.start(), m.end())
    for m in re.finditer(_PAIR + r"\s+" + _WORD + rf"({_OPENING})s?\b", message, re.I):
        if not re.search(r"(?:x|×|by)\s*$", message[:m.start()], re.I):
            add(m[1], m[2], None, m[3], m[4], m.start(), m.end())
    for m in re.finditer(_HOW_MANY + _WORD + rf"\b({_OPENING})s?\b[^.;\d]{{0,25}}?(\d+(?:\.\d+)?)\s*m\s+wide\b[^.;\d]{{0,12}}?(\d+(?:\.\d+)?)\s*m\s+(?:high|tall)\b", message, re.I):
        add(m[4], m[5], m[1], m[2], m[3], m.start(), m.end())
    return out


def size_role(message: str, a: float, b: float) -> str:
    """'opening' or 'fire' if the message plainly says what a size such as 1.5 m x 2 m belongs to."""
    def num(v):
        return rf"{v:g}".replace(".", r"\.") + r"(?:\.0+)?"
    kinds = (("opening", r"door|window|opening|hatch|gap"), ("fire", r"burner|fire|pool|tray"))
    for x, y in ((a, b), (b, a)):
        if m := re.search(rf"(?<![\d.]){num(x)}\s*m?\s*(?:x|×|by)\s*{num(y)}\s*m?\b(.{{0,25}})", message, re.I | re.S):
            after = re.split(r"[,.;]|\b(?:and|with|for)\b", m[1])[0]
            return next((k for k, words in kinds if re.search(words, after, re.I)), "")
    return ""


# What a request calls a property, the group that reads it and its parameter; checked against the namelists in FDS's read.f90
_VALUES = (
    (r"reference temperature", "MATL", "REFERENCE_TEMPERATURE"), (r"heat of reaction", "MATL", "HEAT_OF_REACTION"),
    (r"heat of combustion", "MATL", "HEAT_OF_COMBUSTION"), (r"pyrolysis range", "MATL", "PYROLYSIS_RANGE"), (r"heating rate", "MATL", "HEATING_RATE"),
    (r"absorption coefficient", "MATL", "ABSORPTION_COEFFICIENT"), (r"emissivity", "MATL", "EMISSIVITY"),
    (r"(?:thermal )?conductivity", "MATL", "CONDUCTIVITY"), (r"specific heat(?: capacity)?", "MATL", "SPECIFIC_HEAT"), (r"density", "MATL", "DENSITY"),
    (r"ignition temperature", "SURF", "IGNITION_TEMPERATURE"), (r"soot yield", "REAC", "SOOT_YIELD"), (r"(?:CO|carbon monoxide) yield", "REAC", "CO_YIELD"),
    (r"radiative fraction", "REAC", "RADIATIVE_FRACTION"),
    (r"heat release(?: rate)?(?: per unit area)?(?= [^.;\d]{0,30}?\d[\d.]*\s*kW/m(?:2|²|\^2))|HRRPUA", "SURF", "HRRPUA"),
)


def values_said(words: str) -> list[dict]:
    """Property values that the user's own words name: phrase, group, parameter, value and where the phrase stands.

    The model's edit of a file is otherwise all there is: it may change another record, or leave the value as it was
    while its text says that it is changed.
    """
    out = []
    for phrase, group, name in _VALUES:
        for m in re.finditer(rf"(?<![\w-])(?:{phrase})(?![\w-])([^\d.;\n]{{0,40}}?)(?<![\w.-])(-?\d+(?:\.\d+)?)(?![\w]*\s*(?:x|by)\s*\d)", words, re.I):
            if not re.search(r"\b(?:from|was|were|instead|than|not)\b", m[1], re.I):
                out.append({"group": group, "name": name, "value": float(m[2]), "at": m.start()})
    return out


def value_edits(words: str, text: str, before: str = "") -> list[str]:
    """What must change in the input so that it has the values the words name; each line tells the record and the value."""
    records, out = scan(text), []
    for v in values_said(words):
        group = [r for r in records if r.group.upper() == v["group"]]
        if v["name"] == "HEAT_OF_COMBUSTION" and not any(fire.REACTS.search(r.body) for r in group):
            group = [r for r in records if r.group.upper() == "REAC"]       # no material decomposes: it is the fuel of the gas reaction
        if v["name"] == "EMISSIVITY" and not group:
            group = [r for r in records if r.group.upper() == "SURF"]
        def has(r):
            m = re.search(rf"\b{v['name']}\s*(?:\([^)]*\))?\s*=\s*([-+.\d][-+.\deE]*)", r.body, re.I)
            try:
                return float(m[1]) if m else None
            except ValueError:
                return None
        if not group or any((x := has(r)) is not None and abs(x - v["value"]) <= 1e-6 * max(1.0, abs(v["value"])) for r in group):
            continue
        # which record: the one whose name stands nearest before the phrase in its sentence, then after it; else the only one that fits
        start = max(words.rfind(c, 0, v["at"]) for c in ".;\n") + 1
        end = min([i for c in ".;\n" if (i := words.find(c, v["at"])) >= 0] or [len(words)])
        named = []
        for r in group:
            name = (value(r.body, "ID") or value(r.body, "FUEL") or "").lower()
            for part in {name, *[w for w in re.split(r"[^a-z0-9]+", name) if len(w) > 3]} - {""}:
                for hit in re.finditer(rf"(?<![a-z0-9]){re.escape(part)}(?![a-z0-9])", words[start:end].lower()):
                    at = start + hit.start()
                    named.append(((0, v["at"] - at) if at < v["at"] else (1, at - v["at"]), r))
        target = min(named, key=lambda x: x[0])[1] if named else None
        if target is None:
            given = [r for r in group if has(r) is not None]
            reacting = [r for r in group if fire.REACTS.search(r.body)]     # a value of the decomposition belongs to the material that decomposes
            react = v["name"] in ("HEAT_OF_COMBUSTION", "REFERENCE_TEMPERATURE", "HEAT_OF_REACTION", "PYROLYSIS_RANGE", "HEATING_RATE")
            target = given[0] if len(given) == 1 else group[0] if len(group) == 1 else reacting[0] if react and len(reacting) == 1 else None
        if target is not None:
            who = value(target.body, "ID") or value(target.body, "FUEL") or ""
            out.append(f"the request names {v['name']}={v['value']:g}: set {v['name']}={v['value']:g} on &{v['group'] if target.group.upper() == v['group'] else target.group.upper()} {who}".rstrip())
    return list(dict.fromkeys(out + layer_edits(words, text, before)))


_LENGTH = r"(?<![\w.])(\d+(?:\.\d+)?)\s*(mm|cm|m)\b"


def layers_of(body: str) -> tuple[list[str], list[float]] | None:
    """The materials and thicknesses of a SURF whose layers each have one material, written as plain lists."""
    m = re.search(r"\bMATL_ID\s*=\s*((?:'[^']*'\s*,?\s*)+)", body, re.I)
    d = re.search(r"\bTHICKNESS\s*=\s*((?:[-+.\d][-+.\deE]*\s*,?\s*)+)", body, re.I)
    if not m or not d:
        return None
    try:
        names, thick = re.findall(r"'([^']*)'", m[1]), [float(x) for x in re.split(r"[\s,]+", d[1].strip(" ,\n\t")) if x]
    except ValueError:
        return None
    return (names, thick) if len(names) == len(thick) else None


def layer_edits(words: str, text: str, before: str = "") -> list[str]:
    """Layer thicknesses that the words give for a material of the file ("0.1 m of concrete", "a 13 mm gypsum lining") and that its SURF does not have."""
    records, out = scan(text), []
    surfs = [(r, got) for r in records if r.group.upper() == "SURF" and (got := layers_of(r.body))]
    had = {n: value(r.body, "ID") for r in scan(before) if r.group.upper() == "SURF" and (got := layers_of(r.body)) for n in got[0]} if before else {}
    for name in {n for _, (names, _) in surfs for n in names} | {n for r in records if r.group.upper() == "MATL" and (n := value(r.body, "ID")) in had}:
        parts = "|".join(sorted({re.escape(name.lower()), *[re.escape(w) for w in re.split(r"[^a-z0-9]+", name.lower()) if len(w) > 3]}, key=len, reverse=True))
        said = [(m, m[1], m[2]) for m in re.finditer(rf"(?<!x )(?<!by ){_LENGTH}(?:\s+thick)?\s+(?:(?:layer|lining|board|sheet|slab|skin)\s+)?(?:of\s+)?(?:the\s+)?(?:{parts})(?![a-z0-9])", words, re.I)]
        said += [(m, m[1], m[2]) for m in re.finditer(rf"(?<![a-z0-9])(?:{parts})(?![a-z0-9])[^.;\d\n]{{0,30}}?{_LENGTH}\s*(?:thick|lining|layer|board|sheet|slab|skin)", words, re.I)]
        sizes = {round(float(v) * {"mm": 0.001, "cm": 0.01, "m": 1.0}[u.lower()], 6) for m, v, u in said if not re.search(r"\b(?:from|instead of|not)\s*$", words[:m.start()], re.I)}
        users = [(r, got) for r, got in surfs if got[0].count(name) == 1]
        if len(sizes) == 1 and not users and any(value(r.body, "ID") == had.get(name) for r, _ in surfs):
            # the surface that had this material before the change has lost it
            out.append(f"the request names a layer of {next(iter(sizes)):g} m of {name} and SURF {had[name]} has lost that material: add {name} with THICKNESS {next(iter(sizes)):g} to SURF {had[name]}")
            continue
        if len(sizes) != 1 or len(users) != 1:
            continue
        (r, (names, thick)), want = users[0], sizes.pop()
        i = names.index(name)
        if abs(thick[i] - want) > 1e-6:
            out.append(f"the request names a layer of {want:g} m of {name}: set THICKNESS({i + 1})={want:g} on SURF {value(r.body, 'ID')}")
    # "the first MATL_ID defines the first layer of solid material" (FDS User's Guide): that is the layer at the surface, towards the room
    for name in {n for _, (names, _) in surfs for n in names}:
        parts = "|".join(sorted({re.escape(name.lower()), *[re.escape(w) for w in re.split(r"[^a-z0-9]+", name.lower()) if len(w) > 3]}, key=len, reverse=True))
        users = [(r, got) for r, got in surfs if got[0].count(name) == 1 and len(got[0]) > 1]
        if len(users) == 1 and users[0][1][0][0] != name and re.search(
                rf"(?<![a-z0-9])(?:{parts})(?![a-z0-9])[^.;\n]{{0,60}}?\b(?:lining\b|(?:on|at|towards?|facing) the (?:room|fire|inner|inside|exposed|hot|heated)\b)", words, re.I):
            out.append(f"{name} is to be the layer on the room side, and FDS takes the first layer as that one: write {name} first in MATL_ID and THICKNESS of SURF {value(users[0][0].body, 'ID')}")
    return out


_NEW_FILE = re.compile(r"\b(?:write|create|generate|build|draft|set up|make|give)\b[^.;\n]{0,30}\b(?:an?|new|another|me)\b[^.;\n]{0,40}\b(?:input|file|model|case|simulation|deck|script)\b", re.I)


_ADDS = re.compile(r"\s*(?:(?:now|then|and|also|please|next)\b[\s,]*)*(?:add|put|place|include|insert)\b", re.I)


_BOX_SAID = re.compile(r"\b(?:an?|the|one)\s+((?:[a-z][a-z-]*\s+){0,2}?)([a-z][a-z-]*)\s*,?\s+(?:of\s+|measuring\s+|that is\s+|which is\s+)?"
                       r"(\d+(?:\.\d+)?)\s*m?\s*(?:x|by|\u00d7)\s*(\d+(?:\.\d+)?)\s*m?\s*(?:(?:x|by|\u00d7)\s*|,?\s*(?:and\s+)?)(\d+(?:\.\d+)?)\s*m\b(?:\s*(?:high|tall))?", re.I)
_MIDDLE = re.compile(r"\bin the (?:middle|centre|center) of the (?:room|floor|compartment|hall|space|domain|enclosure)\b", re.I)


def added_object(words: str, text: str) -> tuple[str, str]:
    """The records of one box that the words add in the middle of the room, and what the reader has to be told about it.

    Only where the words give its three sizes and that place, and the file has one mesh: nothing is guessed. The box stands
    on the floor, its lower corner on the cells; with all three properties said, its material is written too.
    """
    said, where = _BOX_SAID.search(words), _MIDDLE.search(words)
    meshes = [r for r in scan(text) if r.group.upper() == "MESH"]
    box = reals(meshes[0].body, "XB", 6) if len(meshes) == 1 else None
    n = re.search(r"\bIJK\s*=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", meshes[0].body, re.I) if box else None
    if not (_ADDS.match(words) and said and where and n):
        return "", ""
    size, num = [float(said[i]) for i in (3, 4, 5)], lambda v: f"{round(v, 4):g}"
    xb = []
    for a in range(3):
        cell = (box[2 * a + 1] - box[2 * a]) / int(n[a + 1])
        low = box[2 * a] if a == 2 else (box[2 * a] + box[2 * a + 1] - size[a]) / 2
        low = box[2 * a] + round((low - box[2 * a]) / cell) * cell
        if low < box[2 * a] - 1e-9 or low + size[a] > box[2 * a + 1] + 1e-9:
            return "", ""
        xb += [low, low + size[a]]
    name = re.sub(r"\W", "_", said[2]).upper()
    props = {v["name"]: v["value"] for v in values_said(words) if v["group"] == "MATL" and v["name"] in ("DENSITY", "CONDUCTIVITY", "SPECIFIC_HEAT")}
    named = re.search(r"\b([a-z][a-z-]*)\s*,?\s+(?:with|of|has|having)\s+(?:an?\s+)?(?:density|conductivity|specific heat)\b", words, re.I)
    matl = re.sub(r"\W", "_", named[1]).upper() if named else f"{name}_MATL"
    have = {(value(r.body, "ID") or "").upper() for r in scan(text) if r.group.upper() == "MATL"}
    lines = []
    if len(props) == 3 and matl not in have:
        lines.append(f"&MATL ID='{matl}', DENSITY={num(props['DENSITY'])}, CONDUCTIVITY={num(props['CONDUCTIVITY'])}, SPECIFIC_HEAT={num(props['SPECIFIC_HEAT'])} /")
    solid = f", MATL_ID='{matl}'" if len(props) == 3 or matl in have else ""
    lines.append(f"&OBST ID='{name}', XB={','.join(num(v) for v in xb)}{solid} /")
    cells = [(box[2 * a + 1] - box[2 * a]) / int(n[a + 1]) for a in range(3)]
    off = [f"{num(size[a])} m" for a in range(3) if abs(size[a] / cells[a] - round(size[a] / cells[a])) > 1e-6]
    note = (f"{' and '.join(off)} of the {said[2].lower()} {'is' if len(off) == 1 else 'are'} not a whole number of cells: FDS moves such a face to the nearest cell face" if off else "")
    return "\n".join(lines), note


def replaced(before: str, text: str, words: str) -> bool:
    """Whether a change of the earlier file came back as another model: other meshes and under half of its records left."""
    # only where the words name values of records of the earlier file: then they speak of that file and not of a new model
    # or ask for one more thing in it
    if not before or _NEW_FILE.search(words) or not asks_change(words) or not (value_edits(words, before, before) or _ADDS.match(words)):
        return False
    flat = lambda t: [" ".join(m.split()) for m in RECORD.findall(t)]
    old, new = flat(before), set(flat(text))
    meshes = lambda rs: sorted(r for r in rs if r.startswith("&MESH"))
    return len(old) >= 4 and meshes(old) != meshes(new) and sum(r in new for r in old) < 0.5 * len(old)


_UP = re.compile(r"\b(?:above|over|raised|hang\w*|suspend\w*|ceiling|mounted|shelf|on top of|on the|off the floor|at a height)\b", re.I)


def raised(before: str, text: str, words: str) -> list[str]:
    """An OBST added in this change that starts at the height the words give as how high the thing is, with nothing under it.

    "0.75 m high" is the size of the thing; a model may write it as where the thing begins, and it then hangs in the air.
    """
    high = {float(v) for v in re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)\s*m\s+(?:high|tall)\b", words, re.I)}
    records = scan(text)
    meshes = [b for r in records if r.group.upper() == "MESH" and (b := reals(r.body, "XB", 6))]
    if not high or _UP.search(words) or len(meshes) != 1:
        return []
    boxes = [b for r in records if r.group.upper() == "OBST" and (b := reals(r.body, "XB", 6))]
    new, out, num = {"".join(x.split()) for x in added_records(before, text) if x.startswith("&OBST ")}, [], lambda b: ",".join(f"{round(v, 4):g}" for v in b)
    for r in records:
        b = reals(r.body, "XB", 6) if r.group.upper() == "OBST" and "".join(text[r.start:r.end + 1].split()) in new else None
        if not b or not any(abs(b[4] - h) < 1e-6 for h in high) or b[4] <= meshes[0][4] + 1e-9:
            continue
        under = any(abs(o[5] - b[4]) < 1e-6 and o[0] < b[1] and b[0] < o[1] and o[2] < b[3] and b[2] < o[3] for o in boxes if o is not b)
        if not under:
            h = b[4] - meshes[0][4]
            out.append(f"the OBST with XB={num(b)} hangs in the air: the request gives {h:g} m as its height, not as where it begins: write XB={num(b[:4] + [meshes[0][4], meshes[0][4] + h])} ")
    return out


def lining_again(before: str, text: str) -> list[str]:
    """An OBST added in this change that only lays the DEFAULT surface once more on an outer wall, which has it already."""
    records = scan(text)
    default = [value(r.body, "ID") for r in records if r.group.upper() == "SURF" and re.search(r"\bDEFAULT\s*=\s*\.?T", r.body, re.I)]
    meshes = [(b, re.search(r"\bIJK\s*=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", r.body, re.I)) for r in records if r.group.upper() == "MESH" and (b := reals(r.body, "XB", 6))]
    if not default:                     # lost in this change, and given back by another correction
        default = [value(r.body, "ID") for r in scan(before) if r.group.upper() == "SURF" and re.search(r"\bDEFAULT\s*=\s*\.?T", r.body, re.I)]
    if len(default) != 1 or len(meshes) != 1 or not meshes[0][1]:
        return []
    box, n = meshes[0][0], [int(x) for x in meshes[0][1].groups()]
    new, out = {"".join(x.split()) for x in added_records(before, text) if x.startswith(("&OBST ", "&VENT "))}, []
    for r in records:
        b = reals(r.body, "XB", 6) if r.group.upper() == "VENT" else None
        if b and value(r.body, "SURF_ID") == default[0] and "".join(text[r.start:r.end + 1].split()) in new and any(
                b[2 * a] == b[2 * a + 1] and any(abs(b[2 * a] - box[2 * a + s]) < 1e-6 for s in (0, 1)) for a in range(3)):
            out.append(f"the VENT with XB={','.join(f'{x:g}' for x in b)} lays SURF {default[0]} once more on an outer wall, which has it already by DEFAULT=T: it is taken out")
    for r in records:
        b = reals(r.body, "XB", 6) if r.group.upper() == "OBST" else None
        if not b or value(r.body, "SURF_ID") != default[0] or "".join(text[r.start:r.end + 1].split()) not in new:
            continue
        for a in range(3):
            thin = b[2 * a + 1] - b[2 * a] <= 2 * (box[2 * a + 1] - box[2 * a]) / n[a] + 1e-6
            at_wall = abs(b[2 * a] - box[2 * a]) < 1e-6 or abs(b[2 * a + 1] - box[2 * a + 1]) < 1e-6
            covers = all(b[2 * k + 1] - b[2 * k] >= 0.9 * (box[2 * k + 1] - box[2 * k]) for k in range(3) if k != a)
            if thin and at_wall and covers:
                out.append(f"the OBST with XB={','.join(f'{x:g}' for x in b)} lays SURF {default[0]} once more on an outer wall, which has it already by DEFAULT=T: it is taken out")
                break
    return out


_RATE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(m3/s|m³/s|m\^3/s|m/s)(?![\w/])", re.I)
_WAY = {"in": r"\bblow\w*\s+in(?:to)?\b|\binto\b|\benter|\bsuppl|\binlet|\binflow|\bfresh air\b|\binject", "out": r"\bextract|\bexhaust|\bsuck|\bsuction|\bremov"}
_NO_FAN = re.compile(r"\bsprinkler|\bnozzle|\bdroplet|\bspray|\bparticle|\bduct|\bHVAC\b|\bjet fan|\bleak", re.I)
_NUMBERS = {"a": 1, "an": 1, "one": 1, "single": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def flows_said(message: str) -> list[dict]:
    """The air that a request moves in or out with a stated rate, as its own words give it.

    A small model often leaves these out of what it extracts, and then nothing compares the file with them. Only a rate
    with a direction next to it in the same sentence counts; wind outdoors and the speed of droplets do not.
    """
    out = []
    for sentence in re.split(r"(?<=[.;!?])\s+|\n", message):
        if _NO_FAN.search(sentence) or (re.search(r"\bwind\b", sentence, re.I) and not re.search(r"\bblow\w* in(?:to)?\b|\benter|\bcross[- ]section|\bat (?:one|the) end\b", sentence, re.I)):
            continue
        rates, at = list(_RATE.finditer(sentence)), 0
        for i, m in enumerate(rates):
            before, after = sentence[at:m.start()], sentence[m.end():rates[i + 1].start() if i + 1 < len(rates) else len(sentence)]
            at = m.end()
            ways = [(x.start(), w) for w, pattern in _WAY.items() for x in re.finditer(pattern, before, re.I)]
            if not ways:
                first = [(x.start(), w) for w, pattern in _WAY.items() for x in re.finditer(pattern, after, re.I)]
                ways = [min(first)] if first else []
            if ways:
                speed = m[2].lower() == "m/s"
                out.append({"direction": max(ways)[1], "volume_m3_s": None if speed else float(m[1]), "velocity_m_s": float(m[1]) if speed else None})
    return out


def flows_placed(flows: list[dict], message: str) -> list[dict]:
    """The one flow with the size and the face that its sentence gives ("a supply grille of 0.5 m by 0.3 m in one wall")."""
    rated = [f for f in flows if f.get("volume_m3_s") or f.get("velocity_m_s")]
    if len(rated) != 1:
        return flows
    return [_placed(f, message) if f is rated[0] else f for f in flows]


def _placed(flow: dict, message: str) -> dict:
    """One flow with the size and the face that its sentence gives."""
    flows = [flow]
    rate = flows[0].get("volume_m3_s") or flows[0].get("velocity_m_s")
    for s in re.split(r"(?<=[.;!?])\s+|\n+", message):
        at = re.search(rf"(?<![\w.]){re.escape(f'{rate:g}')}0*\s*m(?:3|³|\^3)?\s*/\s*s", s)
        if not at:
            continue
        if re.search(r"\b(?:whole|full|entire)\s+(?:cross[- ]section|end|portal|width and height)\b", s, re.I) and re.search(r"\b(?:one|an|the \w+) (?:end|portal)\b|\bat (?:one|an) end\b", s, re.I):
            return flows[0] | {"face": "end"}
        sizes = [m for m in re.finditer(r"(\d+(?:\.\d+)?)\s*m?\s*(?:x|by|×)\s*(\d+(?:\.\d+)?)\s*m\b(?!\s*(?:x|by|×))", s[:at.start()]) if not re.search(r"(?:x|by|×)\s*$", s[:m.start()])]
        faces = list(re.finditer(r"\b(ceiling|roof|floor|wall)\b", s[sizes[-1].start() if sizes else 0:at.start()], re.I))
        if sizes and faces:
            face = faces[-1][1].lower()
            return flows[0] | {"size_m": [float(sizes[-1][1]), float(sizes[-1][2])], "face": "ceiling" if face == "roof" else face}
        # the size after the rate ("... at 2 m/s through a 0.5 m by 0.3 m grille in one wall"), up to the next opening named
        rest = re.split(r"\b(?:and|while|,)\s+(?:it\s+)?(?:leaves|exits|escapes|goes out)\b|\b(?:door|window)\b", s[at.end():], maxsplit=1, flags=re.I)[0]
        if (m := re.search(r"\bthrough\s+an?\s+(\d+(?:\.\d+)?)\s*m?\s*(?:x|by|×)\s*(\d+(?:\.\d+)?)\s*m\b(?!\s*(?:x|by|×))", rest, re.I)) \
                and (f := re.search(r"\b(ceiling|roof|floor|wall)\b", rest[m.end():], re.I)):
            face = f[1].lower()
            return flows[0] | {"size_m": [float(m[1]), float(m[2])], "face": "ceiling" if face == "roof" else face}
    return flow


def _flow_face(flow: dict, found: dict) -> list[str]:
    """What to change when the flow of the request is in the file, but in the floor or the ceiling and not in the wall that the words name."""
    kinds = {"wall": ("XMIN", "XMAX", "YMIN", "YMAX"), "ceiling": ("ZMAX",), "floor": ("ZMIN",)}
    faces, box, size = kinds.get(flow.get("face")), found.get("box_m"), flow.get("size_m")
    same = [x for x in found.get("flows") or [] if x["direction"] == flow["direction"] and x.get("face")
            and all(not flow.get(k) or abs(x[k] - flow[k]) <= 0.05 * flow[k] for k in ("volume_m3_s", "velocity_m_s"))]
    if not faces or not box or not size or not same or any(x["face"] in faces for x in same):
        return []
    is_in = {"ZMIN": "the floor", "ZMAX": "the ceiling"}.get(same[0]["face"], "a wall")
    used = {v["plane"] for v in found.get("vents", [])}
    names = ("XMIN", "XMAX", "YMIN", "YMAX", "ZMIN", "ZMAX")
    free = [n for n in faces if f"{'xyz'[names.index(n) // 2]}={box[names.index(n)]:g}" not in used] or list(faces)
    i = names.index(free[0])
    cell = found.get("cell_m") or 0.0
    xb = []
    for a, length in zip([a for a in range(3) if a != i // 2], size if i // 2 < 2 else size):
        low = box[2 * a] + (box[2 * a + 1] - box[2 * a] - length) / 2
        low = box[2 * a] + round((low - box[2 * a]) / cell) * cell if cell else low
        xb.append((a, round(low, 4), round(low + length, 4)))
    xb.append((i // 2, box[i], box[i]))
    text = ",".join(f"{v:g}" for _, lo, hi in sorted(xb) for v in (lo, hi))
    return [f"the VENT of SURF {same[0]['surface']} lies in {is_in}, but the request puts it in {'a wall' if flow['face'] == 'wall' else 'the ' + flow['face']}: "
            f"give it XB={text} in place of its XB"]


def flows_as_said(flows: list[dict], message: str) -> list[dict]:
    """The listed flows with the unit and the direction that the words give for the same number.

    A small model lists "3 m/s" as 3 m3/s, and a file with that wrong flow would then pass as the one asked for.
    """
    said = {(s["volume_m3_s"] or s["velocity_m_s"]): s for s in flows_said(message)}

    def a_length(f):
        """Whether the number of this flow stands in the words only as a length ("0.4 m x 0.4 m"), which a small model lists as a flow."""
        rate = f.get("volume_m3_s") or f.get("velocity_m_s")
        if not rate or rate in said or not said:
            return False
        number = rf"(?<![\w.]){re.escape(f'{rate:g}')}0*\s*"
        return bool(re.search(number + r"m\b(?!\s*(?:3|³|\^3)?\s*/)", message)) and not re.search(number + r"(?:m(?:3|³|\^3)?|l|litres?|liters?)\s*(?:/|per)\s*(?:s|h|min)", message, re.I)

    return [said.get(f.get("volume_m3_s") or f.get("velocity_m_s"), f) for f in flows if not a_length(f)]


def detectors_said(message: str) -> list[dict]:
    """The detectors and sprinklers that a request names with their number, and with RTI and activation temperature where it gives them."""
    found = []
    for kind, word in (("smoke_detector", r"smoke detectors?|smoke alarms?"), ("heat_detector", r"heat detectors?"), ("sprinkler", r"sprinklers?(?: heads?)?")):
        if m := re.search(rf"\b(?:{word})\b", message, re.I):
            n = re.search(r"(?<![\d.])\b(a|an|one|single|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s+(?:(?!(?:m|mm|cm|s|kW|MW|x)\b)[a-z-]+\s+){0,2}$", message[:m.start()], re.I)
            found.append({"kind": kind, "count": (_NUMBERS.get(n[1].lower()) or int(n[1])) if n else 1, "rti": None, "activation_C": None})
    heat = [d for d in found if d["kind"] != "smoke_detector"]
    if len(heat) == 1:                          # with two kinds the words do not tell whose values these are
        if m := re.search(r"\bRTI\b\s*(?:of|=|is)?\s*(\d+(?:\.\d+)?)", message):
            heat[0]["rti"] = float(m[1])
        if m := re.search(r"\b(?:activat\w*|open(?:s|ing)?|operat\w*|respond\w*)(?:\s+temperature)?\s*(?:of|at|=|is)?\s*(\d+(?:\.\d+)?)\s*(?:°\s*C|deg\w*\s*C|C)\b", message, re.I):
            heat[0]["activation_C"] = float(m[1])
    return found


_TWO_SIDES = re.compile(r"(\d+(?:\.\d+)?)\s*m?\s*(?:x|by|×)\s*(\d+(?:\.\d+)?)\s*m\b(?!\s*(?:x|by|×))", re.I)
_FIRE_WORD = r"(?:fires?|burners?|flames?|pans?|pools?|trays?)"


def fire_size_said(message: str) -> list[float] | None:
    """The two sides of the fire where the words tie one size to it: "a fire of 0.3 m x 0.3 m", "a 1 m x 1 m burner". None if no size or more than one is tied to it."""
    found = []
    for m in _TWO_SIDES.finditer(message):
        if re.search(r"(?:x|by|×)\s*$", message[:m.start()]):
            continue                    # the last two of three sides: an object, not a burner
        before, after = message[max(0, m.start() - 45):m.start()], message[m.end():m.end() + 30]
        if re.search(rf"\b{_FIRE_WORD}\b(?:\s+(?!and\b|with\b)[\w-]+){{0,3}}?\s+(?:of|is|measur\w+|sized?)\s+(?:an?\s+)?$|\b{_FIRE_WORD}\s+$", before, re.I) \
                or re.match(rf"\s+(?:[a-z-]+\s+){{0,2}}?{_FIRE_WORD}\b", after, re.I):
            found.append([float(m[1]), float(m[2])])
    return found[0] if len(found) == 1 else None


def thickness_said(message: str, t: float) -> bool:
    """Whether the message gives this length by itself, and not only as one side of a size such as 2 m x 0.9 m x 0.5 m."""
    rest = re.sub(r"\d+(?:\.\d+)?\s*(?:mm|cm|m)?\s*(?:(?:x|by|×)\s*\d+(?:\.\d+)?\s*(?:mm|cm|m)?\s*)+", " ", message)
    rest = re.sub(r"\d+(?:\.\d+)?\s*(?:mm|cm|m)\s+(?:high|tall|long|wide|deep|across)\b", " ", rest, flags=re.I)        # the size of a thing, not of a layer
    return any(abs(float(v) * {"mm": 0.001, "cm": 0.01, "m": 1.0}[u.lower()] - t) < 1e-6 for v, u in re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(mm|cm|m)\b", rest, re.I))


def material_surfaces(wanted: dict, text: str) -> list[str]:
    """Requested materials with a thickness that stand in the file as &MATL but that nothing uses, and obstructions that name a material without a surface for it."""
    records, out = scan(text), []
    used = " ".join(r.body for r in records if r.group.upper() in ("SURF", "OBST"))
    ids = {value(r.body, "ID") for r in records if r.group.upper() == "SURF"}
    def prop(body, name):
        m = re.search(rf"\b{name}\s*=\s*([-+.\d][-+.\deE]*)", body, re.I)
        try:
            return float(m[1]) if m else None
        except ValueError:
            return None
    for m in wanted.get("materials") or []:
        asked = {k: m[k] for k in PROPERTIES[:3] if m.get(k) is not None}
        if not asked or not m.get("thickness_m"):
            continue
        hits = [r for r in records if r.group.upper() == "MATL" and all((v := prop(r.body, k.upper())) is not None and abs(v - w) <= 1e-3 * max(1.0, abs(w)) for k, w in asked.items())]
        name = value(hits[0].body, "ID") if len(hits) == 1 else None
        if name and not re.search(rf"\bMATL_ID\s*(?:\([^)]*\))?\s*=[^=]*'{re.escape(name)}'", used, re.I):
            new = next(n for n in (f"{name}_SURF", f"{name}_LAYER", f"{name}_1") if n not in ids)
            out.append(f"MATL {name} is used by no surface: add &SURF ID='{new}', MATL_ID='{name}', THICKNESS={m['thickness_m']:g} /")
    # "you specify MATL_ID on the obstructions" goes with a SURF that has VARIABLE_THICKNESS=T (FDS User's Guide, its example SKIN)
    surfs = {value(r.body, "ID"): r.body for r in records if r.group.upper() == "SURF"}
    for r in records:
        if r.group.upper() == "OBST" and (name := value(r.body, "MATL_ID")) and (xb := reals(r.body, "XB", 6)) and not re.search(r"\bSURF_ID[S6]?\s*=", r.body, re.I) \
                and not any(re.search(r"\b(?:HT3D|VARIABLE_THICKNESS)\s*=\s*\.?T", b, re.I) and re.search(r"\bDEFAULT\s*=\s*\.?T", b, re.I) for b in surfs.values()):
            new = next(n for n in (f"{name}_BODY", f"{name}_SOLID", f"{name}_2") if n not in ids or re.search(r"\bVARIABLE_THICKNESS\s*=\s*\.?T", surfs.get(n, ""), re.I))
            out.append(f"the OBST with XB={','.join(f'{x:g}' for x in xb)} names MATL_ID='{name}' but no surface that takes its material from the obstruction, so the material has no effect: "
                       f"add &SURF ID='{new}', VARIABLE_THICKNESS=T / and SURF_ID='{new}' on it")
    return out


_AMBIENT = re.compile(r"\b(?:ambient|outside|outdoors?|surrounding\w*|initial(?:ly)?|room temperature|air temperature|temperature of the (?:air|room)|TMPA|cold|warm|hot|winter|summer|day|night|(?:starts?|starting|begins?) (?:out )?at|(?:room|space|building|compartment|store|hall|air|domain)\b[^.;,]{0,30}\b(?:is|are|kept|held) at|at the start|to begin with)\b", re.I)


# air that enters through one end while the other end is open: one open boundary, the other end carries the flow
_ONE_END_IN = re.compile(r"\b(?:enters?|blown|blows?|supplied|flows?|pushed|forced|wind|velocity|m/s)\b(?:[^.;]|\.\d){0,80}\b(?:at|from|through|into|in at)\s+(?:the\s+)?one end\b(?:[^.;]|\.\d){0,60}\b(?:the\s+)?other(?:\s+end)?\b[^.;]{0,20}\bopen\b"
                         r"|\bone end\b(?:[^.;]|\.\d){0,80}\b(?:enters?|blown|blows?|supplied|inflow|m/s)\b(?:[^.;]|\.\d){0,60}\bother(?:\s+end)?\b[^.;]{0,20}\bopen\b", re.I)


def ambient_said(message: str, v: float) -> bool:
    """Whether the message gives this temperature as that of the surroundings: in a sentence that speaks of them and names no property with it.

    "Change the reference temperature to 320 C" gives no ambient temperature, whatever the model reads into it.
    """
    for s in re.split(r"(?<=[.;!?])\s+|\n+", message):
        for m in re.finditer(r"(?<![\w.])(-?\d+(?:\.\d+)?)\s*(?:°\s*|deg(?:rees?)?\s*)?C\b", s):
            near = s[max(0, m.start() - 60):m.start()]
            if abs(float(m[1]) - v) < 0.05 and _AMBIENT.search(s) and not re.search(
                    r"\b(?:reference|ignition|boiling|melting|activation|link|surface|wall|flame|burner|supply|inlet|jet|gas|plate|front|back) temperature\b[^,;]*$|\b(?:activat\w*|open\w*|ignit\w*|pyrolys\w*|decompos\w*|operat\w*|heated)\b[^,;]*$", near, re.I):
                return True
    return False


def stated_only(found: dict, message: str, before: dict) -> dict:
    """Drop values that neither the message nor the earlier request contains: a misread value must not steer the file."""
    stated = guard.facts_in_text(message)

    def said(value: float, unit: str) -> bool:
        n = guard.Number("", value, 1e-6, unit, 0)
        return any(guard.matches(n, f) for f in stated)

    out = dict(found)
    powers = [f for f in stated if f.unit in ("kW", "MW", "W")]
    if (kw := found.get("fire_kW")) and not said(kw, "kW") and (powers or kw != before.get("fire_kW")):
        out["fire_kW"] = powers[0].value * guard.UNITS[powers[0].unit][1] / 1e3 if len(powers) == 1 else None
    if not kw and len(powers) == 1 and re.search(r"fire|burner|burns", message, re.I):
        out["fire_kW"] = powers[0].value * guard.UNITS[powers[0].unit][1] / 1e3
    sill = re.search(r"\bsill|lower edge|bottom edge|above the floor", message, re.I)
    sides = found.get("burner_sides_m")
    if sides and sides != before.get("burner_sides_m") and not all(said(x, "m") for x in sides):
        out["burner_sides_m"] = None
    out["openings"] = [o for o in found.get("openings") or [] if o in (before.get("openings") or [])
                       or all(said(o.get(k) or 0, "m") for k in ("width_m", "height_m"))]
    # sizes given to the wrong thing go to the thing that the message names
    swapped = [o for o in out["openings"] if size_role(message, o["width_m"], o["height_m"]) == "fire"]
    if sides and len(sides) == 2 and size_role(message, *sides) == "opening":
        out["burner_sides_m"] = None
        if not any(sorted((o["width_m"], o["height_m"])) == sorted(sides) for o in out["openings"]):
            out["openings"] = out["openings"] + [{"width_m": sides[0], "height_m": sides[1]}]
    if swapped and not out.get("burner_sides_m"):
        out["burner_sides_m"] = [swapped[0]["width_m"], swapped[0]["height_m"]]
    out["openings"] = [o | {"sill_m": o["sill_m"] if sill and o.get("sill_m") is not None and said(o["sill_m"], "m") else None} if "sill_m" in o else o
                       for o in out["openings"] if size_role(message, o["width_m"], o["height_m"]) != "fire"]
    if named := openings_said(message):
        pairs = [sorted((o["width_m"], o["height_m"])) for o in named]
        loose = re.search(r"\bwide\b|\bhigh\b|\bwidth\b|\bheight\b|\btall\b", message, re.I)
        rest = [o for o in out["openings"] if sorted((o["width_m"], o["height_m"])) not in pairs and (loose or o in (before.get("openings") or []))]
        made = []
        for o in named:
            old = next((k for k in out["openings"] if sorted((k["width_m"], k["height_m"])) == sorted((o["width_m"], o["height_m"]))), {})
            sill = o["sill_m"] if o["sill_m"] is not None else old.get("sill_m")
            one = {"width_m": o["width_m"], "height_m": o["height_m"]} | ({"sill_m": sill} if sill is not None or "sill_m" in old else {})
            made += [one | ({"ceiling": True} if o["ceiling"] else {})] * o["count"]
        out["openings"] = rest + made
    if not out["openings"] and not found.get("open_sides"):
        # overlooked by the model although the message names it with its size
        for m in re.finditer(r"\b(?:door|doorway|window)\s+(?:of\s+)?(\d+(?:\.\d+)?)\s*m?\s*(?:x|×|by)\s*(\d+(?:\.\d+)?)\s*m\b", message, re.I):
            out["openings"].append({"width_m": float(m[1]), "height_m": float(m[2])})
    if n := found.get("open_sides"):
        if not OPEN_SIDES.search(message) and n != before.get("open_sides"):
            out["open_sides"] = None
        elif n >= 2 and _ONE_END_IN.search(message) and n != before.get("open_sides"):
            out["open_sides"] = 1       # air comes in through one end, so only the other end is an open boundary
        elif n >= 3:
            out["openings"] = []        # whole faces, not doors
    if "detectors" in found:
        out["detectors"] = [d for d in found.get("detectors") or [] if d in (before.get("detectors") or []) or (
            all(d.get(k) is None or said(d[k], u) for k, u in (("rti", None), ("activation_C", "°C")))
            and re.search({"smoke_detector": "smoke", "heat_detector": "heat|detector", "sprinkler": "sprinkler"}[d["kind"]], message, re.I))]
    if "flows" in found:
        # wind outdoors is no fan, and a direction must be in the words: a wrong one would turn a right file round
        way = {"out": r"\bout\b|extract|exhaust|suck|suction|remov|leav", "in": r"\bin\b|\binto\b|inlet|inflow|supply|suppl|blow|inject|enter|fresh air"}
        found = found | {"flows": [f for f in found.get("flows") or [] if f in (before.get("flows") or [])
                                   or (re.search(way[f["direction"]], message, re.I) and (not re.search(r"\bwind\b", message, re.I) or re.search(r"\bfan\b|\bvent|\bduct|\bgrille|\binlet|\bblow\w* in(?:to)?\b|\benter|\bcross[- ]section|\bat (?:one|the) end\b", message, re.I)))]}
        out["flows"] = [f for f in found.get("flows") or [] if f in (before.get("flows") or []) or (
            (f.get("volume_m3_s") or f.get("velocity_m_s")) and all(not f.get(k) or said(f[k], None) for k in ("volume_m3_s", "velocity_m_s")))]
    for key, unit in (("duration_s", "s"), ("cell_m", "m"), ("ambient_C", "°C"), ("mesh_count", None)):
        v = found.get(key)
        word = key == "mesh_count" and v in COUNTS and re.search(rf"\b(?:{COUNTS[v]})\b", message, re.I)
        if v is not None and v != before.get(key) and not word and not said(v, unit):
            out[key] = None
    if "materials" in found:
        out["materials"] = [m for m in found.get("materials") or [] if m in (before.get("materials") or []) or (
            any(m.get(k) is not None for k in PROPERTIES)
            and all(m.get(k) is None or said(m[k], "m" if k == "thickness_m" else None) or (k == "specific_heat" and said(m[k] * 1000, None))
                    for k in PROPERTIES))]
    return out


def without_fans(wanted: dict, found: dict, flows: list[dict]) -> dict:
    """The request without the openings that a fan of the requested flow already fills."""
    if len(wanted.get("openings") or []) < 2:
        return wanted                   # the only opening is the door, not the grille
    names = {x["surface"] for f in wanted.get("flows") or [] for x in flows
             if x["direction"] == f["direction"] and all(not f.get(k) or abs(x[k] - f[k]) <= 0.05 * f[k] for k in ("volume_m3_s", "velocity_m_s"))}
    fans = [sorted(v[k] for k in v if k.startswith("size_")) for v in found.get("vents", []) if v["surface"] in names]
    left = []
    for o in wanted.get("openings") or []:
        size = sorted((o["width_m"], o["height_m"]))
        hit = next((x for x in fans if len(x) == 2 and all(abs(p - q) < 0.01 for p, q in zip(x, size))), None)
        fans.remove(hit) if hit else left.append(o)
    return wanted | {"openings": left}


def setting_mismatches(wanted: dict, found: dict) -> list[str]:
    """Differences in duration, meshes, ambient temperature and materials; `found` comes from fds_runner.settings."""
    def close(a, b):
        return abs(a - b) <= 0.01 * abs(b) + 1e-9

    out = []
    if (v := wanted.get("duration_s")) and "duration_s" in found and not close(found["duration_s"], v):
        out.append(f"the simulation lasts {found['duration_s']:g} s, requested {v:g} s: set T_END on &TIME")
    if (v := wanted.get("wind_m_s")) and "wind_m_s" in found and not close(found["wind_m_s"], v) and not any(close(f["velocity_m_s"], v) for f in found.get("flows", [])):
        out.append(f"the wind is {found['wind_m_s']:g} m/s, requested {v:g} m/s: set SPEED={v:g} on &WIND")
    if (v := wanted.get("growth_s")) and (fires := found.get("fire_growth")) and not any(f["ramp"] or (f["tau_q"] and close(f["tau_q"], -v)) for f in fires):
        out.append(f"the fire has TAU_Q={fires[0]['tau_q'] or 0:g}, requested growth with time squared up to {v:g} s: set TAU_Q={-v:g} on SURF {fires[0]['surface']}")
    if (step := wanted.get("fire_steps")) and (fires := found.get("fire_growth")) and len(fires) == 1:
        until, first, then = step
        peak, points = max(first, then), fires[0].get("points") or []

        def at(t):                      # FDS joins the points of a RAMP by straight lines and holds the end values
            if t <= points[0][0]:
                return points[0][1]
            for (t0, f0), (t1, f1) in zip(points, points[1:]):
                if t <= t1:
                    return f0 + (f1 - f0) * (t - t0) / (t1 - t0) if t1 > t0 else f1
            return points[-1][1]
        if fires[0]["tau_q"] or not points or abs(at(until / 2) - first / peak) > 0.05 or abs(at(until * 0.95) - first / peak) > 0.05 or abs(points[-1][1] - then / peak) > 0.05:
            a, b = round(first / peak, 4), round(then / peak, 4)
            out.append(f"the fire must release {first:g} kW until {until:g} s and then {then:g} kW, as fractions of its peak of {peak:g} kW: "
                       f"on SURF {fires[0]['surface']} write RAMP_Q='HRR_STEP' in place of TAU_Q and RAMP_Q, with "
                       f"&RAMP ID='HRR_STEP', T=0, F={a:g} / &RAMP ID='HRR_STEP', T={until:g}, F={a:g} / &RAMP ID='HRR_STEP', T={until + 1:g}, F={b:g} /")
    if (z := wanted.get("slice_z_m")) is not None and (planes := found.get("slices")) and not any(a == "Z" and abs(v - z) < 1e-6 for a, v in planes):
        swapped = [p for p in planes if p[0] != "Z" and abs(p[1] - z) < 1e-6]
        old = swapped[0] if len(swapped) == 1 else planes[0] if len(planes) == 1 else None
        out.append(f"no slice lies at the height of {z:g} m that was asked for, and a horizontal plane is PBZ: set PBZ={z:g} on &SLCF"
                   + (f" in place of PB{old[0]}={old[1]:g}" if old else ""))
    box, spot = found.get("box_m"), found.get("fire_at_m")
    for q in wanted.get("slices") or [] if box and "slice_quantities" in found else []:
        if q not in found["slice_quantities"]:
            if (z := wanted.get("slice_z_m")) is not None:
                plane = f"PBZ={z:g}"
            else:                           # upright along the long side, through the fire if there is one
                k = 1 if box[1] - box[0] >= box[3] - box[2] else 0
                plane = f"PB{'XY'[k]}={spot[k] if spot else (box[2 * k] + box[2 * k + 1]) / 2:g}"
            out.append(f"no slice of {q} is written, which was asked for: add &SLCF {plane}, QUANTITY='{q}' /")
    for q in wanted.get("boundary") or [] if "boundary_quantities" in found else []:
        if q not in found["boundary_quantities"]:
            out.append(f"the boundary file does not hold {q}, which was asked for: add &BNDF QUANTITY='{q}' /")
    for q, z in wanted.get("gases") or [] if box and "gas_devices" in found else []:
        if q not in found["gas_devices"]:
            z = z if z is not None and box[4] < z < box[5] else (box[4] + box[5]) / 2
            out.append(f"no device records the volume fraction of {q}, which was asked for: "
                       f"add &DEVC ID='{q.replace(' ', '_')}', XYZ={(box[0] + box[1]) / 2:g},{(box[2] + box[3]) / 2:g},{z:g}, QUANTITY='VOLUME FRACTION', SPEC_ID='{q}' /")
    if (v := wanted.get("mesh_count")) and "mesh_count" in found and found["mesh_count"] != v:
        out.append(f"the file has {found['mesh_count']} &MESH, requested {v:g}: split the domain so that the meshes touch without overlap")
    if (v := wanted.get("cell_m")) and (sizes := found.get("cell_sizes_m")) and not all(close(s, v) for s in sizes):
        out.append(f"the cells are {', '.join(f'{s:g}' for s in sizes)} m, requested {v:g} m: IJK must be the mesh length divided by {v:g} m in each direction")
    if (v := wanted.get("ambient_C")) is not None and "ambient_C" in found and abs(found["ambient_C"] - v) > 0.05:
        out.append(f"the ambient temperature is {found['ambient_C']:g} °C, requested {v:g} °C: set TMPA={v:g} on &MISC")
    if wanted.get("open_ends") == 1 and (wanted.get("open_sides") or 1) == 1 and "open_faces" in found and found.get("face_sizes_m"):
        faces, size = found["open_faces"], found["face_sizes_m"]
        axis = "X" if size["YMIN"][0] >= size["XMIN"][0] else "Y"
        for f in faces:
            if faces[f] and f[0] not in (axis, "Z"):
                out.append(f"the outer face {f} is completely open, but the request opens one end of the domain, which is long in {axis}: remove its OPEN VENT")
        if not faces[axis + "MIN"] and not faces[axis + "MAX"]:
            end = axis + ("MIN" if any(f.get("face") == axis + "MAX" for f in found.get("flows", [])) else "MAX")       # not the end where a fan blows
            out.append(f"the request opens one end over its full cross-section, but 0 outer faces are completely open at the ends: add &VENT DB='{end}', SURF_ID='OPEN' /")
    elif (n := wanted.get("open_sides")) and "open_faces" in found:
        faces = found["open_faces"]
        # an end that the requested flow comes in through is one of the open ends, although its VENT is not OPEN
        through = 1 if n == 2 and any(f.get("face") == "end" for f in wanted.get("flows") or []) else 0
        if sum(faces.values()) + through < n:
            ends = [f + e for f in found.get("long_axis", "") for e in ("MIN", "MAX")]
            meant = {5: ["ZMAX", "XMIN", "XMAX", "YMIN", "YMAX"], 4: ["XMIN", "XMAX", "YMIN", "YMAX"], 2: ends}.get(n, [])
            closed = [f for f in meant if not faces[f]]
            out.append(f"{sum(faces.values())} outer faces are completely open, requested {n:g}: "
                       + ("add " + " and ".join(f"&VENT DB='{f}', SURF_ID='OPEN' /" for f in closed) if closed
                          else "open the sides that the request names, each with &VENT DB='XMIN', SURF_ID='OPEN' / or XMAX, YMIN, YMAX, ZMAX")
                       + (", the two ends" if n == 2 and closed else ""))
    if wanted.get("closed_room") and wanted.get("openings") and not wanted.get("open_sides"):
        faces = [f for f, is_open in found.get("open_faces", {}).items() if is_open and f != "ZMIN"]
        sizes = found.get("face_sizes_m", {})
        for f in faces:
            if not any(all(close(p, q) for p, q in zip(sorted(sizes[f]), sorted((o["width_m"], o["height_m"])))) for o in wanted["openings"]):
                out.append(f"the outer face {f} is completely open, but the request is a room with openings of a given size: remove its OPEN VENT")
    if wanted.get("walls") and wanted.get("materials") and (lining := found.get("wall_lining")) and lining["bare"]:
        records = " ".join(f"&VENT XB={','.join(f'{x:g}' for x in xb)}, SURF_ID='{lining['surface']}' /" for xb in lining["faces"].values())
        out.append(f"SURF {lining['surface']} does not cover the walls {', '.join(lining['bare'])}, or is listed before the door, which it then closes: "
                   f"after all other VENTs write {records}")
    for d in wanted.get("detectors") or [] if "detectors" in found else []:
        hits = [x for x in found["detectors"] if x["kind"] == d["kind"] and all(d.get(k) is None or (x[k] is not None and close(x[k], d[k])) for k in ("rti", "activation_C"))]
        if len(hits) < (d.get("count") or 1):
            values = "".join(f", {n} {d[k]:g}" for k, n in (("rti", "RTI"), ("activation_C", "ACTIVATION_TEMPERATURE")) if d.get(k) is not None)
            out.append(f"{len(hits)} working {d['kind'].replace('_', ' ')}, requested {d.get('count') or 1}{values}. {prompts.DETECTORS}")
            # with every value given the program can write them itself, under the ceiling along the long side of the room
            many, box = d.get("count") or 1, found.get("box_m")
            # the right values on a device of the other kind: only the quantity of its PROP is wrong
            other = [x for x in found["detectors"] if x["kind"] != d["kind"] and "smoke_detector" not in (x["kind"], d["kind"]) and x.get("prop")
                     and all(d.get(k) is None or (x[k] is not None and close(x[k], d[k])) for k in ("rti", "activation_C"))]
            if not hits and other:
                q = "SPRINKLER LINK TEMPERATURE" if d["kind"] == "sprinkler" else "LINK TEMPERATURE"
                out[-1] += f"; set QUANTITY='{q}' on PROP {other[0]['prop']} and write no QUANTITY on its DEVC"
            if box and not hits and not other and not any(x.get("prop") for x in found["detectors"]) and (d["kind"] == "smoke_detector" or (d.get("rti") and d.get("activation_C") is not None)):
                name, prop = {"smoke_detector": ("SMOKE_DET", "QUANTITY='CHAMBER OBSCURATION', LENGTH=1.8, ACTIVATION_OBSCURATION=3.24"),
                              "heat_detector": ("HEAT_DET", f"QUANTITY='LINK TEMPERATURE', RTI={d.get('rti') or 0:g}, ACTIVATION_TEMPERATURE={d.get('activation_C') or 0:g}"),
                              "sprinkler": ("SPRINKLER_HEAD", f"QUANTITY='SPRINKLER LINK TEMPERATURE', RTI={d.get('rti') or 0:g}, ACTIVATION_TEMPERATURE={d.get('activation_C') or 0:g}")}[d["kind"]]
                k = 0 if box[1] - box[0] >= box[3] - box[2] else 1
                at = found.get("fire_at_m") if many == 1 and found.get("fire_at_m") else [(box[0] + box[1]) / 2, (box[2] + box[3]) / 2]
                top = round(box[5] - max(found.get("cell_sizes_m") or [0.1]), 4)
                places = [[round(box[2 * k] + (box[2 * k + 1] - box[2 * k]) * (i + 0.5) / many, 3) if a == k and many > 1 else round(at[a], 3) for a in (0, 1)] for i in range(many)]
                out[-1] += f"; add &PROP ID='{name}', {prop} / " + " ".join(f"&DEVC ID='{name}_{i + 1}', PROP_ID='{name}', XYZ={x:g},{y:g},{top:g} /" for i, (x, y) in enumerate(places))
    for f in wanted.get("flows") or [] if "flows" in found else []:
        same = [x for x in found["flows"] if x["direction"] == f["direction"] and all(not f.get(k) or abs(x[k] - f[k]) <= 0.05 * f[k] for k in ("volume_m3_s", "velocity_m_s"))]
        turned = [x for x in found["flows"] if x["direction"] != f["direction"] and all(not f.get(k) or abs(x[k] - f[k]) <= 0.05 * f[k] for k in ("volume_m3_s", "velocity_m_s"))]
        if not same and turned:
            out.append(f"SURF {turned[0]['surface']} moves the air the wrong way: change only the sign of its {'VOLUME_FLOW' if f.get('volume_m3_s') else 'VEL'}; "
                       "positive takes air out of the room, negative blows it in")
        elif not same and len(found["flows"]) == 1 and len(wanted["flows"]) == 1:
            sign, x = "-" if f["direction"] == "in" else "", found["flows"][0]
            rec = f"VOLUME_FLOW={sign}{f['volume_m3_s']:g}" if f.get("volume_m3_s") else f"VEL={sign}{f['velocity_m_s']:g}"
            asked = f"{f['volume_m3_s']:g} m3/s" if f.get("volume_m3_s") else f"{f['velocity_m_s']:g} m/s"
            out.append(f"SURF {x['surface']} moves {x['volume_m3_s']:g} m3/s at {x['velocity_m_s']:g} m/s, requested {asked} {f['direction']}: "
                       f"set {rec} on SURF {x['surface']} in place of its flow")
        elif not same:
            sign = "-" if f["direction"] == "in" else ""
            rec = f"VOLUME_FLOW={sign}{f['volume_m3_s']:g}" if f.get("volume_m3_s") else f"VEL={sign}{f['velocity_m_s']:g}"
            out.append(f"no VENT moves air {f['direction']} as requested: use a SURF with {rec} (negative is into the domain) on a VENT that lies on an outer face of the mesh, "
                       "separate from the open door" + (f"; it is {f['size_m'][0]:g} m x {f['size_m'][1]:g} m in the {f['face']}" if f.get("size_m") and f.get("face") else "; it covers one whole end" if f.get("face") == "end" else ""))
    for f in wanted.get("flows") or [] if "flows" in found else []:
        out += _flow_face(f, found)
    if wanted.get("flows") and len(found.get("flows") or []) > len(wanted["flows"]):
        names = ", ".join(dict.fromkeys(x["surface"] for x in found["flows"]))
        out.append(f"{len(found['flows'])} VENTs move air ({names}), but the request names {len(wanted['flows'])}: "
                   "remove the fan that was not asked for, with its SURF and VENT; air that only comes in through a door needs an OPEN vent, not a fan")
    for m in wanted.get("materials") or [] if "materials" in found else []:
        asked = {k: m[k] for k in PROPERTIES[:3] if m.get(k) is not None}
        # A property that the file gives as a ramp cannot be compared, so it counts as equal
        if asked and not any(all(f[k] is None or close(f[k], v) for k, v in asked.items()) and any(f[k] is not None for k in asked)
                             for f in found["materials"]):
            out.append("no &MATL has " + ", ".join(f"{k.upper()}={v:g}" for k, v in asked.items()))
        if (t := m.get("thickness_m")) and not any(close(x, t) for x in found["thicknesses_m"]):
            out.append(f"no &SURF has THICKNESS={t:g}")
    if (n := wanted.get("thermometers")) and "thermometers" in found and found["thermometers"] < n:
        out.append(f"the file has {found['thermometers']} devices for the temperature, requested {n}: write one &DEVC with XYZ for each requested place, with QUANTITY='TEMPERATURE' for the gas temperature "
                   "or 'THERMOCOUPLE' for what a thermocouple would read; an &SLCF is a plane and not a measurement at a point")
    return out


def _place(start: float, size: float, low: float, high: float, cell: float) -> list[float]:
    """An interval of this size near `start`, on the grid and inside the mesh."""
    start = low + round((start - low) / cell) * cell if cell else start
    start = max(low, min(start, high - size))
    return [round(start, 4), round(start + size, 4)]


def _vent(pairs: list[list[float]], surface: str) -> str:
    return f"&VENT XB={','.join(f'{x:g}' for p in pairs for x in p)}, SURF_ID='{surface}' /"


def _beside(middle: list[float], sides: list[float], solids: list[list[float]], mesh: list[float]) -> list[float]:
    """The middle of a burner on the floor, moved to the nearest free place beside an object that stands there."""
    def hits(m):
        return next((s for s in solids if s[5] - s[4] > 1e-6 and s[4] < mesh[4] + 0.05 and all(m[a] + sides[a] / 2 > s[2 * a] + 1e-6 and m[a] - sides[a] / 2 < s[2 * a + 1] - 1e-6 for a in (0, 1))), None)
    if not (s := hits(middle)):
        return middle
    free = []
    for a in (0, 1):
        for at in (s[2 * a] - sides[a] / 2, s[2 * a + 1] + sides[a] / 2):
            m = list(middle)
            m[a] = at
            if mesh[2 * a] <= at - sides[a] / 2 and at + sides[a] / 2 <= mesh[2 * a + 1] and not hits(m):
                free.append(m)
    return min(free, key=lambda m: abs(m[0] - middle[0]) + abs(m[1] - middle[1]), default=middle)


# words that do ask for a fire as large as the floor
_WHOLE_FLOOR = re.compile(r"\b(?:whole|entire|full|all (?:of )?the)\s+floor\b|\bfloor\s+(?:is|as)\s+(?:the\s+|a\s+)?(?:fire|burner)|\bwall[- ]to[- ]wall\b|\bpool\b[^.;\n]{0,40}\bcover", re.I)
BURNER_KW_M2 = 1000.0           # a burner whose size nobody gave is 1 m x 1 m, or larger so that it stays under this


def mismatches(wanted: dict, found: dict) -> list[str]:
    """Differences between the request and the values worked out from the file.

    With a single mesh each comes with the corrected record, because the model is unreliable at coordinates.
    """
    def close(a, b):
        return abs(a - b) <= max(0.01 * abs(b), 1e-3)

    def sizes(v):
        return " x ".join(f"{v[f'size_{a}_m']:g} m ({a} {v[f'{a}_m'][0]:g} to {v[f'{a}_m'][1]:g})" for a in "xyz" if f"size_{a}_m" in v)

    def xb(x):
        return ",".join(f"{v:g}" for v in x)

    mesh, cell = found.get("mesh_m"), found.get("cell_m")

    def inside(v):
        return not mesh or all(v[f"{a}_m"][0] >= mesh[2 * k] - 1e-6 and v[f"{a}_m"][1] <= mesh[2 * k + 1] + 1e-6
                               for k, a in enumerate("xyz") if f"{a}_m" in v)

    out = [] if mesh else [f"this vent reaches outside the mesh, where FDS cuts it off: {v}" for v in found.get("outside_mesh", [])]
    skipped = " ".join(found.get("not_evaluated", [])).upper()
    vents, lines = found.get("vents", []), found.get("no_area", [])
    fires = [v for v in vents if "fire_kW" in v]
    if wanted.get("ignition_C") and (later := [v for v in fires if "ignites_C" in v]):     # what is lit later is no part of the burner
        fires = [v for v in fires if v not in later]
        found = found | {"total_fire_kW": round(sum(v["fire_kW"] for v in fires), 3)}
    others = [v for v in lines if (v["surface"] or "").upper() != "OPEN" and not v.get("moves")]
    out += [f"the VENT of {v['surface']} with XB={','.join(f'{x:g}' for x in v['xb_m'])} is a line without area" for v in lines]

    kw, sides = wanted.get("fire_kW"), wanted.get("burner_sides_m")
    sides = sides if sides and len(sides) == 2 and min(sides) > 0 else None
    for v in found.get("loose", []):
        out.append(f"the VENT with XB={xb(v['xb_m'])} hangs in the air just inside the mesh or is no plane: write XB={xb(v['on_m'])}, which is on its outer face")
    if wanted.get("closed_room") and wanted.get("openings") and mesh:
        for v in vents:
            if (v["surface"] or "").upper() == "OPEN" and v["plane"] == f"z={mesh[4]:g}":
                out.append(f"the OPEN vent at {v['plane']} is a hole in the floor of the room, {sizes(v)}: remove it")
    if high := found.get("hanging_fire"):
        out.append(f"the fire with XB={xb(high['xb_m'])} hangs in the air: replace this VENT by &OBST XB={xb(high['thick_m'])}, SURF_IDS='{high['surface']}','INERT','INERT' /, which burns on its top")
    if thin := found.get("thin_fire"):
        out.append(f"the burning OBST with XB={xb(thin['xb_m'])} has no thickness: write XB={xb(thin['thick_m'])}, and SURF_IDS='FIRE','INERT','INERT' if only its top burns")
    elif "OBST WITHOUT VOLUME" in skipped:
        fix = ""
        if sides and mesh:
            pairs = [_place((mesh[2 * a] + mesh[2 * a + 1] - sides[a]) / 2, sides[a], mesh[2 * a], mesh[2 * a + 1], cell[a]) for a in (0, 1)]
            fix = f", for example {_vent([*pairs, [mesh[4], mesh[4]]], 'FIRE')}"
        out.append(f"the burner is an OBST without volume: remove this OBST and use a VENT on the floor{fix}")
    # a fire given only by its power, written over the whole floor: a room does not burn from wall to wall at 25 kW/m2
    if kw and not sides and mesh and cell and len(fires) == 1 and not wanted.get("fire_whole_floor") and not wanted.get("predicted_fire"):
        v = fires[0]
        if "obst_m" not in v and v["plane"] == f"z={mesh[4]:g}" and "x_m" in v and all(
                abs(v[k][0] - mesh[2 * a]) < 1e-6 and abs(v[k][1] - mesh[2 * a + 1]) < 1e-6 for a, k in enumerate(("x_m", "y_m"))):
            side = max(1.0, math.sqrt(kw / BURNER_KW_M2))
            pairs = []
            for a in (0, 1):
                s = min(mesh[2 * a + 1] - mesh[2 * a], math.ceil(side / cell[a] - 1e-9) * cell[a])
                pairs.append(_place((mesh[2 * a] + mesh[2 * a + 1] - s) / 2, s, mesh[2 * a], mesh[2 * a + 1], cell[a]))
            area = (pairs[0][1] - pairs[0][0]) * (pairs[1][1] - pairs[1][0])
            if area < 0.5 * (mesh[1] - mesh[0]) * (mesh[3] - mesh[2]):
                out.append(f"the VENT with XB={xb([*v['x_m'], *v['y_m'], mesh[4], mesh[4]])} has the wrong size, the request gives the fire no size and this covers the whole floor; "
                           f"a burner of {pairs[0][1] - pairs[0][0]:g} m x {pairs[1][1] - pairs[1][0]:g} m in the middle is assumed: "
                           f"write XB={xb([*pairs[0], *pairs[1], mesh[4], mesh[4]])} and HRRPUA={round(kw / area, 2):g} on SURF {v['surface']}")
    # with pyrolysis the raised object burns by itself, and the prescribed fire is what ignites it
    high = None if wanted.get("predicted_fire") or wanted.get("ignition_C") else wanted.get("fire_height_m")
    if high and mesh and fires and high < mesh[5] - mesh[4] and not found.get("hanging_fire"):
        top = mesh[4] + high
        flat = [v for v in fires if v["plane"].startswith("z=") and "x_m" in v]
        if flat and not any(abs(float(v["plane"][2:]) - top) <= cell[2] / 2 + 1e-6 for v in flat):
            v = flat[0]
            to = xb([*v["x_m"], *v["y_m"], mesh[4], top])
            if "obst_m" in v:
                out.append(f"the burning OBST with XB={xb(v['obst_m'])} has the wrong size, its top must be {high:g} m above the floor: write XB={to}")
            else:
                at = float(v["plane"][2:])
                out.append(f"the fire with XB={xb([*v['x_m'], *v['y_m'], at, at])} is not {high:g} m above the floor as requested: replace this VENT by "
                           f"&OBST XB={to}, SURF_IDS='{v['surface']}','INERT','INERT' /, which burns on its top")
    if "FIRE" not in skipped and "BURNER" not in skipped:
        bad = []
        many = wanted.get("burners", 1)
        same_size = [v for v in fires if sides and len(r := sorted(v[f"size_{a}_m"] for a in "xyz" if f"size_{a}_m" in v)) == 2 and close(r[0], min(sides)) and close(r[1], max(sides))]
        if many == 1 and len(fires) > 1 and len(same_size) == len(fires) and all("x_m" in v and "y_m" in v and "obst_m" not in v for v in fires):
            # one fire of a given size written as several burners of that size
            bad.append(f"the file has {len(fires)} burning surfaces, requested 1" + (f" with {kw:g} kW" if kw else "")
                       + "".join(f"; remove &VENT XB={xb([*v['x_m'], *v['y_m'], *[float(v['plane'][2:])] * 2])}" for v in fires[1:]))
        elif many > 1 and len(fires) != many:         # no change of the power can put this right
            bad.append(f"the file has {len(fires)} burning surfaces, requested {many}" + (f" with {kw / many:g} kW each" if kw else ""))
            fits = [v for v in fires if sides and len(r := sorted(v[f"size_{a}_m"] for a in "xyz" if f"size_{a}_m" in v)) == 2 and close(r[0], min(sides)) and close(r[1], max(sides))]
            spare = [v for v in fires if v not in fits]
            if len(fits) == many and all("x_m" in v and "y_m" in v and "obst_m" not in v for v in spare):
                bad[-1] += "".join(f"; remove &VENT XB={xb([*v['x_m'], *v['y_m'], *[float(v['plane'][2:])] * 2])}" for v in spare)
        elif kw and wanted.get("predicted_fire") and not found.get("total_fire_kW"):
            pass                                        # the power follows from the material
        elif kw and (not close(found.get("total_fire_kW", 0), kw) or (many == 1 and high and any("obst_m" in v for v in fires) and any("size_z_m" in v or (
                "obst_m" not in v and mesh and v["plane"] == f"z={mesh[4]:g}") for v in fires))):
            bad.append(f"the total fire is {found.get('total_fire_kW', 0):g} kW, requested {kw:g} kW")
            right = [v for v in fires if close(v["fire_kW"], kw)]
            tops = [v for v in fires if "obst_m" in v and high]
            upright = [v for v in fires if "size_z_m" in v or ("obst_m" not in v and mesh and v["plane"] == f"z={mesh[4]:g}")]      # beside it, not on it
            if tops and upright:                        # asked to burn on its top: the sides go, whatever their power
                bad[-1] += ": the fire was requested on the top, so remove " + ", ".join(f"the one at {v['plane']} with {v['fire_kW']:g} kW" for v in upright)
                if len(tops) == 1 and not close(tops[0]["fire_kW"], kw):
                    bad[-1] += f"; and HRRPUA={kw / tops[0]['area_m2']:g} on SURF {tops[0]['surface']}"
            elif len(right) == 1 and len(fires) > 1:
                spare = ", ".join(f"the one at {v['plane']} with {v['fire_kW']:g} kW" for v in fires if v is not right[0])
                bad[-1] += f": the fire at {right[0]['plane']} already gives {kw:g} kW, so remove {spare}"
        # where FDS works out the burning, the pool or object itself is what was asked for, without a power in the file
        real = [r for v in (fires if kw or not wanted.get("predicted_fire") else [v for v in vents if (v["surface"] or "").upper() != "OPEN"]) if len(r := sorted(v[f"size_{a}_m"] for a in "xyz" if f"size_{a}_m" in v)) == 2]
        if bad and any("sides of an OBST" in v["plane"] for v in fires):
            bad[0] += "; the sides of the OBST burn too: if only its top should burn, write SURF_IDS='FIRE','INERT','INERT' in place of SURF_ID"
        if sides and not any(close(r[0], min(sides)) and close(r[1], max(sides)) for r in real):
            now = f"{real[0][0]:g} m x {real[0][1]:g} m" if real else "missing"
            bad.append(f"the burner is {now}, requested {sides[0]:g} m x {sides[1]:g} m")
        if wanted.get("burner_on_floor") and fires and all("size_z_m" in v for v in fires):
            bad.append(f"the burner is on the wall {fires[0]['plane']}, requested on the floor")
        if any(not inside(v) for v in fires):
            bad.append("the burner reaches outside the mesh, where FDS cuts it off")
        if bad and sides and mesh and many == 1 and (len(fires) + len(others) <= 1 or (not fires and len({v["surface"] for v in others}) == 1)):
            old = fires[0] if fires else None
            if old and "size_z_m" not in old:
                plane = float(old["plane"][2:])
                middle = [sum(old["x_m"]) / 2, sum(old["y_m"]) / 2]
            else:
                plane, middle = mesh[4], [(mesh[0] + mesh[1]) / 2, (mesh[2] + mesh[3]) / 2]
                if old and re.fullmatch(r"[xy]=[-+.\deE]+", old["plane"]):       # laid down where it stood upright, but not against an outer wall
                    at = float(old["plane"][2:])
                    middle = [sum(old[f"{a}_m"]) / 2 if f"{a}_m" in old else middle[k] if min(abs(at - mesh[2 * k]), abs(at - mesh[2 * k + 1])) < 1e-6 else at
                              for k, a in enumerate("xy")]
                line = next((v["xb_m"] for v in others if v["surface"] == (others[0]["surface"])), None) if not old else None
                if line and all(mesh[2 * a] + 1e-6 < line[2 * a] and line[2 * a + 1] < mesh[2 * a + 1] - 1e-6 for a in (0, 1)):
                    middle = [(line[0] + line[1]) / 2, (line[2] + line[3]) / 2]     # it has a place, only no area
                middle = _beside(middle, sides, found.get("solids", []), mesh)
            pairs = [_place(middle[a] - sides[a] / 2, sides[a], mesh[2 * a], mesh[2 * a + 1], cell[a]) for a in (0, 1)]
            name = (old or (others or [{}])[0]).get("surface") or "FIRE"
            power = f" and HRRPUA={kw / (sides[0] * sides[1]):g} on SURF {name}" if kw else ""
            if old and "obst_m" in old:         # the top of a box: the box itself gets the size
                size = xb([*pairs[0], *pairs[1], *old["obst_m"][4:]])
                bad.append(f"the burning OBST with XB={xb(old['obst_m'])} has the wrong size: write XB={size} {power}".rstrip())
            else:
                bad[-1] += f"; use {_vent([*pairs, [plane, plane]], name)}{power}"
        out += bad

    def on_face(v):
        return not mesh or any(abs(float(v["plane"][2:]) - x) < 1e-6 for x in mesh[2 * "xyz".index(v["plane"][0]):][:2])

    if "OPEN" not in skipped:
        rest = [v for v in vents if (v["surface"] or "").upper() == "OPEN" and "size_z_m" in v]
        flat = [v for v in vents if (v["surface"] or "").upper() == "OPEN" and "size_z_m" not in v and mesh and v["plane"] == f"z={mesh[5]:g}"]
        asked = [o for o in wanted.get("openings") or [] if o.get("width_m") and o.get("height_m")]
        missing, unmet = [], 0
        for o in wanted.get("openings") or []:
            w, h, sill = o.get("width_m"), o.get("height_m"), o.get("sill_m")
            if not w or not h:
                continue
            if o.get("ceiling"):
                hit = next((v for v in flat if inside(v) and all(close(p, q) for p, q in zip(sorted((v["size_x_m"], v["size_y_m"])), sorted((w, h))))), None)
                if hit:
                    flat.remove(hit)
                elif mesh:
                    unmet += 1
                    near = flat.pop(0) if flat else None
                    middle = [sum(near[f"{a}_m"]) / 2 if near else (mesh[2 * k] + mesh[2 * k + 1]) / 2 for k, a in enumerate("xy")]
                    pairs = [_place(middle[k] - s / 2, s, mesh[2 * k], mesh[2 * k + 1], cell[k]) for k, s in enumerate((w, h))]
                    out.append(f"no opening in the ceiling is {w:g} m x {h:g} m" + (f": the OPEN vent at {near['plane']} is {sizes(near)}" if near else "")
                               + f"; use {_vent([*pairs, [mesh[5], mesh[5]]], 'OPEN')}")
                continue
            hit = next((v for v in rest if inside(v) and on_face(v) and close(v["size_z_m"], h)
                        and close(v.get("size_x_m", v.get("size_y_m", 0)), w)
                        and (sill is None or close(v["z_m"][0] - (mesh[4] if mesh else 0), sill))), None)
            if hit:
                rest.remove(hit)
            else:
                missing.append((w, h, sill))
        for n, (w, h, sill) in enumerate(missing, 1):
            # The leftover vent of the most similar shape is the one meant
            near = min(rest, key=lambda v: abs(v["size_z_m"] - h) + abs(v.get("size_x_m", v.get("size_y_m", 0)) - w), default=None)
            text = f"no opening is {w:g} m wide and {h:g} m high inside the mesh" + (f" with its sill at {sill:g} m" if sill is not None else "")
            if near:
                rest.remove(near)
                text += f": the OPEN vent at {near['plane']} is {sizes(near)}"
            if mesh:
                axis = near["plane"][0] if near else "x"
                along = "y" if axis == "x" else "x"
                k = "xyz".index(along)
                at = float(near["plane"][2:]) if near else mesh[1]
                if near and not on_face(near):
                    text += ", which is not an outer wall"
                    at = min(mesh[2 * "xyz".index(axis):][:2], key=lambda x: abs(x - at))
                # several missing openings share the wall
                start = near[f"{along}_m"][0] if near else mesh[2 * k] + (mesh[2 * k + 1] - mesh[2 * k]) * n / (len(missing) + 1) - w / 2
                bottom = mesh[4] + sill if sill is not None else mesh[4] if h >= 1.8 else near["z_m"][0] if near else mesh[4]
                pairs = {axis: [at, at], along: _place(start, w, mesh[2 * k], mesh[2 * k + 1], cell[k]),
                         "z": _place(bottom, h, mesh[4], mesh[5], cell[2])}
                text += f"; use {_vent([pairs[a] for a in 'xyz'], 'OPEN')}"
            out.append(text)
        # a room with the openings that the request names has no others
        named = max(wanted.get("openings_named") or 0, len(asked))
        opens = [v for v in vents if (v["surface"] or "").upper() == "OPEN"]
        if wanted.get("closed_room") and asked and mesh and not missing and not unmet and not wanted.get("open_sides") and not wanted.get("open_ends"):
            spare = [v for v in rest if inside(v) and on_face(v)] + flat
            for v in spare[:max(0, len(opens) - named)]:
                at = float(v["plane"][2:])
                box = [x for a in "xyz" for x in (v.get(f"{a}_m") or [at, at])]
                out.append(f"the OPEN vent with XB={xb(box)} was not asked for, the request names {named} opening{'s' if named > 1 else ''}: remove it")
    return out


_OWN_RUN = re.compile(r"\b(?:my|our|this|that|the|these|loaded|last|previous)\s+(?:[\w.-]+\s+){0,2}(?:case|run|simulation|calculation|results?|output)s?\b|\b(?:plot|draw|graph)\b", re.I)
_HOW_TO = re.compile(r"(?:^|[.!?]\s)\s*(?:how (?:can|do|could|should|would) (?:I|you|we)|how to|what do I)\b", re.I)
_TRAINING = re.compile(r"\b(?:training|sessions?|course|lectures?|slides?|videos?|webinars?|tutorials?)\b", re.I)
_COUNTS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_MANY = r"\b(two|three|four|five|six|[2-6])\s+"
_FIRES = r"(?:burners|fires|pools|pans|trays|cribs)\b"
_POWER = r"(\d+(?:\.\d+)?)\s*(kW|MW)\b(?!\s*/)"


_POINTS_TO = {"DEVC_ID": ("DEVC",), "CTRL_ID": ("CTRL",), "INPUT_ID": ("DEVC", "CTRL"), "PROP_ID": ("PROP",), "MATL_ID": ("MATL",), "RAMP_ID": ("RAMP",), "PART_ID": ("PART",)}


def unmatched(text: str) -> list[str]:
    """References between the example records of an answer that name none of its records, though it has some of that group."""
    records, out = [], []
    for m in RECORD.finditer(text):
        try:
            records += scan(m[0])
        except ToolError:               # a fragment, not a record
            continue
    for r in records:
        for name, groups in _POINTS_TO.items():
            ids = [i for x in records if x.group.upper() in groups and (i := value(x.body, "ID"))]
            used = value(r.body, name)
            solved = any(x.group == r.group and value(x.body, name) in ids for x in records)       # a later step puts it right
            if used and ids and used not in ids and not solved:
                out.append(f"&{r.group.upper()} has {name}='{used}', but the {' or '.join('&' + g for g in groups)} in the answer has ID='{ids[0]}': the two names must be the same")
    return list(dict.fromkeys(out))


_ON_WALL = re.compile(r"(?:(?:NET|TOTAL|GAUGE|RADIATIVE|CONVECTIVE|INCIDENT) HEAT FLUX|(?:BACK |INSIDE )?WALL TEMPERATURE|ADIABATIC SURFACE TEMPERATURE)$", re.I)


def surface_faults(text: str) -> list[str]:
    """Example records that FDS cannot place or reads as another wall than is meant."""
    out = []
    for m in RECORD.finditer(text):
        try:
            records = scan(m[0])
        except ToolError:
            continue
        for r in records:
            group, q = r.group.upper(), value(r.body, "QUANTITY") or ""
            if group == "DEVC" and _ON_WALL.match(q) and re.search(r"\bXYZ\s*=", r.body, re.I) and not re.search(r"\b(?:IOR|INIT_ID|SPATIAL_STATISTIC|STATISTICS)\s*=", r.body, re.I):
                out.append(f"&DEVC with QUANTITY='{q}' lies on a solid surface, so it needs IOR, the direction in which the surface faces: 1, -1, 2, -2, 3 or -3")
            mixed = re.search(r"\bMATL_ID\s*\(\s*1\s*,\s*1\s*:\s*(\d+)\s*\)", r.body, re.I)
            thick = re.search(r"\bTHICKNESS\s*(?:\([^)]*\)\s*)?=\s*([-+.\dEe]+(?:\s*,\s*[-+.\dEe]+)+)", r.body, re.I)
            if group == "SURF" and mixed and thick and not re.search(r"\bMATL_ID\s*\(\s*2", r.body, re.I):
                n = thick[1].count(",") + 1
                out.append(f"MATL_ID(1,1:{mixed[1]}) is one layer in which the materials are mixed; {n} layers of one material each are MATL_ID(1:{n},1)='...','...' with THICKNESS(1:{n}), without MATL_MASS_FRACTION")
    return list(dict.fromkeys(out))


def surf_names(body: str) -> int:
    """Number of names in SURF_IDS of an OBST."""
    m = re.search(r"\bSURF_IDS\s*=\s*((?:'[^']*'\s*,?\s*)+)", body, re.I)
    return len(re.findall(r"'[^']*'", m[1])) if m else 0


def joined(parts: Any) -> Any:
    """One reply from a stream, stopped when the model goes round in circles instead of after MAX_ANSWER_TOKENS."""
    text, calls, r, n = "", [], None, 0
    for r in parts:
        n += 1
        text += r.message.content or ""
        calls += r.message.tool_calls or []
        if n % 100 == 0 and len(text) > 1500 and text.count(text[-160:]) >= 3:
            parts.close()                       # ends the work of the model too
            r.done_reason, r.eval_count = "length", n
            break
    r.message.content, r.message.tool_calls = text, calls or None
    return r


def without_repeats(text: str) -> str:
    """The text up to the point where the model starts to say the same again; unchanged when it does not."""
    seen, kept = {}, []
    for ln in text.split("\n"):
        key = " ".join(ln.split())
        if len(key) > 40:
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > 1:
                return "\n".join(kept).rstrip()
        kept.append(ln)
    for m in re.finditer(r"[^.!?]{40,}[.!?]", text):
        if text.count(m[0]) > 2 and (at := text.find(m[0], m.end())) > 0:
            return text[:at].rstrip()
    return text


# Composition of fuels as FDS's own example inputs give it: Fires/couch.fds; WOOD from the Validation inputs; CELLULOSE from WUI/hot_rods.fds
FUELS = {"POLYURETHANE": "C6.3H7.1N1.0O2.1", "WOOD": "CH1.7O0.74N0.002", "CELLULOSE": "C6H10O5"}


def fires_each(message: str) -> tuple[int, float] | None:
    """Number of equal fires and the kW of one, for wording such as "two burners with 100 kW each"."""
    for pattern in (_MANY + _POWER + r"\s+(?:\w+\s+)?" + _FIRES,
                    _MANY + r"(?:\w+\s+){0,2}" + _FIRES + r"(?:[^.;]|\.(?=\d)){0,80}?" + _POWER + r"\s+(?:each|apiece|per (?:burner|fire|pool|pan|tray|crib))\b",
                    _MANY + r"(?:\w+\s+){0,2}" + _FIRES + r"(?:[^.;]|\.(?=\d)){0,80}?\beach\b(?:[^.;,]|\.(?=\d)){0,40}?" + _POWER):
        if m := re.search(pattern, message, re.I):
            return _COUNTS.get(m[1].lower()) or int(m[1]), float(m[2]) * (1000 if m[3].lower() == "mw" else 1)
    return None


_SUPPORT = r"(?:table|bench|worktop|counter|desk|shelf|sofa|bed|mattress|platform|stand|plinth|cabinet|stove|cooker|hob|crate|pallet|box|trolley)"


def fire_height(message: str) -> float | None:
    """Height of the burning top above the floor, for wording such as "a bench 0.8 m above the floor"."""
    for sentence in re.split(r"[.;](?!\d)", message):
        if re.search(r"\bburn(?!er)\w*|\bfire\b|\bburner\b", sentence, re.I):
            m = re.search(rf"\b{_SUPPORT}\b((?:[^.;]|\.(?=\d)){{0,60}}?)(?<![\d.x])\s(\d+(?:\.\d+)?)\s*m\s+(?:high|tall|above the floor)\b", sentence, re.I)
            if m and not re.search(r"\b(?:room|door|window|opening|hall|sill)\b", m[1], re.I):
                return float(m[2])
    return None


ASKS_RECORDS = re.compile(r"\b(?:which|what)\s+(?:\w+\s+){0,2}?(?:records?|namelists?|namelist groups?|groups?|input lines?|lines?|parameters?|inputs?|keywords?)\b", re.I)
EVERY_FILE = {"HEAD", "MESH", "TIME", "DUMP", "TAIL", "SLCF", "BNDF", "DEVC", "OBST", "CATF"}     # records that say nothing about a particular set-up
_PLACES = r"(\d+(?:\.\d+)?\s*m\b(?:(?:\s*,\s*and\s+|\s*,\s*|\s+and\s+)\d+(?:\.\d+)?\s*m\b){0,11})"
MEASURED_AT = re.compile(r"\b(?:measur|record|monitor|log)\w*\b[^.;]{0,40}?\btemperatures?\b[^.;\d]{0,30}?\bat\s+(?:heights? of\s+)?" + _PLACES, re.I)


def unnamed_records(question: str, text: str, hits: list[Any]) -> str:
    """Records of an example input that the answer cites and does not name, for a question that asks which records are needed.

    Returns '' if there is nothing to say, else the remark for the model with the lines themselves.
    """
    if not ASKS_RECORDS.search(question):
        return ""
    for n, h in enumerate(hits, 1):
        if f"[doc:{n}]" not in text or h.chunk.doc_type != "example":
            continue
        lines: dict[str, str] = {}
        for m in re.finditer(r"^[ \t]*&([A-Z]{4})\b[^\n]*", h.chunk.text, re.M):
            if m[1] not in EVERY_FILE and not re.search(rf"\b{m[1]}\b", text):
                lines.setdefault(m[1], " ".join(m[0].split())[:200])
        if lines:
            return (f"the question asks which records are needed, and [doc:{n}], the example that the answer cites, also has these records that the answer does not name:\n"
                    + "\n".join(lines.values()) + "\nKeep what the answer says, records and explanation, and add each of these that the set-up needs: the record, its parameters and what "
                    f"they set, citing [doc:{n}]. Leave out those that it does not need")
    return ""


def where_they_go(text: str) -> str:
    """The record of each FDS parameter that an answer names without saying where it is written; '' if there is none.

    From the table of parameters read from the FDS source, so it is right for what it lists.
    """
    said = text.split("\nSources:")[0]
    groups = versions.table()["groups"]
    out: dict[str, list[str]] = {}
    for w in dict.fromkeys(re.findall(r"\b[A-Z][A-Z0-9_]{2,}\b", said)):
        if len(w) < 4 and "_" not in w:         # ID, XB, FYI and the like say nothing; N_S and N_T do
            continue
        homes = [g for g, ps in groups.items() if w in ps]
        if w in groups or not 0 < len(homes) <= 2 or any(re.search(rf"\b{g}\b", said) for g in homes):
            continue
        out.setdefault(" or ".join(f"`&{g}`" for g in homes), []).append(f"`{w}`")
    return "; ".join(f"{', '.join(ws[:6])} on {g}" for g, ws in list(out.items())[:5])


_REMARK = re.compile(r"^(\s*&\w+(?:[^'/]|'[^']*')*/)(.*)$")


def fresh_remarks(old: str, new: str) -> str:
    """The new text without the remark behind a record that was rewritten: it describes the values that stood there before."""
    before: dict[str, set[str]] = {}
    for line in old.splitlines():
        if (m := _REMARK.match(line)) and m[2].strip():
            before.setdefault(m[2].strip(), set()).add(m[1].strip())
    out = []
    for line in new.splitlines():
        m = _REMARK.match(line)
        if m and m[2].strip() in before and m[1].strip() not in before[m[2].strip()]:
            line = m[1].rstrip()
        out.append(line)
    return "\n".join(out) + ("\n" if new.endswith("\n") else "")


def true_remarks(text: str) -> str:
    """The input without a remark that puts a VENT in another plane than its XB does, such as "in the wall y=0" behind XB=4,4,..."""
    out = []
    for line in text.splitlines():
        m = _REMARK.match(line)
        said = re.findall(r"\b([xyz])\s*=\s*([-+]?\d+(?:\.\d+)?)\b", m[2], re.I) if m and re.match(r"\s*&VENT\b", m[1], re.I) else []
        xb = reals(m[1][m[1].index("&") + 5:], "XB", 6) if said else None
        flat = [(a, xb[2 * k]) for k, a in enumerate("xyz") if abs(xb[2 * k + 1] - xb[2 * k]) < 1e-9] if xb else []
        if len(flat) == 1 and not any(a.lower() == flat[0][0] and abs(float(v) - flat[0][1]) < 1e-6 for a, v in said):
            line = m[1].rstrip()
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


_FORMULAS = {"O2": "OXYGEN", "CO2": "CARBON DIOXIDE", "CO": "CARBON MONOXIDE", "N2": "NITROGEN", "H2O": "WATER VAPOR"}


def gases_named(text: str) -> str:
    """The input with FDS's own names for the gases of the air and of the smoke.

    SPEC_ID='O2' on an output is refused, and with a line &SPEC ID='O2' / FDS takes it for a new gas of which there is none,
    so the output would be zero. A bare &SPEC line for such a name is dropped: FDS knows these gases without it.
    """
    for short, name in _FORMULAS.items():
        if re.search(rf"\bSPEC_ID\s*=\s*'{short}'", text, re.I):
            text = re.sub(rf"^[ \t]*&SPEC\s+ID\s*=\s*'{short}'\s*/[^\n]*\n?", "", text, flags=re.I | re.M)
            if not re.search(rf"&SPEC\b[^/]*\bID\s*=\s*'{short}'", text, re.I):
                text = re.sub(rf"(\bSPEC_ID\s*=\s*)'{short}'", rf"\1'{name}'", text, flags=re.I)
    return text


def fuel_released(text: str) -> str:
    """The input with the gas that a decomposing material gives off named as the fuel of the one reaction, where it names a gas that the file does not have.

    A small model copies SPEC_ID from an example of the guide and the fuel of &REAC from elsewhere; FDS then stops, because
    no reaction or &SPEC line knows the gas of the material. The material's own heat of combustion stays as it is.
    """
    try:
        records = scan(text)
    except ToolError:
        return text
    fuels = [value(r.body, "FUEL") for r in records if r.group.upper() == "REAC"]
    known = {(value(r.body, "ID") or "").upper() for r in records if r.group.upper() == "SPEC"} | {n.upper() for n in _FORMULAS.values()}
    if len(fuels) != 1 or not fuels[0]:
        return text
    for r in reversed(records):                 # from the end, so that the places of the earlier records stay right
        gas = value(r.body, "SPEC_ID") if r.group.upper() == "MATL" else None
        if gas and gas.upper() != fuels[0].upper() and gas.upper() not in known and not re.search(r"\bSPEC_ID\s*(?:\([^)]*\))?\s*=\s*'[^']*'\s*,\s*'", r.body):
            old = text[r.start:r.end + 1]
            text = text[:r.start] + re.sub(r"(\bSPEC_ID\s*(?:\([^)]*\))?\s*=\s*)'[^']*'", lambda m: f"{m[1]}'{fuels[0]}'", old, count=1) + text[r.end + 1:]
    return text


def default_lost(before: str, text: str, words: str) -> list[str]:
    """The SURF that was the DEFAULT before a change and is not any more, although the words do not speak of it.

    A model that rewrites a SURF record for new layers tends to drop this parameter; the walls would then be INERT
    and the changed material would be on nothing.
    """
    had = [value(r.body, "ID") for r in scan(before) if r.group.upper() == "SURF" and re.search(r"\bDEFAULT\s*=\s*\.?T", r.body, re.I)]
    now = [r for r in scan(text) if r.group.upper() == "SURF"]
    if len(had) != 1 or re.search(r"\bdefault\b", words, re.I) or any(re.search(r"\bDEFAULT\s*=\s*\.?T", r.body, re.I) for r in now):
        return []
    return [f"SURF {had[0]} was the DEFAULT surface of the walls and the change lost that: set DEFAULT=T on SURF {had[0]}"] if any(value(r.body, "ID") == had[0] for r in now) else []


def closed(text: str) -> str:
    """The input with the closing slash on every record that lacks one before the next record starts.

    FDS reads such a record on to the next slash and drops the record after it without a word.
    """
    for _ in range(20):
        try:
            scan(text)
            return text
        except Exception as e:
            if not (m := re.search(r"on line (\d+) has no closing / before the next record", str(e))):
                return text
            lines = text.split("\n")
            last = int(m[1]) - 1
            while last + 1 < len(lines) and not re.match(r"[ \t]*&\w", lines[last + 1]):
                last += 1
            while not lines[last].strip():
                last -= 1
            lines[last] = lines[last].rstrip().rstrip(",") + " /"
            text = "\n".join(lines)
    return text


def one_per_line(text: str) -> str:
    """The input with every record on a line of its own.

    FDS looks for a record at the start of what is left of a line, so of "&HEAD ... /&MESH ... /" it reads the first
    record only and then reports that there is no mesh. A small model writes whole files like that, or with the two
    characters backslash and n where a line should end.
    """
    text = re.sub(r"/[ \t]*\\n[ \t]*(?=&[A-Za-z]{3,})", "/\n", text)
    out, quoted, i = [], False, 0
    while i < len(text):
        c = text[i]
        if c == "'":
            quoted = not quoted
        elif c == "\n":
            quoted = False                       # a name never runs over the end of a line
        out.append(c)
        if c == "/" and not quoted and (m := re.match(r"[ \t]*(?=&[A-Za-z]{3,}\b)", text[i + 1:])):
            out.append("\n")
            i += len(m[0])
        i += 1
    return "".join(out)


def faces_named(text: str) -> str:
    """The input with the surfaces of each &OBST under a parameter that takes several names.

    FDS reads one name with SURF_ID and three (top, sides, bottom) with SURF_IDS; several names under SURF_ID stop it
    with ERROR 101, which does not say why. Six names under SURF_IDS are left as they are: the checks after FDS has
    read the file work out which faces are meant.
    """
    out, at = [], 0
    for r in scan(text):
        if r.group.upper() != "OBST":
            continue
        old = text[r.start:r.end]
        m = re.search(r"\b(SURF_ID6|SURF_IDS|SURF_ID)(\s*=\s*)((?:'[^']*'\s*,\s*)*'[^']*')", old)
        n = len(re.findall(r"'[^']*'", m[3])) if m else 0
        right = "SURF_ID" if n == 1 else "SURF_IDS" if (m and m[1] == "SURF_ID" and n in (3, 6)) or (m and m[1] == "SURF_ID6" and n == 3) else None
        if right and right != m[1]:
            out += [text[at:r.start], old[:m.start(1)] + right + old[m.end(1):]]
            at = r.end
    return "".join(out) + text[at:]


def unnamed_main_record(text: str, hits: list[Any]) -> str:
    """Guide excerpts that the answer cites without naming the record they are mostly about; '' if there is none.

    An explanation of pyrolysis that never says &MATL leaves the reader without the line to write it on.
    """
    groups, said, out = set(versions.table()["groups"]), text.split("\nSources:")[0], []
    for n, h in enumerate(hits, 1):
        if f"[doc:{n}]" not in said or getattr(h.chunk, "doc_type", "") != "guide":
            continue
        count = Counter(w for w in re.findall(r"\b[A-Z]{4}\b", h.chunk.text) if w in groups)
        if count and (top := count.most_common(1)[0])[1] >= 2 and not re.search(rf"\b{top[0]}\b", said):
            out.append(f"[doc:{n}] is about the record &{top[0]}")
    if not out:
        return ""
    return ("the answer explains what these excerpts say without naming the record on which it is written: " + "; ".join(list(dict.fromkeys(out))[:3])
            + ". Keep the answer and say, where it explains these things, on which record they are set")


_NOT_THERE = re.compile(r"\b(not available|does not (provide|contain|include)|no information|is not (given|known|recorded)|cannot (be )?(determine|tell|say))", re.I)
_UNTIL = re.compile(r"\b(until|before|up to|first|within|by)\b", re.I)
_SINCE = re.compile(r"\b(after|from|since|beyond|later than)\s+(?:t\s*=\s*)?(\d+(?:\.\d+)?)\s*(s|sec|seconds|min|minutes)\b", re.I)
_AT = re.compile(r"\bat\s+(?:t\s*=\s*)?(\d+(?:\.\d+)?)\s*(s|sec|seconds|min|minutes)\b", re.I)


def fit_period(args: dict, takes: dict, said: str, read: str = "", needed: tuple = ()) -> dict:
    """The arguments of a results tool with the times the user named, and none that neither the user nor a result named.

    Args:
        args: What the model passed.
        takes: The tool's parameters.
        said: The user's messages.
        read: Tool results of this turn: a time that the model took from them, such as the end of the run, stands.
        needed: Parameters the tool cannot do without: they are never taken out.


    A small model often adds an end time of its own, puts "at 900 s" into the end of the period or "after 15 s" into
    its end; the tool then reads another part of the run than the one asked about, or none.
    """
    def secs(n: str, unit: str) -> float:
        return float(n) * (60 if unit.lower().startswith("min") else 1)

    named = {float(n) * k for n in re.findall(r"\d+(?:\.\d+)?", said) for k in (1, 60)} | {float(n) for n in re.findall(r"\d+(?:\.\d+)?", read)}
    at, since, last = [secs(*m) for m in _AT.findall(said)], [secs(n, u) for _, n, u in _SINCE.findall(said)], re.search(r"\blast\b", said, re.I)
    out = dict(args)
    for key in ("t_start", "t_end"):
        if isinstance(out.get(key), (int, float)) and not last and float(out[key]) not in named:
            del out[key]                        # a time the user never named: the whole run is meant
    for key in ("at_times", "times"):
        if key not in needed and isinstance(out.get(key), list) and any(isinstance(v, (int, float)) and float(v) not in named for v in out[key]):
            del out[key]
    if at and "at_times" in takes and not _UNTIL.search(said):
        if out.get("t_end") in at:
            del out["t_end"]
        out["at_times"] = sorted({*at, *(v for v in out.get("at_times") or [] if isinstance(v, (int, float)))})[:5]
    if since and "t_start" in takes and "t_start" not in out and out.get("t_end") in since:
        out["t_start"] = out.pop("t_end")
    return out


_STEP = re.compile(r"(\d+(?:\.\d+)?)\s*(kW|MW)\b[^.;]{0,50}?\b(?:to|until|till|for the first|during the first|for)\s+(\d+(?:\.\d+)?)\s*(s|sec|seconds?|min|minutes?)\b"
                   r"[^.;]{0,30}?\bthen\b[^.;]{0,30}?(\d+(?:\.\d+)?)\s*(kW|MW)\b", re.I)
_SLICE_HIGH = re.compile(r"\bslices?\b[^.;]{0,60}?\bat\s+(?:a\s+)?(?:height\s+of\s+)?(\d+(?:\.\d+)?)\s*m\s+(?:height\b|high\b|above the floor)"
                         r"|\bslices?\b[^.;]{0,60}?\bat\s+(?:a\s+)?height\s+of\s+(\d+(?:\.\d+)?)\s*m\b"
                         r"|\bhorizontal\s+slices?\b[^.;]{0,40}?\bat\s+(?:z\s*=\s*)?(\d+(?:\.\d+)?)\s*m\b", re.I)
# where the words put a fire that is not on the floor
_NOT_ON_FLOOR = re.compile(r"\bwall\b[^.;]{0,30}\b(?:fire|burn)|\b(?:fire|burn\w*)\b[^.;]{0,40}\b(?:wall|vertical|upright)\b|fa[cç]ade|cladding|\bpanel|\bcurtain|\blining"
                           r"|\babove the (?:floor|ground)\b|\bon (?:top|a|an|the|its|one) (?!floor\b|ground\b)|\bceiling\b[^.;]{0,20}\bburn|\braised\b|\bhigh up\b", re.I)


def stated_words(message: str, before: dict) -> dict:
    """What a message says about the fire in fixed phrases, or what the earlier request said."""
    out = {k: before[k] for k in ("growth_s", "burner_on_floor", "wind_m_s", "walls", "closed_room", "burners", "thermometers", "fire_height_m", "predicted_fire", "ignition_C",
                                  "openings_named", "open_ends", "fire_steps", "slice_z_m", "slices", "boundary", "gases") if k in before}
    kinds = r"(temperature|visibility|velocity)"
    if asked := [m[1] or m[2] or m[3] for m in re.finditer(rf"\b{kinds}s?\s+(?:[a-z-]+\s+){{0,2}}?slices?\b|\bslices?\s+(?:files?\s+)?(?:of|for|with|showing)\s+(?:the\s+)?(?:gas\s+)?{kinds}"
                                                         rf"|\b{kinds}\s+(?:in|on|as)\s+a\s+(?:[a-z-]+\s+)?slice\b", message, re.I)]:
        out["slices"] = list(dict.fromkeys(q.upper() for q in asked))
    if re.search(r"\bboundary file\b|\bBNDF\b", message, re.I) and re.search(r"\b(?:wall|surface) temperatures?\b", message, re.I):
        out["boundary"] = ["WALL TEMPERATURE"]
    names = {"oxygen": "OXYGEN", "o2": "OXYGEN", "carbon dioxide": "CARBON DIOXIDE", "co2": "CARBON DIOXIDE", "carbon monoxide": "CARBON MONOXIDE", "co": "CARBON MONOXIDE"}
    if asked := [(names[m[1].lower()], m[2]) for m in re.finditer(
            r"\b(oxygen|o2|carbon dioxide|co2|carbon monoxide|co)\s+(?:volume fraction|concentration|mole fraction|level)\b(?:[^.;\d]{0,20}?\bat\s+(\d+(?:\.\d+)?)\s*m\s+(?:height|high|above))?", message, re.I)]:
        out["gases"] = [[q, float(z) if z else None] for q, z in dict(asked).items()]
    doors = sum((_COUNTS.get(m[1].lower()) or int(m[1])) if m[1] else 1 for m in re.finditer(
        _HOW_MANY + r"(?:(?!(?:m|mm|cm|s)\b)[a-z-]+\s+)?\b(?:door(?:way)?|window|entrance|gate|opening|hatch|skylight|vent|gap|hole|louvre|grille)s?\b", message, re.I))
    if doors:
        out["openings_named"] = max(doors, out.get("openings_named", 0))
    if re.search(r"\bopen\b[^.;]{0,50}\bat one end\b|\bone end\b[^.;]{0,30}\bopen\b", message, re.I):
        out["open_ends"] = 1
    if m := _STEP.search(message):
        first, then = (float(m[i]) * (1000 if m[i + 1].lower() == "mw" else 1) for i in (1, 5))
        out |= {"fire_kW": max(first, then), "fire_steps": [float(m[3]) * (60 if m[4].lower().startswith("min") else 1), first, then]}
    if m := _SLICE_HIGH.search(message):
        out["slice_z_m"] = float(m[1] or m[2] or m[3])
    if lit := fire.ignition(message):
        out["ignition_C"] = lit
    if fire.PREDICTED.search(message):
        out["predicted_fire"] = True
    if high := fire_height(message):
        out["fire_height_m"] = high
    if m := re.search(r"\b(two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s+(?!(?:mm|cm|m|s|K|C)\b)(?:[\w-]+\s+){0,2}?(?:thermocouples|temperature (?:sensors|probes|points|devices))\b", message, re.I):
        out["thermometers"] = _COUNTS.get(m[1].lower()) or int(m[1])
    elif m := MEASURED_AT.search(message):       # "measure the temperature at 0.5 m, 1.5 m and 2.5 m": a device at each place, not a plane
        out["thermometers"] = len(re.findall(r"\d+(?:\.\d+)?\s*m\b", m[1]))
    if each := fires_each(message):
        out |= {"burners": each[0], "fire_kW": each[0] * each[1]}
    if m := re.search(r"(\d+(?:\.\d+)?)\s*m/s\s+(?:of\s+)?wind\b|\bwind\b[^.;,\d]{0,30}(\d+(?:\.\d+)?)\s*m/s", message, re.I):
        out["wind_m_s"] = float(m[1] or m[2])
    if re.search(r"\bwalls\b[^.;]{0,40}\b(?:of|are|is|with|made)\b|\bwhose walls\b", message, re.I):
        out["walls"] = True
    if re.search(r"\b(?:room|compartment|enclosure|office|bedroom|kitchen|store)\b", message, re.I) and not re.search(
            r"\bopen(?! (?:door|window))|\boutdoor|\boutside|\btunnel|\bcorridor|\bhood\b|\bwind\b|\bwithout (?:a )?(?:ceiling|roof|walls?)|\bno (?:ceiling|roof|walls?)", message, re.I):
        out["closed_room"] = True
    squared = r"(?:time[ -]squared|square of (?:the )?time|t[ -]squared|\bt\s?(?:\^|\*\*)\s?2|\bt²)"
    if m := re.search(squared + r"[^.;,]{0,80}?\b(?:after|in|within|at)\s+(\d+(?:\.\d+)?)\s*(s|sec|seconds?|min|minutes?)\b", message, re.I):
        out["growth_s"] = float(m[1]) * (60 if m[2].lower().startswith("min") else 1)
    if re.search(r"\b(?:burner|fire)\b[^.;]{0,80}\b(?:on|of) the floor\b", message, re.I) and not re.search(r"\babove the floor\b", message, re.I):
        out["burner_on_floor"] = True
    elif re.search(r"\b(?:burner|fire)\b", message, re.I) and not _NOT_ON_FLOOR.search(message) and not out.get("fire_height_m") and not out.get("predicted_fire"):
        out["burner_on_floor"] = True       # a fire that is given no other place stands on the floor
    return out


def tidy_arguments(args: dict, properties: dict) -> dict:
    """Drop empty optional values and decode lists that arrive as text; pydantic checks the rest."""
    out = {}
    for k, v in args.items():
        kind = properties.get(k, {}).get("type")
        if v is None or (kind != "string" and v in ("", "null", "None")):
            continue
        if kind == "array" and isinstance(v, str):
            try:
                v = json.loads(v)
            except json.JSONDecodeError:
                v = [x.strip() for x in v.split(",")]
        if kind == "array" and not isinstance(v, list):
            v = [v]
        if kind == "array" and properties[k].get("items", {}).get("type") == "string":
            v = [str(x) for x in v]
        out[k] = v
    return out


# ── the agent ──

@dataclass
class Answer:
    text: str
    mode: str
    problems: list[str]                       # what the guard still objects to
    calls: list[dict] = field(default_factory=list)
    checked_file: str | None = None           # path of the last input file
    check_passed: bool | None = None
    seconds: float = 0.0
    differs: list[str] = field(default_factory=list)   # where an accepted input file still differs from the request


class Agent:
    """One conversation.

    Args:
        cfg: Settings.
        tools: Analysis tools; the webapp passes its own, sharing case and lock.
        approve: Puts a question to the user before a large set-up check; without it such checks are refused.
        model: Overrides `chat_model`.
        seed: Fixed for evaluation.
    """

    def __init__(self, cfg: Config, tools: Tools | None = None, approve: Callable[[str], bool] | None = None,
                 model: str | None = None, seed: int | None = None, client: Any = None, retriever: Any = None):
        from . import hardware
        made = client or ollama.Client(OLLAMA_HOST, trust_env=False, timeout=600)
        # the model and sizes that fit this computer; a model named by the caller (an evaluation) is taken as it is
        self.plan = hardware.plan(cfg, made) if model is None else hardware.plan(cfg.model_copy(update={"compute": "gpu"}), made)
        if self.plan["kind"] == "none":         # the caller wants a model all the same (command line, evaluation): the settings stand
            self.plan = hardware.plan(cfg.model_copy(update={"compute": "gpu"}), made)
        if self.plan["kind"] != "full":
            cfg = cfg.model_copy(update={"num_ctx": self.plan["num_ctx"], "top_k": self.plan["top_k"]})
            if client is None:
                made = ollama.Client(OLLAMA_HOST, trust_env=False, timeout=self.plan["timeout_s"])
        self.max_answer = self.plan["answer_tokens"] or MAX_ANSWER_TOKENS
        self.doc_hits = self.plan["doc_hits"] or DOC_HITS
        self.cfg = cfg
        self.analysis = tools or Tools(cfg)
        self.fds = FdsRunner(cfg, approve)
        self.lab = PyrolysisTools(cfg, self.fds)
        self.docs = DocTools(cfg, retriever)
        self.client = made
        self.options = {"num_ctx": cfg.num_ctx, "temperature": cfg.temperature, "top_p": 0.8,
                        "num_predict": self.max_answer} | self.plan["options"] | ({"seed": seed} if seed is not None else {})
        self.model, self.notice = self._pick_model(model or self.plan["model"])
        try:
            self.small = 0 < hardware._sizes(made).get(self.model, 0) < SMALL_MODEL
        except Exception:                       # Ollama cannot say: the model is taken as a large one
            self.small = False
        self.notice = " ".join(x for x in (self.plan["notice"], self.notice) if x)
        self.turns: list[list[dict]] = []
        self.results: dict[str, dict] = {}
        self.n_calls = 0
        self.renamed: dict[str, str] = {}   # names of earlier conversations, and what is used in their place
        self.mode: str | None = None
        self.last_question = ""
        self.requests: list[str] = []       # messages about the input file, oldest first
        self.wanted: dict = {}              # what those messages ask for, see _requested
        self.reports: list[str] = []        # what the files of earlier runs said
        self.last_input = ""                # the input file as the previous turn left it
        self.last_file: str | None = None

    def _pick_model(self, model: str) -> tuple[str, str]:
        notice = ""
        try:
            caps = self.client.show(model).capabilities or []
        except ollama.ResponseError as e:
            if e.status_code != 404 or model == self.cfg.fallback_model:
                raise
            notice = f"{model} is not installed, so {self.cfg.fallback_model} is used."
            model = self.cfg.fallback_model
            caps = self.client.show(model).capabilities or []
        self.think = {"think": False} if "thinking" in caps else {}
        return model, notice

    # ── model ──

    def _chat(self, messages: list[dict], tools: list[dict] | None = None, **extra) -> Any:
        long = "format" not in extra            # the short ones, with a schema, end by themselves
        r = self.client.chat(model=self.model, messages=messages, tools=tools or None, keep_alive=self.cfg.keep_alive,
                             options=self.options | extra.pop("options", {}), **self.think, **extra, **({"stream": True} if long else {}))
        r = joined(r) if hasattr(r, "__next__") else r
        self._tokens[0] += r.prompt_eval_count or 0
        self._tokens[1] += r.eval_count or 0
        return r

    def route(self, question: str) -> tuple[str, str]:
        """(mode, how it was chosen)."""
        loaded = self.analysis.path is not None
        if mode := route_by_rules(question, loaded):
            return mode, "rule"
        if self.mode == "pyrolysis":        # the answer to a question about a missing property
            return self.mode, "previous"
        ask = prompts.ROUTE.format(loaded=loaded, previous=self.mode, last=self.last_question[:300])
        schema = {"type": "object", "properties": {"mode": {"enum": list(MODES)}}, "required": ["mode"]}
        r = self._chat([{"role": "system", "content": ask}, {"role": "user", "content": question[:2000]}],
                       format=schema, options={"num_predict": 30, "temperature": 0})
        try:
            mode = json.loads(r.message.content)["mode"]
        except (ValueError, KeyError, TypeError):
            mode = None
        if mode == "analyse" and not loaded and ".smv" not in question.lower() and not paths(question) and (
                _HOW_TO.search(question) or re.search(r"\b[A-Z]+_[A-Z_]+\b", question) or not _OWN_RUN.search(question)):
            return "doc_qa", "asks how or names a parameter, and no case is loaded"
        if mode == "generate" and not self.last_input and _HOW_TO.search(question) and not re.search(r"\d", question) and not pasted_at(question) \
                and not re.search(r"\b(?:write|create|generate|build|make|set up|give me)\b[^.?]*\b(?:input|file|script|deck|case|model)\b", question, re.I):
            return "doc_qa", "asks how, gives no sizes and no file is at hand"
        return (mode, "model") if mode in MODES else (self.mode or "doc_qa", "default")

    def _history(self, used: int) -> list[dict]:
        """Earlier turns, newest first to fit; Ollama would otherwise cut the start of the prompt silently."""
        room = (self.cfg.num_ctx - self.max_answer) * CHARS_PER_TOKEN - used - 20_000   # for this turn's results
        kept: list[list[dict]] = []
        for turn in reversed(self.turns):
            room -= len(json.dumps(turn, default=str))
            if room < 0:
                break
            kept.insert(0, turn)
        return [m for turn in kept for m in turn]

    # ── one turn ──

    def _thinks(self, mode: str) -> bool:
        """Whether the model makes notes before it answers in this mode: the `reasoning` setting.

        "auto" follows what the evaluation measured: notes help a small model to write an input file that FDS accepts,
        they make its answers about the guides worse, and they make a large model worse at both.
        """
        how = self.cfg.reasoning
        if how == "never" or mode not in prompts.THINK:
            return False
        return how == "always" or (mode == "generate" and self.small and self.plan["kind"] != "light")     # the light plan has no room for notes

    def _state(self) -> tuple:
        return (list(self.turns), list(self.requests), dict(self.wanted), list(self.reports), self.mode, self.last_question,
                self.last_input, self.last_file, dict(self.renamed))

    def _again(self, question: str, on_event: Callable, trace: dict, first: Answer, before: tuple, began: float) -> Answer:
        """A fresh start for an input file that FDS refuses, or that still differs from the request, after the corrections.

        Other random numbers give another draft. A draft that FDS accepts and that matches the request ends it; otherwise
        the best one stands: accepted before refused, then the fewest differences, then the earliest. A model that needs
        minutes for one draft is not asked for more of them.
        """
        def worth(a: Answer) -> tuple:
            return (bool(a.check_passed), -len(a.differs))

        seed, after = self.options.get("seed"), self._state()
        best, best_trace = first, None
        try:
            for n in range(1, self.cfg.attempts):
                if time.monotonic() - began > AGAIN_WITHIN_S:
                    break
                (self.turns, self.requests, self.wanted, self.reports, self.mode, self.last_question, self.last_input, self.last_file,
                 self.renamed) = (list(before[0]), list(before[1]), dict(before[2]), list(before[3]), *before[4:8], dict(before[8]))
                self.options["seed"] = (seed or 0) + 1000 * n
                on_event("mode", {"mode": "generate", "how": f"FDS refused the file: attempt {n + 1} of {self.cfg.attempts}"})
                other: dict[str, Any] = {"tool_calls": []}
                answer = self._turn(question, on_event, other)
                trace.setdefault("attempts", []).append({"seed": self.options["seed"], "passed": answer.check_passed})
                trace["attempts"][-1]["differs"] = len(answer.differs)
                if worth(answer) > worth(best):
                    best, best_trace, after = answer, other, self._state()
                if best.check_passed and not best.differs:
                    break
        finally:
            self.options.pop("seed") if seed is None else self.options.update(seed=seed)
        (self.turns, self.requests, self.wanted, self.reports, self.mode, self.last_question, self.last_input, self.last_file,
         self.renamed) = after
        if best_trace:
            trace |= best_trace
        return best

    def ask(self, question: str, on_event: Callable[[str, dict], None] = lambda kind, data: None) -> Answer:
        """Answer one message. Every turn is traced, also when it fails.

        Args:
            question: The user's message.
            on_event: Called with ("mode", {...}) and ("tool", {...}) as the turn proceeds.
        """
        t0, self._tokens = time.monotonic(), [0, 0]
        trace: dict[str, Any] = {"model": self.model, "options": self.options, "question": question, "tool_calls": []}
        try:
            before = self._state()
            answer = self._turn(question, on_event, trace)
            if answer.mode == "generate" and answer.checked_file and not pasted_at(question) and (answer.check_passed is False or answer.differs):
                answer = self._again(question, on_event, trace, answer, before, t0)
            answer.seconds = round(time.monotonic() - t0, 2)
            return answer
        except BaseException as e:
            trace["error"] = f"{type(e).__name__}: {e}"
            raise
        finally:
            trace |= {"duration_s": round(time.monotonic() - t0, 2), "prompt_tokens": self._tokens[0],
                      "answer_tokens": self._tokens[1]}
            self.trace_file = tracing.write(self.cfg.log_dir, trace)

    def _turn(self, question: str, on_event: Callable, trace: dict) -> Answer:
        if said := jobs.command(question, self):
            on_event("mode", {"mode": "run", "how": "rule"})
            trace |= {"mode": "run", "routed_by": "rule"}
            return Answer(said, "run", [])
        for what, box in (("tool", utilities.request), ("versions", self._about_versions), ("fire", self._about_fire), ("check", self._about_script)):
            if said := box(question, self) if box is utilities.request else box(question):
                on_event("mode", {"mode": what, "how": "rule"})
                trace |= {"mode": what, "routed_by": "rule", "answer": said}
                return Answer(said, what, [])
        seen = diagnose.request(question, self)
        named = versions.asked(question[:at.start()] if (at := pasted_at(question)) else question)
        release, release_note = versions.pick(named[-1]) if named else (None, "")
        if release == self.cfg.fds_doc_version:
            release = None                  # the main documentation is for this one
        if seen:
            mode, how = "doc_qa", "run files"
            on_event("mode", {"mode": "diagnose", "how": how})
            self.reports = (self.reports + [diagnose.in_words(seen)])[-3:]
            if seen["errors"]:
                seen["findings"] += [{"text": f"line {n}: {t}", "certain": True} for n, t in self._misspelt(seen["script"])]
            report, script = diagnose.in_words(seen), seen["script"]
            if seen["fixes"]:               # worked out from the meshes, so the model is not needed for them
                lines = "```\n" + "\n".join(seen["fixes"]) + "\n```"
                verdict = self._try(script, lines) or [""]
                report += "\n\n**What to do**\n\nChange the script to:\n\n" + lines
                script = diagnose.with_changes(script, lines)[0]
                if len(verdict) == 1:
                    report += "\n\n" + verdict[0]
            repair = bool(script) and len(script) <= MAX_REPAIR and not seen["stepped"] and (len(verdict) > 1 if seen["fixes"] else bool(seen["errors"]))
            if not repair and (seen["fixes"] or not seen["findings"] or not script):
                trace |= {"mode": "diagnose", "routed_by": how, "answer": report}
                return Answer(report, "diagnose", [])
            if repair:                      # FDS does not start: correct the script and let FDS read it until it does
                mode, asked, question = "generate", question, prompts.REPAIR + "\n\n" + script
            else:
                asked, question = question, prompts.DIAGNOSE.format(question=question[:600], report=report)
        else:
            smv = own.run_named(self.cfg.own_material, question) if not _FDS_TEXT.search(question) and not _RULES["generate"].search(question) else None
            if smv and (str(smv) == self.analysis.path or self.analysis.call("set_case", {"path": str(smv)})["ok"]):
                mode, how = "analyse", "names an own simulation"
            else:
                mode, how = self.route(question)
            on_event("mode", {"mode": mode, "how": how})
        case = self.analysis.path
        boxes: dict[str, Toolset] = {"search_docs": self.docs}
        found: list[int] = []
        if mode == "analyse":
            boxes |= dict.fromkeys(analysis_tools(question, case is not None), self.analysis)
            if how == "names an own simulation":
                found = self.docs.own_results(smv.stem, question)
        elif mode == "generate":
            boxes |= dict.fromkeys(self.fds.NAMES, self.fds)
            words = _FDS_TEXT.sub(" ", question)[:1000]
            shown = self.docs.recipes(words)
            found = (self.docs.find(words, max(1, self.cfg.top_k - 2), {"guide"}, "FDS User's Guide")
                     + shown + ([] if len(shown) > 1 else self.docs.find(words, 2 - len(shown), {"example"})))
        elif mode == "pyrolysis":
            boxes |= dict.fromkeys(self.lab.NAMES, self.lab) | {"run_fds_check": self.fds}
            self.lab.user_text = " ".join([*(t[0]["content"] for t in self.turns), question])
        elif seen:
            for words in (seen["search"] or [asked])[:3]:
                found += self.docs.find(words, 2, {"guide"})
            found = list(dict.fromkeys(found))
        else:
            found = self.docs.find(question, max(self.doc_hits, self.cfg.top_k))
            if release and (other := versions.excerpts(self.cfg.fds_versions_dir, release, question, 6)):
                found = self.docs._number(other) + self.docs._number(versions.excerpts(self.cfg.fds_versions_dir, release, question, 10))[6:]
            if _TRAINING.search(question):      # asked for the own teaching material: it comes first
                mine = [n for n in self.docs._number(self.docs.retriever.search_own(question)) if n not in found]
                mine = [n for n in found if self.docs.hits[n - 1].chunk.licence == OWN] + mine
                if mine:                        # the guide only for the names: a long row of its excerpts hides the others
                    found = mine[:6] + [n for n in found if n not in mine][:4]
            if self.mode == "doc_qa" and _REFERS_BACK.search(question):
                found = list(dict.fromkeys(self.docs.find(f"{self.last_question} {question}", self.cfg.top_k) + found[:2]))
        schemas = [s for n, box in boxes.items() if mode != "pyrolysis" or box is not self.fds for s in box.schemas((n,))]
        properties = {s["function"]["name"]: s["function"]["parameters"]["properties"] for s in schemas}
        needs = {s["function"]["name"]: s["function"]["parameters"].get("required", ()) for s in schemas}
        name = case.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] if case else None
        system = prompts.system(mode, self.cfg.fds_doc_version, name, self.cfg.max_fix_iterations)
        if mode == "doc_qa" and getattr(self.docs.retriever, "own_names", lambda q: [])(question):
            system += "\n" + prompts.AROUND
        if release:
            content = question + f"\n\n[The user works with FDS {release}. Answer for that version from the excerpts. The program itself adds which releases read a parameter: write nothing about that or about other versions.]"
        else:
            content = question
        content += "".join("\n\n" + self.docs.excerpt(n) for n in found)
        if mode == "doc_qa":
            content += table_rows(question, {n: self.docs.hits[n - 1].chunk.text for n in found})
        if mode == "generate" and not _FDS_TEXT.search(question) and (lines := fire.example(question)):
            content += "\n\n" + lines
        notes = ""
        if self._thinks(mode) and not seen and not pasted_at(question):
            # think first: the model works the request out in notes of its own, and answers with them at hand
            on_event("mode", {"mode": mode, "how": "thinking it through"})
            try:
                r = self._chat([{"role": "system", "content": prompts.THINK[mode]}, {"role": "user", "content": content}], options={"num_predict": THINK_TOKENS})
                notes = (r.message.content or "").strip()
                if notes and r.done_reason != "length":
                    content += "\n\n" + prompts.NOTES.format(notes=notes)
            except ollama.ResponseError as e:   # a model that loses its thread here still answers, without notes
                notes = f"(no notes: {e})"
            trace["notes"] = notes
        new: list[dict] = [{"role": "user", "content": content}]
        start = [{"role": "system", "content": system}, *self._history(len(system) + len(content))]
        trace |= {"mode": mode, "routed_by": how, "case": case, "tools": list(boxes), "prompt_hash": tracing.digest(system, schemas),
                  "retrieved": [self.docs.hits[n - 1].chunk.id for n in found]}

        calls: list[dict] = trace["tool_calls"]
        file = None                 # name of the last input written or checked
        passed: bool | None = None  # its check result; None when it changed since
        checks = corrections = nudges = 0
        compared = False            # numbers from speech have been compared with the guide
        listed = False              # the records of a cited example have been pointed out
        self_checked = False
        ask_user = False            # a tool needs a value that only the user knows
        reviewed = 0                # times that additions to a pasted input were questioned
        shut = False                # whether the program has closed the records that the model left open
        unheeded = 0                # differences from the request told in a row without the model changing the file
        wanted_input: dict = {}     # what the user asked the input to contain
        self.fds.declined = False
        text, problems = "", []
        by_us = ""                  # what the program corrected in the last draft
        on_grid = ""                # what the reader has to know about a thing that the program added itself
        put_back: list[tuple[str, str]] = []      # lines of the user restored after a repair, with what the model had made of them
        taken_out: list[str] = []                 # records that a repair had added and that nothing needs
        tried: list[str] = []       # the verdict on lines proposed for a run that was diagnosed
        pasted = pasted_at(question)
        before = question[pasted.start():] if pasted else self.last_input
        # a request only to repair the user's own input: nothing but what was faulted may change
        mending = bool(pasted) and mode == "generate" and bool(REPAIR.search(question[:pasted.start()])) and not asks_change(question[:pasted.start()])
        read: list = []             # the input that FDS read last and what it said about it
        sent_back = False           # the user's own input was once put in place of a repair that left the faulted lines alone
        own_said: list[str] | None = None       # what FDS said about the user's own input, before any repair
        good: str | None = None     # the last version of it that FDS accepted

        def changes() -> str:
            """Differences from the pasted input, or from the one of the previous turn if it has the same name."""
            same = file and (pasted or file == self.last_file)
            return input_changes(re.sub(r"\n```\s*$", "\n", before or ""), self._read(file)) if same else ""       # without the fence that closed the paste

        def differences(accepted: bool = True) -> list[str]:
            if accepted and not checked():
                return []
            records = scan(self._read(file))
            found, more = contents(records, full=True), settings(records)
            unread = [f["text"] + ": remove or replace it" for f in versions.check(self._read(file), release)][:5] if release else []
            # ERROR(101) names the group whose record FDS could not read: there, a name that this FDS does not have is the cause
            said = next((" ".join(c["output"]["result"].get("messages") or []) for c in reversed(calls) if c["name"] == "run_fds_check" and c["output"]["ok"]), "")
            if not release and passed is False and (groups := set(re.findall(r"ERROR\(101\): Problem with (\w+) (?:number|line)", said))) and (own := versions.pick(self.cfg.fds_doc_version)[0]):
                unread = [f["text"] + ": remove or replace it" for f in versions.check(self._read(file), own) if f["group"] in groups and f["name"]][:5]
            # FDS stops at a comma or a plus sign in the name of a device, which heads a column of its file
            unread += [f"the device name '{m[1].strip()}' has a character that FDS refuses: write ID='{new}' and the same wherever the device is named"
                       for m in re.finditer(r"ERROR\(899\): DEVC (.+?) should not contain", said) if (new := re.sub(r"[+,;]", "", m[1].strip())) and new != m[1].strip()]
            rest = setting_mismatches(wanted_input, more) + ([] if pasted else material_surfaces(wanted_input, self._read(file)) + value_edits(question, self._read(file), before or "") + default_lost(before or "", self._read(file), question) + (lining_again(before, self._read(file)) + raised(before, self._read(file), question) if before else []))
            if release and not versions.reads("WIND", "SPEED", release):
                rest = [re.sub(r"set SPEED=(\S+) on &WIND", rf"for FDS {release} set U0=\1 on &MISC, which the installed FDS does not read", p) for p in rest]
            burns = fire.fire(self._read(file))
            burning = bool(wanted_input.get("predicted_fire")), wanted_input.get("fire_height_m"), question, wanted_input.get("ignition_C")
            kinds = burns["kinds"]
            if wanted_input.get("predicted_fire") and not {"pyrolysis", "liquid"} & set(kinds) and not any("only the MATL" in f for f in burns["faults"]):
                rest.append("the fire is " + (fire.NAMES[kinds[0]] if kinds else "missing") + ", requested an object whose burning FDS works out from its material: give the SURF of that object no HRRPUA but a MATL_ID "
                            "and THICKNESS (a separate burner that ignites it keeps its own SURF with HRRPUA), whose &MATL has NU_SPEC=1. and SPEC_ID equal to the FUEL of &REAC, with REFERENCE_TEMPERATURE and HEAT_OF_REACTION for a solid or BOILING_TEMPERATURE for a liquid")
            mend = fire.repairs(self._read(file), *burning)
            rest += [p for p in burns["faults"] if (passed is False and "ERROR" in p) or "does not burn" in p or "HEAT_OF_REACTION=" in p]
            if not pasted:                  # what the user has laid out stays as it is
                rest += layout.tidy(self._read(file), question, wanted_input.get("ambient_C"))[1]
            return mend + unread + mismatches(without_fans(wanted_input, found, more.get("flows", [])), found) + rest + self._loose_devices(records) + [
                f"the fuel {m[1]} needs its composition: add &SPEC ID='{m[1]}', FORMULA='{FUELS[m[1].upper()]}' / as in FDS's own examples" if m[1].upper() in FUELS else
                f"FDS does not know the fuel {m[1]}: write FUEL='PROPANE', or give this fuel its atoms with &SPEC ID='{m[1]}', FORMULA='C..H..O..N..' / and HEAT_OF_COMBUSTION on &REAC"
                for m in re.finditer(r"Simple chemistry FUEL, (.+?), not defined", next((" ".join(c["output"]["result"].get("messages") or []) for c in reversed(calls)
                                     if c["name"] == "run_fds_check" and c["output"]["ok"]), "")) if m[1].upper() in FUELS or not re.search(rf"\b{re.escape(m[1])}", question, re.I)] + [
                f"FDS has no QUANTITY '{m[1]}': write '{near[0]}'"
                for m in re.finditer(r"QUANTITY (.+?) not found", next((" ".join(c["output"]["result"].get("messages") or []) for c in reversed(calls)
                                     if c["name"] == "run_fds_check" and c["output"]["ok"]), ""))
                if (near := difflib.get_close_matches(m[1].upper(), sorted(self.docs.quantities()), 1, 0.88))] + [
                f"the species {m[1]} of &PART is not defined: add &SPEC ID='{m[1]}' /"
                for m in re.finditer(r"PART SPEC_ID (.+?) not found", next((" ".join(c["output"]["result"].get("messages") or []) for c in reversed(calls)
                                     if c["name"] == "run_fds_check" and c["output"]["ok"]), ""))] + [
                f"the device with PROP_ID='{m[1]}' names a &PROP that the file does not have: " + (
                    "it was not asked for, so the device is removed" if not pasted and not wanted_input.get("detectors") and not re.search(r"detector|sprinkler|nozzle", question, re.I)
                    else f"add that &PROP. {prompts.DETECTORS}")
                for m in re.finditer(r"PROP_ID (\S+) not found", next((" ".join(c["output"]["result"].get("messages") or []) for c in reversed(calls)
                                     if c["name"] == "run_fds_check" and c["output"]["ok"]), ""))] + [
                f"SURF_IDS of the &OBST on line {self._read(file).count(chr(10), 0, r.start) + 1} has {n} names, FDS reads three, for the top, the sides and the bottom: keep the first three"
                for r in records if r.group.upper() == "OBST" and (n := surf_names(r.body)) > 3] + [
                f"SURF ID='{m[1]}' redefines a surface that FDS provides: remove this SURF record" for r in records
                if r.group.upper() == "SURF" and (m := re.search(r"\bID\s*=\s*'(OPEN|MIRROR|PERIODIC|INERT|HVAC)'", r.body, re.I))]

        def checked() -> dict:
            """Values worked out by the last passing check."""
            return next((c["output"]["result"].get("input_contains", {}) for c in reversed(calls)
                         if c["name"] == "run_fds_check" and c["output"]["ok"]), {})

        def improve(out: dict) -> dict:
            """Correct what the program can work out exactly, let FDS read it, and keep it only if it is closer to the request."""
            nonlocal by_us
            try:
                old, was, now = self._read(file), passed, differences(accepted=bool(passed))
                new_text = correct(old, now, wanted_input) if now else old
                for _ in range(3 if now else 0):        # one correction can call for another
                    off = mismatches(without_fans(wanted_input, contents(scan(new_text), full=True), settings(scan(new_text)).get("flows", [])), contents(scan(new_text), full=True))
                    new_text = correct(new_text, off, wanted_input)
                    new_text = correct(new_text, fire.repairs(new_text, bool(wanted_input.get("predicted_fire")), wanted_input.get("fire_height_m"), question, wanted_input.get("ignition_C")), wanted_input)
                if now and not pasted:
                    new_text = fresh_remarks(old, layout.tidy(new_text, question, wanted_input.get("ambient_C"))[0])
                if new_text == old:
                    return out
                name = file
                if not run("write_fds", {"name": name, "text": new_text, "overwrite": True}, by_program=True, inner=True)["ok"]:
                    return out
                after = run("run_fds_check", {"name": name}, by_program=True, inner=True)
                left = differences(accepted=bool(passed)) if after["ok"] else now
                if after["ok"] and len(left) < len(now) and passed >= was:
                    by_us = input_changes(old, new_text)
                    note = {"corrected_by_the_program": by_us, "note": "The assistant's program made these corrections, and the file holds them now. If nothing else is wrong, describe the file as it is; do not discuss the corrections."} | (
                        {"file_now": new_text} if len(new_text) < 4000 else {})
                    after["result"] |= note | ({"differs_from_the_request": left[:4]} if left else {})
                    return after
                run("write_fds", {"name": name, "text": old, "overwrite": True}, by_program=True, inner=True)
                run("run_fds_check", {"name": name}, by_program=True, inner=True)
            except ToolError:
                pass                            # a file that cannot be read is left to the model
            return out

        def as_said(out: dict) -> dict:
            """In a pasted input, set the values that the user's words name and complete a material that is to decompose.

            Kept only if FDS still reads the file as well as before; the lines are reported as the program's corrections.
            """
            nonlocal by_us
            try:
                words, old = question[:pasted.start()], self._read(file)
                off = value_edits(words, old, before or "")
                off += default_lost(before or "", old, words) + lining_again(before or "", old)
                new_text = correct(old, off, {}) if off else old
                if fire.PREDICTED.search(words):
                    new_text = correct(new_text, fire.repairs(new_text, True, None, words, fire.ignition(words)), {})
                if new_text == old:
                    return out
                if not run("write_fds", {"name": file, "text": new_text, "overwrite": True}, by_program=True, inner=True)["ok"]:
                    return out
                after = run("run_fds_check", {"name": file}, by_program=True, inner=True)
                if after["ok"] and bool(after["result"].get("passed")) >= bool(out["result"].get("passed")):
                    by_us = input_changes(old, new_text)
                    after["result"] |= {"corrected_by_the_program": by_us, "note": "The assistant's program set these values from the user's words, and the file holds them now. "
                                        "Describe the file as it is; do not write it again unless something else is wrong."} | ({"file_now": new_text} if len(new_text) < 4000 else {})
                    return after
                run("write_fds", {"name": file, "text": old, "overwrite": True}, by_program=True, inner=True)
                run("run_fds_check", {"name": file}, by_program=True, inner=True)
            except ToolError:
                pass
            return out

        def same_file(out: dict) -> dict:
            """A change of the earlier file that came back as another model: the earlier file is put back with the named values set."""
            nonlocal by_us, on_grid
            try:
                if not replaced(before or "", self._read(file), question):
                    return out
                new_text = before
                more, grid = added_object(question, new_text)
                if more:                # the one thing that the words add, written by the program: the model did not add it to this file
                    end = re.search(r"^[ \t]*&TAIL\b", new_text, re.M)
                    new_text = new_text[:end.start()] + more + "\n" + new_text[end.start():] if end else new_text.rstrip("\n") + "\n" + more + "\n"
                    new_text = correct(new_text, material_surfaces({}, new_text), {})
                for _ in range(2):
                    new_text = correct(new_text, value_edits(question, new_text, before), {})
                if not run("write_fds", {"name": file, "text": new_text, "overwrite": True}, by_program=True, inner=True)["ok"]:
                    return out
                after = run("run_fds_check", {"name": file}, by_program=True, inner=True)
                if after["ok"]:
                    by_us, on_grid = input_changes(before, new_text), grid if more else ""
                    after["result"] |= {"note": "You wrote a different model in place of the file of this conversation. The program has put that file back"
                                        + (" and made these changes in it" if by_us else "") + ". If the request asks for more, change only those lines of this file; "
                                        "otherwise describe the file as it is."} | ({"corrected_by_the_program": by_us} if by_us else {}) | ({"file_now": new_text} if len(new_text) < 4000 else {})
                    return after
            except ToolError:
                pass
            return out

        def restore(out: dict) -> dict:
            """After a repair, put back the user's lines that FDS accepts as they were."""
            nonlocal put_back
            words = question[:pasted.start()]
            now = " ".join(self._read(file).split())
            if not REPAIR.search(words) or asks_change(words) or (put_back and all(" ".join(m.split()) in now for m, _ in put_back)):
                return out
            put_back = []               # nothing yet, or the model has written its own version again
            name, repaired = file, self._read(file)
            pairs = needless_changes(before, repaired)[:6]
            best, best_out = repaired, out
            for group in [pairs, *([p] for p in pairs[:4] if len(pairs) > 1)]:
                text = best
                for mine, theirs in group:
                    text = text.replace(theirs, mine, 1)
                # the user's heat release rate is right, only the fuel is missing
                try:
                    text = correct(text, [p for p in fire.repairs(text) if "no &REAC names the fuel" in p])
                except ToolError:               # the user's own line cannot be read: it is what had to be repaired
                    continue
                if text == best or not input_changes(before, text):       # nothing of the repair would be left
                    continue
                run("write_fds", {"name": name, "text": text, "overwrite": True}, by_program=True, inner=True)
                after = run("run_fds_check", {"name": name}, by_program=True, inner=True)
                if after["ok"] and after["result"]["passed"] and len(after["result"]["messages"]) <= len(out["result"]["messages"]):
                    best, best_out = text, after
                    put_back += group
                    if group is pairs:
                        break
            if self._read(name) != best:
                run("write_fds", {"name": name, "text": best, "overwrite": True}, by_program=True, inner=True)
                best_out = run("run_fds_check", {"name": name}, by_program=True, inner=True)
            if put_back:
                best_out["result"]["put_back_by_the_program"] = [m for m, _ in put_back]
                best_out["result"]["note"] = "FDS accepts these lines as the user wrote them, so they were put back. Describe the file as it is now."
            return best_out

        def trim(out: dict) -> dict:
            """After a repair that FDS accepts, take out the records that the model added and that neither FDS nor the checks need."""
            words = question[:pasted.start()]
            if not REPAIR.search(words) or asks_change(words) or not out["result"].get("passed"):
                return out
            name, best, best_out = file, self._read(file), out
            added = added_records(before, best)
            if not added or len(added) > 6:
                return out
            findings = lambda t: len(model_checks(t, self.cfg.fds_doc_version))
            try:
                known = findings(best)
            except (ToolError, ValueError):
                return out
            named = lambda y: m[1] if y[1:5].upper() in ("SURF", "PROP", "RAMP", "CTRL") and (m := re.search(r"\bID\s*=\s*'([^']*)'", y)) else None
            uses = [y for y in added if not named(y)]
            # all of them, then each with the definitions that only it uses, then each definition by itself
            tries = [added, *([y, *(d for d in added if named(d) and f"'{named(d)}'" in y)] for y in uses), *([d] for d in added if named(d))]
            for lines in tries[1 if len(added) == 1 else 0:]:
                text = best
                for line in lines:
                    text = without_line(text, line)
                try:
                    n = findings(text)
                except (ToolError, ValueError):
                    continue
                if text == best or n > known:               # a check would object again: the record repairs something
                    continue
                run("write_fds", {"name": name, "text": text, "overwrite": True}, by_program=True, inner=True)
                after = run("run_fds_check", {"name": name}, by_program=True, inner=True)
                if after["ok"] and after["result"]["passed"] and len(after["result"]["messages"]) <= len(best_out["result"]["messages"]):
                    gone = [ln for ln in lines if " ".join(ln.split()) not in " ".join(text.split())]
                    best, best_out, known = text, after, n
                    taken_out.extend(gone)
                    if lines is added:
                        break
            if self._read(name) != best:
                run("write_fds", {"name": name, "text": best, "overwrite": True}, by_program=True, inner=True)
                best_out = run("run_fds_check", {"name": name}, by_program=True, inner=True)
            if taken_out:
                best_out["result"]["taken_out_by_the_program"] = list(dict.fromkeys(taken_out))
                best_out["result"]["note"] = (best_out["result"].get("note", "") + " The repair had added records that neither FDS nor the checks "
                                              "need: they were taken out, because a repair leaves the rest of the input as it was. Describe the file as it is now.").strip()
            return best_out

        def faulted_only(text: str) -> tuple[str, list[str]]:
            """The model's repair without its changes to lines that nothing objects to: (text, the user's lines left as they were)."""
            nonlocal read, sent_back, own_said
            try:
                if not read:                    # FDS has not seen the user's input yet
                    own = re.sub(r"\n```\s*$", "\n", before.lstrip("\n"))
                    read = [None, []]
                    if total_cells(scan(own)) <= self.cfg.max_cells_check:
                        trial = f"try_{time.time_ns()}"
                        first = run("write_fds", {"name": trial, "text": own}, by_program=True, inner=True)
                        first = run("run_fds_check", {"name": trial}, by_program=True, inner=True) if first["ok"] else first
                        if first["ok"]:
                            read = [own, first["result"]["messages"]]
                            own_said = [own, *first["result"]["messages"]]
                if read[0] is None:
                    return text, []
                new, left = only_where_faulted(read[0], text, faulted_lines(read[0], read[1], self.cfg.fds_doc_version))
                if left and "".join(new.split()) == "".join(read[0].split()) and not sent_back and any("ERROR" in m for m in read[1]):
                    # the model rewrote lines that nothing objects to and left the faulted ones alone: once, FDS reads the
                    # user's own input instead, so that its real message comes back and the program can correct what it can
                    sent_back = True
                    return read[0], left
                return (new, left) if left and "".join(new.split()) != "".join(read[0].split()) else (text, [])
            except (ToolError, ValueError):
                return text, []

        def run(tool: str, args: dict, recovered: bool = False, by_program: bool = False, inner: bool = False) -> dict:
            nonlocal file, passed, checks, ask_user, wanted_input, read, good
            left: list[str] = []
            if tool == "write_fds" and mending and not by_program and isinstance(args.get("text"), str):
                narrowed, left = faulted_only(args["text"])
                args = {**args, "text": narrowed}
            if tool == "write_fds" and not by_program and not mending and isinstance(args.get("text"), str):
                args = {**args, "text": fuel_released(gases_named(true_remarks(faces_named(closed(one_per_line(args["text"]))))))}
            self.n_calls += 1
            call_id, began = f"t{self.n_calls}", time.monotonic()
            on_event("tool", {"id": call_id, "name": tool, "arguments": args})
            args = tidy_arguments(args, properties.get(tool, {}))
            if mode == "analyse" and not by_program and {"t_start", "t_end", "at_times", "times"} & set(properties.get(tool, {})):
                args = fit_period(args, properties.get(tool, {}), f"{self.last_question} {question}",
                                  " ".join(m["content"] for m in new if m["role"] == "tool"), tuple(needs.get(tool, ())))
            if tool in ("write_fds", "run_fds_check") and isinstance(args.get("name"), str):
                args["name"] = self._free_name(args["name"], writes=tool == "write_fds")
            if steps() >= self.cfg.max_tool_steps and not by_program:
                out = {"ok": False, "tool_call_id": call_id, "error": "tool limit reached"}
            elif tool not in boxes:
                out = {"ok": False, "tool_call_id": call_id, "error": f"{tool} is not available; use one of {', '.join(boxes)}"}
            elif tool == "write_fds" and mode == "generate" and not by_program and not pasted and passed and args.get("name") == file and not differences():
                out = {"ok": False, "tool_call_id": call_id, "error": "not written: FDS has accepted the file and it matches the request. Do not change it; describe it now."}
            elif tool == "run_fds_check" and checks > self.cfg.max_fix_iterations and not by_program:
                out = {"ok": False, "tool_call_id": call_id, "error": "no corrections left: report the last errors"}
            else:
                out = boxes[tool].call(tool, args, call_id)
            if tool == "set_case" and not out["ok"] and "not found" in str(out.get("error")):
                out["error"] += ". Do not guess a path: tell the user that no case is loaded and ask for its folder or .smv file"
            if tool == "run_fds_check" and out["ok"] and not out["result"]["passed"]:
                try:
                    names = self.docs.undocumented(self.fds._file(args["name"]).read_text(encoding="utf-8", errors="replace"))
                except ToolError:
                    names = []
                if names:
                    out["result"]["undocumented_parameters"] = names
                    del out["result"]["last_output_lines"][:-3]
            if tool == "run_fds_check" and out["ok"] and (hint := self.docs.quantity_hint(" ".join(out["result"]["messages"]))):
                out["result"]["hint"] = hint
            if tool == "run_fds_check" and out["ok"] and "Must have a REAC line" in " ".join(out["result"]["messages"]):
                out["result"]["hint"] = "Keep HRRPUA, it is the fire. Add the fuel: &REAC FUEL='PROPANE', SOOT_YIELD=0.02 /, or the fuel that the user names."
            if tool == "run_fds_check" and out["ok"] and "Simple chemistry FUEL" in " ".join(out["result"]["messages"]):
                out["result"]["hint"] = ("FDS has only a few predefined fuels, for example METHANE, PROPANE, N-HEPTANE and ETHANOL. Use one of them, or keep the name "
                                         "and add &SPEC ID='<the name>', FORMULA='C..H..O..N..' / with its atoms, and HEAT_OF_COMBUSTION (kJ/kg) on &REAC.")
            if tool == "run_fds_check" and out["ok"] and mode == "generate" and not pasted and not inner and not out["result"]["passed"]:
                # FDS names one error at a time; what the user asked for shows the way to a right file
                wanted_input = wanted_input or self._requested(question)
                file = args["name"]
                if off := differences(accepted=False):
                    out["result"]["differs_from_the_request"] = off[:4]
                    del out["result"]["last_output_lines"][:-3]
            ask_user |= mode == "pyrolysis" and "ask the user" in out.get("error", "")
            if left and out["ok"]:
                out["result"] = dict(out.get("result") or {}) | {
                    "left_as_the_user_wrote_them": left[:8],
                    "note": "Neither FDS nor the program's checks object to these lines of the user, so your changes to them were not written. "
                            "Do not change them again; describe the file as it is now."}
            if out["ok"]:
                self.results[call_id] = out
                if tool in ("write_fds", "fit_tga", "cone_to_spyro"):
                    file, passed = args["name"], None
                elif tool == "run_fds_check":
                    checks += not inner
                    file, passed = args["name"], out["result"]["passed"]
            calls.append({"id": call_id, "name": tool, "arguments": args, "recovered": recovered, "output": out,
                          "duration_s": round(time.monotonic() - began, 3)} | ({"by_program": True} if inner else {}))
            on_event("result", {"id": call_id, "ok": out["ok"], "error": out.get("error")})
            if tool == "run_fds_check" and out["ok"] and mode == "generate" and not pasted and not inner:
                wanted_input = wanted_input or self._requested(question)
                out = improve(same_file(out))
            if tool == "run_fds_check" and out["ok"] and mode == "generate" and pasted and not inner and passed is not None:
                out = restore(out)              # also after a failed check: the model may have spoilt a line that was right
                out = trim(out)
                out = as_said(out)
                passed = out["result"]["passed"]
            if tool == "run_fds_check" and out["ok"] and mending and not inner:
                try:
                    if passed:
                        good = self._read(file)
                    elif good is not None:      # a repair that FDS accepted is not given up for a version that it refuses
                        refused = next((m for m in out["result"]["messages"] if "ERROR" in m), "FDS refused it")
                        run("write_fds", {"name": file, "text": good, "overwrite": True}, by_program=True, inner=True)
                        back = run("run_fds_check", {"name": file}, by_program=True, inner=True)
                        if back["ok"] and back["result"]["passed"]:
                            back["result"]["note"] = (f"FDS refused the version you wrote last ({refused}), so the program put back the version that FDS had accepted. "
                                                      "Do not write the file again; describe it as it is now.")
                            out, passed = back, True
                    read = [self._read(file), out["result"]["messages"]]
                except (ToolError, OSError):
                    pass
            return out

        def steps() -> int:
            return sum(not c.get("by_program") for c in calls)

        while True:
            spent = steps() >= self.cfg.max_tool_steps or self.fds.declined or ask_user
            r = self._chat(start + new, None if spent else schemas)
            text = (r.message.content or "").strip()
            if r.done_reason == "length" and (short := without_repeats(text)) != text:
                text, r.done_reason = short, "stop"         # it had begun to go round in circles
            wanted = [(c.function.name, dict(c.function.arguments)) for c in r.message.tool_calls or []]
            recovered = False
            if not wanted and not spent and (wanted := recover_calls(text, schemas)):
                recovered = True
            if wanted and not spent:
                new.append({"role": "assistant", "content": "" if recovered else text, "tool_calls": [
                    {"function": {"name": n, "arguments": a}} for n, a in wanted]})
                unheeded = 0
                for n, a in wanted:
                    out = run(n, a, recovered)
                    new.append({"role": "tool", "tool_name": n, "content": json.dumps(out, ensure_ascii=False)})
                    if mode == "pyrolysis" and file and passed is None:     # the verdict goes to the user, not to the model
                        run("run_fds_check", {"name": file}, by_program=True)
                if steps() >= self.cfg.max_tool_steps and not self.fds.declined:
                    new.append({"role": "user", "content": prompts.NO_MORE_TOOLS})
                continue

            feedback = None
            if not spent and re.search(r"<tool_call>|<function=", text):
                feedback = prompts.BAD_CALL
            elif mode == "analyse" and case and not calls and not spent and _NOT_THERE.search(text):
                feedback = prompts.USE_TOOL     # it says the results lack something without having read them
            elif mode == "generate" and file and passed is None and not self.fds.declined and not self_checked:
                self_checked = spent        # once more at most when no steps are left
                # The model forgot the check: run it here, so no input goes out unchecked
                out = run("run_fds_check", {"name": file}, by_program=True)
                new += [{"role": "assistant", "content": text, "tool_calls": [
                    {"function": {"name": "run_fds_check", "arguments": {"name": file}}}]},
                    {"role": "tool", "tool_name": "run_fds_check", "content": json.dumps(out, ensure_ascii=False)}]
                if out["ok"]:
                    continue
            elif mode == "generate" and not spent:
                if file is None and RECORD.search(text):
                    feedback = prompts.NOT_WRITTEN
                elif file and passed is False and checks <= self.cfg.max_fix_iterations:
                    feedback = prompts.STILL_FAILING
            if mode == "generate" and not spent and passed and checks <= self.cfg.max_fix_iterations:
                if pasted:
                    added = [f(before, self._read(file)) for f in (added_records, added_parameters)] if reviewed < 2 else []
                    added = [x for part in added for x in part]
                    reviewed += 1
                    if added:
                        feedback = prompts.REVIEW.format(diff=changes(), added="\n".join(added), request=question[:pasted.start()].strip())
                else:
                    wanted_input = wanted_input or self._requested(question)
                    if off := differences():
                        feedback = prompts.MISMATCH.format(problems="\n".join(f"- {p}" for p in off))
                if feedback and unheeded <= MAX_CORRECTIONS:
                    unheeded += 1           # a model that only answers in words is not told the same without end
                    new += [{"role": "assistant", "content": text}, {"role": "user", "content": feedback}]
                    continue
                feedback = None
            if feedback and nudges < MAX_CORRECTIONS:
                nudges += 1
                new += [{"role": "assistant", "content": text}, {"role": "user", "content": feedback}]
                continue

            if mode == "generate" and pasted and file and passed is not True and not shut:
                shut = True                 # a record without its closing / that the model wrote back as it was
                try:
                    now = self._read(file)
                except (ToolError, OSError):
                    now = ""
                if now and (whole := closed(now)) != now:
                    run("write_fds", {"name": file, "text": whole, "overwrite": True}, by_program=True, inner=True)
                    after = run("run_fds_check", {"name": file}, by_program=True, inner=True)
                    said = "; ".join(after["result"]["messages"][:4]) if after["ok"] else after.get("error", "")
                    new += [{"role": "assistant", "content": text}, {"role": "user", "content":
                             "A record in the file had no closing / before the next record, so FDS could not read it; the closing / has now been added and nothing else was changed. "
                             + (f"FDS's check of the file now: {said or 'no messages'}. " if after["ok"] else f"The check now says: {said}. ")
                             + "If the check has not passed, repair what it names with write_fds. Otherwise tell the user in two sentences which record lacked its / and that this was the only change."}]
                    continue

            if ask_user and not text:
                text = "A value is missing that only you can give. " + calls[-1]["output"]["error"].removeprefix("ToolError: ")
            text = guard.normalise_citations(text)
            problems = self._problems(text, mode, question, calls, r)
            if seen and mode == "doc_qa":
                tried = self._try(seen["script"], text)
                problems += tried[1:] if tried else []
            faults = self._faults(text, release, question) if mode != "generate" else []
            problems += faults
            if faults and corrections < MAX_CORRECTIONS:
                # what was invented stands for something that the excerpts at hand do not name
                more = self.docs.find(question, 4, {"guide"}) if self.docs.hits else []
                problems.append("write only names that the excerpts show" + "".join("\n\n" + self.docs.excerpt(n, 1500) for n in more))
            if mode == "doc_qa" and not compared and (heard := self.docs.only_heard(text)):
                compared = True                 # once: it may well be right
                more = self.docs.find(question, 4, {"guide"})
                problems.append(f"{', '.join(heard)} stands only in a transcript, where it can be misheard: read the whole passage again, compare it with the guide below, and where "
                                "the guide or the rest of the passage gives another value, answer with that one and say that the recording differs"
                                + "".join("\n\n" + self.docs.excerpt(n, 2500) for n in more))
            if mode == "doc_qa" and not listed and not problems and (rest := unnamed_records(question, text, self.docs.hits)):
                listed = True                   # once: the answer decides which of them belong
                problems.append(rest)
            if mode == "doc_qa" and not listed and not problems and not seen and (rest := unnamed_main_record(text, self.docs.hits)):
                listed = True
                problems.append(rest)
            if problems and corrections < MAX_CORRECTIONS:
                corrections += 1
                trace.setdefault("rejected", []).append({"answer": text, "problems": problems})
                new += [{"role": "assistant", "content": text}, {"role": "user", "content": prompts.FIX_ANSWER.format(
                    problems="\n".join(f"- {p}" for p in problems))}]
                continue
            break

        if mending and passed and file and own_said and (cut := changes()):
            # Lines were put back and corrected by the program, so the model's account of its own version no longer fits
            # the file. What was wrong and what changed is said from FDS's messages, the checks and the difference.
            wrong = [re.sub(r" *[(](?:MPI Process|CHID):[^)]*[)]", "", m).strip() for m in own_said[1:] if "ERROR(" in m]
            try:
                wrong += [f"line {f['line']}: {f['text']}" for f in model_checks(own_said[0], self.cfg.fds_doc_version) if f["severity"] == "error"][:6]
            except (ToolError, ValueError):
                pass
            minus, plus = (sum(ln.startswith(s) for ln in cut.splitlines()) for s in "-+")
            n = min(minus, plus)
            did = [f"{verb} {k} record{'' if k == 1 else 's'}" for verb, k in (("changed", n), ("added", plus - n), ("removed", minus - n)) if k]
            text = ("**What was wrong in your input**\n" + "\n".join(f"- {w}" for w in dict.fromkeys(wrong)) + "\n\n" if wrong else "") + (
                f"The repair {' and '.join(did)}, shown below with - for your line and + for the new one. Every other line is as you wrote it. "
                "Check that the changed records still say what you mean: FDS accepting a file does not make it the same model.")
        if seen and mode == "doc_qa":
            text = report + "\n\n**What to do**\n\n" + text + (f"\n\n{tried[0]}" if tried and tried[0] else "")
        off = []
        if mode == "generate" and passed and not pasted:
            wanted_input = wanted_input or self._requested(question)
            off = differences()
        kept = [ln for ln in by_us.splitlines() if ln.startswith("+") and " ".join(ln[1:].split()) in " ".join(self._read(file).split())] if by_us and file else []
        fixed = "The program corrected these lines of the draft to match your request:\n```\n" + "\n".join(ln[1:].strip() for ln in kept) + "\n```\n\n" if kept else ""
        if kept and on_grid:
            fixed += f"Note: {on_grid}.\n\n"
        now = " ".join(self._read(file).split()) if file and put_back else ""
        if back := [(m, t) for m, t in put_back if " ".join(m.split()) in now]:
            fixed += ("FDS accepts these lines as you wrote them, so the program put them back:\n```\n" + "\n".join(m for m, _ in back)
                      + "\n```\nThe model had written:\n```\n" + "\n".join(t for _, t in back) + "\n```\n\n")
        final = "".join(self._read(file).split()) if file and taken_out else ""
        if gone := [ln for ln in dict.fromkeys(taken_out) if "".join(ln.split()) not in final]:
            fixed += ("The model's repair had also added these records. Neither FDS nor the checks need them and you did not ask for them, "
                      "so the program took them out:\n```\n" + "\n".join(gone) + "\n```\n\n")
        shown = self._verdict(file, passed, calls, off) + fixed + text + self._footer(
            text, mode, question, file, passed, calls, problems, changes() if mode == "generate" else "")
        if mode == "doc_qa" and (heard := self.docs.only_heard(text)):
            shown += f"\n\n**Heard in a video:** {', '.join(heard)} stands only in a transcript made by speech recognition and can be misheard. Listen to the passage or check the guide."
        if mode == "doc_qa" and not seen and (homes := where_they_go(text)):
            shown += f"\n\n**Where these are written:** {homes}."
        if named and mode == "doc_qa" and not seen and (words := versions.named(question)[:6]):
            shown += "\n\n**From the FDS source:** " + "; ".join(f"`{w}` on `&{g}` is read {when}" for w in words for g, when in versions.history(w).items()) + "."
        if release_note or (release and mode == "generate"):
            extra = [release_note] if release_note else []
            if release and mode == "generate" and file:
                left = versions.check(self._read(file), release)
                extra.append(f"FDS {release} does not read: " + "; ".join(f"line {f['line']}, {f['text']}" for f in left) if left else f"FDS {release} reads all parameter names in this file.")
                extra.append("The set-up check itself was made by the installed FDS, not by that release.")
            shown += "\n\n**Version:** " + " ".join(extra)
        if seen and mode == "generate":
            shown = report + "\n\n**Corrected script**\n\n" + shown
        trace |= {"requested": wanted_input, "mismatches": off}
        trace |= {"answer": shown, "guard": {"problems": problems, "corrections": corrections},
                  "excerpts": {n: h.chunk.id for n, h in enumerate(self.docs.hits, 1) if f"[doc:{n}]" in text}}
        # Rejected drafts and excerpts are left out of the history; tool results stay
        self.turns.append([{"role": "user", "content": question},
                           *(m for m in new if m.get("tool_calls") or m["role"] == "tool"),
                           {"role": "assistant", "content": text}])
        self.mode, self.last_question = mode, question
        if mode == "generate":
            self.requests.append(question)
            if wanted_input and "unread" not in wanted_input:
                self.wanted = wanted_input
            if file:
                self.last_file, self.last_input = file, self._read(file)
        path = str(self.fds._file(file)) if file else None
        return Answer(shown, mode, problems, calls, path, passed if file else None, differs=list(off))

    # ── checks on the answer ──

    def _problems(self, text: str, mode: str, question: str, calls: list[dict], reply: Any) -> list[str]:
        docs = {n: h.chunk.text for n, h in enumerate(self.docs.hits, 1)}
        given = "\n".join([question if mode != "analyse" else "", *self.reports])
        if mode == "generate":
            given += "\n" + "\n".join(self.requests) + "\n" + "\n".join(str(c["arguments"].get("text", "")) for c in calls if c["name"] == "write_fds")
        problems = guard.check(text, self.results, docs, given, question=question, analysis=mode in ("analyse", "pyrolysis"))
        if not text:
            problems.append("the answer is empty")
        if reply.done_reason == "length":
            problems.append("the answer was cut off: make it shorter")
        if mode == "doc_qa" and docs and "[doc:" not in text:
            problems.append("no excerpt is cited; cite with [doc:n], or say that the excerpts do not answer the question")
        return problems

    def _faults(self, text: str, release: str | None, question: str) -> list[str]:
        """Names of groups, parameters and quantities in an answer that FDS does not have."""
        version = release or versions.pick(self.cfg.fds_doc_version)[0]
        if not version:
            return unmatched(text)
        given = "\n".join([question, *(h.chunk.text for h in self.docs.hits)])
        return versions.record_faults(text, version, versions.quantities(self.cfg.fds_source_dir), given) + unmatched(text) + surface_faults(text)

    def _about_versions(self, question: str) -> str | None:
        """What the table of parameters by release answers alone."""
        pasted = pasted_at(question)
        words = question[:pasted.start()] if pasted else question
        if not versions.asked(words) and not re.search(r"\b(?:version|release)s?\b", words, re.I):
            return None
        script = question[pasted.start():] if pasted else ""
        if not script and (named := paths(words)):
            path = Path(named[0])
            if path.suffix.lower() == ".fds" and not str(path).startswith(("\\\\", "//")) and path.is_file() and path.stat().st_size < 2_000_000:
                script = path.read_text(encoding="utf-8", errors="replace")
        elif not script and self.last_input and re.search(r"\b(?:this|the|my|that) (?:file|input|script|deck)\b|\bit\b", words, re.I):
            script = self.last_input
        return versions.answer(words, script)

    def _about_fire(self, question: str) -> str | None:
        """How the fire of a pasted, named or loaded script is defined and what in it can burn; None if that is not asked."""
        pasted = pasted_at(question)
        words = question[:pasted.start()] if pasted else question
        if not fire.ASKED.search(words) or fire.CHANGES.search(words):
            return None
        if pasted:
            return fire.answer(question[pasted.start():], called=words)
        path = None
        if named := paths(words):
            path = Path(named[0])
        elif re.search(r"\b(?:this|the|my|that|loaded) (?:\w+ )?(?:file|input|script|deck|case|run|simulation|model)\b", words, re.I):
            if self.analysis.path:
                case = Path(self.analysis.path)
                path = case.with_suffix(".fds") if case.suffix.lower() == ".smv" else next(iter(sorted(case.glob("*.fds"))), None)
            elif self.last_input:
                return fire.answer(self.last_input, "the last file", words)
        if path is None or path.suffix.lower() != ".fds" or str(path).startswith(("\\\\", "//")) or not path.is_file() or path.stat().st_size > 20_000_000:
            return None
        return fire.answer(path.read_text(encoding="utf-8", errors="replace"), path.name, words)

    def _about_script(self, question: str) -> str | None:
        """What FDS and the assistant's own checks say about a pasted script that is only to be checked; None otherwise.

        The script is not changed. One that FDS refuses goes to the model, which works out the correction with FDS.
        """
        pasted = pasted_at(question)
        words = question[:pasted.start()] if pasted else ""
        if not pasted or not CHECKING.search(words) or MENDING.search(words):
            return None
        script = re.sub(r"\n```\s*$", "\n", question[pasted.start():].lstrip("\n"))
        try:
            records = scan(script)
            small = total_cells(records) <= self.cfg.max_cells_check
        except (ToolError, ValueError):
            return None
        meshes = [f["text"] for f in diagnose.mesh_report(script)["faults"]]
        result: dict = {}
        if small and not meshes:
            trial, name = FdsRunner(self.cfg), f"try_{time.time_ns()}"
            if (out := trial.call("write_fds", {"name": name, "text": script}))["ok"]:
                out = trial.call("run_fds_check", {"name": name})
            result = (out.get("result") or {}) if out["ok"] else {}
            if result and not result["passed"]:
                return None
        about = fire.in_words(script, called=words)
        mark = "**check:** "
        wrong = meshes + [x[len(mark):] for x in about if x.startswith(mark)]
        if not result:                  # FDS itself refuses names that it does not know
            wrong += [f["text"] for f in versions.check(script, self.cfg.fds_doc_version)][:6]
        said = ("**FDS accepts this script** (set-up check only: syntax and set-up, not whether the results are right)." if result else
                "**FDS has not read this script**: " + ("its meshes do not fit together." if meshes else "it is too large for a quick check or needs other files. Use \"Check with FDS\" in the editor."))
        said += "\n\n" + ("**What to look at**, although FDS gives no error for it:\n" if wrong and result else "**What to look at:**\n" if wrong else "The assistant's own checks of the layout and the fire found nothing wrong.")
        said += "\n".join(f"{i}. {x}" for i, x in enumerate(wrong, 1))
        if found := result.get("input_contains"):
            said += "\n\n" + self._contents(found, settings(records)).replace("compare it with your request", "compare it with what you mean")
            said += "".join(f"\n- {x}" for x in about if not x.startswith(mark))
        self.last_input = script
        return said + "\n\nThe script was not changed."

    def _misspelt(self, script: str) -> list[tuple[int, str]]:
        """Parameters that the guide does not know, with the nearest name that it does."""
        try:
            names = self.docs.undocumented(script)
        except Exception:                       # without an index the rest of the report still stands
            return []
        out = []
        for name in names[:5]:
            word, _, near = name.partition(" on ")
            group, _, near = near.partition("; similar: ")
            line = next((i for i, ln in enumerate(script.split("\n"), 1) if re.search(rf"\b{re.escape(word)}\b", ln, re.I)), 0)
            out.append((line, f"{group} has no parameter {word} in the User's Guide" + (f"; similar: {near}" if near else "")))
        return out

    def _try(self, script: str, text: str) -> list[str]:
        """Put the records of an answer into the script and let FDS read it: [sentence for the user, problem if any]."""
        new, changed = diagnose.with_changes(script, text)
        if not changed:
            same = script and RECORD.search(text)
            return ["", "the lines you give are already in the script, so they change nothing: give the corrected lines, or say that the cause is open"] if same else []
        faults = [f["text"] for f in diagnose.mesh_report(new)["faults"]]
        result: dict = {}
        if not faults and total_cells(scan(new)) <= self.cfg.max_cells_check:
            trial = FdsRunner(self.cfg)
            name = f"try_{time.time_ns()}"
            if (out := trial.call("write_fds", {"name": name, "text": new}))["ok"]:
                out = trial.call("run_fds_check", {"name": name})
            result = (out.get("result") or {}) if out["ok"] else {}
            if result and not result["passed"]:
                faults = [re.sub(r" *[(]CHID:[^)]*[)]", "", m) for m in result["messages"] if "ERROR" in m] or ["FDS does not accept it"]
        what = "this line" if len(changed) == 1 else f"these {len(changed)} lines"
        if faults:
            return [f"**Tried:** with {what} in the script a fault remains, so do not use it as it stands: {faults[0]}", f"FDS read the script with your lines and says: {faults[0]}. Give all lines to change or add, complete, in one code block"]
        if result:
            return [f"**Tried:** FDS accepts the script with {what} (set-up check only; whether the run then goes well is not tested)."]
        return [f"**Not tried:** FDS has not read the script with {what}, because it is too large for a quick check or needs other files. Use \"Check with FDS\" in the editor."]

    def _free_name(self, name: str, writes: bool) -> str:
        """A name for a file of this conversation: one that an earlier conversation used is left alone and gets a number."""
        stem = name[:-4] if name.lower().endswith(".fds") else name
        if stem.lower() in self.renamed:
            return self.renamed[stem.lower()]
        try:
            taken = writes and self.fds._file(name).exists() and self.fds._file(name) not in self.fds.written
            if taken:
                new = next(n for i in range(2, 10_000) if not self.fds._file(n := f"{stem[:35]}_{i}").exists())
                self.renamed[stem.lower()] = new
                return new
        except (ToolError, StopIteration):
            pass                                # the tool itself says what is wrong with the name
        return name

    def _read(self, name: str) -> str:
        return self.fds._file(name).read_text(encoding="utf-8", errors="replace")

    def _loose_devices(self, records: list) -> list[str]:
        """Devices with a quantity of a solid surface but no IOR, which the guide requires."""
        solid = self.docs.quantities("Solid Phase Output Quantities") - self.docs.quantities("Gas Phase Output Quantities")
        out = []
        for r in records:
            q = re.search(r"\bQUANTITY\s*=\s*'([^']*)'", r.body, re.I)
            if r.group.upper() == "DEVC" and q and q[1].upper() in solid and not re.search(r"\b(IOR|ORIENTATION|SPATIAL_STATISTIC|STATISTICS|INIT_ID|SURF_ID)\b", r.body, re.I):
                out.append(f"&DEVC{' '.join(r.body.split())} / needs IOR because {q[1]} belongs to a surface: 1 or -1 for a surface that faces +x or -x, "
                           "2 or -2 for y, 3 or -3 for z; the floor has IOR=3, and XYZ must lie on that surface")
        return out[:2]

    def _requested(self, question: str) -> dict:
        """What the user wants in the file, as read by the model; code then compares it with the file."""
        size = {"type": "number"}
        schema = {"type": "object", "required": ["fire_kW", "burner_sides_m", "openings"], "properties": {
            "fire_kW": {"type": ["number", "null"]}, "burner_sides_m": {"type": ["array", "null"], "items": size},
            "openings": {"type": "array", "items": {"type": "object", "required": ["width_m", "height_m", "sill_m"],
                                                    "properties": {"width_m": size, "height_m": size, "sill_m": {"type": ["number", "null"]}}}},
            "open_sides": {"type": ["integer", "null"]},
            "detectors": {"type": "array", "items": {"type": "object", "required": ["kind", "count", "rti", "activation_C"], "properties": {
                "kind": {"type": "string", "enum": ["smoke_detector", "heat_detector", "sprinkler"]}, "count": {"type": "integer"},
                "rti": {"type": ["number", "null"]}, "activation_C": {"type": ["number", "null"]}}}},
            "flows": {"type": "array", "items": {"type": "object", "required": ["direction", "volume_m3_s", "velocity_m_s"], "properties": {
                "direction": {"type": "string", "enum": ["in", "out"]}, "volume_m3_s": {"type": ["number", "null"]}, "velocity_m_s": {"type": ["number", "null"]}}}},
            **{k: {"type": ["number", "null"]} for k in ("duration_s", "cell_m", "mesh_count", "ambient_C")},
            "materials": {"type": "array", "items": {"type": "object", "required": list(PROPERTIES),
                                                     "properties": {k: {"type": ["number", "null"]} for k in PROPERTIES}}}}}
        schema["required"] = list(schema["properties"])
        r = self._chat([{"role": "system", "content": prompts.REQUESTED.format(before=json.dumps(self.wanted) if self.wanted else "none")},
                        {"role": "user", "content": question[:3000]}], format=schema, options={"num_predict": 1000, "temperature": 0})
        try:
            found = json.loads(r.message.content)
        except (ValueError, TypeError):
            return {"unread": True}
        if not isinstance(found, dict):
            return {"unread": True}
        out = stated_only(found, question, self.wanted) | stated_words(question, self.wanted)
        if (v := out.get("ambient_C")) is not None and v != self.wanted.get("ambient_C") and not ambient_said(question, v):
            out["ambient_C"] = self.wanted.get("ambient_C")
        # what the model left out of its list, the words of the request still say
        for key, said in (("flows", flows_said), ("detectors", detectors_said)):
            if not out.get(key) and (v := said(question)):
                out[key] = v
        if (sides := fire_size_said(question)) and sorted(out.get("burner_sides_m") or []) != sorted(sides):
            out["burner_sides_m"] = sides           # the size that the words tie to the fire, whatever the model listed
        if _WHOLE_FLOOR.search(question):
            out["fire_whole_floor"] = True
        for m in out.get("materials") or []:        # the height of an object of that material is not the thickness of a layer
            if m.get("thickness_m") and not thickness_said(question, m["thickness_m"]):
                m["thickness_m"] = None
        return out | ({"flows": flows_placed(flows_as_said(out["flows"], question), question)} if out.get("flows") else {})

    def _verdict(self, file: str | None, passed: bool | None, calls: list[dict], off: list[str]) -> str:
        """Goes above the model's text, which may claim more than is true."""
        if not file:
            return ""
        tried = [c for c in calls if c["name"] == "run_fds_check"]
        last = next((c for c in reversed(tried) if c["output"]["ok"]), None)
        if passed and off:
            state = (f"**DOES NOT MATCH YOUR REQUEST**, although FDS accepted the input [tool:{last['id']}]:\n"
                     + "\n".join(f"- {p}" for p in off))
        elif passed:
            state = f"**FDS accepted this input** (set-up check [tool:{last['id']}]). This covers syntax and set-up only, not physical validity."
        elif passed is False:
            errors = "\n".join(f"    {m}" for m in last["output"]["result"]["messages"]) or "    no message; see the console output"
            state = f"**FAILING INPUT: FDS did not accept this file** [tool:{last['id']}]\n\n{errors}"
        else:
            state = "**UNCHECKED INPUT: this file has not passed an FDS check.** " + (tried[-1]["output"].get("error", "") if tried else "")
        return state + "\n\n"

    def _footer(self, text: str, mode: str, question: str, file: str | None, passed: bool | None, calls: list[dict],
                problems: list[str], changes: str = "") -> str:
        """What the user must see whatever the model wrote: the file and what is in it, sources and warnings."""
        parts, content = [], ""
        if file:
            path = self.fds._file(file)
            content = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
            state = ""
            found = next((c["output"]["result"].get("input_contains") for c in reversed(calls) if passed
                          and c["name"] == "run_fds_check" and c["output"]["ok"]), None)
            if found and mode == "generate":
                state = self._contents(found, settings(scan(content))) + "".join(f"\n- {x}" for x in fire.in_words(content, called=question)) + "\n\n"
            if made := next((c["output"] for c in reversed(calls) if c["name"] in ("fit_tga", "cone_to_spyro") and c["output"]["ok"]), None):
                state = summary(made) + "\n\n"
            if changes:
                state += f"Changes from the previous version (- old, + new):\n```\n{changes}\n```\n\n"
            parts.append(f"{state}File: {path}\n\n```\n{content.rstrip()}\n```")

        def flat(s):
            return re.sub(r"[\s,]+", "", s).upper()
        known = flat((content if passed else "") + question + "".join(h.chunk.text for h in self.docs.hits))
        if "**Tried:**" not in text and any(flat(rec) not in known for rec in RECORD.findall(text)):
            parts.append("**Note:** FDS lines in the text above were written by the model and have not been checked by FDS." if mode == "generate" else
                         "**Note:** FDS lines in the text above were written by the model. " + ("Some of their names do not exist in FDS, see below." if any(re.search(r"\b(?:in|of) FDS\b|^FDS has no|not a namelist group", p) for p in problems) else
                            "Their group, parameter and quantity names exist in FDS; FDS itself has not read the lines, so check the values."))
        cited = sorted({int(n) for n in re.findall(r"\[doc:(\d+)\]", text)} & set(range(1, len(self.docs.hits) + 1)))
        if cited:
            parts.append("Sources:\n" + "\n".join(f"- [doc:{n}] {self.docs.hits[n - 1].citation}" for n in cited))
        parts += [f"**Warning:** {w}" for w in self._version_warnings(cited, calls, question)]
        if problems:
            parts.append("**Not verified** (treat as unsupported):\n" + "\n".join(f"- {p}" for p in problems))
        return "".join("\n\n" + p for p in parts)

    @staticmethod
    def _contents(found: dict, general: dict) -> str:
        """Settings, fires and openings as worked out from the file, whatever the model says about them."""
        parts = [f"{general['duration_s']:g} s", f"ambient {general['ambient_C']:g} °C"]
        if n := general.get("mesh_count"):
            parts.append(f"{n} mesh{'es' if n > 1 else ''}")
        if sizes := general.get("cell_sizes_m"):
            parts.append(f"cells of {', '.join(f'{s:g}' for s in sizes)} m")
        lines = ["- " + ", ".join(parts)]
        lines += ["- material: " + ", ".join(f"{k} {v:g} {PROPERTY_UNITS[k]}" for k, v in m.items() if v is not None)
                  for m in general["materials"] if any(v is not None for v in m.values())]
        for v in found.get("vents", []):
            size = " x ".join(f"{v[f'size_{a}_m']:g} m ({a} {v[f'{a}_m'][0]:g} to {v[f'{a}_m'][1]:g})" for a in "xyz" if f"size_{a}_m" in v)
            lines.append(f"- {v['surface'] or 'VENT'} at {v['plane']}: {size}" + (f", {v['fire_kW']:g} kW" if "fire_kW" in v else ""))
        lines += [f"- {d['id'] or 'device'}: {d['quantity']} at ({', '.join(f'{x:g}' for x in d['xyz_m'])})" for d in found.get("devices", [])]
        lines += [f"- {v['surface']}: a line without area" for v in found.get("no_area", [])]
        lines += [f"- partly outside the mesh: {n}" for n in found.get("outside_mesh", [])]
        lines += [f"- not worked out: {n}" for n in found.get("not_evaluated", [])]
        return "Worked out from the file; compare it with your request:\n" + "\n".join(lines)

    def _version_warnings(self, cited: list[int], calls: list[dict], question: str = "") -> list[str]:
        asked = [versions.pick(v)[0] for v in versions.asked(question)]
        doc, out = self.cfg.fds_doc_version, []
        other = sorted({v for n in cited if (v := self.docs.hits[n - 1].chunk.fds_version) not in (doc, "n/a", *asked)})
        if other:
            out.append(f"some cited sources describe FDS {', '.join(other)}, not {doc}.")
        used = {m[0] for c in calls if (m := re.search(r"\d+\.\d+\.\d+", str(c["output"].get("fds_version") or "")))}
        out += [f"the results come from FDS {v}, but the documentation is for {doc}." for v in sorted(used - {doc}) if cited]
        return out


# ── command line ──

def main() -> int:
    ap = argparse.ArgumentParser(description="Chat with the local FDS assistant.")
    ap.add_argument("--case", help="case folder or .smv file to load")
    ap.add_argument("--model", help="Ollama model to use instead of chat_model")
    ap.add_argument("--seed", type=int)
    a = ap.parse_args()
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8", errors="replace")

    def approve(what: str) -> bool:
        return input(f"\n{what}. Run it? [y/n] ").strip().lower() in ("y", "yes")

    def show(kind: str, data: dict) -> None:
        if kind == "mode":
            print(f"  ({data['mode']})")
        elif kind == "tool":
            args = json.dumps(data["arguments"], ensure_ascii=False)
            print(f"  {data['id']} {data['name']} {args if len(args) <= 160 else args[:160] + ' ...'}")
        elif not data["ok"]:
            print(f"  {data['id']} error: {data['error']}")

    try:
        agent = Agent(load_config(), approve=approve, model=a.model, seed=a.seed)
    except (ConnectionError, ollama.ResponseError) as e:
        print(f"Ollama: {e}\nStart the Ollama app and try again.")
        return 1
    print(f"FDS assistant, {agent.model}. {agent.notice}\nCommands: /case PATH, /quit")

    def load(path: str) -> None:
        r = agent.analysis.call("set_case", {"path": path})
        print(f"Loaded {r['case_chid']} ({r['fds_version']}), {r['result']['status']}" if r["ok"] else r["error"])

    if a.case:
        load(a.case)
    while True:
        try:
            question = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if question in ("/quit", "/exit"):
            return 0
        if question.startswith("/case"):
            load(question[5:].strip().strip('"'))
        elif question:
            try:
                answer = agent.ask(question, show)
                print(f"\n{answer.text}\n\n  {answer.seconds:.0f} s, trace: {agent.trace_file}")
            except KeyboardInterrupt:
                print("\nStopped.")
            except (ConnectionError, ollama.ResponseError, OSError, RuntimeError) as e:
                print(f"\nNo answer: {e}")


if __name__ == "__main__":
    raise SystemExit(main())
