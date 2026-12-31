import json
import os
from types import SimpleNamespace as NS

import ollama
import pytest

from fds_agent import agent as A, prompts
from fds_agent.config import ROOT, load_config
from fds_agent.system import find_fds
from fds_agent.tools import Toolset

CFG = load_config(ROOT / "config.example.toml").model_copy(update=find_fds() | {"attempts": 1})      # the scripted replies below are those of one draft
FAKE_FDS = "import sys; t=open(sys.argv[-1]).read(); print(' Revision : FDS-6.11.0-x'); print('ERROR(101): Problem with SURF' if 'BAD' in t else 'STOP: Set-up only')"
GOOD = "&HEAD CHID='x' /\n&MESH IJK=5,5,5, XB=0,1,0,1,0,1 /\n&TIME T_END=9. /\n&TAIL /"


class Analysis(Toolset):
    NAMES = ("set_case", "case_info", "list_outputs", *A._TOOL_WORDS)
    path = r"C:\cases\demo.smv"

    def __init__(self, cfg):
        self.NAMES = ("hrr_summary",)
        super().__init__(cfg)

    def schemas(self, names=None):
        return super().schemas([n for n in names or self.NAMES if n in self.NAMES])

    def hrr_summary(self, column: str = "HRR") -> dict:
        """HRR.

        Args:
            column: Column.
        """
        return {"units": "kW", "fds_version": "FDS-6.11.0-x", "result": {"max": 512.25, "time_of_max_s": 30.0}}


class Retriever:
    chunks = []
    def __init__(self, version="6.11.0"):
        chunk = NS(id="c1", text="HRRPUA is on SURF. Default 10 cm.", source="FDS User's Guide", fds_version=version, group="SURF")
        self.hit, self.by_id = NS(chunk=chunk, citation="FDS User's Guide, 9.1"), {"c1": chunk}
        self.tables = {"HRRPUA": ["c1"], "ID": ["c1"]}

    def search(self, query, k=None, doc_types=None):
        return [self.hit]

    def recipes(self, request, n=3):
        return []


class Model:
    """Replays replies: text, or a list of (tool, arguments)."""

    def __init__(self, *replies, caps=("tools",), missing=()):
        self.replies, self.caps, self.missing, self.seen = list(replies), caps, missing, []

    def show(self, model):
        if model in self.missing:
            raise ollama.ResponseError("not found", 404)
        return NS(capabilities=self.caps)

    def chat(self, **kw):
        self.seen.append(json.loads(json.dumps(kw)))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        calls = [NS(function=NS(name=n, arguments=a)) for n, a in r] if isinstance(r, list) else None
        return NS(message=NS(content="" if calls else r, tool_calls=calls), prompt_eval_count=10, eval_count=5, done_reason="stop")


def make(tmp_path, *replies, retriever=None, **kw):
    import sys
    cfg = CFG.model_copy(update={"scratch_dir": tmp_path / "scratch", "log_dir": tmp_path / "logs",
                                 "fds_command": [sys.executable, "-c", FAKE_FDS]})
    a = A.Agent(cfg, tools=Analysis(cfg), client=Model(*replies, **kw), retriever=retriever or Retriever(), seed=7)
    a.fds._env = dict(os.environ)
    return a


def traces(a):
    return [json.loads(x) for x in a.trace_file.read_text(encoding="utf-8").splitlines()]


# ── routing ──

@pytest.mark.parametrize("text,mode", [
    ("What does DT_DEVC do?", "doc_qa"), ("How do I align meshes?", "doc_qa"), ("Which namelist group holds HRRPUA?", "doc_qa"),
    ("Write an FDS input for a room fire", "generate"), ("fix this\n&HEAD CHID='x' /", "generate"), ("check room.fds", "generate"),
    ("What was the peak HRR?", "analyse"), ("Plot TC_1", "analyse"), ("When did the sprinkler activate?", "analyse"),
    ("Has the run finished?", "analyse"), ("hello", None)])
def test_rules(text, mode):
    assert A.route_by_rules(text, True) == mode


def test_unclear_messages_are_routed_by_the_model(tmp_path):
    a = make(tmp_path, '{"mode": "analyse"}', "Nothing to report.")
    assert a.ask("and at the end?").mode == "analyse"
    assert traces(a)[0]["routed_by"] == "model" and a.client.seen[0]["options"]["num_ctx"] == CFG.num_ctx


@pytest.mark.parametrize("text", ["", "peak temperature profile inside the panel wall, sprinkler activation, slice, cpu load and a plot of hrr"])
def test_at_most_six_analysis_tools(text):
    for loaded in (True, False):
        names = A.analysis_tools(text, loaded)
        assert len(names) == len(set(names)) <= 6 and names[1] == "list_outputs"
    assert A.analysis_tools(r"load D:\x\a.smv", True)[0] == "set_case"
    assert "wall_profile" in A.analysis_tools("temperature profile through the depth", True)


# ── recovery ──

SCHEMAS = [{"function": {"name": "f", "parameters": {"properties": {"a": {"type": "string"}, "n": {"type": "integer"}}}}}]


@pytest.mark.parametrize("text", [
    "<tool_call>\n<function=f>\n<parameter=a>\nx\ny\n</parameter>\n<parameter=n>\n3\n</parameter>\n</function>\n</tool_call>",
    "I will look.\n<function=f>\n<parameter=a>x\ny</parameter><parameter=n>3</parameter>\n</function>"])
def test_qwen_calls_are_recovered(text):
    assert A.recover_calls(text, SCHEMAS) == [("f", {"a": "x\ny", "n": "3"})]


def test_json_calls_are_recovered():
    for text in ('{"name": "f", "parameters": {"n": 3}}', '<tool_call>{"name": "f", "arguments": {"n": 3}}</tool_call>'):
        assert A.recover_calls(text, SCHEMAS) == [("f", {"n": 3})]


@pytest.mark.parametrize("text", [
    "plain text", "<function=g>\n</function>", "<function=f>\n<parameter=z>1</parameter>\n</function>", "<function=f>\n<parameter=a>1",
    "<function=f>\n</function>\nand then some more text", '{"name": "g", "parameters": {}}', '{"name": "f", "parameters": 3}', "{broken}"])
def test_anything_else_is_not_a_call(text):
    assert A.recover_calls(text, SCHEMAS) == []


def test_arguments_are_tidied():
    props = {"ids": {"type": "array", "items": {"type": "string"}}, "t": {"type": "number"}, "s": {"type": "string"}}
    assert A.tidy_arguments({"ids": '["a", "b"]', "t": "null", "s": ""}, props) == {"ids": ["a", "b"], "s": ""}
    assert A.tidy_arguments({"ids": "a, b", "t": None}, props) == {"ids": ["a", "b"]}
    assert A.tidy_arguments({"ids": 0}, props) == {"ids": ["0"]}


# ── turns ──

def test_a_cited_answer_and_its_trace(tmp_path):
    a = make(tmp_path, [("hrr_summary", {})], "The peak is 512.25 kW [t1].")
    r = a.ask("What was the peak HRR?")
    assert r.text == "The peak is 512.25 kW [tool:t1]." and r.problems == []
    t = traces(a)[0]
    assert t["tool_calls"][0] | {"duration_s": 0} == {"id": "t1", "name": "hrr_summary", "arguments": {}, "recovered": False,
                                                    "output": a.results["t1"], "duration_s": 0}
    assert t["model"] == CFG.chat_model and t["options"]["seed"] == 7 and len(t["prompt_hash"]) == 64
    assert t["answer"] == r.text and t["guard"] == {"problems": [], "corrections": 0} and t["duration_s"] >= 0
    sent = a.client.seen[1]
    assert sent["messages"][-1]["role"] == "tool" and sent["messages"][-1]["tool_name"] == "hrr_summary"
    assert sent["keep_alive"] == "30m" and sent["options"]["top_p"] == 0.8 and "think" not in sent


def test_wrong_numbers_are_sent_back_then_flagged(tmp_path):
    a = make(tmp_path, [("hrr_summary", {})], "600 kW [tool:t1]", "512.25 kW [tool:t1]")
    r = a.ask("What was the peak HRR?")
    assert r.text == "512.25 kW [tool:t1]" and "600 kW" in a.client.seen[2]["messages"][-1]["content"]
    assert traces(a)[0]["rejected"][0]["answer"] == "600 kW [tool:t1]"
    assert not any("600" in json.dumps(m) for m in a.turns[0])
    a = make(tmp_path, "600 kW", "600 kW", "600 kW")
    assert "Not verified" in a.ask("What was the peak HRR?").text


def test_calls_in_text_are_logged_as_recovered(tmp_path):
    a = make(tmp_path, "<function=hrr_summary>\n</function>", "512 kW [tool:t1]")
    assert a.ask("What was the peak HRR?").calls[0]["recovered"] is True


def test_tool_steps_are_limited(tmp_path):
    a = make(tmp_path, *[[("hrr_summary", {}), ("nope", {})]] * 4, "512 kW [tool:t1]")
    r = a.ask("What was the peak HRR?")
    assert len(r.calls) == CFG.max_tool_steps and a.client.seen[-1]["tools"] is None
    assert "not available" in r.calls[1]["output"]["error"]


def test_a_failure_is_traced(tmp_path):
    a = make(tmp_path, ConnectionError("gone"))
    with pytest.raises(ConnectionError):
        a.ask("What was the peak HRR?")
    assert traces(a)[0]["error"] == "ConnectionError: gone"


def test_documentation_answers_need_a_source_and_warn_about_versions(tmp_path):
    a = make(tmp_path, "HRRPUA on SURF.", "HRRPUA on SURF [doc:1].", retriever=Retriever("6.7.5"))
    r = a.ask("What does HRRPUA do?")
    assert "Sources:\n- [doc:1] FDS User's Guide, 9.1" in r.text and "describe FDS 6.7.5, not 6.11.0" in r.text
    assert "HRRPUA is on SURF." in a.client.seen[0]["messages"][-1]["content"]


def test_fallback_model_and_thinking(tmp_path):
    a = make(tmp_path, "x [doc:1]", missing=(CFG.chat_model,), caps=("tools", "thinking"))
    assert a.model == CFG.fallback_model and "not installed" in a.notice
    a.ask("What does HRRPUA do?")
    assert a.client.seen[0]["think"] is False


def test_old_turns_are_dropped_before_the_context_is_full(tmp_path):
    a = make(tmp_path)
    a.turns = [[{"role": "user", "content": str(i) * 20_000}] for i in range(6)]
    kept = a._history(2000)
    assert 0 < len(kept) < 6 and kept[-1]["content"][0] == "5"


# ── input files ──

NOTHING = '{"fire_kW": null, "burner_sides_m": null, "openings": []}'


def test_the_program_corrects_what_it_can_work_out(tmp_path):
    def room(q):
        return GOOD.replace("&TAIL /", f"&SURF ID='F', HRRPUA={q} /\n&VENT XB=0,.5,0,.5,0,0, SURF_ID='F' /\n&TAIL /")
    want = '{"fire_kW": 100, "burner_sides_m": [0.5, 0.5], "openings": []}'
    a = make(tmp_path, [("write_fds", {"name": "x", "text": room(100)})], [("run_fds_check", {"name": "x"})], want, "Done.")
    r = a.ask("Write an FDS input for a box with a 100 kW fire of 0.5 m x 0.5 m")
    assert "corrected_by_the_program" in a.client.seen[-1]["messages"][-1]["content"]
    assert r.text.startswith("**FDS accepted") and "100 kW" in r.text and "HRRPUA=400" in r.text
    assert "The program corrected these lines" in r.text and a.client.replies == [] and traces(a)[0]["mismatches"] == []


def test_a_mismatch_that_stays_is_stated_above_the_text(tmp_path):
    step = [[("write_fds", {"name": "x", "text": GOOD, "overwrite": True})], [("run_fds_check", {"name": "x"})]]
    want = '{"fire_kW": 100, "burner_sides_m": null, "openings": []}'
    a = make(tmp_path, *step, want, "Matches exactly.", *([*step, "Matches exactly."] * 3))
    r = a.ask("Write an FDS input for a box with a 100 kW fire")
    assert "the total fire is 0 kW, requested 100 kW" in a.client.seen[4]["messages"][-1]["content"]
    assert r.text.startswith("**DOES NOT MATCH YOUR REQUEST**") and traces(a)[0]["mismatches"]


PASTED = GOOD.replace("&TAIL /", "&SURF ID='F', HRRPUA=400.\n&VENT XB=0,.5,0,.5,0,0, SURF_ID='F' /\n&TAIL /")
MOVED = PASTED.replace("HRRPUA=400.", "HRRPUA=400. /").replace("XB=0,.5,0,.5,0,0", "XB=0,.5,0,0,0,.5")


@pytest.mark.parametrize("words, kept", [("Fix this input file:", False), ("Why does this fail?", False), ("Fix this and move the burner to the wall:", True)])
def test_a_repair_leaves_the_other_lines_alone(tmp_path, words, kept):
    a = make(tmp_path, [("write_fds", {"name": "x", "text": MOVED})], [("run_fds_check", {"name": "x"})], "Done.", "Done.", "Done.")
    r = a.ask(f"{words}\n{PASTED}")
    text = open(r.checked_file, encoding="utf-8").read()
    assert ("XB=0,.5,0,0,0,.5" in text) is kept and "HRRPUA=400. /" in text
    assert ("put them back" in r.text) is not kept


def test_a_line_that_the_model_changes_again_is_put_back_again(tmp_path):
    a = make(tmp_path, [("write_fds", {"name": "x", "text": MOVED})], [("run_fds_check", {"name": "x"})],
             [("write_fds", {"name": "x", "text": MOVED, "overwrite": True})], [("run_fds_check", {"name": "x"})], "Done.", "Done.", "Done.")
    r = a.ask(f"Fix this input file:\n{PASTED}")
    text = open(r.checked_file, encoding="utf-8").read()
    assert "XB=0,.5,0,.5,0,0" in text and "HRRPUA=400. /" in text and "put them back" in r.text


def test_names_in_an_example_must_match():
    text = "```\n&HOLE XB=1,1.1,2,3,0,2, DEVC_ID='{}' /\n```\nand\n```\n&DEVC XYZ=1,2,1, ID='sensor', QUANTITY='TEMPERATURE', SETPOINT=300. /\n```"
    assert "has ID='sensor'" in A.unmatched(text.format("window"))[0] and A.unmatched(text.format("sensor")) == []
    assert A.unmatched("&HOLE XB=1,1.1,2,3,0,2, DEVC_ID='window' /") == []       # an excerpt, not a whole input
    assert A.unmatched(text.format("window") + "\n&HOLE XB=1,1.1,2,3,0,2, DEVC_ID='sensor' /") == []
    assert A.unmatched("&MESH IJK=5,5,5, XB=... ' /\n&DEVC ID='a' /") == []


def test_missing_thermocouples_are_reported():
    from fds_agent.fds_runner import scan, settings
    want = A.stated_words("a tree of four thermocouples at 0.5, 1.0, 1.5 and 2.5 m", {})
    line = "&DEVC ID='T', XYZ=1,1,1, QUANTITY='THERMOCOUPLE' /\n"
    said = lambda text: [p for p in A.setting_mismatches(want, settings(scan(text))) if "temperature" in p]
    assert want["thermometers"] == 4 and "has 1 devices" in said(line)[0] and said(line * 4) == []
    assert said("&DEVC ID='T', XB=1,1,1,1,0.5,2.5, POINTS=4, QUANTITY='TEMPERATURE' /\n") == []
    assert "thermometers" not in A.stated_words("use 3 mm thermocouples", {}) and "thermometers" not in A.stated_words("add 2 thermocouple trees", {})


def test_changed_lines_of_a_repair():
    assert A.needless_changes(PASTED, MOVED) == [("&VENT XB=0,.5,0,.5,0,0, SURF_ID='F' /", "&VENT XB=0,.5,0,0,0,.5, SURF_ID='F' /")]
    assert A.needless_changes(GOOD, GOOD.replace("IJK=5,5,5,", "IJK=5,5,5, ")) == []


def test_two_meshes_side_by_side_are_one_room():
    from fds_agent.correct import correct
    from fds_agent.fds_runner import contents, scan
    text = ("&MESH IJK=30,30,24, XB=0,3,0,3,0,2.4 /\n&MESH IJK=30,30,24, XB=3,6,0,3,0,2.4 /\n"
            "&VENT XB=6,6,1,2,0,2.4, SURF_ID='OPEN' /\n")
    want = {"openings": [{"width_m": 1, "height_m": 2}]}
    off = A.mismatches(want, contents(scan(text)))
    assert "use &VENT XB=6,6,1,2,0,2, SURF_ID='OPEN' /" in off[0]
    assert A.mismatches(want, contents(scan(correct(text, off, want)))) == []
    for other in (text.replace("IJK=30,30,24, XB=3", "IJK=15,15,12, XB=3"), text.replace("XB=3,6,0,3,0,2.4", "XB=3,6,0,3,0,1.2").replace("IJK=30,30,24, XB=3", "IJK=30,30,12, XB=3")):
        assert "mesh_m" not in contents(scan(other))         # different cells, or not a box


def test_mismatches():
    from fds_agent.fds_runner import contents, scan
    found = contents(scan(prompts.EXAMPLE))
    ok = {"fire_kW": 150, "burner_sides_m": [0.5, 0.5], "openings": [{"width_m": 1.2, "height_m": 1.0}, {"width_m": 0.9, "height_m": 2.1}]}
    assert A.mismatches(ok, found) == [] and A.mismatches({}, found) == [] and A.mismatches({"unread": True}, found) == []
    bad = A.mismatches({"fire_kW": 200, "burner_sides_m": [1, 0.5], "openings": [{"width_m": 2.1, "height_m": 0.9}]}, found)
    assert len(bad) == 3 and "no opening is 2.1 m wide and 0.9 m high" in bad[2]


def test_a_misread_request_does_not_steer_the_file():
    before = {"fire_kW": 100, "burner_sides_m": [0.5, 0.5], "openings": [{"width_m": 1, "height_m": 2}]}
    assert A.stated_only(before, "Change the burner to 200 kW", before) == before | {"fire_kW": 200.0}
    assert A.stated_only(before, "Use a finer mesh", before) == before
    assert A.stated_only(before | {"fire_kW": 1200}, "a 1.2 MW fire", {})["fire_kW"] == 1200
    odd = A.stated_only({"fire_kW": 300, "burner_sides_m": [2, 2], "openings": [{"width_m": 9, "height_m": 9}]}, "a room", {})
    assert odd == {"fire_kW": None, "burner_sides_m": None, "openings": []}


def test_settings_are_compared_with_the_request():
    from fds_agent.fds_runner import scan, settings
    text = """&MESH IJK=20,20,24, XB=0,2,0,2,0,2.4 /
&MESH IJK=20,20,24, XB=2,4,0,2,0,2.4 /
&TIME T_END=60. /
&MISC TMPA=5. /
&MATL ID='BOARD 7', CONDUCTIVITY=0.48, SPECIFIC_HEAT=0.84, DENSITY=1440. /
&MATL ID='R', CONDUCTIVITY_RAMP='K', SPECIFIC_HEAT=1., DENSITY=500. /
&SURF ID='W', MATL_ID='BOARD 7', THICKNESS=0.012 /"""
    found = settings(scan(text))
    board = {"conductivity": 0.48, "density": 1440, "specific_heat": 0.84, "thickness_m": 0.012}
    ok = {"duration_s": 60, "cell_m": 0.1, "mesh_count": 2, "ambient_C": 5, "materials": [board, board | {"density": 500, "specific_heat": 1, "conductivity": 9}]}
    assert A.setting_mismatches(ok, found) == [] and A.setting_mismatches({}, found) == []
    bad = A.setting_mismatches({"duration_s": 120, "cell_m": 0.2, "mesh_count": 1, "ambient_C": 0, "materials": [board | {"density": 1000, "thickness_m": 0.0125}]}, found)
    assert len(bad) == 6 and "set T_END" in bad[0] and "THICKNESS=0.0125" in bad[5]
    default = settings(scan("&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /"))
    assert default["duration_s"] == 1 and default["ambient_C"] == 20
    assert "mesh_count" not in settings(scan("&MESH IJK=10,10,10, XB=0,1,0,1,0,1, MULT_ID='M' /\n&MULT ID='M', N_UPPER=3, DX=1 /"))
    assert "cell_sizes_m" not in settings(scan("&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&TRNX CC=.5, PC=.4 /"))
    assert settings(scan("&TIME T_BEGIN=-10, T_END=50 /"))["duration_s"] == 60


def test_misread_settings_do_not_steer_the_file():
    m = "Two meshes, 5 min, 10 cm cells, 5 °C ambient, walls of 12 mm board with 0.48 W/m/K, 1440 kg/m3 and 840 J/kg/K"
    right = {"duration_s": 300, "cell_m": 0.1, "mesh_count": 2, "ambient_C": 5,
             "materials": [{"conductivity": 0.48, "density": 1440, "specific_heat": 0.84, "thickness_m": 0.012}]}
    kept = A.stated_only(right, m, {})
    assert {k: kept[k] for k in right} == right
    wrong = {"duration_s": 200, "cell_m": 0.2, "mesh_count": 3, "ambient_C": 20, "materials": [right["materials"][0] | {"density": 700}]}
    kept = A.stated_only(wrong, m, {})
    assert not any(kept[k] for k in wrong)
    assert A.stated_only(right, "Add a door", right)["materials"] == right["materials"]


def test_a_wrong_duration_is_corrected(tmp_path):
    want = '{"fire_kW": null, "burner_sides_m": null, "openings": [], "duration_s": 60}'
    a = make(tmp_path, [("write_fds", {"name": "x", "text": GOOD})], [("run_fds_check", {"name": "x"})], want, "Done.")
    r = a.ask("Write an FDS input for a box and simulate 60 s")
    assert r.text.startswith("**FDS accepted") and "T_END=60" in r.text


@pytest.mark.parametrize("vents", [
    "&VENT XB=2.5,3.0,1.0,1.0,0,0, SURF_ID='F' /\n&VENT XB=3,3,0.5,2.5,0,2.4, SURF_ID='OPEN' /",       # a line; a door too large
    "&VENT XB=2.75,3.25,1,1.5,0,0, SURF_ID='F' /", ""])
def test_suggested_records_are_right(vents):
    """Putting in the suggested records must leave nothing to correct."""
    import re
    from fds_agent.fds_runner import contents, scan
    want = {"fire_kW": 100, "burner_sides_m": [0.5, 0.5], "openings": [{"width_m": 1, "height_m": 2}]}
    base = "&MESH IJK=30,30,24, XB=0,3,0,3,0,2.4 /\n&SURF ID='F', HRRPUA={} /\n"
    off = " ".join(A.mismatches(want, contents(scan(base.format(100) + vents))))
    records, power = re.findall(r"&VENT [^/]*SURF_ID='\w+' /(?=;|$| and)", off), re.search(r"HRRPUA=(\d+)", off)[1]
    text = (base.format(power) + "\n".join(records[-2:])).replace("'FIRE'", "'F'")
    assert power == "400" and A.mismatches(want, contents(scan(text))) == [], text
    assert all(abs(float(x) * 10 - round(float(x) * 10)) < 1e-6 for r in records[-2:] for x in re.findall(r"[\d.]+(?=,)", r))


def test_the_last_file_is_checked_when_no_steps_are_left(tmp_path):
    write = [("write_fds", {"name": "x", "text": GOOD, "overwrite": True})]
    a = make(tmp_path, *[write] * CFG.max_tool_steps, "Done.", "Done.", NOTHING)
    r = a.ask("Write an FDS input for a box")
    assert r.calls[-1]["name"] == "run_fds_check" and r.check_passed


def test_additions_to_a_pasted_input_are_questioned(tmp_path):
    more = GOOD.replace("&TAIL /", "&VENT XB=1,1,0,1,0,1, SURF_ID='OPEN' /\n&TAIL /")
    a = make(tmp_path, [("write_fds", {"name": "x", "text": more})], [("run_fds_check", {"name": "x"})], "Done.", "Done.", "Done.")
    r = a.ask("Fix this input:\n" + GOOD)
    # a whole record that nothing needs is taken out by the program, so the model is not asked about it
    assert "SURF_ID='OPEN'" not in open(r.checked_file, encoding="utf-8").read() and "took them out" in r.text
    assert not any("Remove each one unless" in s["messages"][-1]["content"] for s in a.client.seen)


def test_no_is_final(tmp_path):
    asked = []
    a = make(tmp_path, [("write_fds", {"name": "x", "text": GOOD})], [("run_fds_check", {"name": "x"})], "Checked successfully.")
    a.fds.cfg = a.cfg.model_copy(update={"max_cells_check": 10})
    a.fds.approve = lambda q: asked.append(q)
    r = a.ask("Write an FDS input for a box")
    assert len(asked) == 1 and r.text.startswith("**UNCHECKED INPUT") and r.check_passed is None


def test_passing_input_is_shown_with_its_check(tmp_path):
    a = make(tmp_path, [("write_fds", {"name": "x", "text": GOOD})], [("run_fds_check", {"name": "x"})], "Done.", NOTHING)
    r = a.ask("Write an FDS input for a box")
    assert r.check_passed and "FDS accepted this input** (set-up check [tool:t2])" in r.text and GOOD in r.text


def test_changes_to_a_pasted_input_are_shown(tmp_path):
    new = GOOD.replace("T_END=9.", "T_END=5.")
    a = make(tmp_path, [("write_fds", {"name": "x", "text": new})], [("run_fds_check", {"name": "x"})], "Done.")
    r = a.ask("Fix this input:\n" + GOOD)
    assert "- &TIME T_END=9. /\n+ &TIME T_END=5. /" in r.text
    assert A.input_changes("&A  B /\n\n", "&A B /") == ""


def test_a_forgotten_check_is_run(tmp_path):
    a = make(tmp_path, [("write_fds", {"name": "x", "text": GOOD})], "Done.", "Done.", NOTHING)
    r = a.ask("Write an FDS input for a box")
    assert [c["name"] for c in r.calls] == ["write_fds", "run_fds_check"] and r.check_passed


def test_failing_input_is_labelled_and_attempts_are_limited(tmp_path):
    bad = GOOD + "\n&SURF ID='BAD', HRRPUAX=1. /"
    step = [[("write_fds", {"name": "x", "text": bad, "overwrite": True})], [("run_fds_check", {"name": "x"})]]
    a = make(tmp_path, *step * 4, "It fails.")
    r = a.ask("Write an FDS input for a box")
    assert r.check_passed is False and "FAILING INPUT" in r.text and "ERROR(101)" in r.text
    assert r.calls[1]["output"]["result"]["undocumented_parameters"] == ["HRRPUAX on &SURF; similar: HRRPUA"]


def test_a_name_from_an_earlier_conversation_is_not_touched(tmp_path):
    from fds_agent.fds_runner import FdsRunner
    a = object.__new__(A.Agent)
    a.renamed, a.fds = {}, object.__new__(FdsRunner)
    a.fds.cfg, a.fds.written = type("C", (), {"scratch_dir": tmp_path})(), set()
    (tmp_path / "room.fds").write_text("old")
    assert a._free_name("room.fds", writes=False) == "room.fds"         # the user may want to check that one
    assert a._free_name("room.fds", writes=True) == "room_2"
    assert a._free_name("room", writes=False) == "room_2" and a._free_name("new", writes=True) == "new"
    a.fds.written.add(tmp_path.resolve() / "mine.fds")
    (tmp_path / "mine.fds").write_text("x")
    assert a._free_name("mine", writes=True) == "mine" and (tmp_path / "room.fds").read_text() == "old"


def test_an_invented_record_in_an_answer_is_sent_back(cfg=None):
    from fds_agent import versions
    a = object.__new__(A.Agent)
    a.cfg = type("C", (), {"fds_doc_version": "6.11.0", "fds_source_dir": __import__("pathlib").Path("none")})()
    a.docs = type("D", (), {"hits": []})()
    assert "no parameter TEMP" in a._faults("&SURF ID='V', TEMP=TRUE /", None, "q")[0]
    assert a._faults("&SLCF PBY=1.5, QUANTITY='TEMPERATURE' /", None, "q") == []
    assert a._faults("&SLCF PBY=1.5, FACE_CENTERED=T, QUANTITY='TEMPERATURE' /", "6.7.5", "q") == []


def test_input_that_was_never_checked_is_labelled(tmp_path):
    a = make(tmp_path, *["&MESH IJK=1,2,3 /"] * 3)
    assert "have not been checked by FDS" in a.ask("Write an FDS input for a box").text


def test_files_from_before_are_not_overwritten(tmp_path):
    a = make(tmp_path)
    a.cfg.scratch_dir.mkdir()
    (a.cfg.scratch_dir / "mine.fds").write_text("mine")
    r = a.fds.call("write_fds", {"name": "mine", "text": GOOD, "overwrite": True})
    assert "before this conversation" in r["error"] and (a.cfg.scratch_dir / "mine.fds").read_text() == "mine"


@pytest.mark.skipif(not os.path.isfile(CFG.fds_command[-1]), reason="FDS is not installed")
def test_the_example_in_the_prompt_passes_fds(tmp_path):
    from fds_agent.fds_runner import FdsRunner
    r = FdsRunner(CFG.model_copy(update={"scratch_dir": tmp_path}))
    assert r.call("write_fds", {"name": "example", "text": prompts.EXAMPLE})["ok"]
    out = r.call("run_fds_check", {"name": "example"})
    assert out["result"]["passed"] and out["result"]["messages"] == [], out


# ── checks added after the first evaluation ──

RECIPES = """&HEAD CHID='recipes' /
&MESH IJK=20,20,24, XB=0,2,0,2,0,2.4 /
&MESH IJK=20,20,24, XB=2,4,0,2,0,2.4 /
&TIME T_END=10. /
&MISC TMPA=5. /
&REAC FUEL='PROPANE', SOOT_YIELD=0.02 /
&SURF ID='FIRE', HRRPUA=400. /
&SURF ID='SUPPLY', VEL=-1. /
&SURF ID='EXHAUST', VOLUME_FLOW=0.5 /
&OBST XB=1,1.5,1,1.5,0,0.5, SURF_IDS='FIRE','INERT','INERT' /
&VENT DB='XMAX', SURF_ID='OPEN' /
&VENT XB=0,0,0.5,0.9,0.5,0.9, SURF_ID='SUPPLY' /
&VENT XB=2.5,3,0.5,1,2.4,2.4, SURF_ID='EXHAUST' /
&PROP ID='SMOKE', QUANTITY='CHAMBER OBSCURATION', LENGTH=1.8, ACTIVATION_OBSCURATION=3.24 /
&PROP ID='HEAT', QUANTITY='LINK TEMPERATURE', RTI=50., ACTIVATION_TEMPERATURE=68. /
&DEVC ID='S1', PROP_ID='SMOKE', XYZ=1,1,2.35 /
&DEVC ID='H1', PROP_ID='HEAT', XYZ=1.2,1,2.35 /
&DEVC ID='Q1', XYZ=3,1,0, IOR=3, QUANTITY='GAUGE HEAT FLUX' /
&DEVC ID='Q2', XYZ=0,1,1.5, IOR=1, QUANTITY='GAUGE HEAT FLUX' /
&TAIL /"""


@pytest.mark.skipif(not os.path.isfile(CFG.fds_command[-1]), reason="FDS is not installed")
def test_fds_accepts_what_the_prompt_teaches(tmp_path):
    from fds_agent.fds_runner import FdsRunner
    f = FdsRunner(CFG.model_copy(update={"scratch_dir": tmp_path}))
    f.write_fds("recipes", RECIPES)
    r = f.run_fds_check("recipes")["result"]
    assert r["passed"], r["messages"]


def test_open_sides_detectors_and_flows_are_compared():
    from fds_agent.fds_runner import contents, scan, settings
    records = scan(RECIPES)
    found = settings(records)
    assert found["open_faces"] == {"XMIN": False, "XMAX": True, "YMIN": False, "YMAX": False, "ZMIN": False, "ZMAX": False}
    assert contents(records)["total_fire_kW"] == 100
    ok = {"open_sides": 1, "detectors": [{"kind": "smoke_detector", "count": 1, "rti": None, "activation_C": None}, {"kind": "heat_detector", "count": 1, "rti": 50, "activation_C": 68}],
          "flows": [{"direction": "in", "volume_m3_s": None, "velocity_m_s": 1}, {"direction": "out", "volume_m3_s": 0.5, "velocity_m_s": None}]}
    assert A.setting_mismatches(ok, found) == []
    bad = A.setting_mismatches({"open_sides": 3, "detectors": [{"kind": "heat_detector", "count": 2, "rti": 50, "activation_C": 68}],
                                "flows": [{"direction": "in", "volume_m3_s": 0.5, "velocity_m_s": None}]}, found)
    assert len(bad) == 4 and "open the sides that the request names" in bad[0] and "1 working heat detector, requested 2" in bad[1] and "sign of its VOLUME_FLOW" in bad[2]
    assert "2 VENTs move air" in bad[3] and "the request names 1" in bad[3]
    fixed = RECIPES.replace("&TAIL /", "&VENT DB='ZMAX', SURF_ID='OPEN' /\n&VENT DB='XMIN', SURF_ID='OPEN' /\n&TAIL /")
    assert A.setting_mismatches({"open_sides": 3}, settings(scan(fixed))) == []


def test_requests_for_open_sides_detectors_and_flows_must_be_stated():
    d = {"kind": "heat_detector", "count": 1, "rti": 50, "activation_C": 68}
    f = {"direction": "in", "volume_m3_s": 0.3, "velocity_m_s": None}
    want = {"open_sides": 5, "detectors": [d], "flows": [f], "openings": [{"width_m": 4, "height_m": 6}]}
    kept = A.stated_only(want, "open on all sides, a heat detector with RTI 50 and 68 °C, 0.3 m3/s supply, 4 m x 6 m", {})
    assert kept["open_sides"] == 5 and kept["detectors"] == [d] and kept["flows"] == [f] and kept["openings"] == []
    kept = A.stated_only(want, "a room with a burner", {})
    assert kept["open_sides"] is None and kept["detectors"] == [] and kept["flows"] == []


def test_a_record_that_swallows_the_next_is_refused():
    from fds_agent.fds_runner import scan
    from fds_agent.tools import ToolError
    with pytest.raises(ToolError, match="&SURF on line 1 has no closing / before the next record, &VENT"):
        scan("&SURF ID='F', HRRPUA=400.\n&VENT XB=0,1,0,1,0,0, SURF_ID='F' /")
    assert len(scan("&SURF ID='A&B',\n HRRPUA=400. / text\n! &OBST\n&VENT MB='XMIN' /")) == 2


def test_a_loose_vent_is_named():
    from fds_agent.fds_runner import loose_vent, scan
    r = scan("&MESH IJK=10,10,10, XB=0,4,0,3,0,2 /\n&VENT MB='XMIN', SURF_ID='OPEN' /\n&VENT XB=1,2,2.5,2.5,0,1, SURF_ID='F' /")
    assert "2.5,2.5" in loose_vent("2", r) and "y=0 and y=3" in loose_vent("2", r) and "2.5" not in loose_vent("7", r)


def test_sizes_are_not_given_to_the_wrong_thing():
    text = "a 6 m x 5 m x 3 m room with a 1.5 m x 2 m opening. The 1 m x 1 m fire grows to 1 MW"
    assert A.size_role(text, 1.5, 2) == "opening" and A.size_role(text, 1, 1) == "fire" and A.size_role(text, 6, 5) == ""
    kept = A.stated_only({"fire_kW": 1000, "burner_sides_m": [1.5, 2], "openings": [{"width_m": 1, "height_m": 1, "sill_m": None}]}, text, {})
    assert kept["burner_sides_m"] == [1, 1] and kept["openings"] == [{"width_m": 1.5, "height_m": 2}]
    plain = "a room with a 1.5 m x 2 m opening"
    kept = A.stated_only({"fire_kW": None, "burner_sides_m": [1.5, 2], "openings": [{"width_m": 1.5, "height_m": 2}]}, plain, {})
    assert kept["burner_sides_m"] is None and len(kept["openings"]) == 1


def test_the_sill_of_a_window_is_compared():
    from fds_agent.fds_runner import contents, scan
    text = "&MESH IJK=40,50,26, XB=0,4,0,5,0,2.6 /\n&VENT XB=4,4,1,2,{}, SURF_ID='OPEN' /"
    want = {"openings": [{"width_m": 1, "height_m": 1, "sill_m": 1}]}
    assert A.mismatches(want, contents(scan(text.format("1,2")), full=True)) == []
    assert "use &VENT XB=4,4,1,2,1,2, SURF_ID='OPEN' /" in A.mismatches(want, contents(scan(text.format("0,1")), full=True))[0]


def test_a_box_that_burns_all_over_is_explained():
    from fds_agent.fds_runner import contents, scan
    text = "&MESH IJK=50,50,30, XB=0,5,0,5,0,3 /\n&SURF ID='FIRE', HRRPUA=400. /\n&OBST XB=2,3,2,3,0,0.5, {} /"
    want = {"fire_kW": 400, "burner_sides_m": [1, 1]}
    assert "SURF_IDS='FIRE','INERT','INERT'" in A.mismatches(want, contents(scan(text.format("SURF_ID='FIRE'")), full=True))[0]
    assert A.mismatches(want, contents(scan(text.format("SURF_IDS='FIRE','INERT','INERT'")), full=True)) == []
    assert A.mismatches(want | {"burner_sides_m": [2, 1]}, contents(scan(text.format("SURF_ID='FIRE'")), full=True))


def test_additions_to_a_pasted_input_are_found():
    old = "&SURF ID='WALL', THICKNESS=0.01\n&SURF ID='B', HRRPUA=300. /\n&TAIL /"
    new = "&MISC TMPA=20. /\n&SURF ID='WALL', THICKNESS=0.01 /\n&SURF ID='B', HRRPUA=300., TAU_Q=-30. /\n&TAIL /"
    assert A.added_records(old, new) == ["&MISC TMPA=20. /"] and A.added_parameters(old, new) == ["TAU_Q on &SURF ID='B'"]
    fixed = new.replace("&MISC TMPA=20. /\n", "").replace(", TAU_Q=-30.", "")
    assert A.added_records(old, fixed) == [] and A.added_parameters(old, fixed) == []


def test_a_vent_on_the_wrong_axis_gets_its_coordinates():
    from fds_agent.fds_runner import loose_vent, scan
    r = scan("&MESH IJK=50,40,28, XB=0,5,0,4,0,2.8 /\n&VENT XB=2.2,2.8,2.8,2.8,2.2,2.8, SURF_ID='E' /")
    assert "XB=2.2,2.8,2.2,2.8,2.8,2.8" in loose_vent("1", r)


def test_an_open_door_is_not_an_open_side():
    want = {"open_sides": 2, "openings": [{"width_m": 1, "height_m": 2, "sill_m": 0.5}]}
    kept = A.stated_only(want, "a kitchen with an open door 1 m x 2 m and a 0.5 m high box, burner of 150 kW", {})
    assert kept["open_sides"] is None and kept["openings"][0]["sill_m"] is None and kept["fire_kW"] == 150
    for text in ("a plume in the open", "open on four sides", "a corridor with both ends open", "outdoors"):
        assert A.stated_only({"open_sides": 2}, text, {})["open_sides"] == 2
    assert A.stated_only(want, "a window 1 m x 2 m with the sill at 0.5 m", {})["openings"][0]["sill_m"] == 0.5


def test_missing_windows_get_different_places_on_an_outer_wall():
    from fds_agent.fds_runner import contents, scan
    mesh = "&MESH IJK=40,50,26, XB=0,4,0,5,0,2.6 /\n"
    w = {"width_m": 1, "height_m": 1, "sill_m": 1}
    a, b = A.mismatches({"openings": [w, w]}, contents(scan(mesh), full=True))
    assert a.split("use ")[1] != b.split("use ")[1] and "1,2, SURF_ID='OPEN'" in a
    inside = contents(scan(mesh + "&VENT XB=1,2,2.6,2.6,1,2, SURF_ID='OPEN' /"), full=True)
    assert "not an outer wall" in A.mismatches({"openings": [w]}, inside)[0]


def test_a_fan_that_turns_the_wrong_way_is_named():
    flow = {"surface": "EXTRACT", "direction": "in", "volume_m3_s": 0.72, "velocity_m_s": 2.0}
    out = A.setting_mismatches({"flows": [{"direction": "out", "volume_m3_s": 0.72, "velocity_m_s": None}]}, {"flows": [flow]})
    assert "SURF EXTRACT" in out[0] and "sign of its VOLUME_FLOW" in out[0]


def test_a_rejected_file_is_compared_with_the_request(tmp_path):
    bad = GOOD.replace("&TAIL /", "&VENT XB=0.2,0.8,0.5,0.5,0.2,0.8, SURF_ID='OPEN' /\n&TAIL /")
    want = json.dumps({"fire_kW": None, "burner_sides_m": None, "openings": [], "duration_s": 77})
    a = make(tmp_path, [("write_fds", {"name": "x", "text": bad})], [("run_fds_check", {"name": "x"})], want, "Stopped.", "Stopped.", "Stopped.", "Stopped.")
    def check(name):
        """Check."""
        return {"result": {"passed": False, "messages": ["ERROR(818)"], "last_output_lines": ["a"] * 9}}
    a.fds.run_fds_check = check
    a.ask("Write an FDS input for a box, 77 s")
    log = next(tmp_path.rglob("trace_*.jsonl")).read_text(encoding="utf8")
    assert "differs_from_the_request" in log and "77" in log


def test_the_grille_of_a_fan_is_not_an_open_window():
    want = {"flows": [{"direction": "in", "volume_m3_s": 0.3, "velocity_m_s": None}], "openings": [{"width_m": 0.5, "height_m": 0.5}, {"width_m": 1, "height_m": 2}]}
    found = {"vents": [{"surface": "SUPPLY", "size_y_m": 0.5, "size_z_m": 0.5}, {"surface": "EXHAUST", "size_y_m": 1.0, "size_z_m": 2.0}]}
    flows = [{"surface": "SUPPLY", "direction": "in", "volume_m3_s": 0.3, "velocity_m_s": 1.2}, {"surface": "EXHAUST", "direction": "out", "volume_m3_s": 0.3, "velocity_m_s": 0.15}]
    assert A.without_fans(want, found, flows)["openings"] == [{"width_m": 1, "height_m": 2}]
    assert len(A.without_fans(want | {"flows": []}, found, flows)["openings"]) == 2


def test_a_second_fire_is_named():
    from fds_agent.fds_runner import contents, scan
    text = ("&MESH IJK=50,50,30, XB=0,5,0,5,0,3 /\n&SURF ID='FIRE', HRRPUA=400. /\n&OBST XB=2,3,2,3,0,0.5, SURF_IDS='FIRE','INERT','INERT' /\n"
            "&VENT XB=2,3,0,0,0,0.5, SURF_ID='FIRE' /")
    assert "at z=0.5 already gives 400 kW, so remove the one at y=0 with 200 kW" in A.mismatches({"fire_kW": 400}, contents(scan(text), full=True))[0]


def test_both_ends_are_the_ends_of_the_long_side():
    from fds_agent.fds_runner import scan, settings
    found = settings(scan("&MESH IJK=100,30,30, XB=0,10,0,3,0,3 /\n&VENT MB='XMAX', SURF_ID='OPEN' /"))
    (two,), (five,) = (A.setting_mismatches({"open_sides": n}, found) for n in (2, 5))
    assert "DB='XMIN'" in two and "ZMAX" not in two and "XMAX" not in two
    assert all(f"DB='{f}'" in five for f in ("ZMAX", "XMIN", "YMIN", "YMAX")) and "XMAX" not in five


def test_a_door_drawn_as_a_fan_is_still_missing():
    want = {"flows": [{"direction": "out", "volume_m3_s": 0.5, "velocity_m_s": None}], "openings": [{"width_m": 1, "height_m": 2}]}
    found = {"vents": [{"surface": "SUPPLY", "size_x_m": 1.0, "size_y_m": 2.0}]}
    flows = [{"surface": "SUPPLY", "direction": "out", "volume_m3_s": 0.5, "velocity_m_s": 0.25}]
    assert len(A.without_fans(want, found, flows)["openings"]) == 1


def test_a_burner_without_height_is_sent_back():
    from fds_agent.fds_runner import contents, scan
    text = "&MESH IJK=30,30,24, XB=0,3,0,3,0,2.4 /\n&SURF ID='FIRE', HRRPUA=400. /\n&OBST XB=1,1.5,1,1.5,0,0, SURF_IDS='FIRE','INERT','INERT' /"
    out = A.mismatches({"fire_kW": 100, "burner_sides_m": [0.5, 0.5]}, contents(scan(text), full=True))
    assert len(out) == 1 and "OBST without volume" in out[0] and "0,0, SURF_ID='FIRE' /" in out[0]


def test_an_overlooked_door_is_added():
    text = "a cold store 4 m x 3 m x 3 m. Door 1 m x 2 m, burner 0.5 m x 0.5 m with 100 kW"
    assert A.stated_only({"openings": []}, text, {})["openings"] == [{"width_m": 1, "height_m": 2}]
    assert A.stated_only({"openings": []}, "a burner 0.5 m x 0.5 m", {})["openings"] == []


@pytest.mark.skipif(not os.path.isfile(CFG.fds_command[-1]), reason="FDS is not installed")
def test_a_pasted_script_is_only_checked_when_that_is_asked(tmp_path):
    a = make(tmp_path)                          # the model is not asked
    r = a.ask("Check this script for mistakes:\n" + GOOD)
    assert "FDS accepts this script" in r.text and "The script was not changed" in r.text and r.checked_file is None and a.last_input.strip() == GOOD.strip()


def test_a_repair_of_a_line_that_cannot_be_read(tmp_path):
    broken = PASTED.replace("SURF_ID='F' /", "SURF_ID='F /", 1)
    assert broken != PASTED
    a = make(tmp_path, [("write_fds", {"name": "x", "text": PASTED})], [("run_fds_check", {"name": "x"})], "Done.", "Done.", "Done.")
    assert a.ask(f"Repair this input:\n{broken}").text


def test_a_right_line_that_the_model_spoils_is_put_back_after_a_failed_check(tmp_path):
    spoilt = PASTED.replace("HRRPUA=400.", "HRRPUA=400. /").replace("XB=0,.5,0,.5,0,0", "XB=0,.5,0,.5,0,.2")   # a burner that is no plane: FDS refuses it
    a = make(tmp_path, [("write_fds", {"name": "x", "text": spoilt})], [("run_fds_check", {"name": "x"})], "Done.", "Done.", "Done.")
    r = a.ask(f"Fix this input file:\n{PASTED}")
    text = open(r.checked_file, encoding="utf-8").read()
    assert r.check_passed and "XB=0,.5,0,.5,0,0," in text and "HRRPUA=400. /" in text and "put them back" in r.text


def test_a_burner_that_fds_refuses_in_the_air_is_laid_down_by_the_program(tmp_path):
    upright = ("&HEAD CHID='x' /\n&MESH IJK=60,60,30, XB=0,6,0,6,0,3 /\n&TIME T_END=240. /\n&REAC FUEL='PROPANE' /\n&SURF ID='FIRE', HRRPUA=800., RAMP_Q='r' /\n"
               "&VENT XB=6,6,2,4,0,2, SURF_ID='OPEN' /\n&VENT XB=3,4,3,3,0,1, SURF_ID='FIRE' /\n&RAMP ID='r', T=0., F=0. /\n&RAMP ID='r', T=60., F=1. /\n&TAIL /")
    step = [[("write_fds", {"name": "x", "text": upright, "overwrite": True})], [("run_fds_check", {"name": "x"})]]
    want = '{"fire_kW": 800, "burner_sides_m": [1, 1], "openings": [{"width_m": 2, "height_m": 2, "sill_m": null}]}'
    a = make(tmp_path, *step, want, "Done.", "Done.", "Done.")
    r = a.ask("Write an FDS input for a 6 m x 6 m x 3 m workshop with a 2 m x 2 m door and a 1 m x 1 m fire of 800 kW")
    text = open(r.checked_file, encoding="utf-8").read()
    assert r.check_passed and "XB=3,4,2.5,3.5,0,0" in text.replace(" ", ""), text


# ── a repair keeps to what was faulted ──

MISSPELT = GOOD.replace("&TAIL /", "! my note\n&SURF ID='F', HRRPUA_BAD=400. /\n&OBST XB=0,.2,0,.2,0,.2 /\n&TAIL /")
MENDED = MISSPELT.replace("HRRPUA_BAD", "HRRPUA")


def test_a_repair_changes_only_the_lines_that_were_faulted(tmp_path):
    rewritten = MENDED.replace("! my note\n", "").replace("&OBST XB=0,.2,0,.2,0,.2 /\n", "")      # the model also drops what nobody objected to
    a = make(tmp_path, [("write_fds", {"name": "x", "text": rewritten})], [("run_fds_check", {"name": "x"})], "Done.", "Done.", "Done.")
    r = a.ask(f"Fix this input file:\n{MISSPELT}")
    assert r.check_passed and open(r.checked_file, encoding="utf-8").read().strip() == MENDED
    told = next(c["output"]["result"] for c in r.calls if c["name"] == "write_fds" and not c.get("by_program"))
    assert "&OBST XB=0,.2,0,.2,0,.2 /" in told["left_as_the_user_wrote_them"]


def test_a_change_that_the_user_asks_for_is_not_narrowed(tmp_path):
    rewritten = MENDED.replace("&OBST XB=0,.2,0,.2,0,.2 /\n", "")
    a = make(tmp_path, [("write_fds", {"name": "x", "text": rewritten})], [("run_fds_check", {"name": "x"})], "Done.", "Done.", "Done.")
    r = a.ask(f"Fix this input file and remove the block:\n{MISSPELT}")
    assert r.check_passed and "&OBST" not in open(r.checked_file, encoding="utf-8").read()


def test_an_accepted_repair_is_not_given_up_for_a_version_that_fds_refuses(tmp_path):
    worse = MENDED.replace("HRRPUA=400.", "HRRPUA=400., TAU_Q_BAD=1.")
    a = make(tmp_path, [("write_fds", {"name": "x", "text": MENDED})], [("run_fds_check", {"name": "x"})],
             [("write_fds", {"name": "x", "text": worse, "overwrite": True})], [("run_fds_check", {"name": "x"})], "Done.", "Done.", "Done.")
    r = a.ask(f"Fix this input file:\n{MISSPELT}")
    assert r.check_passed and open(r.checked_file, encoding="utf-8").read().strip() == MENDED
    assert r.text.startswith("**FDS accepted this input**")


@pytest.mark.parametrize("words,change", [
    ("FDS does not accept this input. Repair it and change nothing else:", False),
    ("Fix this, FDS 6.11 stops with ERROR(899). Do not change anything else.", False),
    ("Debug this script, it fails at line 45; leave the rest as it is.", False),
    ("Repair this without changing the geometry:", False),
    ("Fix the error and change the cells to 10 cm:", True),
    ("Repair this and also add a smoke detector:", True),
    ("Fix this but make the burner 500 kW:", True),
])
def test_words_that_ask_for_no_change_leave_a_repair_a_repair(words, change):
    from fds_agent.agent import asks_change
    assert asks_change(words) is change


def test_a_fan_that_was_not_asked_for_is_a_mismatch():
    from fds_agent.agent import setting_mismatches as mismatches
    flows = [{"surface": "EXTRACT", "direction": "in", "volume_m3_s": 0.5, "velocity_m_s": 0.5}, {"surface": "SUPPLY", "direction": "out", "volume_m3_s": 0.5, "velocity_m_s": 0.125}]
    wanted = {"flows": [{"direction": "out", "volume_m3_s": 0.5, "velocity_m_s": None}]}
    assert any("2 VENTs move air (EXTRACT, SUPPLY), but the request names 1" in p for p in mismatches(wanted, {"flows": flows}))
    assert not any("VENTs move air" in p for p in mismatches(wanted, {"flows": flows[1:]}))


def test_a_changed_record_is_found_beside_an_added_one():
    from fds_agent.agent import needless_changes
    old = "&MATL ID='FOAM', DENSITY=40. /\n&SURF ID='BED', MATL_ID='FOAM', THICKNESS=0.1, HRRPUA=300. /\n&OBST XB=1,3,1,2,0,0.5 /\n"
    new = "&MATL ID='FOAM', DENSITY=40. /\n&REAC FUEL='PROPANE' /\n&SURF ID='BED', MATL_ID='FOAM', THICKNESS=0.1 /\n&OBST XB=1,3,1,2,0,0.5 /\n"
    assert needless_changes(old, new) == [("&SURF ID='BED', MATL_ID='FOAM', THICKNESS=0.1, HRRPUA=300. /", "&SURF ID='BED', MATL_ID='FOAM', THICKNESS=0.1 /")]
    assert needless_changes(old, new.replace("ID='BED'", "ID='COT'")) == []          # another record, not a change of this one


EXTRA = "&SURF ID='G', HRRPUA=300. /\n&VENT XB=.5,1,.5,1,0,0, SURF_ID='G' /\n"


@pytest.mark.parametrize("words, kept", [("Fix this input file:", False), ("Fix this and add a second burner of 300 kW/m2:", True)])
def test_records_that_a_repair_adds_without_need_are_taken_out(tmp_path, words, kept):
    repaired = PASTED.replace("HRRPUA=400.", "HRRPUA=400. /").replace("&TAIL /", EXTRA + "&TAIL /")
    a = make(tmp_path, [("write_fds", {"name": "x", "text": repaired})], [("run_fds_check", {"name": "x"})], "Done.", "Done.", "Done.")
    r = a.ask(f"{words}\n{PASTED}")
    text = open(r.checked_file, encoding="utf-8").read()
    assert r.check_passed and "HRRPUA=400. /" in text
    assert ("SURF_ID='G'" in text) is kept and ("ID='G', HRRPUA=300." in text) is kept
    assert ("took them out" in r.text) is not kept


def test_a_temperature_to_measure_at_places_is_a_device_at_each():
    from fds_agent.agent import setting_mismatches as mismatches, stated_words
    said = stated_words("a 3 m room with a 1 m x 2 m door, and measure the gas temperature at 0.5 m, 1.5 m and 2.5 m height in a corner. 10 cm cells", {})
    assert said["thermometers"] == 3
    assert stated_words("Record the temperature at 2 m above the burner.", {})["thermometers"] == 1
    assert "thermometers" not in stated_words("A room at a temperature of 20 C with a door of 1 m and 2 m.", {})
    assert stated_words("four thermocouples at 1 m", {})["thermometers"] == 4
    off = mismatches({"thermometers": 3}, {"thermometers": 0})
    assert len(off) == 1 and "&SLCF is a plane" in off[0] and "QUANTITY='TEMPERATURE'" in off[0]


def test_records_of_a_cited_example_are_pointed_out_once_asked_for():
    from types import SimpleNamespace as NS
    from fds_agent.agent import unnamed_records
    example = NS(chunk=NS(doc_type="example", text="stack.fds\n&HEAD CHID='s' /\n&MISC TMPA=10. /\n&WIND LAPSE_RATE=0.0 /\n&HVAC TYPE_ID='NODE', ID='A' /\n&HVAC TYPE_ID='DUCT', ID='B' /\n&TAIL /"))
    guide = NS(chunk=NS(doc_type="guide", text="&ZONE XB=0,1,0,1,0,1 /"))
    said = unnamed_records("How is it modelled? Which records does it need?", "Leaks are &HVAC ducts [doc:1], see [doc:2].", [example, guide])
    assert "&MISC TMPA=10. /" in said and "&WIND LAPSE_RATE=0.0 /" in said and "HVAC TYPE_ID" not in said and "HEAD" not in said and "ZONE" not in said
    assert unnamed_records("How is it modelled?", "Leaks are &HVAC ducts [doc:1].", [example]) == ""            # not asked for
    assert unnamed_records("Which records does it need?", "Leaks are &HVAC ducts.", [example]) == ""             # the example is not cited
    assert unnamed_records("Which records does it need?", "MISC, WIND and HVAC [doc:1].", [example]) == ""       # all named


def test_surface_names_of_an_obstruction_go_under_a_parameter_that_takes_several():
    from fds_agent.agent import faces_named
    text = ("&OBST XB=1,2,1,2,0,0.5, SURF_ID='A','INERT','INERT','INERT','INERT','INERT' /\n&OBST XB=0,1,0,1,0,1, SURF_ID6='A','B','C' /\n"
            "&OBST XB=0,1,0,1,0,1, SURF_IDS='A' /\n&OBST XB=0,1,0,1,0,1, SURF_ID='A','B','C' /\n"
            "&OBST XB=0,1,0,1,0,1, SURF_IDS='A','I','I','I','I','I' /\n&OBST XB=0,1,0,1,0,1, SURF_ID6='A','B','C','D','E','F' /\n&VENT XB=0,0,0,1,0,1, SURF_ID='OPEN' /\n")
    new = faces_named(text).splitlines()
    assert "SURF_IDS='A','INERT','INERT','INERT','INERT','INERT'" in new[0] and "SURF_IDS='A','B','C'" in new[1] and "SURF_ID='A' /" in new[2]
    assert "SURF_IDS='A','B','C'" in new[3] and new[4:] == text.splitlines()[4:]       # six under SURF_IDS or SURF_ID6 are left to the checks
    assert faces_named("&OBST XB=0,1,0,1,0,1, SURF_ID='A','B' /") == "&OBST XB=0,1,0,1,0,1, SURF_ID='A','B' /"      # two names: which is meant is not known


def test_the_record_of_a_parameter_is_added_where_the_answer_does_not_name_it():
    from fds_agent.agent import where_they_go
    said = where_they_go("Pyrolysis is set with HEATING_RATE and N_S [doc:1]; a prescribed fire with HRRPUA on the SURF line.\nSources:\n- MATL")
    assert "`HEATING_RATE`" in said and "`&MATL`" in said and "HRRPUA" not in said
    assert where_they_go("Set HEATING_RATE on the MATL line and the ID.") == ""


def test_the_model_thinks_a_request_through_first_when_the_setting_says_so():
    from fds_agent import prompts
    assert set(prompts.THINK) == {"generate", "doc_qa"} and "{notes}" in prompts.NOTES
    assert "&OBST" in prompts.THINK["generate"] and "Do not answer yet" in prompts.THINK["doc_qa"]


def test_notes_made_first_are_given_to_the_answer(tmp_path):
    a = make(tmp_path, "1. Asked: what HRRPUA is. 2. Excerpt 1, SURF.", "HRRPUA is on SURF [doc:1].")
    a.cfg = a.cfg.model_copy(update={"reasoning": "always"})
    r = a.ask("What does HRRPUA do?")
    first, second = (s["messages"] for s in a.client.seen[-2:])
    assert "Do not answer yet" in first[0]["content"] and "Your own notes" in second[-1]["content"] and "Excerpt 1, SURF" in second[-1]["content"]
    assert "HRRPUA is on SURF" in r.text and "Your own notes" not in r.text


def test_an_excerpt_cited_without_its_record_is_pointed_out():
    from types import SimpleNamespace as NS
    from fds_agent.agent import unnamed_main_record
    hits = [NS(chunk=NS(doc_type="guide", text="Reaction rates. Each MATL line has A and E. A MATL may have several reactions; see SURF.")),
            NS(chunk=NS(doc_type="example", text="&MATL ID='X' /\n&MATL ID='Y' /"))]
    assert "[doc:1] is about the record &MATL" in unnamed_main_record("Pyrolysis uses kinetic parameters [doc:1], see also [doc:2].\nSources:\n- [doc:1] MATL", hits)
    assert unnamed_main_record("Pyrolysis is set on the MATL line [doc:1].", hits) == ""
    assert unnamed_main_record("Pyrolysis uses kinetic parameters.", hits) == ""


def test_only_a_small_model_makes_notes_and_only_before_an_input_file(tmp_path):
    a = make(tmp_path)
    assert a.cfg.reasoning == "auto" and not a._thinks("generate")          # the stand-in model has no size: taken as large
    a.small = True
    assert a._thinks("generate") and not a._thinks("doc_qa") and not a._thinks("analyse")
    a.cfg = a.cfg.model_copy(update={"reasoning": "never"})
    assert not a._thinks("generate")
    assert CFG.model_copy().model_validate(CFG.model_dump() | {"reasoning": True}).reasoning == "always"


def test_notes_that_ollama_aborts_do_not_end_the_answer(tmp_path):
    a = make(tmp_path, ollama.ResponseError("prediction aborted, token repeat limit reached"), "HRRPUA is on SURF [doc:1].")
    a.cfg = a.cfg.model_copy(update={"reasoning": "always"})
    assert "HRRPUA is on SURF" in a.ask("What does HRRPUA do?").text


def test_a_sentence_repeated_without_a_later_copy_does_not_stop_the_answer():
    from fds_agent import agent as A
    cut = next(f for f in vars(A).values() if callable(f) and "seen[key]" in (getattr(f, "__code__", None) and __import__("inspect").getsource(f) or ""))
    said = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaab. " * 1 + "x" * 5
    assert cut(said) == said


def test_a_refused_file_is_drafted_afresh_and_the_accepted_draft_is_kept(tmp_path):
    bad = GOOD + "\n&SURF ID='BAD', HRRPUAX=1. /"
    fails = [[("write_fds", {"name": "x", "text": bad, "overwrite": True})], [("run_fds_check", {"name": "x"})]]
    a = make(tmp_path, *fails * 4, "It fails.", [("write_fds", {"name": "x", "text": GOOD, "overwrite": True})], [("run_fds_check", {"name": "x"})], "Done.", NOTHING)
    a.cfg = a.cfg.model_copy(update={"attempts": 2})
    a.options["seed"] = 7
    r = a.ask("Write an FDS input for a box")
    assert r.check_passed and "FDS accepted this input" in r.text and a.options["seed"] == 7 and len(a.turns) == 1 and a.requests == ["Write an FDS input for a box"]
    assert any(s["options"].get("seed") == 1007 for s in a.client.seen)


def test_when_every_draft_is_refused_the_first_answer_stands(tmp_path):
    bad = GOOD + "\n&SURF ID='BAD', HRRPUAX=1. /"
    fails = [[("write_fds", {"name": "x", "text": bad, "overwrite": True})], [("run_fds_check", {"name": "x"})]]
    a = make(tmp_path, *fails * 4, "It fails.", *fails * 4, "It fails again.")
    a.cfg = a.cfg.model_copy(update={"attempts": 2})
    r = a.ask("Write an FDS input for a box")
    assert r.check_passed is False and "FAILING INPUT" in r.text and len(a.turns) == 1 and "seed" not in a.options or a.options.get("seed") == 7


def test_no_fresh_draft_is_started_after_a_long_answer(tmp_path, monkeypatch):
    bad = GOOD + "\n&SURF ID='BAD', HRRPUAX=1. /"
    fails = [[("write_fds", {"name": "x", "text": bad, "overwrite": True})], [("run_fds_check", {"name": "x"})]]
    a = make(tmp_path, *fails * 4, "It fails.")
    a.cfg = a.cfg.model_copy(update={"attempts": 3})
    monkeypatch.setattr(A, "AGAIN_WITHIN_S", -1)
    assert a.ask("Write an FDS input for a box").check_passed is False


def test_a_model_that_only_talks_is_not_told_the_same_without_end(tmp_path):
    words = "The file is as you asked."
    a = make(tmp_path, [("write_fds", {"name": "x", "text": GOOD})], [("run_fds_check", {"name": "x"})], *[words] * 12, NOTHING)
    r = a.ask("Write an FDS input for a room of 3 m x 3 m x 2.4 m with a 500 kW fire, 10 cm cells, 60 s")
    assert r.check_passed and len(a.client.replies) > 3           # it stopped asking long before the replies ran out


def test_a_results_tool_gets_the_times_the_user_named_and_no_others():
    from fds_agent.agent import fit_period as f
    T = {"t_start": 1, "t_end": 1, "at_times": 1}
    assert f({"at_times": [15], "t_end": 15}, T, "What was the HRR at 15 s?") == {"at_times": [15.0]}
    assert f({"t_end": 15}, T, "What was the peak HRR after 15 s?") == {"t_start": 15}
    assert f({"t_end": 300}, T, "What was the peak heat release rate?") == {}
    assert f({"device_ids": ["a"], "t_end": 900}, T, "Temperature at a at 900 s?") == {"device_ids": ["a"], "at_times": [900.0]}
    assert f({"t_end": 60}, T, "mean HRR in the first 60 s") == {"t_end": 60}
    assert f({"t_start": 240, "t_end": 300}, T, "mean HRR in the last 60 s") == {"t_start": 240, "t_end": 300}
    assert f({"t_start": 120, "t_end": 300}, T, "mean between 2 and 5 minutes") == {"t_start": 120, "t_end": 300}
    assert f({"profile_id": "P", "times": [120]}, {"times": 1}, "temperature at the end of the run") == {"profile_id": "P"}


def test_the_draft_that_matches_the_request_best_is_kept(tmp_path):
    a = make(tmp_path)
    one, two = A.Answer("a", "generate", [], [], "x", True, differs=["the fire is 0 kW"]), A.Answer("b", "generate", [], [], "x", True)
    a.cfg = a.cfg.model_copy(update={"attempts": 2})
    a._turn = lambda q, e, t: two
    assert a._again("q", lambda k, d: None, {}, one, a._state(), __import__("time").monotonic()) is two
    a._turn = lambda q, e, t: A.Answer("c", "generate", [], [], "x", False)
    assert a._again("q", lambda k, d: None, {}, one, a._state(), __import__("time").monotonic()) is one


def test_a_model_that_says_the_results_lack_something_without_reading_them_is_sent_to_the_tools(tmp_path):
    a = make(tmp_path, "The loaded case does not provide information about the meshes.", [("case_info", {})], "It has 2 meshes [tool:t1].", NOTHING)
    a.analysis.path = Analysis.path
    r = a.ask("How many meshes does this case have?")
    assert [c["name"] for c in r.calls] == ["case_info"]


def test_a_time_from_a_tool_result_stands_and_a_needed_argument_is_never_taken_out():
    from fds_agent.agent import fit_period as f
    assert f({"profile_id": "P", "times": [30.0]}, {"times": 1}, "temperature at the end of the run", '{"t_end": 30.0}', ("profile_id", "times")) == {"profile_id": "P", "times": [30.0]}
    assert f({"profile_id": "P", "times": [120]}, {"times": 1}, "temperature at the end of the run", "", ("profile_id", "times")) == {"profile_id": "P", "times": [120]}
    assert f({"t_end": 30.0}, {"t_end": 1}, "mean HRR", '{"t_end": 30.0}') == {"t_end": 30.0}


def test_records_written_on_one_line_are_put_on_lines_of_their_own():
    from fds_agent.agent import one_per_line
    text = "&HEAD CHID='a/&b', TITLE='x' /&MESH IJK=5,5,5, XB=0,1,0,1,0,1 / the mesh\n&TIME T_END=1. /  &TAIL /"
    assert one_per_line(text) == "&HEAD CHID='a/&b', TITLE='x' /\n&MESH IJK=5,5,5, XB=0,1,0,1,0,1 / the mesh\n&TIME T_END=1. /\n&TAIL /"
    assert one_per_line("&HEAD CHID='a' /\\n&TAIL /") == "&HEAD CHID='a' /\n&TAIL /"
    assert one_per_line(GOOD) == GOOD


def test_the_requested_air_speed_is_set_on_the_surface_that_moves_the_air():
    from fds_agent.agent import setting_mismatches
    from fds_agent.correct import correct
    text = "&SURF ID='VELIN', VOLUME_FLOW=-3.0, COLOR='BLUE' /\n&VENT MB='XMIN', SURF_ID='VELIN' /\n"
    wanted = {"flows": [{"direction": "in", "volume_m3_s": None, "velocity_m_s": 3}]}
    found = {"flows": [{"surface": "VELIN", "direction": "in", "volume_m3_s": 3.0, "velocity_m_s": 0.1}]}
    off = [m for m in setting_mismatches(wanted, found) if "in place of its flow" in m]
    assert off and "set VEL=-3 on SURF VELIN" in off[0]
    assert "&SURF ID='VELIN', COLOR='BLUE', VEL=-3 /" in correct(text, off)


from fds_agent.correct import correct  # noqa: E402
from fds_agent.fds_runner import contents, scan, settings  # noqa: E402


# ── rules found with new, unseen requests for input files ──

ROOM = ("&HEAD CHID='r' /\n&MESH IJK=40,30,24, XB=0,4,0,3,0,2.4 /\n&TIME T_END=60. /\n&REAC FUEL='PROPANE' /\n"
        "&SURF ID='FIRE', HRRPUA=500. /\n&VENT XB=1.5,2.5,1,2,0,0, SURF_ID='FIRE' /\n")


def test_openings_are_read_from_the_words_with_their_number():
    from fds_agent.agent import openings_said, stated_only
    two = "a classroom 8 m x 6 m x 3 m with two doors of 1 m x 2 m each and a 600 kW fire of 1 m x 1 m"
    assert [(o["width_m"], o["height_m"], o["count"]) for o in openings_said(two)] == [(1, 2, 2)]
    hatch = openings_said("a cellar 5 m x 3 m x 2.2 m without any opening except a hatch of 0.8 m x 0.8 m in the ceiling")
    assert [(o["width_m"], o["height_m"], o["ceiling"]) for o in hatch] == [(0.8, 0.8, True)]
    assert [(o["width_m"], o["ceiling"]) for o in openings_said("two entrances of 2 m x 2.5 m and a roof vent of 2 m x 2 m that is open")] == [(2, False), (2, True)]
    # the opening that a fan blows through is a flow, the size of the room is no door, and a grille is a fan
    fan = "room 5 m x 5 m x 3 m with a door 1 m x 2 m. A fan in one wall blows 0.5 m3/s of fresh air in through an opening of 0.5 m x 0.5 m."
    assert [(o["width_m"], o["height_m"]) for o in openings_said(fan)] == [(1, 2)]
    grille = "a bathroom 2.4 m x 2 m x 2.4 m with a door 0.8 m x 2 m and a 0.4 m x 0.4 m extract grille in the ceiling that removes 0.05 m3/s"
    assert [(o["width_m"], o["height_m"], o["ceiling"]) for o in openings_said(grille)] == [(0.8, 2, False)]
    assert [(o["width_m"], o["sill_m"]) for o in openings_said("a 1.5 m x 1.2 m window with its sill at 1 m")] == [(1.5, 1)]
    both = openings_said("with a door 0.9 m x 2 m and a window 1.5 m x 1.2 m with its sill at 1 m. A 1 MW fire of 1 m x 1 m")
    assert [(o["width_m"], o["sill_m"]) for o in both] == [(0.9, None), (1.5, 1)]
    assert [(o["width_m"], o["height_m"]) for o in openings_said("a door, 0.9 m wide and 2 m high")] == [(0.9, 2)]
    # the model took the number of doors for their width
    read = {"fire_kW": 600, "burner_sides_m": [1, 1], "openings": [{"width_m": 2, "height_m": 2, "sill_m": None}]}
    assert stated_only(read, two, {})["openings"] == [{"width_m": 1, "height_m": 2}] * 2


def test_a_roof_vent_that_is_open_is_not_an_open_side():
    assert not A.OPEN_SIDES.search("two entrances of 2 m x 2.5 m and a roof vent of 2 m x 2 m that is open")
    assert A.OPEN_SIDES.search("a domain with all sides and the top open")


def test_an_opening_in_the_ceiling_is_a_horizontal_vent():
    want = {"openings": [{"width_m": 0.8, "height_m": 0.8, "sill_m": None, "ceiling": True}]}
    text = ROOM + "&VENT XB=1.6,2.4,1.1,1.9,2.4,2.4, SURF_ID='OPEN' /\n&TAIL /\n"
    assert A.mismatches(want, contents(scan(text))) == []
    wall = ROOM + "&VENT XB=4,4,1.1,1.9,0,0.8, SURF_ID='OPEN' /\n&TAIL /\n"
    off = A.mismatches(want, contents(scan(wall)))
    assert any("no opening in the ceiling is 0.8 m x 0.8 m" in p for p in off)
    assert "XB=1.6,2.4,1.1,1.9,2.4,2.4, SURF_ID='OPEN'" in correct(wall, off, want)


def test_an_open_vent_that_nobody_asked_for_is_removed():
    want = {"closed_room": True, "openings_named": 1, "openings": [{"width_m": 0.9, "height_m": 2, "sill_m": None}]}
    text = ROOM + "&VENT XB=3.7,4,0,3,2.4,2.4, SURF_ID='OPEN' /  open ceiling\n&VENT XB=4,4,1,1.9,0,2, SURF_ID='OPEN' /\n&TAIL /\n"
    off = A.mismatches(want, contents(scan(text)))
    assert [p for p in off if "was not asked for" in p] == ["the OPEN vent with XB=3.7,4,0,3,2.4,2.4 was not asked for, the request names 1 opening: remove it"]
    new = correct(text, off, want)
    assert "open ceiling" not in new and "XB=4,4,1,1.9,0,2" in new and A.mismatches(want, contents(scan(new))) == []
    # a second opening that the words name without a size stays
    assert not [p for p in A.mismatches(want | {"openings_named": 2}, contents(scan(text))) if "was not asked for" in p]


def test_one_open_end_is_the_end_of_the_long_axis():
    want = A.stated_words("a car park bay 10 m x 6 m x 2.8 m that is open over its full cross-section at one end, with a car fire of 4 m x 2 m", {})
    assert want["open_ends"] == 1 and want["burner_on_floor"]
    text = ("&HEAD CHID='bay' /\n&MESH IJK=50,30,14, XB=0,10,0,6,0,2.8 /\n&TIME T_END=60. /\n&REAC FUEL='PROPANE' /\n&SURF ID='FIRE', HRRPUA=500. /\n"
            "&VENT XB=3,7,2,4,0,0, SURF_ID='FIRE' /\n&VENT XB=0,10,0,0,0,2.8, SURF_ID='OPEN' /\n&TAIL /\n")
    off = A.setting_mismatches(want, settings(scan(text)))
    assert any(p.startswith("the outer face YMIN is completely open") for p in off) and any("add &VENT DB='XMAX'" in p for p in off)
    new = correct(text, off, want)
    assert "XB=0,10,0,0,0,2.8" not in new and "&VENT XB=10,10,0,6,0,2.8, SURF_ID='OPEN' /" in new
    assert A.setting_mismatches(want, settings(scan(new))) == []
    assert "open_ends" not in A.stated_words("a corridor closed at one end and with a door of 0.9 m x 2 m at the other end", {})


def test_a_fire_without_a_place_stands_on_the_floor():
    floor = lambda text: A.stated_words(text, {}).get("burner_on_floor")
    assert floor("a room with a door and a 600 kW fire of 1 m x 1 m")
    assert not floor("a pan fire of 0.3 m x 0.3 m burns on a worktop 0.9 m above the floor")
    assert not floor("a fire of 1 m x 2 m on the wall opposite the door")
    assert not floor("a cabinet that burns on its top with 120 kW")


def test_a_fire_in_two_steps_gets_its_ramp_from_the_program():
    said = "the heat release rate of a 0.6 m x 0.6 m burner is 100 kW from the start to 60 s and then 300 kW until the end"
    want = A.stated_words(said, {})
    assert want["fire_kW"] == 300 and want["fire_steps"] == [60, 100, 300]
    text = ("&HEAD CHID='s' /\n&MESH IJK=40,40,26, XB=0,4,0,4,0,2.6 /\n&TIME T_END=180. /\n&REAC FUEL='PROPANE' /\n"
            "&SURF ID='FIRE', HRRPUA=833.333, TAU_Q=-60., RAMP_Q='fire' /\n&RAMP ID='fire', T=0.0, F=0.0 /\n&RAMP ID='fire', T=60.0, F=1.0 /\n"
            "&VENT XB=1.7,2.3,1.7,2.3,0,0, SURF_ID='FIRE' /\n&TAIL /\n")
    off = A.setting_mismatches(want, settings(scan(text)))
    assert len(off) == 1 and "100 kW until 60 s and then 300 kW" in off[0]
    new = correct(text, off, want)
    assert "TAU_Q" not in new and "'fire'" not in new and "&SURF ID='FIRE', HRRPUA=833.333, RAMP_Q='HRR_STEP' /" in new
    assert [(r.body.split("T=")[1].split(",")[0], r.body.split("F=")[1].strip()) for r in scan(new) if r.group == "RAMP"] == [("0", "0.3333"), ("60", "0.3333"), ("61", "1")]
    assert A.setting_mismatches(want, settings(scan(new))) == []
    assert "fire_steps" not in A.stated_words("a fire that grows with t squared to 360 kW in 90 s", {})


def test_a_slice_at_a_height_is_a_horizontal_plane():
    want = A.stated_words("Write the visibility in a slice at 2 m height.", {})
    assert want["slice_z_m"] == 2
    text = ROOM + "&SLCF PBY=2.0, QUANTITY='VISIBILITY' /\n&TAIL /\n"
    off = A.setting_mismatches(want, settings(scan(text)))
    assert off == ["no slice lies at the height of 2 m that was asked for, and a horizontal plane is PBZ: set PBZ=2 on &SLCF in place of PBY=2"]
    new = correct(text, off, want)
    assert "&SLCF PBZ=2, QUANTITY='VISIBILITY' /" in new and A.setting_mismatches(want, settings(scan(new))) == []
    assert "slice_z_m" not in A.stated_words("a temperature slice along the length of the hall through the fire", {})


def test_the_remark_behind_a_rewritten_record_goes_and_others_stay():
    old = "&SURF ID='F', HRRPUA=500. /  the burner surface\n&VENT XB=1,1.45,1,1.3,0,0, SURF_ID='F' /  0.45 m x 0.3 m burner: 112.5 kW\n&VENT XB=4,4,1,1.9,0,2, SURF_ID='OPEN' /  door\n"
    new = old.replace("XB=1,1.45,1,1.3,0,0", "XB=1.7,2.3,1.2,1.8,0,0")
    assert A.fresh_remarks(old, new) == "&SURF ID='F', HRRPUA=500. /  the burner surface\n&VENT XB=1.7,2.3,1.2,1.8,0,0, SURF_ID='F' /\n&VENT XB=4,4,1,1.9,0,2, SURF_ID='OPEN' /  door\n"
    assert A.fresh_remarks(old, old) == old


def test_a_burner_written_upright_on_an_outer_wall_goes_to_the_middle_of_the_floor():
    want = {"fire_kW": 300, "burner_sides_m": [0.6, 0.6], "burner_on_floor": True}
    text = ("&HEAD CHID='b' /\n&MESH IJK=40,30,24, XB=0,4,0,3,0,2.4 /\n&TIME T_END=60. /\n&REAC FUEL='PROPANE' /\n&SURF ID='FIRE', HRRPUA=833.333 /\n"
            "&VENT XB=4,4,1.2,1.8,0,0.6, SURF_ID='FIRE' /\n&TAIL /\n")
    off = A.mismatches(want, contents(scan(text)))
    assert any("requested on the floor" in p and "use &VENT XB=1.7,2.3,1.2,1.8,0,0, SURF_ID='FIRE' /" in p for p in off), off


def test_a_remark_that_names_another_wall_than_the_record_goes():
    text = ("&VENT XB=4.0,4.0,1.05,1.95,0.0,2.0, SURF_ID='OPEN' /  door, 0.9 m wide and 2.0 m high, in the wall y=0\n"
            "&VENT XB=0,0,1,2,0,2, SURF_ID='OPEN' /  window in the wall x = 0\n&OBST XB=0,1,0,1,0,1 /  box at x=3\n")
    assert A.true_remarks(text) == ("&VENT XB=4.0,4.0,1.05,1.95,0.0,2.0, SURF_ID='OPEN' /\n"
                                    "&VENT XB=0,0,1,2,0,2, SURF_ID='OPEN' /  window in the wall x = 0\n&OBST XB=0,1,0,1,0,1 /  box at x=3\n")


def test_outputs_and_detectors_that_were_asked_for_are_added_by_the_program():
    said = ("a room 4 m x 3 m x 2.4 m with a door and a 250 kW fire, one sprinkler under the ceiling above the fire with an RTI of 80 that activates at 74 C. "
            "Output a temperature slice through the fire, write the wall temperatures to the boundary file and record the oxygen volume fraction at 1.5 m height.")
    want = A.stated_words(said, {}) | {"detectors": [{"kind": "sprinkler", "count": 1, "rti": 80, "activation_C": 74}]}
    assert want["slices"] == ["TEMPERATURE"] and want["boundary"] == ["WALL TEMPERATURE"] and want["gases"] == [["OXYGEN", 1.5]]
    text = ROOM + "&TAIL /\n"
    off = A.setting_mismatches(want, settings(scan(text)))
    new = correct(text, off, want)
    for record in ("&PROP ID='SPRINKLER_HEAD', QUANTITY='SPRINKLER LINK TEMPERATURE', RTI=80, ACTIVATION_TEMPERATURE=74 /",
                   "&DEVC ID='SPRINKLER_HEAD_1', PROP_ID='SPRINKLER_HEAD', XYZ=2,1.5,2.3 /", "&SLCF PBY=1.5, QUANTITY='TEMPERATURE' /",
                   "&BNDF QUANTITY='WALL TEMPERATURE' /", "&DEVC ID='OXYGEN', XYZ=2,1.5,1.5, QUANTITY='VOLUME FRACTION', SPEC_ID='OXYGEN' /"):
        assert record in new, (record, new)
    assert A.setting_mismatches(want, settings(scan(new))) == [] and correct(new, off, want) == new
    assert "slices" not in A.stated_words("put three thermocouples under the ceiling", {})


def test_gases_get_the_names_that_fds_knows():
    text = "&SPEC ID='O2' /\n&DEVC ID='a', XYZ=1,1,1, QUANTITY='VOLUME FRACTION', SPEC_ID='O2' /\n"
    assert A.gases_named(text) == "&DEVC ID='a', XYZ=1,1,1, QUANTITY='VOLUME FRACTION', SPEC_ID='OXYGEN' /\n"
    own = "&SPEC ID='CO', MW=28., SPECIFIC_HEAT=1.04 /\n&DEVC ID='a', XYZ=1,1,1, QUANTITY='VOLUME FRACTION', SPEC_ID='CO' /\n"
    assert A.gases_named(own) == own


def test_fans_and_detectors_are_read_from_the_words_of_the_request():
    assert A.flows_said("Air blows in at 3 m/s over the full cross-section at one end, the other end is open.") == [{"direction": "in", "volume_m3_s": None, "velocity_m_s": 3.0}]
    assert A.flows_said("A fan extracts 0.4 m3/s through a vent in the ceiling.") == [{"direction": "out", "volume_m3_s": 0.4, "velocity_m_s": None}]
    assert A.flows_said("A fan blows 0.3 m3/s into the room and the air leaves through an open door.")[0]["direction"] == "in"
    # wind outdoors, the speed of droplets and a rate without a direction are no fan
    assert A.flows_said("An outdoor fire with a wind of 3 m/s. Sprinkler water leaves the nozzle at 5 m/s. The burner gives 0.02 m3/s of gas.") == []
    assert A.detectors_said("burner with 80 kW and two sprinklers under the ceiling, RTI 80, opening at 74 C") == [{"kind": "sprinkler", "count": 2, "rti": 80.0, "activation_C": 74.0}]
    assert A.detectors_said("a 50 kW fire on 0.5 m x 0.5 m and a smoke alarm on the ceiling") == [{"kind": "smoke_detector", "count": 1, "rti": None, "activation_C": None}]
    assert A.detectors_said("a room 4 m x 3 m x 2.4 m with a door") == []


def test_a_sprinkler_written_as_a_heat_detector_gets_its_own_quantity():
    text = ROOM + ("&PROP ID='SPK', QUANTITY='LINK TEMPERATURE', RTI=50., ACTIVATION_TEMPERATURE=68. /\n"
                   "&DEVC ID='S1', XYZ=2,1.5,2.3, PROP_ID='SPK', QUANTITY='LINK TEMPERATURE' /\n&TAIL /\n")
    want = {"detectors": [{"kind": "sprinkler", "count": 1, "rti": 50, "activation_C": 68}]}
    off = A.setting_mismatches(want, settings(scan(text)))
    assert len(off) == 1 and off[0].endswith("; set QUANTITY='SPRINKLER LINK TEMPERATURE' on PROP SPK and write no QUANTITY on its DEVC")
    new = correct(text, off, want)
    assert "&PROP ID='SPK', QUANTITY='SPRINKLER LINK TEMPERATURE', RTI=50., ACTIVATION_TEMPERATURE=68. /" in new and "PROP_ID='SPK' /" in new
    assert A.setting_mismatches(want, settings(scan(new))) == []


def test_a_record_without_its_closing_slash_gets_one():
    text = "&HEAD CHID='a' /\n&SURF ID='WALL', MATL_ID='BOARD',\n      THICKNESS=0.0125, DEFAULT=T\n\n&SURF ID='FIRE', HRRPUA=400.,\n&VENT XB=1,2,1,2,0,0, SURF_ID='FIRE' /  FYI a/b\n&TAIL /\n"
    new = A.closed(text)
    assert "      THICKNESS=0.0125, DEFAULT=T /\n\n&SURF ID='FIRE', HRRPUA=400. /\n&VENT" in new and [r.group for r in scan(new)] == ["HEAD", "SURF", "SURF", "VENT", "TAIL"]
    assert A.closed(new) == new and A.closed("&HEAD CHID='a', TITLE='b/c' /\n&TAIL /\n") == "&HEAD CHID='a', TITLE='b/c' /\n&TAIL /\n"


def test_a_listed_flow_takes_its_unit_from_the_words():
    said = "Air blows in at 3 m/s over the full cross-section at one end, the other end is open."
    assert A.flows_as_said([{"direction": "in", "volume_m3_s": 3, "velocity_m_s": None}], said) == [{"direction": "in", "volume_m3_s": None, "velocity_m_s": 3.0}]
    kept = [{"direction": "out", "volume_m3_s": 0.5, "velocity_m_s": None}]
    assert A.flows_as_said(kept, "the fan takes 0.5 m3/s through the ceiling") == kept


DECK = ("&HEAD CHID='a' /\n&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&REAC FUEL='PROPANE', SOOT_YIELD=0.02 /\n"
        "&MATL ID='GYPSUM', CONDUCTIVITY=0.17, SPECIFIC_HEAT=1.09, DENSITY=930. /\n"
        "&MATL ID='PU_FOAM', CONDUCTIVITY=0.05, SPECIFIC_HEAT=1.0, DENSITY=40., REFERENCE_TEMPERATURE=350., HEAT_OF_REACTION=1500. /\n"
        "&SURF ID='FIRE', HRRPUA=500. /\n&TAIL /\n")


def test_values_named_in_the_request_are_set_on_the_record_they_belong_to():
    words = "Change the reference temperature to 320 C and the density of the foam to 30 kg/m3. Soot yield 0.05, and a heat release of 800 kW/m2."
    off = A.value_edits(words, DECK)
    assert off == ["the request names REFERENCE_TEMPERATURE=320: set REFERENCE_TEMPERATURE=320 on &MATL PU_FOAM", "the request names DENSITY=30: set DENSITY=30 on &MATL PU_FOAM",
                   "the request names SOOT_YIELD=0.05: set SOOT_YIELD=0.05 on &REAC PROPANE", "the request names HRRPUA=800: set HRRPUA=800 on &SURF FIRE"]
    new = correct(DECK, off, {})
    assert "DENSITY=30., REFERENCE_TEMPERATURE=320., HEAT_OF_REACTION=1500. /" in new and "SOOT_YIELD=0.05 /" in new and "HRRPUA=800. /" in new and "DENSITY=930. /" in new
    assert A.value_edits(words, new) == []
    # a value that some record already has, a size, and a material that the words do not tell apart change nothing
    assert A.value_edits("gypsum with a density of 930 and a board of 1.2 m x 0.8 m", DECK) == []
    assert A.value_edits("set the density to 55", DECK) == [] and A.value_edits("change the density from 40 to 35 for the foam", DECK) == []
    # the heat of combustion belongs to the material that decomposes, and to the gas reaction where none does
    assert A.value_edits("heat of combustion 25000 kJ/kg", DECK) == ["the request names HEAT_OF_COMBUSTION=25000: set HEAT_OF_COMBUSTION=25000 on &MATL PU_FOAM"]
    plain = DECK.replace(", REFERENCE_TEMPERATURE=350., HEAT_OF_REACTION=1500.", "")
    assert A.value_edits("heat of combustion 25000 kJ/kg", plain) == ["the request names HEAT_OF_COMBUSTION=25000: set HEAT_OF_COMBUSTION=25000 on &REAC PROPANE"]


def test_a_change_that_loses_the_default_surface_gets_it_back():
    before = "&MATL ID='G', DENSITY=930. /\n&SURF ID='WALL', MATL_ID='G', THICKNESS=0.013, DEFAULT=T /\n&TAIL /\n"
    after = "&MATL ID='G', DENSITY=930. /\n&SURF ID='WALL', MATL_ID='G','C', THICKNESS=0.013,0.1, BACKING='VOID' /\n&TAIL /\n"
    off = A.default_lost(before, after, "make the concrete 0.1 m thick")
    assert len(off) == 1 and "&SURF ID='WALL', MATL_ID='G','C', THICKNESS=0.013,0.1, BACKING='VOID', DEFAULT=T /" in correct(after, off, {})
    assert A.default_lost(before, before, "x") == [] and A.default_lost(before, after, "the wall is no longer the default surface") == []


def test_the_lining_of_the_walls_is_the_material_surface_that_no_object_uses():
    from fds_agent.fds_runner import wall_lining
    text = ("&MESH IJK=10,10,10, XB=0,5,0,4,0,2.5 /\n&MATL ID='BRICK', DENSITY=1600. /\n&MATL ID='FOAM', DENSITY=40. /\n"
            "&SURF ID='BRICK_SURF', MATL_ID='BRICK', THICKNESS=0.2 /\n&SURF ID='FOAM_SURF', MATL_ID='FOAM', THICKNESS=0.1 /\n"
            "&OBST XB=2,4,1.5,2.4,0,0.5, SURF_ID='FOAM_SURF' /\n&VENT XB=1,1.9,4,4,0,2, SURF_ID='OPEN' /\n&TAIL /\n")
    lining = wall_lining(scan(text), [0, 5, 0, 4, 0, 2.5])
    assert lining["surface"] == "BRICK_SURF" and lining["bare"] == ["XMIN", "XMAX", "YMIN", "YMAX"]
    assert wall_lining(scan(text.replace("THICKNESS=0.2 /", "THICKNESS=0.2, DEFAULT=T /")), [0, 5, 0, 4, 0, 2.5]) is None


def test_a_layer_thickness_named_for_a_material_is_set_on_its_layer():
    text = ("&MATL ID='GYPSUM', DENSITY=930. /\n&MATL ID='CONCRETE', DENSITY=2300. /\n&MATL ID='FOAM', DENSITY=40. /\n"
            "&SURF ID='WALL', MATL_ID='GYPSUM','CONCRETE', THICKNESS=0.013,0.087, DEFAULT=T /\n&SURF ID='SOFA', MATL_ID='FOAM', THICKNESS=0.1 /\n&TAIL /\n")
    off = A.layer_edits("Now make the concrete 0.1 m thick and give the gypsum back as a 13 mm lining on the room side.", text)
    assert off == ["the request names a layer of 0.1 m of CONCRETE: set THICKNESS(2)=0.1 on SURF WALL"]
    assert "THICKNESS=0.013,0.1, DEFAULT=T /" in correct(text, off, {})
    assert A.layer_edits("the wall is 20 mm of gypsum on 0.087 m of concrete", text) == ["the request names a layer of 0.02 m of GYPSUM: set THICKNESS(1)=0.02 on SURF WALL"]
    # the size of an object of that material is not the thickness of a layer
    assert A.layer_edits("a sofa of 2 m x 0.9 m x 0.5 m of foam", text) == []


def test_the_lining_is_the_first_layer_and_a_slab_that_repeats_it_goes():
    before = ("&MESH IJK=40,30,24, XB=0,4,0,3,0,2.4 /\n&MATL ID='GYPSUM', DENSITY=930. /\n&MATL ID='CONCRETE', DENSITY=2300. /\n"
              "&SURF ID='WALL', MATL_ID='CONCRETE', THICKNESS=0.2, DEFAULT=T /\n&OBST XB=1,3,1,2,0,0.5 /\n&TAIL /\n")
    after = before.replace("MATL_ID='CONCRETE', THICKNESS=0.2,", "MATL_ID='CONCRETE', 'GYPSUM', THICKNESS=0.1,0.013, BACKING='VOID',").replace(
        "&TAIL", "&OBST XB=0,0.013,0,3,0,2.4, SURF_ID='WALL' /\n&TAIL")
    words = "Now make the concrete 0.1 m thick and give the gypsum back as a 13 mm lining on the room side."
    off = A.layer_edits(words, after) + A.lining_again(before, after)
    assert len(off) == 2 and "write GYPSUM first" in off[0] and "lays SURF WALL once more" in off[1]
    new = correct(after, off, {})
    assert "&SURF ID='WALL', MATL_ID='GYPSUM','CONCRETE', THICKNESS=0.013,0.1, BACKING='VOID', DEFAULT=T /" in new and "XB=0,0.013" not in new
    assert A.layer_edits(words, new) == [] and A.lining_again(before, new) == []
    assert A.lining_again(before, after.replace("XB=0,0.013,0,3,0,2.4", "XB=2,2.1,0,1,0,2.4")) == []      # a partition in the room stays


def test_a_change_that_comes_back_as_another_model_is_seen_and_a_lost_layer_is_added():
    other = "&HEAD CHID='b' /\n&MESH IJK=20,20,20, XB=0,1,0,1,0,1 /\n&MATL ID='FOAM', DENSITY=30., REFERENCE_TEMPERATURE=320. /\n&TAIL /\n"
    words = "Change the reference temperature to 320 C and the density of the foam to 30 kg/m3."
    assert A.replaced(DECK, other, words) and not A.replaced(DECK, correct(DECK, A.value_edits(words, DECK), {}), words)
    assert not A.replaced(DECK, other, "Write a new input for a box of 1 m with foam of density 30") and not A.replaced(DECK, other, "now a box of 1 m")
    before = "&MATL ID='GYPSUM', DENSITY=930. /\n&MATL ID='CONCRETE', DENSITY=2300. /\n&SURF ID='WALL', MATL_ID='CONCRETE', THICKNESS=0.2, DEFAULT=T /\n&TAIL /\n"
    after = before.replace("MATL_ID='CONCRETE', THICKNESS=0.2,", "MATL_ID='GYPSUM', THICKNESS=0.013, HT3D=T,")
    off = A.layer_edits("Now make the concrete 0.1 m thick and give the gypsum back as a 13 mm lining on the room side.", after, before)
    assert off == ["the request names a layer of 0.1 m of CONCRETE and SURF WALL has lost that material: add CONCRETE with THICKNESS 0.1 to SURF WALL"]
    assert "&SURF ID='WALL', MATL_ID='GYPSUM','CONCRETE', THICKNESS=0.013,0.1, HT3D=T, DEFAULT=T /" in correct(after, off, {})


def test_only_a_temperature_of_the_surroundings_is_the_ambient_one():
    assert not A.ambient_said("Change the reference temperature to 320 C and the density of the foam to 30 kg/m3.", 320)
    assert not A.ambient_said("a sprinkler that opens at 74 C in a warm room", 74) and not A.ambient_said("ambient 20 C, wall temperature 300 C", 300)
    assert A.ambient_said("The room is at an ambient temperature of 35 C.", 35) and A.ambient_said("a cold store, initially at -18 °C", -18)


def test_wall_vents_added_for_a_surface_that_was_the_default_go():
    before = "&MESH IJK=40,30,24, XB=0,4,0,3,0,2.4 /\n&MATL ID='G', DENSITY=930. /\n&SURF ID='WALL', MATL_ID='G', THICKNESS=0.013, DEFAULT=T /\n&VENT XB=4,4,1,1.9,0,2, SURF_ID='OPEN' /\n&TAIL /\n"
    after = before.replace(", DEFAULT=T", "").replace("&TAIL", "&VENT XB=0,0,0,3,0,2.4, SURF_ID='WALL' /\n&VENT XB=0,4,3,3,0,2.4, SURF_ID='WALL' /\n&TAIL")
    off = A.default_lost(before, after, "thicker wall") + A.lining_again(before, after)
    new = correct(after, off, {})
    assert len(off) == 3 and "SURF_ID='WALL'" not in new and "DEFAULT=T /" in new and "SURF_ID='OPEN'" in new


def test_a_room_that_starts_at_a_temperature_has_that_ambient_temperature():
    assert A.ambient_said("a server room 6 m x 4 m x 3 m with a door 1 m x 2.1 m that starts at 30 C. A cabinet burns on its top with 120 kW.", 30)
    assert not A.ambient_said("the sprinkler is at the ceiling and activates at 68 C", 68) and not A.ambient_said("the burner surface is at 500 C", 500)


def test_a_fan_that_is_missing_is_built_from_the_request():
    q = "A bathroom 2.4 m x 2 m x 2.4 m with a door 0.8 m x 2 m and a 0.4 m x 0.4 m extract grille in the ceiling that removes 0.05 m3/s."
    flows = A.flows_placed(A.flows_said(q), q)
    assert flows[0]["size_m"] == [0.4, 0.4] and flows[0]["face"] == "ceiling"
    text = "&MESH IJK=24,20,24, XB=0,2.4,0,2,0,2.4 /\n&SURF ID='FIRE', HRRPUA=333.3 /\n&VENT XB=2.4,2.4,1.2,2,0,2, SURF_ID='OPEN' /\n&TAIL /\n"
    p = ["no VENT moves air out as requested: use a SURF with VOLUME_FLOW=0.05 (negative is into the domain) on a VENT that lies on an outer face of the mesh, separate from the open door; it is 0.4 m x 0.4 m in the ceiling"]
    new = correct(text, p, {"openings": []})
    assert "&SURF ID='EXTRACT', VOLUME_FLOW=0.05 /" in new and "&VENT XB=1,1.4,0.8,1.2,2.4,2.4, SURF_ID='EXTRACT' /" in new
    assert correct(text, [p[0].split(";")[0]], {}) == text           # without a size and a face nothing is made up


def test_materials_that_nothing_uses_get_a_surface():
    text = ("&MATL ID='BRICK', CONDUCTIVITY=0.7, SPECIFIC_HEAT=0.84, DENSITY=1600. /\n&MATL ID='FOAM', CONDUCTIVITY=0.05, DENSITY=40. /\n"
            "&SURF ID='FIRE', HRRPUA=100. /\n&OBST XB=1,3,1,2,0,0.5, MATL_ID='FOAM' /\n&TAIL /\n")
    wanted = {"materials": [{"conductivity": 0.7, "density": 1600, "specific_heat": 0.84, "thickness_m": 0.2}]}
    off = A.material_surfaces(wanted, text)
    new = correct(text, off, wanted)
    assert "&SURF ID='BRICK_SURF', MATL_ID='BRICK', THICKNESS=0.2 /" in new and "&SURF ID='FOAM_BODY', VARIABLE_THICKNESS=T /" in new
    assert "&OBST XB=1,3,1,2,0,0.5, MATL_ID='FOAM', SURF_ID='FOAM_BODY' /" in new and A.material_surfaces(wanted, new) == []
    assert A.thickness_said("walls of 0.2 m of brick and a sofa of 2 m x 0.9 m x 0.5 m", 0.2) and not A.thickness_said("a sofa of 2 m x 0.9 m x 0.5 m of foam", 0.5)


def test_the_size_of_the_fire_is_read_from_the_words_that_tie_it_to_the_fire():
    assert A.fire_size_said("a door 0.8 m x 2 m and a 0.4 m x 0.4 m extract grille. A waste bin fire of 0.3 m x 0.3 m releases 30 kW.") == [0.3, 0.3]
    assert A.fire_size_said("Door 0.8 m x 2 m, burner 0.5 m x 0.5 m with 150 kW.") == [0.5, 0.5] and A.fire_size_said("a 0.6 m x 0.6 m burner") == [0.6, 0.6]
    assert A.fire_size_said("A cabinet of 0.6 m x 1 m, 2 m high, burns on its top") is None and A.fire_size_said("a sofa of 2 m x 0.9 m x 0.5 m and a burner") is None


def test_a_wind_over_a_whole_end_becomes_the_inflow_there():
    q = "a tunnel 40 m x 8 m x 6 m, open at both ends, with a wind of 2.5 m/s blowing in over the whole cross-section at one end."
    f = A.flows_placed(A.flows_said(q), q)
    assert f and f[0].get("face") == "end"
    text = "&MESH IJK=80,16,12, XB=0,40,0,8,0,6 /\n&VENT DB='XMIN', SURF_ID='OPEN' /\n&VENT DB='XMAX', SURF_ID='OPEN' /\n&WIND SPEED=2.5 /\n&TAIL /\n"
    p = ["no VENT moves air in as requested: use a SURF with VEL=-2.5 (negative is into the domain) on a VENT that lies on an outer face of the mesh, separate from the open door; it covers one whole end"]
    new = correct(text, p, {})
    assert "&SURF ID='WIND_IN', VEL=-2.5 /" in new and "&VENT DB='XMIN', SURF_ID='WIND_IN' /" in new and "DB='XMAX', SURF_ID='OPEN'" in new and "&WIND" not in new


def test_air_that_enters_through_one_end_leaves_one_open_boundary():
    from fds_agent.agent import _ONE_END_IN
    assert _ONE_END_IN.search("A duct 12 m long with 3 m/s of air blown in at one end and the other end open.")
    assert _ONE_END_IN.search("Air enters over the whole section at one end with 0.8 m/s, the other end is open.")
    assert not _ONE_END_IN.search("A channel with both ends open and a wind of 2 m/s.")


def test_the_size_of_a_grille_is_read_when_it_follows_the_rate():
    from fds_agent.agent import flows_placed
    flow = [{"volume_m3_s": None, "velocity_m_s": 2.0, "direction": "in"}]
    got = flows_placed(flow, "Air comes in at 2 m/s through a 0.5 m x 0.3 m grille in one wall and leaves through an open door 0.9 m x 2 m.")
    assert got[0]["size_m"] == [0.5, 0.3] and got[0]["face"] == "wall"
    assert "size_m" not in flows_placed(flow, "Air comes in at 2 m/s and leaves through an open door 0.9 m x 2 m in one wall.")[0]


def test_a_length_that_the_model_lists_as_a_flow_is_left_out():
    from fds_agent.agent import flows_as_said
    words = "Air enters at 2 m/s through a 0.5 m x 0.3 m grille in one wall."
    listed = [{"direction": "in", "volume_m3_s": 0.5, "velocity_m_s": None}, {"direction": "in", "volume_m3_s": None, "velocity_m_s": 2.0}]
    assert [f["velocity_m_s"] for f in flows_as_said(listed, words)] == [2.0]
    both = "A fan extracts 0.5 m3/s through a 0.5 m x 0.5 m grille."
    assert len(flows_as_said([{"direction": "out", "volume_m3_s": 0.5, "velocity_m_s": None}], both)) == 1


def test_a_supply_in_the_floor_is_moved_to_the_wall_that_the_request_names():
    from fds_agent.agent import _flow_face
    flow = {"direction": "in", "volume_m3_s": None, "velocity_m_s": 2.0, "size_m": [0.5, 0.3], "face": "wall"}
    found = {"box_m": [0, 4, 0, 3, 0, 2.4], "cell_m": 0.1, "vents": [{"plane": "x=4"}],
             "flows": [{"surface": "IN", "direction": "in", "volume_m3_s": 0.3, "velocity_m_s": 2.0, "face": "ZMIN"}]}
    assert _flow_face(flow, found) == ["the VENT of SURF IN lies in the floor, but the request puts it in a wall: give it XB=0,0,1.2,1.7,1,1.3 in place of its XB"]
    found["flows"][0]["face"] = "YMAX"
    assert _flow_face(flow, found) == []


def test_the_row_of_a_named_parameter_is_written_out():
    from fds_agent.agent import table_rows
    text = "Table: Things (THNG namelist group)\nKeyword | Type | Description | Units | Default\nABC_RATE | Real | Section 4.2 | 1/s | 0.5\nABC_TIME | Real | Section 4.3 | s | 2"
    got = table_rows("What happens when ABC_TIME is left out?", {3: text})
    assert "ABC_TIME in the table of [doc:3]: type Real, description Section 4.3, units s, default 2." in got and "ABC_RATE" not in got
    assert table_rows("What happens when ABC_TIME is left out?", {3: "no table here ABC_TIME"}) == ""


def test_a_remark_added_after_a_record_is_no_change():
    from fds_agent.agent import input_changes
    old = "&VENT XB=5,5,1,1.9,0,2, SURF_ID='OPEN' /\n&OBST XB=0,1,0,1,0,1 /"
    new = "&VENT XB=5,5,1,1.9,0,2, SURF_ID='OPEN' /  the door\n&OBST XB=0,1,0,1,0,2 /  taller"
    assert input_changes(old, new) == "- &OBST XB=0,1,0,1,0,1 /\n+ &OBST XB=0,1,0,1,0,2 / taller"
    assert input_changes("&DUMP RENDER_FILE='a/b.ge1' /", "&DUMP RENDER_FILE='a/c.ge1' /").count("\n") == 1


def test_the_gas_of_a_decomposing_material_is_the_fuel_of_the_reaction_when_the_file_has_no_such_gas():
    from fds_agent.agent import fuel_released
    text = ("&REAC FUEL='PROPANE', SOOT_YIELD=0.02 /\n"
            "&MATL ID='FOAM', DENSITY=40., NU_SPEC=1., SPEC_ID='FOAMGAS', REFERENCE_TEMPERATURE=280., HEAT_OF_COMBUSTION=22700. /\n"
            "&MATL ID='WET', DENSITY=500., NU_SPEC=1., SPEC_ID='WATER VAPOR', REFERENCE_TEMPERATURE=100. /\n")
    got = fuel_released(text)
    assert "ID='FOAM', DENSITY=40., NU_SPEC=1., SPEC_ID='PROPANE'" in got and "SPEC_ID='WATER VAPOR'" in got and "HEAT_OF_COMBUSTION=22700." in got
    declared = text + "&SPEC ID='FOAMGAS', FORMULA='C6H7NO2' /\n"
    assert fuel_released(declared) == declared
    assert fuel_released(text.replace("&REAC FUEL='PROPANE', SOOT_YIELD=0.02 /\n", "")) == text.replace("&REAC FUEL='PROPANE', SOOT_YIELD=0.02 /\n", "")


def test_one_more_thing_asked_for_that_came_back_as_another_model_is_seen():
    from fds_agent.agent import replaced
    before = ("&HEAD CHID='room' /\n&MESH IJK=50,40,25, XB=0,5,0,4,0,2.5 /\n&TIME T_END=120. /\n&REAC FUEL='PROPANE' /\n"
              "&SURF ID='FIRE', HRRPUA=1000. /\n&OBST XB=0,2,0,0.9,0,0.5 /\n&VENT XB=0.8,1.1,0.3,0.6,0.5,0.5, SURF_ID='FIRE' /\n&TAIL /\n")
    other = "&HEAD CHID='table' /\n&MESH IJK=100,100,100, XB=0,10,0,10,0,10 /\n&TIME T_END=120. /\n&OBST XB=4.4,5.6,4.6,5.4,0,0.75 /\n&TAIL /\n"
    assert replaced(before, other, "Now add a table 1.2 m x 0.8 m, 0.75 m high, in the middle of the room.")
    assert not replaced(before, before.replace("&TAIL /", "&OBST XB=1.9,3.1,1.6,2.4,0,0.7 /\n&TAIL /"), "Add a table 1.2 m x 0.8 m, 0.75 m high, in the middle of the room.")
    assert not replaced(before, other, "Write a new input for a hall of 10 m with a table in it.")


def test_a_box_added_in_the_middle_of_the_room_is_written_from_the_words_and_nothing_is_guessed():
    from fds_agent.agent import added_object
    before = "&HEAD CHID='room' /\n&MESH IJK=50,40,25, XB=0,5,0,4,0,2.5 /\n&MATL ID='FOAM', CONDUCTIVITY=0.05, SPECIFIC_HEAT=1.0, DENSITY=40. /\n&TAIL /\n"
    lines, note = added_object("Now add a wooden desk 1.2 m x 0.8 m, 0.75 m high, in the middle of the room, wood with density 500, conductivity 0.14 and specific heat 1.4.", before)
    assert lines.splitlines() == ["&MATL ID='WOOD', DENSITY=500, CONDUCTIVITY=0.14, SPECIFIC_HEAT=1.4 /", "&OBST ID='DESK', XB=1.9,3.1,1.6,2.4,0,0.75, MATL_ID='WOOD' /"]
    assert "0.75 m" in note and "nearest cell face" in note
    assert added_object("Add a steel cabinet of 0.6 m by 0.4 m by 1.8 m in the centre of the room.", before) == ("&OBST ID='CABINET', XB=2.2,2.8,1.8,2.2,0,1.8 /", "")
    assert added_object("Put a box 1 m x 1 m x 1 m next to the door.", before) == ("", "")              # no place that the program can work out
    assert added_object("Add a shelf 12 m x 0.8 m, 0.75 m high, in the middle of the room.", before) == ("", "")     # does not fit
    assert added_object("Add a shelf 1 m x 0.8 m, 0.7 m high, in the middle of the room.", before + "&MESH IJK=10,10,10, XB=5,6,0,1,0,1 /\n") == ("", "")


def test_the_height_of_a_thing_is_not_the_thickness_of_a_layer():
    from fds_agent.agent import thickness_said
    assert not thickness_said("Add a wooden desk 1.2 m x 0.8 m, 0.75 m high, in the middle of the room.", 0.75)
    assert thickness_said("The walls are 0.2 m of brick and the door is 2 m high.", 0.2) and not thickness_said("The walls are 0.2 m of brick and the door is 2 m high.", 2.0)


def test_a_thing_written_to_begin_at_its_own_height_is_set_on_the_floor():
    from fds_agent.agent import raised
    from fds_agent.correct import correct
    before = "&HEAD CHID='room' /\n&MESH IJK=50,40,25, XB=0,5,0,4,0,2.5 /\n&OBST XB=2,4,0,0.9,0,0.5 /\n&TAIL /\n"
    words = "Add a desk 1.2 m x 0.8 m, 0.75 m high, in the middle of the room."
    text = before.replace("&TAIL /", "&OBST XB=1.9,3.1,1.6,2.4,0.75,1.5 /\n&TAIL /")
    said = raised(before, text, words)
    assert len(said) == 1 and "write XB=1.9,3.1,1.6,2.4,0,0.75 " in said[0]
    assert "&OBST XB=1.9,3.1,1.6,2.4,0,0.75 /" in correct(text, said, {}) and "&OBST XB=2,4,0,0.9,0,0.5 /" in correct(text, said, {})
    assert raised(before, before.replace("&TAIL /", "&OBST XB=1.9,3.1,1.6,2.4,0,0.75 /\n&TAIL /"), words) == []
    assert raised(before, text, "Add a cupboard 1.2 m x 0.8 m, 0.75 m high, hanging on the wall above the desk.") == []
    on_top = before.replace("&TAIL /", "&OBST XB=2,3,0,0.9,0.5,1.0 /\n&TAIL /")
    assert raised(before, on_top, "Add a box 1 m x 0.9 m, 0.5 m high.") == []           # it stands on the thing below it


def test_a_fire_given_only_by_its_power_is_not_written_over_the_whole_floor():
    from fds_agent.agent import mismatches
    from fds_agent.correct import correct
    text = ("&HEAD CHID='room' /\n&MESH IJK=40,30,24, XB=0,4,0,3,0,2.4 /\n&TIME T_END=60. /\n&REAC FUEL='PROPANE' /\n"
            "&SURF ID='FIRE', HRRPUA=25 /\n&VENT XB=0,4,0,3,0,0, SURF_ID='FIRE' /\n&TAIL /\n")
    found = contents(scan(text), full=True)
    said = mismatches({"fire_kW": 300.0}, found)
    assert len(said) == 1 and "write XB=1.5,2.5,1,2,0,0 and HRRPUA=300 on SURF FIRE" in said[0]
    new = correct(text, said, {"fire_kW": 300.0})
    assert "&VENT XB=1.5,2.5,1,2,0,0, SURF_ID='FIRE' /" in new and "HRRPUA=300" in new
    assert mismatches({"fire_kW": 300.0, "fire_whole_floor": True}, found) == []           # asked for in those words
    assert mismatches({"fire_kW": 300.0, "burner_sides_m": [4, 3]}, found) == []            # its size was given
    assert mismatches({"fire_kW": 300.0}, contents(scan(new), full=True)) == []
