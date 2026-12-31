"""Scenarios are copies of an input in which only the named parameters differ."""
import pytest

from fds_agent import scenarios
from fds_agent.tools import ToolError

BASE = """Text before the first record stays.
&HEAD CHID='wall', TITLE='Layered wall' /
&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /
&TIME T_END=10. /
&MATL ID='FOAM', CONDUCTIVITY=0.03, SPECIFIC_HEAT=1.4, DENSITY=40.,
      N_REACTIONS=1, REFERENCE_TEMPERATURE=350., NU_SPEC=1., SPEC_ID='PROPANE', HEAT_OF_REACTION=1500. /
&MATL ID='BRICK', CONDUCTIVITY=0.7, SPECIFIC_HEAT=0.8, DENSITY=1600. /
&REAC FUEL='PROPANE' /
&SURF ID='WALL', COLOR='GRAY', MATL_ID='FOAM', THICKNESS=0.05, BACKING='EXPOSED' /   the wall
&SURF ID='OTHER', MATL_ID='BRICK', THICKNESS=0.1 /
&OBST XB=0.4,0.6,0,1,0,1, SURF_ID='WALL' /
&TAIL /
"""


def _one(edits, name="s"):
    out = scenarios.build(BASE, [{"name": name, "edits": edits}])["scenarios"][0]
    assert "error" not in out, out.get("error")
    return out


def _lines_changed(new: str) -> list[int]:
    return [k + 1 for k, (a, b) in enumerate(zip(BASE.split("\n"), new.split("\n"))) if a != b]


def test_an_adiabatic_surface_loses_its_solid_and_nothing_else_changes():
    s = _one([{"do": "adiabatic", "surf": "WALL"}], "adiabatic")
    assert s["chid"] == "wall_adiabatic" and "CHID='wall_adiabatic', TITLE='Layered wall'" in s["text"]
    assert "&SURF ID='WALL', COLOR='GRAY', ADIABATIC=T /   the wall" in s["text"]
    assert _lines_changed(s["text"]) == [2, 9] and len(s["text"].split("\n")) == len(BASE.split("\n"))
    assert [c["line"] for c in s["changes"]] == [9] and "testing only" in s["remarks"][0]


@pytest.mark.parametrize("kind", ["VOID", "INSULATED", "EXPOSED"])
def test_the_backing_of_a_layered_surface(kind):
    if kind == "EXPOSED":
        with pytest.raises(AssertionError):     # the base has it already: the scenario would change nothing
            _one([{"do": "backing", "surf": "WALL", "value": kind}])
        return
    s = _one([{"do": "backing", "surf": "WALL", "value": kind}])
    assert f"THICKNESS=0.05, BACKING='{kind}' /   the wall" in s["text"] and _lines_changed(s["text"]) == [2, 9]
    s = _one([{"do": "backing", "surf": "OTHER", "value": kind}])
    assert f"&SURF ID='OTHER', MATL_ID='BRICK', THICKNESS=0.1, BACKING='{kind}' /" in s["text"]


def test_a_material_without_its_reaction():
    s = _one([{"do": "inert", "matl": "FOAM"}])
    assert "&MATL ID='FOAM', CONDUCTIVITY=0.03, SPECIFIC_HEAT=1.4, DENSITY=40. /" in s["text"]
    assert "&MATL ID='BRICK', CONDUCTIVITY=0.7" in s["text"]


def test_set_remove_and_swap():
    s = _one([{"do": "set", "group": "MATL", "id": "FOAM", "name": "REFERENCE_TEMPERATURE", "value": "400."},
              {"do": "set", "group": "SURF", "id": "WALL", "name": "TMP_INNER", "value": "50"},
              {"do": "remove", "group": "SURF", "id": "WALL", "name": "COLOR"},
              {"do": "swap", "what": "MATL_ID", "old": "FOAM", "new": "BRICK"}])
    assert "N_REACTIONS=1, REFERENCE_TEMPERATURE=400., NU_SPEC=1." in s["text"]
    assert "&SURF ID='WALL', MATL_ID='BRICK', THICKNESS=0.05, BACKING='EXPOSED', TMP_INNER=50 /   the wall" in s["text"]
    s = _one([{"do": "swap", "what": "SURF_ID", "old": "WALL", "new": "OTHER"}])
    assert "&OBST XB=0.4,0.6,0,1,0,1, SURF_ID='OTHER' /" in s["text"] and "&SURF ID='WALL'" in s["text"]
    s = _one([{"do": "set", "group": "SURF", "id": "WALL", "name": "COLOR", "value": "RED"}])
    assert "COLOR='RED', MATL_ID='FOAM'" in s["text"]


@pytest.mark.parametrize("edits,word", [
    ([{"do": "adiabatic", "surf": "NONE"}], "no &SURF with ID='NONE'"),
    ([{"do": "backing", "surf": "WALL", "value": "OPEN"}], "BACKING is one of"),
    ([{"do": "swap", "what": "SURF_ID", "old": "WALL", "new": "MISSING"}], "no &SURF with ID='MISSING'"),
    ([{"do": "set", "group": "SURF", "id": "WALL", "name": "THICKNESS", "value": "0.1 / &OBST"}], "may not"),
    ([{"do": "set", "group": "SURF", "id": "WALL", "name": "ID", "value": "X"}], "leaves it alone"),
    ([], "changes nothing"),
    ([{"do": "explode"}], "unknown kind of change"),
])
def test_an_edit_that_cannot_be_made_is_said_and_the_other_scenarios_are_made(edits, word):
    out = scenarios.build(BASE, [{"name": "bad", "edits": edits}, {"name": "good", "edits": [{"do": "inert", "matl": "FOAM"}]}])["scenarios"]
    assert word in out[0]["error"] and "text" not in out[0] and "text" in out[1]


def test_names_must_differ_and_the_input_needs_a_chid():
    with pytest.raises(ToolError, match="different names"):
        scenarios.build(BASE, [{"name": "a b", "edits": [{"do": "inert", "matl": "FOAM"}]}, {"name": "a_b", "edits": [{"do": "inert", "matl": "FOAM"}]}])
    with pytest.raises(ToolError, match="CHID"):
        scenarios.build("&MESH IJK=1,1,1, XB=0,1,0,1,0,1 /\n", [{"name": "a", "edits": []}])
