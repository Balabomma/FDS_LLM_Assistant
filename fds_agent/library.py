"""Inputs to open in the editor: the FDS Verification and Validation cases, and your own cases.

Everything here only reads. A case is named by its collection and its path inside it, never by a free path.
"""

from __future__ import annotations

import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import Config
from .tools import ToolError

MAX_BYTES = 2_000_000
MAX_COMPANION = 500_000_000
DEPTH = 4
KEEP_S = 300.0
_seen: dict[str, tuple[float, list[Path]]] = {}
_words: dict[Path, tuple[float, str]] = {}


def roots(cfg: Config) -> dict[str, tuple[str, Path]]:
    """Collection id: (name, folder)."""
    out = {"ver": ("Verification", cfg.fds_source_dir / "Verification"), "val": ("Validation", cfg.fds_source_dir / "Validation")}
    out |= {"lib": ("Material and fuel libraries", cfg.fds_source_dir / "Utilities" / "Input_Libraries"), "trn": ("Training", cfg.fds_source_dir / "Utilities" / "Training")}
    out |= {f"my{i}": (f"My cases: {d.name}", d) for i, d in enumerate(cfg.case_dirs)}
    return {k: (n, d.resolve()) for k, (n, d) in out.items() if d.is_dir()}


def _files(root: Path) -> list[Path]:
    """Every .fds file down to a few levels; folders with results can hold thousands of other files."""
    at, found = _seen.get(str(root), (0.0, []))
    if time.monotonic() - at < KEEP_S and found:
        return found
    found, todo = [], [(root, 0)]
    while todo:
        folder, depth = todo.pop()
        try:
            with os.scandir(folder) as entries:
                for e in entries:
                    if e.is_symlink():
                        continue
                    if e.name.lower().endswith(".fds") and e.is_file():
                        found.append(Path(e.path))
                    elif depth < DEPTH and "." not in e.name and e.is_dir():
                        todo.append((Path(e.path), depth + 1))
        except OSError:
            continue
    found.sort()
    _seen[str(root)] = (time.monotonic(), found)
    return found


def _content(path: Path) -> str:
    """The start of a file in lower case, for searching."""
    try:
        changed = path.stat().st_mtime
        if path not in _words or _words[path][0] != changed:
            with path.open("rb") as fh:
                _words[path] = (changed, fh.read(60_000).decode("utf-8", errors="replace"))
        return _words[path][1]
    except OSError:
        return ""


def search(cfg: Config, query: str = "", group: str = "", limit: int = 100) -> dict:
    """Cases whose path or text contains every word, those with the words in the path first."""
    words = query.lower().split()[:8]
    found: list[tuple[int, str, Path, Path]] = []
    groups = roots(cfg)
    for key, (_, root) in groups.items():
        if group and key != group:
            continue
        files = _files(root)
        if words:
            with ThreadPoolExecutor(8) as ex:
                texts = list(ex.map(_content, files))
        for i, f in enumerate(files):
            rel = f.relative_to(root).as_posix().lower()
            if not words:
                found.append((0, key, root, f))
            elif all(w in rel for w in words):
                found.append((0, key, root, f))
            elif all(w in rel or w in t for t in [texts[i].lower()] for w in words):
                found.append((1, key, root, f))
    found.sort(key=lambda x: x[0])
    cases = []
    for _, key, root, f in found[:limit]:
        title = re.search(r"\bTITLE\s*=\s*'([^'\n]*)'", _content(f), re.I)
        cases.append({"id": f"{key}/{f.relative_to(root).as_posix()}", "name": f.name, "group": groups[key][0],
                      "folder": f.parent.relative_to(root).as_posix().removesuffix("/FDS_Input_Files"), "title": title[1].strip()[:160] if title else ""})
    return {"groups": [{"id": k, "name": n} for k, (n, _) in groups.items()], "total": len(found), "cases": cases}


def path_of(cfg: Config, case: str) -> Path:
    """The file of a case from `search`."""
    key, _, rel = case.partition("/")
    root = roots(cfg).get(key, (None, None))[1]
    if not root or not rel or not rel.lower().endswith(".fds"):
        raise ToolError("there is no such case")
    path = root / rel
    if ".." in Path(rel).parts or not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ToolError("there is no such case")
    return path


def read(cfg: Config, case: str) -> dict:
    path = path_of(cfg, case)
    if path.stat().st_size > MAX_BYTES:
        raise ToolError(f"{path.name} is too large for the editor")
    text = path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")
    return {"name": path.name, "text": text, "companions": [p.name for p in companions(cfg, case, text)]}


def companions(cfg: Config, case: str, text: str) -> list[Path]:
    """Terrain and picture files beside the case that the text names; FDS needs a copy of them."""
    if not case:
        return []
    folder, out = path_of(cfg, case).parent, []
    names = re.findall(r"\b(?:BINARY_FILE|TERRAIN_IMAGE)\s*=\s*['\"]([^'\"/\\]+)['\"]", text, re.I)
    for name in dict.fromkeys(n.strip() for n in names):
        p = folder / name
        if p.suffix.lower() in (".bingeom", ".png", ".jpg") and p.is_file() and not p.is_symlink() and p.stat().st_size < MAX_COMPANION:
            out.append(p)
    return out
