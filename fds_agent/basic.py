"""Answers without a language model, for a computer that cannot run one or when Ollama is not running.

Nothing here is generated text: a question gets the passages of the guides that match it best, word for word with their
source, and a pasted input gets what FDS itself says about it, the guide's line on each error number and the findings of
the program's checks.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from . import diagnose
from .config import Config

RECORD_LINE = re.compile(r"^[ \t]*&[A-Za-z]{4}\b", re.M)
PASSAGE_CHARS = 900
LABEL = "no language model"


def pasted_input(message: str) -> str | None:
    """The FDS input inside a message, from its first record to its last line; None if there is none."""
    if len(RECORD_LINE.findall(message)) < 2:
        return None
    text = message[RECORD_LINE.search(message).start():]
    return re.sub(r"\n```\s*$", "\n", text.rstrip() + "\n")


def _passages(retriever: Any, query: str, k: int) -> list[str]:
    out = []
    names = set(re.findall(r"\b[A-Z][A-Z0-9_]{2,}\b", query))
    hits = retriever.search(query, k, {"guide"})
    if names and (naming := [h for h in hits if names & set(re.findall(r"\b[A-Z][A-Z0-9_]{2,}\b", h.chunk.text))]):
        hits = naming                   # the question names FDS words: a passage without any of them is beside the point
    for n, hit in enumerate(hits, 1):
        text = hit.chunk.text.split("\n", 1)[-1].strip()
        lines = text.splitlines()
        if names and any(" | " in ln for ln in lines[:3]):      # a table of parameters: its rows for the names asked about, not its start
            rows = [ln for ln in lines if ln.split(" | ")[0].split("(")[0].strip() in names]
            if rows:
                text = "\n".join([*[ln for ln in lines[:2] if ln not in rows], *rows])
        out.append(f"**{n}. {hit.citation}**\n\n{text[:PASSAGE_CHARS]}" + (" […]" if len(text) > PASSAGE_CHARS else ""))
    return out


def answer(cfg: Config, message: str, reason: str, retriever: Callable[[], Any], check: Callable[[str], dict], findings: Callable[[str], list[dict]]) -> str:
    """The program's answer to one message.

    Args:
        cfg: The settings.
        message: What the user wrote.
        reason: Why no language model is used, as a sentence.
        retriever: Gives the search index; it may raise if there is none.
        check: Lets FDS read an input and returns passed, messages, cells and fds_version, or approve.
        findings: The model checks of an input, as dictionaries with severity, line and text.
    """
    head = (f"**Answered without a language model.** {reason} Everything below comes from the program, from FDS and from the guides, word for word; "
            "nothing is written by a model.\n\n")
    script = pasted_input(message)
    if script is None:
        try:
            found = _passages(retriever(), message, 5)
        except Exception as e:
            return head + f"The guides cannot be searched: {e}"
        if not found:
            return head + "No passage of the guides matches these words. Try the FDS name of what you mean, for example HRRPUA or VENT."
        return head + "The passages of the FDS guides that match your question best:\n\n" + "\n\n".join(found)

    parts = [head.rstrip()]
    r = check(script)
    said: list[str] = []
    if "approve" in r:
        parts.append(f"**FDS has not read the input:** {r['approve']} Use *Check with FDS* in the Model workspace or the input editor, which ask first.")
    elif r.get("passed"):
        parts.append(f"**FDS {r.get('fds_version', '')} accepts the input**" + (f" ({r['cells']:,} cells)" if r.get("cells") else "")
                     + ". This covers syntax and set-up only, not physical validity.")
    else:
        said = [m.strip() for m in r.get("messages", []) if m.strip()]
        parts.append("**FDS stops with:**\n" + "\n".join(f"- {m}" for m in said[:8]))
        for number in dict.fromkeys(re.findall(r"ERROR\((\d+)\)", " ".join(said))):
            try:
                known = diagnose.lookup(number, cfg.fds_source_dir, " ".join(said))
            except Exception:
                continue
            if known.get("guide"):
                parts.append(f"ERROR({number}) in the User's Guide: \"{known['guide']}\"" + (f" See the section *{known['section']}*." if known.get("section") else ""))
        for h in r.get("hints") or []:
            parts.append(str(h))
    try:
        found = findings(script)
    except Exception:
        found = []
    if found:
        parts.append("**The program's checks found:**\n" + "\n".join(f"- {'line ' + str(f['line']) if f['line'] else 'the file'} ({f['severity']}): {f['text']}" for f in found[:15])
                     + (f"\n- and {len(found) - 15} more: open the input in the Model workspace" if len(found) > 15 else ""))
    elif "approve" not in r:
        parts.append("The program's checks of layout, fire, mesh, layers and parameter names found nothing.")
    if said:
        try:
            if more := _passages(retriever(), " ".join(said)[:600], 3):
                parts.append("Passages of the guides that match the message:\n\n" + "\n\n".join(more))
        except Exception:
            pass
    parts.append("The program does not rewrite the input here. Open it in the Model workspace (File ▸ Open) to change the records, and check it again.")
    return "\n\n".join(parts)
