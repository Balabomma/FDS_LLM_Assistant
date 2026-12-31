"""The model and sizes that fit a computer: a large GPU, a small one, or the CPU alone."""
from types import SimpleNamespace as NS

from fds_agent import hardware
from fds_agent.config import load_config

GIB = 2**30


class Ollama:
    def __init__(self, vram_of_embedder=1, models=(("big:30b", 18.6e9), ("small:8b", 4.9e9), ("embed:latest", 0.3e9))):
        self.models, self.vram = models, vram_of_embedder

    def list(self):
        return NS(models=[NS(model=n, size=s) for n, s in self.models])

    def embed(self, model, input):
        return NS()

    def ps(self):
        return NS(models=[NS(model="embed:latest", size_vram=self.vram)])


def cfg(**kw):
    return load_config().model_copy(update={"chat_model": "big:30b", "fallback_model": "small:8b", "embed_model": "embed", "num_ctx": 32768,
                                            "top_k": 5, "compute": "auto", "prefer": "speed", "light_model": None, "light_num_ctx": 16384} | kw)


def test_a_gpu_that_holds_the_large_model_changes_nothing():
    p = hardware.plan(cfg(), Ollama(), 24 * GIB)
    assert (p["kind"], p["model"], p["num_ctx"], p["top_k"], p["notice"], p["options"]) == ("full", "big:30b", 32768, 5, "", {})


def test_a_small_gpu_gets_the_small_model_and_says_so():
    p = hardware.plan(cfg(), Ollama(), 8 * GIB)
    assert (p["kind"], p["model"], p["num_ctx"], p["top_k"], p["answer_tokens"]) == ("small-gpu", "small:8b", 16384, 3, 4096)
    assert "8 GB" in p["notice"] and "small:8b" in p["notice"] and "compute = 'gpu'" in p["notice"]


def test_without_a_gpu_the_small_model_runs_on_the_cpu_with_more_time():
    for vram, client in ((0, Ollama()), (None, Ollama(vram_of_embedder=0)), (3 * GIB, Ollama())):
        p = hardware.plan(cfg(), client, vram, 32 * GIB)         # the main memory is given: the test must not depend on the computer
        assert (p["kind"], p["model"], p["timeout_s"]) == ("light", "small:8b", 1800) and "minutes" in p["notice"], vram
    assert hardware.plan(cfg(), Ollama(vram_of_embedder=5), None)["kind"] == "full"        # a GPU that this program cannot size


def test_the_setting_decides_when_it_is_given():
    assert hardware.plan(cfg(compute="gpu"), Ollama(), 0)["kind"] == "full"
    p = hardware.plan(cfg(compute="cpu", light_model="other:7b"), Ollama(), 24 * GIB)
    assert (p["kind"], p["model"], p["options"]) == ("light", "other:7b", {"num_gpu": 0})


def test_nothing_lighter_installed_and_a_client_that_cannot_say():
    only_big = Ollama(models=(("big:30b", 18.6e9),))
    p = hardware.plan(cfg(), only_big, 8 * GIB)
    assert p["model"] == "big:30b" and "ollama pull small:8b" in p["notice"]
    assert hardware.plan(cfg(), object(), 8 * GIB)["kind"] == "full"       # no Ollama yet: the settings stand


def test_the_estimate_matches_what_the_two_default_models_took():
    # measured with Ollama at 32768 tokens of context: 23.6 GB for an 18.56 GB file, 9.54 GB for a 4.92 GB file
    assert abs(hardware.needs(18.56e9, 32768) - 23.6e9) < 0.5e9 and abs(hardware.needs(4.92e9, 32768) - 9.54e9) < 0.5e9


def test_quality_keeps_the_same_model_and_settings_wherever_the_memory_holds_it():
    q = cfg(prefer="quality")
    full = hardware.plan(q, Ollama(), 24 * GIB, 64 * GIB)
    for vram, ram, where in ((8 * GIB, 32 * GIB, "partly"), (0, 32 * GIB, "on the CPU"), (None, 32 * GIB, "on the CPU")):
        p = hardware.plan(q, Ollama(vram_of_embedder=0), vram, ram)
        assert p["kind"] == "full-slow" and where in p["notice"] and "prefer = 'speed'" in p["notice"], vram
        assert all(p[k] == full[k] for k in ("model", "num_ctx", "top_k", "answer_tokens", "doc_hits", "options")) and p["timeout_s"] == 3600
    assert full["kind"] == "full" and full["notice"] == ""
    assert hardware.plan(q, Ollama(), 8 * GIB, 16 * GIB)["kind"] == "small-gpu"         # too little memory for the large model
    assert hardware.plan(q, Ollama(), 0, 16 * GIB)["kind"] == "light"
    p = hardware.plan(cfg(prefer="quality", compute="cpu"), Ollama(), 24 * GIB, 64 * GIB)
    assert (p["kind"], p["model"], p["options"]) == ("full-slow", "big:30b", {"num_gpu": 0})
    p = hardware.plan(cfg(prefer="quality", compute="cpu"), Ollama(), 24 * GIB, 16 * GIB)
    assert p["model"] == "small:8b" and "too little memory" in p["notice"]
