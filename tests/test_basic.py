"""Answers without a language model."""
from types import SimpleNamespace as NS

from fds_agent import basic, hardware
from fds_agent.config import load_config

TABLE = "FDS User's Guide | SURF\nTable: Surface properties\nKeyword | Type | Description | Units | Default\nADIABATIC | Logical | Section 8.2.3 |  | F\nHRRPUA | Real | Section 9.1 | kW/m2 | 0"


class Search:
    def __init__(self, texts):
        self.texts, self.asked = texts, []

    def search(self, query, k, doc_types=None):
        self.asked.append(query)
        return [NS(chunk=NS(text=t), citation=f"Guide, p. {n}") for n, t in enumerate(self.texts[:k], 1)]


def ask(message, search=None, check=None, findings=None):
    return basic.answer(load_config(), message, "Ollama is not running.", lambda: search or Search([TABLE]), check or (lambda text: {"passed": True, "cells": 1000, "fds_version": "6.11.0"}),
                        findings or (lambda text: []))


def test_a_question_gets_the_passages_and_the_rows_it_names():
    text = ask("What does HRRPUA mean?")
    assert text.startswith("**Answered without a language model.** Ollama is not running.")
    assert "Guide, p. 1" in text and "HRRPUA | Real | Section 9.1 | kW/m2 | 0" in text and "ADIABATIC" not in text
    assert "No passage" in ask("xyz", Search([]))


def test_a_pasted_input_gets_what_fds_and_the_checks_say():
    script = "Fix this:\n&HEAD CHID='a' /\n&MESH IJK=5,5,5, XB=0,1,0,1,0,1 /\n&TAIL /\n```"
    seen = []
    text = ask(script, check=lambda t: seen.append(t) or {"passed": False, "messages": ["ERROR(314): SURF BED Must have a REAC line"]},
               findings=lambda t: [{"line": 0, "severity": "warning", "text": "no fuel"}, {"line": 2, "severity": "error", "text": "bad mesh"}])
    assert seen[0].startswith("&HEAD") and "```" not in seen[0] and "Fix this" not in seen[0]
    assert "FDS stops with" in text and "ERROR(314)" in text and "- the file (warning): no fuel" in text and "- line 2 (error): bad mesh" in text
    good = ask(script)
    assert "accepts the input** (1,000 cells)" in good and "found nothing" in good
    assert "FDS has not read the input" in ask(script, check=lambda t: {"approve": "This input has 3,000,000 cells."})


def test_a_computer_with_little_memory_gets_a_smaller_context_or_no_model():
    class Ollama:
        def list(self):
            return NS(models=[NS(model="big:30b", size=18.6e9), NS(model="small:8b", size=4.9e9)])
    cfg = load_config().model_copy(update={"chat_model": "big:30b", "fallback_model": "small:8b", "compute": "auto", "prefer": "speed", "light_model": None, "light_num_ctx": 16384, "num_ctx": 32768})
    plan = lambda gb: hardware.plan(cfg, Ollama(), 0, int(gb * 2**30))
    assert (plan(32)["kind"], plan(32)["num_ctx"]) == ("light", 16384)
    assert (plan(9.5)["kind"], plan(9.5)["num_ctx"]) == ("light", 8192)
    assert plan(4)["kind"] == "none" and "light_model" in plan(4)["notice"]
    assert hardware.plan(cfg.model_copy(update={"compute": "none"}), Ollama(), 24 * 2**30)["kind"] == "none"
    empty = NS(list=lambda: NS(models=[]))
    assert hardware.plan(cfg, empty, 0, 32 * 2**30)["kind"] == "none"
