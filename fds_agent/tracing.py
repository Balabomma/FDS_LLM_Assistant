"""One JSON line per turn in logs/trace_YYYYMMDD.jsonl."""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime
from pathlib import Path

_lock = threading.Lock()


def digest(*parts) -> str:
    """SHA-256 of the prompt and tool definitions, to tell which version produced an answer."""
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def write(log_dir: Path, record: dict) -> Path:
    """Append one record and return the file."""
    now = datetime.now().astimezone()
    path = log_dir / f"trace_{now:%Y%m%d}.jsonl"
    line = json.dumps({"time": now.isoformat(timespec="milliseconds")} | record, ensure_ascii=False, default=str)
    with _lock:
        log_dir.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    return path
