import json
import sys
import threading

import numpy as np
import pytest

from fds_agent import tools as T
from fds_agent.config import ROOT, load_config

SMALL = ROOT / "agent_data" / "scratch" / "agent_small" / "agent_small.smv"
needs_case = pytest.mark.skipif(not SMALL.is_file(), reason="run eval/cases/agent_small.fds in agent_data/scratch/agent_small")


@pytest.fixture
def tools(tmp_path):
    return T.Tools(load_config(ROOT / "config.example.toml").model_copy(update={"plots_dir": tmp_path}))


@pytest.fixture
def small(tools):
    assert tools.call("set_case", {"path": str(SMALL)})["ok"]
    return tools


def test_schemas_are_plain_and_described(tools):
    for s in tools.schemas():
        f = s["function"]
        assert f["description"] and "Args:" not in f["description"]
        assert "$ref" not in json.dumps(f) and "anyOf" not in json.dumps(f)
        assert all(p["type"] and p["description"] for p in f["parameters"]["properties"].values())
    assert tools.schemas(("make_plot",))[0]["function"]["parameters"]["properties"]["kind"]["enum"][0] == "hrr"


@pytest.mark.parametrize("name,args,message", [
    ("nope", {}, "unknown tool"),
    ("hrr_summary", {}, "set_case first"),
    ("hrr_summary", {"t_start": "soon"}, "valid number"),
    ("hrr_summary", {"t_start": float("nan")}, "finite"),
    ("hrr_summary", {"extra": 1}, "not permitted"),
    ("list_outputs", {"kind": "everything"}, "'devices'"),
    ("set_case", {"path": r"\\server\share\case.smv"}, "UNC"),
    ("set_case", {"path": "//server/share"}, "UNC"),
    ("set_case", {"path": r"C:\no\such\case"}, "not found"),
])
def test_bad_calls_return_an_error(tools, name, args, message):
    r = tools.call(name, args)
    assert r["ok"] is False and message in r["error"] and r["tool_call_id"] == "t1"


@pytest.mark.skipif(sys.platform != "win32", reason="a junction is a link of Windows")
def test_links_are_rejected(tools, tmp_path):
    import _winapi
    (tmp_path / "real").mkdir()
    _winapi.CreateJunction(str(tmp_path / "real"), str(tmp_path / "link"))
    assert "links" in tools.call("set_case", {"path": str(tmp_path / "link" / "a.smv")})["error"]


def test_shrink_marks_what_was_cut():
    p = {"ok": True, "result": {"rows": [["name" * 5, i] for i in range(500)]}, "warnings": ["kept"]}
    out = T.shrink(p, 2000)
    assert len(json.dumps(out).encode()) <= 2000
    assert out["result"]["rows"][0][1] == 0 and "kept" in out["warnings"]
    assert f"first {len(out['result']['rows'])} of 500 shown" in out["warnings"][-1]
    one = T.shrink({"ok": True, "result": {"x": "y" * 5000}, "warnings": []}, 2000)
    assert one["ok"] and one["result"]["x"].startswith("yyy") and "[truncated]" in one["warnings"][0] and len(json.dumps(one).encode()) <= 2000
    none = T.shrink({"ok": True, "result": {str(i): i for i in range(900)}, "warnings": []}, 2000)
    assert none["ok"] is False and "[truncated]" in none["error"]


def test_mean_is_time_weighted_and_nan_is_ignored():
    s = T.series_stats(np.array([0.0, 1.0, 2.0, 10.0]), np.array([0.0, np.nan, 2.0, 2.0]), None, None)
    assert s["mean"] == pytest.approx(1.8) and s["max"] == 2.0 and s["time_of_max_s"] == 2.0


def test_tools_run_under_the_given_lock(tools):
    seen = []

    class Lock:
        def __enter__(self):
            seen.append("in")

        def __exit__(self, *a):
            seen.append("out")
    tools.lock = Lock()
    tools.call("case_info")
    assert seen == ["in", "out"]
    assert isinstance(T.Tools(tools.cfg).lock, type(threading.RLock()))


@needs_case
def test_small_case_matches_the_raw_files():
    from eval.check_tools import compare
    checks = compare(str(SMALL), "Panel", [0.2, 1.8, 0.8, 0.9, 0.0, 1.0], -2)
    assert len(checks) > 50 and [c for c in checks if not c.ok] == []


@needs_case
def test_every_result_fits_the_byte_limit(small):
    calls = [("case_info", {}), ("hrr_summary", {"at_times": [1, 2, 3]}), ("device_stats", {"quantity": "TEMPERATURE"}),
             ("slice_stats", {"slice_id": 0}), ("boundary_peak", {"obstruction_id": "Panel", "quantity": "wall temperature"}),
             ("device_activations", {}), ("performance", {}), ("wall_profile", {"profile_id": "Panel_T", "times": [10, 20]})]
    calls += [("list_outputs", {"kind": k.value}) for k in T.OutputKind]
    keys = {"ok", "tool_call_id", "case_chid", "fds_version", "quantity", "units", "result", "source_file", "warnings"}
    for name, args in calls:
        r = small.call(name, args)
        assert r["ok"] and set(r) == keys, (name, r)
        assert len(json.dumps(r, ensure_ascii=False).encode()) <= 2000


@needs_case
@pytest.mark.parametrize("name,args,message", [
    ("hrr_summary", {"at_times": [10000]}, "outside the data"),
    ("hrr_summary", {"t_start": 100, "t_end": 200}, "No samples"),
    ("wall_profile", {"profile_id": "Panel_T", "times": [500]}, "outside the data"),
    ("time_to_threshold", {"device_id": "Flux", "threshold": 1, "units": "C"}, "is in kW/m2"),
    ("device_stats", {"device_ids": ["none"]}, "not found"),
    ("boundary_peak", {"obstruction_id": "Panel", "quantity": "HRRPUA"}, "available: WALL TEMPERATURE"),
    ("make_plot", {"kind": "slice", "ids": ["0"], "time_s": 900}, "outside the data"),
])
def test_questions_the_case_cannot_answer(small, name, args, message):
    r = small.call(name, args)
    assert r["ok"] is False and message in r["error"]


@needs_case
@pytest.mark.parametrize("args", [
    {"kind": "hrr"}, {"kind": "devices", "ids": ["TC_low"]}, {"kind": "slice", "ids": ["0"], "time_s": 20},
    {"kind": "boundary", "ids": ["Panel"], "time_s": 20, "quantity": "wall temperature", "orientation": -2},
    {"kind": "cpu"}, {"kind": "steps"}])
def test_plots_are_files_in_the_plots_folder(small, args):
    from pathlib import Path
    f = Path(small.call("make_plot", args)["result"]["png"])
    assert f.parent == small.cfg.plots_dir and f.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


@needs_case
def test_a_filter_without_match_lists_everything(small):
    r = small.call("list_outputs", {"kind": "devices", "contains": "xyz"})
    assert r["result"]["count"] == 4 and "no ID or quantity contains 'xyz'" in r["warnings"][0]
    assert small.call("list_outputs", {"kind": "devices", "contains": "TC_"})["result"]["count"] == 2


@needs_case
def test_many_devices_become_a_table_with_the_extremes(small, monkeypatch):
    full = small.call("device_stats", {"quantity": "TEMPERATURE", "at_times": [10]})["result"]
    monkeypatch.setattr(T, "MAX_FULL_DEVICES", 1)
    table = small.call("device_stats", {"quantity": "TEMPERATURE", "at_times": [10]})["result"]
    first = dict(zip(table["columns"], table["rows"][0]))
    assert first["device_id"] == full["devices"][0]["device_id"] and first["max"] == full["devices"][0]["max"]
    assert table["rows"][0][-1] == full["devices"][0]["at_times"][0]["value"] and len(table["rows"][0]) == len(table["columns"])
    assert full["lowest_max"]["value"] == full["devices"][-1]["max"] == table["lowest_max"]["value"]


def test_a_device_named_time_does_not_hide_the_time_column():
    from types import SimpleNamespace as N
    import fds_utils
    clock, own, tc = N(id="Time", data=[0.0, 1.0]), N(id="Time", data=[0.0, 1.0]), N(id="TC", data=[20.0, 30.0])
    line = [N(id="Tree", data=[1.0]), N(id="Tree", data=[2.0])]
    index = fds_utils.device_index(N(devices=[[clock, own], tc, line]))
    assert list(index) == ["Time", "Time[2]", "TC", "Tree[1]", "Tree[2]"] and index["Time"] is clock and index["Time[2]"] is own


def test_a_run_without_a_device_file_says_so(tmp_path):
    from types import SimpleNamespace as N
    import fds_utils
    sim = N(devices=[N(id="Spr_1", data=None)], chid="s", root_path=str(tmp_path))
    with pytest.raises(ValueError, match="wrote no s_devc.csv") as e:
        fds_utils._require_devc_rows(sim)
    assert "ctrl_log" not in str(e.value)
    (tmp_path / "s_devc_ctrl_log.csv").write_text("x")
    fds_utils._device_index_cache.clear()
    with pytest.raises(ValueError, match="s_devc_ctrl_log.csv"):
        fds_utils._require_devc_rows(sim)
