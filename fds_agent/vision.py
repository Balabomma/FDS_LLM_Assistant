"""Room names on a scanned floor plan, read by a vision model of the local Ollama server.

Optional and off unless ``vision_model`` is set. The model only names rooms: walls, doors and windows are measured by the
program (``pdfplan``), because a model places them by eye and gets sizes and counts wrong.
"""
from __future__ import annotations

import json
import re
from typing import Any

MAX_NAMES = 40
ASK = ("This is an architectural floor plan. List the room names that are written on it, each once for every place where "
       "it is written, with the box around the written name in pixels of the picture. Write no name that is not on the plan.")
FORM = {"type": "object", "required": ["rooms"], "properties": {"rooms": {"type": "array", "maxItems": MAX_NAMES, "items": {
    "type": "object", "required": ["name", "bbox_2d"],
    "properties": {"name": {"type": "string"}, "bbox_2d": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4}}}}}}


def room_names(png: bytes, width: int, height: int, model: str, client: Any = None, timeout: float = 300.0) -> list[tuple[str, float, float]]:
    """The names written in the rooms, each with the middle of its place as fractions of the width and of the height from the top.

    Args:
        png: The picture of the plan.
        width: Its width in pixels.
        height: Its height in pixels.
        model: The vision model in Ollama.
        client: An Ollama client; made for the local server if not given.
        timeout: Seconds to wait for the model.

    Returns:
        (name, x, y) for each name; none if the answer could not be read.
    """
    if client is None:
        import ollama
        from .config import OLLAMA_HOST
        client = ollama.Client(OLLAMA_HOST, trust_env=False, timeout=timeout)
    r = client.chat(model=model, messages=[{"role": "user", "content": ASK, "images": [png]}], format=FORM, keep_alive=0,
                    options={"temperature": 0, "num_predict": 900, "num_ctx": 8192})
    try:
        rooms = json.loads(r["message"]["content"])["rooms"]
    except (ValueError, KeyError, TypeError):
        return []
    out, seen = [], set()
    for room in rooms if isinstance(rooms, list) else []:
        box = room.get("bbox_2d") if isinstance(room, dict) else None
        name = " ".join(str(room.get("name", "")).split()) if isinstance(room, dict) else ""
        if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box)):
            continue
        if not re.fullmatch(r"[\w .,&/()'+-]{2,40}", name) or not re.search(r"[^\W\d_]{2}", name):
            continue
        x, y = (box[0] + box[2]) / 2 / width, (box[1] + box[3]) / 2 / height
        key = (name.lower(), round(x, 1), round(y, 1))
        if 0 <= x <= 1 and 0 <= y <= 1 and key not in seen:      # a model that repeats itself gives the same box again
            seen.add(key)
            out.append((name, x, y))
    return out[:MAX_NAMES]
