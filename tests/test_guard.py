import pytest

from fds_agent import guard as g

RESULTS = {
    "t1": {"tool_call_id": "t1", "units": "kW", "result": {"max": 6479.63, "time_of_max_s": 860.002, "device": "LV1(1006.5)"}},
    "t2": {"tool_call_id": "t2", "units": "C", "result": {"max": 282.413, "y_m": 0.999999, "depth_mm": [0.0, 6.0], "orientation": 3}},
    "t3": {"tool_call_id": "t3", "units": "s where the name ends in _s", "result": {
        "total_cells": 144000, "communication_share": 0.0116402, "load_imbalance_max_over_mean": 1.25}},
    "t4": {"tool_call_id": "t4", "units": "see each device", "result": {"devices": [{"device_id": "F", "units": "kW/m2", "max": 4.49729}]}},
}
RESULTS["t5"] = {"units": "C", "result": {"columns": ["device_id", "max", "time_of_max_s"], "rows": [["A1", 1162.86, 780.001]]}}
DOCS = {1: "HRRPUA=500. gives 500 kW/m^2", 2: "The default is 10 cm."}


def check(text, **kw):
    return g.check(text, RESULTS, DOCS, **{"analysis": True} | kw)


@pytest.mark.parametrize("text", [
    "Peak 6479.63 kW [tool:t1] at 860 s [t1].", "**6,479.6 kW** [tool:t1]", "6.48 MW [tool:t1]", "6.48 × 10^3 kW [tool:t1]",
    "282 °C at y = 1.0 m [tool:t2]", "14.33 min [tool:t1]", "6-mm depth [tool:t2]", "0.6 cm [tool:t2]", "144,000 cells [tool:t3]",
    "1.16 % [tool:t3] and 1.25 [tool:t3]", "4.5 kW/m² [tool:t4]", "4.50 kW/m^2 [tool:t4]",
    "LV1(1006.5) was hottest", "1163 °C at 780 s [tool:t5]", "| Peak (kW) | time |\n|---|---|\n| 6480 [tool:t1] | 860.0 [tool:t1] |", "FDS 6.11.0 and version 6.7.5",
    "`6479.63` kW [tool:t1]", "$6479.63\\,\\text{kW}$ [tool:t1]"])
def test_supported_numbers_pass(text):
    assert check(text) == []


@pytest.mark.parametrize("text,problem", [
    ("6500 kW [tool:t1]", "6500 kW: not in any"), ("6 MW [tool:t1]", "6 MW: not in any"), ("860 kW [tool:t1]", "not in any"),
    ("282 K [tool:t2]", "not in any"), ("3 °C [tool:t2]", "not in any"), ("6479.63 kW", "cite it with [tool:t1]"),
    ("6479.63 kW [tool:t2]", "cite it with [tool:t1]"), ("from 200 to 282 °C [tool:t2]", "200: not in any"),
    ("| max |\n| 7000 |", "7000: not"), ("ratio 1.7", "1.7: not"), ("ok [tool:t9]", "[tool:t9] is not"), ("780 °C [tool:t5]", "not in any"), ("ok [doc:7]", "[doc:7] does not"),
    ("-282 °C [tool:t2]", "-282 °C: not"), ("6479.63 kW\n\nSee [tool:t1]", "cite it")])
def test_unsupported_numbers_are_named(text, problem):
    assert any(problem in p for p in check(text))


def test_every_wrong_number_is_reported_once():
    assert len(check("999 kW, 888 kW and 999 kW [tool:t1]")) == 2


def test_numbers_of_the_question_only_in_a_denial():
    q = "Was it above 5000 kW at 900 s?"
    assert check("There is no output at 900 s.", question=q) == []
    assert check("Yes, it was 5000 kW.", question=q) != []
    assert check("It was 5000 kW. That is not surprising.", question=q) != []


def test_documentation_numbers():
    assert check("Set 500 kW/m² [doc:1]. The default is 0.1 m [doc:2].", analysis=False) == []
    assert "cite it with [doc:2]" in check("The default is 10 cm.", analysis=False)[0]
    assert check("The default is 20 cm [doc:2].", analysis=False) != []
    assert check("a 3 m room, see Section 6.3.4", given="room of 3 m", analysis=False) == []


def test_citations_are_normalised():
    assert g.normalise_citations("[t1, t2] [Tool:T3] [doc 1, 2] [docs: 4]") == "[tool:t1][tool:t2] [tool:t3] [doc:1][doc:2] [doc:4]"
