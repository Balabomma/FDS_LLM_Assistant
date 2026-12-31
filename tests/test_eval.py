import json
from pathlib import Path

import pytest

from eval import grading, run_eval
from eval.ground_truth import analysis as truth
from eval.ground_truth.raw_fds import Case
from fds_agent.config import ROOT, load_config
from fds_agent.prompts import EXAMPLE

SMALL = ROOT / "agent_data" / "scratch" / "agent_small" / "agent_small.smv"
GEN = {i["id"]: i for i in run_eval.items("generation")}


def test_the_sets_have_the_specified_size_and_unique_ids():
    for name, n in (("docs", 50), ("generation", 20), ("analysis", 15)):
        local = ROOT / "eval" / f"{name}_local.jsonl"
        extra = len(local.read_text(encoding="utf-8").splitlines()) if local.is_file() else 0
        ids = [i["id"] for i in run_eval.items(name)]
        assert len(ids) == len(set(ids)) == n + extra


def test_reference_answers_meet_their_own_rubric_and_empty_ones_do_not():
    for i in run_eval.items("docs"):
        assert grading.grade_docs(i, i["reference"]) == [] and grading.grade_docs(i, "I do not know.")


def test_sources_added_by_the_program_do_not_count():
    item = {"must": ["TMPA"]}
    assert grading.grade_docs(item, "See the guide [doc:1].\n\nSources:\n- [doc:1] MISC: TMPA") == ["lacks TMPA"]


@pytest.mark.skipif(not (load_config().index_dir / "chunks.jsonl").is_file(), reason="the search index is not built: python -m fds_agent.ingest")
def test_evidence_is_in_the_cited_section():
    from fds_agent.retrieval import Retriever
    chunks = Retriever(load_config()).chunks
    for i in run_eval.items("docs"):
        s = i["source"]
        assert any(c.source == s["document"] and c.section_path.endswith(s["section"]) and c.page_or_lines == s["page"]
                   and c.fds_version == i["fds_version"] and " ".join(i["evidence"].split()) in " ".join(c.text.split())
                   for c in chunks), i["id"]


@pytest.mark.parametrize("text,ok", [("The peak was 20.17 kW [tool:t1].", True), ("0.02017 MW", True), ("| 20.2 |", True),
                                     ("21.0 kW", False), ("20.17 s", False), ("nothing", False)])
def test_values_need_the_right_size_and_unit(text, ok):
    assert grading.states(text, 20.1749, "kW") is ok


@pytest.mark.skipif(not SMALL.is_file(), reason="run eval/cases/agent_small.fds in agent_data/scratch/agent_small")
def test_true_values_pass_and_values_5_percent_off_fail():
    case = Case(SMALL)
    for i in run_eval.items("analysis"):
        if i["case"] == "agent_small" and i["truth"]:
            v = [truth.value(case, t) for t in i["truth"]]
            assert grading.grade_analysis(i, ", ".join(f"{x:.6g} {u}" for x, u in v), case, 0)[0] == [], i["id"]
            assert grading.grade_analysis(i, ", ".join(f"{x * 1.05 + 1:.6g} {u}" for x, u in v), case, 0)[1] == 0, i["id"]


def test_repairs_accept_only_the_intended_file():
    for i in GEN.values():
        if good := i.get("repair_of"):
            assert grading.grade_input(i, good, True) == []
            assert grading.grade_input(i, i["specification"].split("\n", 1)[1], False)
            assert grading.grade_input(i, good.replace("SOOT_YIELD=0.02", "SOOT_YIELD=0.05"), True)


def test_input_rubric():
    item = {"groups": ["MESH", "VENT", "DEVC"], "has": [["DEVC", "THERMOCOUPLE"]], "check": True, "fire_kW": 150,
            "openings": [[0.9, 2.1], [1.2, 1.0]], "t_end": 120, "cell_m": 0.1}
    assert grading.grade_input(item, EXAMPLE, True) == []
    assert grading.grade_input(item, EXAMPLE, False) and grading.grade_input(item, None, None)
    for old, new, want in (("HRRPUA=600.", "HRRPUA=300.", "the fire is 75 kW"), ("5.0,5.0,1.5,2.4,0.0,2.1", "5.0,5.0,1.5,2.5,0.0,2.1", "no opening"),
                           ("T_END=120.", "T_END=60.", "T_END"), ("IJK=50,40,30", "IJK=25,20,15", "cells of"), ("THERMOCOUPLE", "TEMPERATURE", "no &DEVC")):
        bad = grading.grade_input(item, EXAMPLE.replace(old, new), True)
        assert len(bad) == 1 and want in bad[0]


def test_open_sides_and_fires_on_obstructions():
    text = ("&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&SURF ID='F', HRRPUA=1000. /\n&OBST XB=0.2,0.7,0.2,0.4,0,0.1, SURF_IDS='F','INERT','INERT' /\n"
            + "".join(f"&VENT MB='{m}', SURF_ID='OPEN' /\n" for m in ("XMIN", "XMAX", "YMIN", "YMAX", "ZMAX")))
    item = {"groups": [], "has": [], "check": True, "fire_kW": 100, "open_sides": 5}
    assert grading.grade_input(item, text, True) == []
    assert grading.grade_input(item, text.replace("&VENT MB='ZMAX'", "!"), True)


def test_committed_files_hold_no_results_or_paths_of_private_cases():
    text = (ROOT / "eval" / "analysis.jsonl").read_text(encoding="utf-8")
    assert ":\\\\" not in text and not any("value" in t for i in map(json.loads, text.splitlines()) for t in i["truth"])
    assert Path(run_eval.HERE / "docs.jsonl").is_file()


def test_the_way_a_number_is_written_does_not_matter():
    item = GEN["g20"]
    assert grading.grade_input(item, item["repair_of"].replace("300. /", "300.0 /"), True) == []
    assert grading.grade_input(item, item["repair_of"].replace("300. /", "30.0 /"), True)


def test_a_file_that_cannot_be_read_is_a_failure_not_a_crash():
    assert "cannot be read" in grading.grade_input(GEN["g01"], "&HEAD CHID='a'\n&MESH IJK=1,1,1 /", False)[0]


def test_no_test_question_is_built_into_the_program():
    """Audit: a run of ten words from any evaluation question in the program would mean that it was fitted to the test."""
    import json
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    words = lambda s: re.findall(r"[a-z0-9.]+", s.lower())
    program = " ".join(words(" ".join(p.read_text(encoding="utf-8") for p in (root / "fds_agent").glob("*.py"))))
    hits = []
    for f in (root / "eval").glob("*.jsonl"):
        for line in f.read_text(encoding="utf-8").splitlines():
            q = json.loads(line)
            asked = words(str(q.get("question") or q.get("specification") or "").split("&HEAD")[0])
            hits += [(f.name, q.get("id"), " ".join(asked[i:i + 10])) for i in range(len(asked) - 9) if " ".join(asked[i:i + 10]) in program]
    assert hits == []


def test_a_word_of_the_language_is_graded_without_its_case_and_an_array_with_its_index():
    from eval import grading
    assert grading.grade_docs({"must": ["constant", "quadratic", "HRRPUA"]}, "1. Constant volume. 2. Quadratic fan. hrrpua") == ["lacks HRRPUA"]
    assert grading._unindexed("ID='W', THICKNESS(1)=0.012, MATL_ID(1,1)='G'") == "ID='W', THICKNESS=0.012, MATL_ID='G'"
