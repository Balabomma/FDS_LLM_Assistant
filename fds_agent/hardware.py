"""Which model and context size fit this computer: a large GPU, a small GPU, or the CPU alone.

Ollama places a model by itself: on the GPU if it fits, partly on the CPU if not, wholly on the CPU without a GPU. So the
assistant runs everywhere, but a model that does not fit is slow. `plan` looks at the computer and chooses within what
config.toml allows: with prefer = "quality" the configured model wherever the memory holds it, so that the answers are the
same on every computer and only the time differs; with "speed" a small model with smaller sizes. `compute` in config.toml sets it by hand.
"""
from __future__ import annotations

import shutil
import subprocess
from functools import lru_cache
from typing import Any

from .config import Config
from .system import hidden

GB = 1e9
PER_1024_TOKENS = 0.15 * GB     # memory beside the model file per 1024 tokens of context; measured with the two default models at 32768
LIGHT_ANSWER_TOKENS = 4096
SLOW_TIMEOUT_S = 3600           # the large model on the CPU reads a long prompt for many minutes
SPARE = 3 * GB                  # main memory left for the system, the app and FDS beside a model on the CPU
LIGHT_DOC_HITS = 6              # excerpts for a question about the documentation; on a CPU the time goes into reading the prompt


@lru_cache(maxsize=1)
def gpu_memory() -> int | None:
    """Bytes of memory of the largest NVIDIA GPU, 0 if the driver lists none, None if it cannot be told.

    None covers Apple Silicon and the GPUs of other makers, which Ollama uses without this program seeing their size.
    """
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=memory.total", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10, **hidden())
    except (OSError, subprocess.SubprocessError):
        return None
    sizes = [int(x) for x in out.stdout.split() if x.isdigit()]
    return max(sizes) * 2**20 if sizes else 0


def needs(size: int, num_ctx: int) -> float:
    """Bytes a model of this file size takes when loaded with this context: an estimate."""
    return size + PER_1024_TOKENS * num_ctx / 1024


def _sizes(client: Any) -> dict[str, int]:
    """File size of each installed model, by name with and without ':latest'."""
    out: dict[str, int] = {}
    for m in getattr(client.list(), "models", None) or []:
        name, size = getattr(m, "model", None) or "", int(getattr(m, "size", 0) or 0)
        if name and size:
            out[name] = out[name.removesuffix(":latest")] = size
    return out


def _on_cpu_only(client: Any, embed_model: str) -> bool:
    """True if Ollama has put the small embedding model wholly into main memory: it found no GPU of any maker."""
    client.embed(model=embed_model, input="x")
    for m in getattr(client.ps(), "models", None) or []:
        if (getattr(m, "model", "") or "").split(":")[0] == embed_model.split(":")[0]:
            return int(getattr(m, "size_vram", 0) or 0) == 0
    return False


def _for_memory(p: dict, size: int | None, ram: int, none: dict) -> dict:
    """The light plan as the main memory of the computer allows it: a smaller context, or no model at all."""
    if not size or p["kind"] != "light":
        return p
    for ctx in dict.fromkeys((p["num_ctx"], 8192)):
        if needs(size, ctx) + SPARE <= ram:
            return p | {"num_ctx": ctx}
    return none | {"notice": f"This computer has {ram / 2**30:.0f} GB of memory and {p['model']} needs about {(needs(size, 8192) + SPARE) / GB:.0f} GB, "
                             "so no language model is used. Name a smaller model as light_model in config.toml to try one."}


def plan(cfg: Config, client: Any, vram: int | None | str = "ask", ram: int | None = None) -> dict:
    """The model and sizes for this computer.

    Args:
        cfg: The settings; `compute` is auto, gpu, cpu or none.
        client: The Ollama client.
        vram: GPU memory in bytes for a test; by default the computer is asked.
        ram: Main memory in bytes for a test; by default the computer is asked.

    Returns:
        A dictionary with ``kind`` (full, small-gpu, light, or none: answers come from the program alone), ``model``, ``num_ctx``, ``top_k``, ``answer_tokens``, ``doc_hits``,
        ``options`` for Ollama, ``timeout_s``, ``where`` (a few words for the user) and ``notice`` ('' if nothing changed).
    """
    full = {"kind": "full", "model": cfg.chat_model, "num_ctx": cfg.num_ctx, "top_k": cfg.top_k, "answer_tokens": None, "doc_hits": None, "options": {},
            "timeout_s": 600, "where": "as set in config.toml", "notice": ""}
    small = cfg.light_model or cfg.fallback_model
    light = full | {"kind": "light", "model": small, "num_ctx": min(cfg.num_ctx, cfg.light_num_ctx), "top_k": min(cfg.top_k, 3),
                    "answer_tokens": LIGHT_ANSWER_TOKENS, "timeout_s": 1800,
                    # with "quality" the small model reads as many excerpts as the large one: measured with qwen3:8b on 50
                    # questions about the guides, 47 right with twelve excerpts against 42 with six, at twice the time
                    "doc_hits": None if cfg.prefer == "quality" else LIGHT_DOC_HITS}
    slow = ("Answers take minutes instead of seconds, and this small model makes clearly more mistakes than the large one: "
            "let FDS and the model checks confirm what it writes.")
    none = full | {"kind": "none", "model": "", "where": "no language model"}
    same = full | {"kind": "full-slow", "timeout_s": SLOW_TIMEOUT_S}
    unchanged = (f"This computer cannot hold {cfg.chat_model} on its GPU, so it runs {{}}. The model, its settings and the excerpts are the same as on a large GPU, "
                 "so the answers are as good; only the time grows, to minutes per answer. Set prefer = 'speed' in config.toml for a small, quick and weaker model.")
    weaker = (f"This computer has too little memory for {cfg.chat_model} ({{:.0f}} GB needed), so {small} is used. It makes clearly more mistakes: "
              "let FDS and the model checks confirm what it writes.")
    if cfg.compute == "none":
        return none | {"notice": "config.toml says compute = 'none'."}
    if cfg.compute == "gpu":
        return full
    try:
        vram = gpu_memory() if vram == "ask" else vram
        sizes = _sizes(client)
        if ram is None:
            import psutil
            ram = psutil.virtual_memory().total
    except Exception:
        return full if cfg.compute != "cpu" else light | {"options": {"num_gpu": 0}, "where": "CPU (set in config.toml)"}
    quality = cfg.prefer == "quality" and cfg.chat_model in sizes
    need = needs(sizes[cfg.chat_model], cfg.num_ctx) + SPARE if cfg.chat_model in sizes else 0
    if cfg.compute == "cpu":
        if quality and need <= ram:
            return same | {"options": {"num_gpu": 0}, "where": "CPU (set in config.toml)", "notice": unchanged.format("on the CPU, as config.toml says")}
        return light | {"options": {"num_gpu": 0}, "where": "CPU (set in config.toml)",
                        "notice": (weaker.format(need / GB) if quality else f"Running {small} on the CPU, as config.toml says.") + " " + slow}
    try:
        if not sizes:
            return none | {"notice": f"No model is installed in Ollama. For the assistant's own words run: ollama pull {small}"}
        if small not in sizes and cfg.chat_model in sizes:     # nothing lighter is installed
            hint = f"ollama pull {small}"
            if vram and needs(sizes[cfg.chat_model], cfg.num_ctx) <= vram:
                return full | {"where": f"GPU with {vram / 2**30:.0f} GB"}
            return full | {"where": "partly or wholly on the CPU", "notice": f"{cfg.chat_model} does not fit the GPU of this computer, so answers are slow. "
                                                                           f"For a lighter model run: {hint}"} if vram is not None else full
        if vram:
            fits = lambda name, ctx: name in sizes and needs(sizes[name], ctx) <= vram
            if cfg.chat_model not in sizes or fits(cfg.chat_model, cfg.num_ctx):
                return full | {"where": f"GPU with {vram / 2**30:.0f} GB"}
            if quality and need <= ram + vram:
                return same | {"where": f"GPU with {vram / 2**30:.0f} GB and CPU", "notice": unchanged.format(f"partly on the GPU ({vram / 2**30:.0f} GB) and partly on the CPU")}
            if fits(small, light["num_ctx"]):
                return light | {"kind": "small-gpu", "timeout_s": 600, "where": f"GPU with {vram / 2**30:.0f} GB",
                                "notice": f"{cfg.chat_model} needs about {needs(sizes[cfg.chat_model], cfg.num_ctx) / GB:.0f} GB of GPU memory and this "
                                          f"computer has {vram / 2**30:.0f} GB, so {small} is used. It makes clearly more mistakes: let FDS and the "
                                          "model checks confirm what it writes. Set compute = 'gpu' in config.toml to use the large model anyway, partly on the CPU."}
            return _for_memory(light | {"where": f"mostly CPU (GPU with {vram / 2**30:.0f} GB is too small)",
                                        "notice": f"The GPU of this computer ({vram / 2**30:.0f} GB) is too small for the models, so {small} runs mostly on the CPU. {slow}"},
                               sizes.get(small), ram, none)
        if vram == 0 or _on_cpu_only(client, cfg.embed_model):
            if quality and need <= ram:
                return same | {"where": "CPU, no GPU found", "notice": unchanged.format("on the CPU")}
            return _for_memory(light | {"where": "CPU, no GPU found", "notice": f"No GPU was found, so {small} runs on the CPU. {slow}"}, sizes.get(small), ram, none)
        return full | {"where": "GPU of unknown size"}
    except Exception:       # a client that cannot say, or no Ollama yet: the settings stand, and the first question reports what is wrong
        return full


def describe(p: dict) -> str:
    """One line for the settings check."""
    if p["kind"] == "none":
        return "no language model: the assistant answers with passages of the guides, FDS's own messages and the program's checks"
    return f"{p['model']}, context {p['num_ctx']:,} tokens, {p['top_k']} excerpts per question; runs on: {p['where']}"
