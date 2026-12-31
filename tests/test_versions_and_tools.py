"""Program-made corrections, FDS releases and the tools of the FDS repository."""

import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from fds_agent import agent as A, utilities as U, versions as V
from fds_agent.config import load_config
from fds_agent.correct import correct
from fds_agent.fds_runner import contents, scan, settings

CFG = load_config()
SOURCE = (CFG.fds_source_dir / "Utilities").is_dir()
needs_fds = pytest.mark.skipif(bool(CFG.fdsinit_path) and not Path(CFG.fdsinit_path).is_file(), reason="the set-up script of FDS is not on this computer")
needs_source = pytest.mark.skipif(not SOURCE, reason="the FDS source is not on this computer")
ROOM = """&HEAD CHID='r' /
&MESH IJK=40,30,25, XB=0,4,0,3,0,2.5 /
&TIME T_END=60. /
&SURF ID='FIRE', HRRPUA=400., TAU_Q=-30. /
&VENT XB=1.75,2.25,1.25,1.75,0,0, SURF_ID='FIRE' /
&VENT XB=4,4,1,1.9,0,2, SURF_ID='OPEN' /
&TAIL /
"""
WANT = {"fire_kW": 100, "burner_sides_m": [0.5, 0.5], "openings": [{"width_m": 0.9, "height_m": 2.0}], "duration_s": 60, "cell_m": 0.1}


def off(text, wanted):
    records = scan(text)
    found, more = contents(records, full=True), settings(records)
    return A.mismatches(A.without_fans(wanted, found, more["flows"]), found) + A.setting_mismatches(wanted, more)


@pytest.mark.parametrize("old, new, extra", [
    ("XB=4,4,1,1.9,0,2", "XB=4,4,1.5,3,0,2.5", {}),                         # a door of the wrong size
    ("XB=4,4,1,1.9,0,2", "XB=4,4,1,1.9,0,0", {}),                           # a door without area
    ("XB=1.75,2.25,1.25,1.75,0,0", "XB=1.75,2.15,1.25,1.75,0,0", {}),       # a burner of the wrong size
    ("XB=1.75,2.25,1.25,1.75,0,0", "XB=1.75,2.25,0,0,1,1.5", {"burner_on_floor": True}),
    ("IJK=40,30,25", "IJK=40,60,50", {}), ("T_END=60.", "T_END=9.", {}), ("HRRPUA=400.", "HRRPUA=100.", {}),
    ("TAU_Q=-30.", "TAU_Q=-120.", {"growth_s": 100.0}), ("&TAIL /", "&TAIL /", {"ambient_C": 30}), ("&TAIL /", "&TAIL /", {"wind_m_s": 2.0}),
    ("&TAIL /", "&WIND DIRECTION=180. /\n&TAIL /", {"wind_m_s": 2.0}),
])
def test_exact_corrections(old, new, extra):
    text, wanted = ROOM.replace(old, new), WANT | extra
    assert off(text, wanted) and off(correct(text, off(text, wanted), wanted), wanted) == []


def test_a_fan_on_the_ceiling_is_not_taken_for_a_window():
    text = ROOM.replace("&TAIL /", "&SURF ID='FAN', VOLUME_FLOW=-0.5 /\n&VENT XB=4,4,1.25,1.75,2.5,2.5, SURF_ID='FAN' /\n&TAIL /")
    wanted = WANT | {"openings": [*WANT["openings"], {"width_m": 0.5, "height_m": 0.5}], "flows": [{"direction": "out", "volume_m3_s": 0.5, "velocity_m_s": None}]}
    fixed = correct(text, off(text, wanted), wanted)
    assert off(fixed, wanted) == [] and fixed.count("'OPEN'") == 1 and "XB=3.5,4,1.25,1.75,2.5,2.5" in fixed


def test_open_sides_are_written_so_that_every_release_reads_them():
    text = ROOM.replace("&VENT XB=4,4,1,1.9,0,2, SURF_ID='OPEN' /\n", "")
    wanted = WANT | {"openings": [], "open_sides": 5}
    fixed = correct(text, off(text, wanted), wanted)
    assert off(fixed, wanted) == [] and "DB=" not in fixed and V.check(fixed, "6.5.3") == []


def test_wind_is_no_fan_and_a_direction_must_be_said():
    flow = {"direction": "out", "volume_m3_s": None, "velocity_m_s": 2}
    base = {"fire_kW": None, "burner_sides_m": None, "openings": []}
    assert A.stated_only(base | {"flows": [flow]}, "A burner outdoors with 2 m/s wind", {})["flows"] == []
    assert A.stated_only(base | {"flows": [flow]}, "A room with 2 m/s through a vent", {})["flows"] == []
    assert A.stated_only(base | {"flows": [flow]}, "A fan extracts air at 2 m/s", {})["flows"] == [flow]
    inward = flow | {"direction": "in"}
    assert A.stated_only(base | {"flows": [inward]}, "a tunnel with a wind of 2 m/s blowing in over the cross-section at one end", {})["flows"] == [inward]


LINED = """&MESH IJK=30,30,24, XB=0,3,0,3,0,2.4 /
&MATL ID='G', CONDUCTIVITY=0.17, SPECIFIC_HEAT=1., DENSITY=800. /
&SURF ID='BOARD', MATL_ID='G', THICKNESS=0.012 /
{}
&TAIL /
"""
WALLS = {"openings": [{"width_m": 0.8, "height_m": 2.0}], "materials": [{"conductivity": 0.17, "density": 800, "specific_heat": 1.0, "thickness_m": 0.012}],
         "walls": True, "closed_room": True}
DOOR = "&VENT XB=3,3,1,1.8,0,2, SURF_ID='OPEN' /"


@pytest.mark.parametrize("vents", [
    f"&VENT XB=0,3,0,.5,0,2.4, SURF_ID='BOARD' / a block\n{DOOR}",                                                 # walls as blocks
    f"&VENT XB=3,3,0,3,0,2.4, SURF_ID='BOARD' / it closes the door\n{DOOR}",
    "&VENT XB=0,3,0,0,0,2.4, SURF_ID='OPEN' / wall\n&VENT XB=2.2,3,1,1.8,0,2.4, SURF_ID='OPEN' / a door as a block",     # a whole wall open
    DOOR])
def test_walls_of_a_material(vents):
    text = LINED.format(vents)
    fixed = correct(text, off(text, WALLS), WALLS)
    assert off(text, WALLS) and off(fixed, WALLS) == []
    assert fixed.count("'BOARD' /") == 4 and fixed.count("'OPEN'") == 1 and fixed.index("'OPEN'") < fixed.index("SURF_ID='BOARD'")


def test_a_ceiling_lining_and_open_sides_that_were_asked_for_stay():
    text = LINED.format("&VENT XB=0,3,0,3,2.4,2.4, SURF_ID='BOARD' /\n" + DOOR)
    assert "XB=0,3,0,3,2.4,2.4" in correct(text, off(text, WALLS), WALLS)
    say = A.stated_words
    assert say("a room with walls of concrete", {}) == {"walls": True, "closed_room": True} and say("a room with an open ceiling", {}) == {}
    assert say("a tunnel, open at both ends", {}) == {} and say("a room with an open door 1 m x 2 m", {}) == {"closed_room": True, "openings_named": 1}
    whole = {"openings": [{"width_m": 3, "height_m": 2.4}], "closed_room": True}         # the opening is the whole wall
    assert off(LINED.format("&VENT XB=0,3,0,0,0,2.4, SURF_ID='OPEN' /"), whole) == []


HALL = """&MESH IJK=50,50,30, XB=0,5,0,5,0,3 /
&REAC FUEL='PROPANE' /
&SURF ID='FIRE', HRRPUA=400. /
&SURF ID='FAN', VOLUME_FLOW=0.4 /
{}
&VENT XB=5,5,2,3,0,2, SURF_ID='OPEN' /
&TAIL /
"""


@pytest.mark.parametrize("bad, good", [
    # a second fire, and a door that lies on the floor
    ("&OBST XB=2,3,2,3,0,.5, SURF_IDS='FIRE','INERT','INERT' /\n&VENT XB=2,3,0,0,0,.5, SURF_ID='FIRE' / again\n&VENT XB=2,3,0,2,0,0, SURF_ID='OPEN' / door",
     "&OBST XB=2,3,2,3,0,.5, SURF_IDS='FIRE','INERT','INERT' /"),
    # a table top without thickness gets one cell
    ("&OBST XB=2,3,2,3,.7,.7, SURF_IDS='FIRE','INERT','INERT' / top", "&OBST XB=2,3,2,3,0.6,0.7, SURF_IDS='FIRE','INERT','INERT' / top"),
    # a fire that hangs in the air gets a plate that burns on its top
    ("&VENT XB=2,3,2,3,0.7,0.7, SURF_ID='FIRE' / top", "&OBST XB=2,3,2,3,0.6,0.7, SURF_IDS='FIRE','INERT','INERT' / top"),
    # a ceiling vent with a thickness, a burning box of the wrong size
    ("&VENT XB=2,3,2,3,0,0, SURF_ID='FIRE' /\n&VENT XB=1,1.6,1,1.6,2.999,3, SURF_ID='FAN' /", "&VENT XB=2,3,2,3,0,0, SURF_ID='FIRE' /\n&VENT XB=1,1.6,1,1.6,3,3, SURF_ID='FAN' /"),
    # a vent just below the ceiling
    ("&VENT XB=2,3,2,3,0,0, SURF_ID='FIRE' /\n&VENT XB=1,1.6,1,1.6,2.9,2.9, SURF_ID='FAN' /", "&VENT XB=2,3,2,3,0,0, SURF_ID='FIRE' /\n&VENT XB=1,1.6,1,1.6,3,3, SURF_ID='FAN' /"),
])
def test_faults_with_one_exact_correction(bad, good):
    want = {"fire_kW": 400, "openings": [{"width_m": 1, "height_m": 2}], "closed_room": True}
    text = HALL.format(bad)
    fixed = correct(text, off(text, want), want)
    assert fixed == HALL.format(good) and off(fixed, want) == []


def test_power_given_for_each_of_several_burners():
    from fds_agent.agent import fires_each, stated_words
    for text, want in (("two burners of 0.5 m x 0.5 m with 100 kW each on the floor", (2, 100)), ("three 1.5 MW pools", (3, 1500)),
                       ("2 burners, each 0.4 m x 0.4 m with 80 kW", (2, 80)), ("two doors and a burner with 100 kW", None),
                       ("two burners with 300 kW in total", None), ("two windows of 1 m x 1 m each and a 200 kW fire", None), ("two burners, each 400 kW/m2", None)):
        assert fires_each(text) == want, text
    want = {"burner_sides_m": [0.5, 0.5], "openings": []} | stated_words("two burners of 0.5 m x 0.5 m with 100 kW each", {})
    assert want["fire_kW"] == 200
    one, two = (HALL.format("\n".join(f"&VENT XB={x},{x + .5},1,1.5,0,0, SURF_ID='FIRE' /" for x in at)) for at in ((1,), (1, 3)))
    assert not any("fire" in p or "burning" in p for p in off(two, want))
    assert any("has 1 burning surfaces, requested 2 with 100 kW each" in p for p in off(one, want))
    assert correct(one, off(one, want), want).count("HRRPUA=400") == 1      # the power is not doubled to hide the missing burner


def test_a_burning_box_gets_the_size_itself():
    want = {"fire_kW": 90, "burner_sides_m": [0.3, 0.3], "openings": [{"width_m": 1, "height_m": 2}], "closed_room": True}
    text = HALL.replace("HRRPUA=400.", "HRRPUA=1000").format("&OBST XB=1.3,1.6,2,2.1,0.8,0.9, SURF_IDS='FIRE','INERT','INERT' / pan")
    fixed = correct(text, off(text, want), want)
    assert off(fixed, want) == [] and fixed.count("'FIRE'") == 2 and "0.8,0.9, SURF_IDS=" in fixed and "HRRPUA=1000" in fixed


def test_a_fan_in_mid_air_goes_to_an_outer_face():
    from fds_agent.fds_runner import contents, scan
    base = ("&MESH IJK=25,25,15, XB=0,5,0,5,0,3 /\n&SURF ID='FAN', VOLUME_FLOW=0.4 /\n{}\n&TAIL /\n")
    for xb, want in (("2.2,2.8,2.9,2.9,2.2,2.8", "2.2,2.8,2.2,2.8,3,3"),       # y and z exchanged
                     ("2,2.6,2,2.6,2,2", "2,2.6,2,2.6,3,3"), ("4,4,1,1.6,1,1.6", "5,5,1,1.6,1,1.6")):
        text = base.format(f"&VENT XB={xb}, SURF_ID='FAN', IOR=3 /")
        fixed = correct(text, off(text, {}), {})
        assert f"XB={want}, SURF_ID='FAN' /" in fixed and "loose" not in contents(scan(fixed)), xb
    on = base.format("&OBST XB=2,3,2,3,1,2 /\n&VENT XB=2,3,2,3,2,2, SURF_ID='FAN' /")
    assert "loose" not in contents(scan(on))


def test_the_fire_is_at_the_requested_height():
    from fds_agent.agent import fire_height
    for text, h in (("A 1 m x 0.5 m table top, 0.7 m high, burns on its upper side", 0.7), ("a tray burns on a bench 0.8 m above the floor", 0.8),
                    ("a sofa of 2 m x 0.8 m, 0.4 m high, burns on its top", 0.4), ("a room with a table and a door 2 m high and a fire", None),
                    ("a room 2.5 m high with a burner on the floor", None), ("a table 0.7 m high. A burner on the floor with 100 kW", None)):
        assert fire_height(text) == h, text
    want = {"fire_kW": 100, "burner_sides_m": [0.5, 0.5], "openings": [], "fire_height_m": 0.6}
    text = HALL.format("&VENT XB=1,1.5,1,1.5,0,0, SURF_ID='FIRE' /")
    fixed = correct(text, off(text, want), want)
    assert "&OBST XB=1,1.5,1,1.5,0,0.6, SURF_IDS='FIRE','INERT','INERT' /" in fixed and off(fixed, want) == []


def test_a_fan_line_with_the_ceiling_height_in_the_wrong_place():
    want = {"openings": [{"width_m": 1, "height_m": 2}, {"width_m": 0.5, "height_m": 0.5}], "flows": [{"direction": "out", "volume_m3_s": 0.5, "velocity_m_s": None}]}
    text = ("&MESH IJK=40,30,25, XB=0,4,0,3,0,2.5 /\n&SURF ID='FAN', VOLUME_FLOW=-0.5 /\n&VENT XB=4,4,1,2,0,2, SURF_ID='OPEN' /\n"
            "&VENT XB=2,2.5,2.5,2.5,0,0, SURF_ID='FAN' /\n&TAIL /\n")
    fixed = correct(text, off(text, want), want)
    assert "XB=2,2.5,1.25,1.75,2.5,2.5, SURF_ID='FAN'" in fixed and "VOLUME_FLOW=0.5" in fixed and fixed.count("'OPEN'") == 1


def test_an_obstruction_with_six_names_keeps_three():
    from fds_agent.agent import surf_names
    text = "&HEAD CHID='a' /\n&OBST XB=1,2,1,2,0,0.4, SURF_IDS='FIRE','INERT','INERT','INERT', 'INERT','INERT' /\n&TAIL /\n"
    assert surf_names(text) == 6 and surf_names("SURF_IDS='A','B','C', COLOR='RED'") == 3
    fixed = correct(text, ["SURF_IDS of the &OBST on line 2 has 6 names, FDS reads three"])
    assert "XB=1,2,1,2,0,0.4, SURF_IDS='FIRE','INERT','INERT' /" in fixed


def test_burners_without_area_become_one():
    want = {"fire_kW": 100, "burner_sides_m": [0.5, 0.5], "openings": []}
    text = HALL.format("&VENT XB=1,1.9,3,3,0,0, SURF_ID='FIRE' /\n&VENT XB=2,2.5,0,0,0,0, SURF_ID='FIRE' /")
    fixed = correct(text, off(text, want), want)
    assert fixed.count("SURF_ID='FIRE'") == 1 and off(fixed, want) == []


def test_a_missing_species_is_added_once():
    p = "the species WATER VAPOR of &PART is not defined: add &SPEC ID='WATER VAPOR' /"
    text = correct("&PART ID='D', SPEC_ID='WATER VAPOR' /\n&TAIL /\n", [p])
    assert text.count("&SPEC ID='WATER VAPOR' /") == 1 and correct(text, [p]) == text


def test_a_vent_on_an_obstruction_does_not_hang_in_the_air():
    text = HALL.format("&OBST XB=1,2,1,2,2.5,2.9 /\n&VENT XB=1,1.6,1,1.6,2.9,2.9, SURF_ID='FAN' /\n&VENT XB=2,3,2,3,0,0, SURF_ID='FIRE' /")
    assert not [p for p in off(text, {"closed_room": True}) if "hangs" in p]


def test_an_unknown_fuel_is_replaced_but_not_one_with_its_atoms():
    p = "FDS does not know the fuel WOOD: write FUEL='PROPANE', or give this fuel its C, H, O and N atoms and HEAT_OF_COMBUSTION on &REAC"
    assert correct("&REAC FUEL='WOOD', SOOT_YIELD=0.02 /\n", [p]) == "&REAC FUEL='PROPANE', SOOT_YIELD=0.02 /\n"
    own_fuel = "&REAC FUEL='WOOD', C=3.4, H=6.2, O=2.5 /\n"
    assert correct(own_fuel, [p]) == own_fuel


def test_everyday_words_reach_the_manual():
    from fds_agent.retrieval import Retriever
    lay = lambda q: Retriever._lay_words(None, q)
    assert "MULT" in lay("How do I copy one obstruction ten times?") and "MULT" in lay("boxes at an equal spacing")
    assert "BACKING" in lay("a wall with cold air behind it") and "BACKING" not in lay("smoke layer behind the fire")
    assert "HOLE" in lay("How do I open a door after 60 s?") or "HOLE" in lay("a door opens after 60 s")
    assert "HOLE" not in lay("a door 2 m high") and "isothermal" in lay("a flow without fire")
    assert "BNDF" in lay("How can I see the temperature on the surface of a wall?") and "BNDF" not in lay("a wall of brick")
    assert lay("Copy the results to a csv file") == "Copy the results to a csv file" and lay("What does MULT do to copies of a mesh?").count("MULT") == 1


def test_a_right_file_and_an_open_problem_stay_as_they_are():
    assert correct(ROOM, off(ROOM, WANT), WANT) == ROOM and correct(ROOM, ["the fire is too bright"], WANT) == ROOM


def test_words_about_the_fire():
    say = A.stated_words
    assert say("The burner grows with time squared and reaches 360 kW after 100 s. Simulate in 200 s.", {}) == {"growth_s": 100.0, "burner_on_floor": True}
    assert say("A t^2 fire, 1 MW at 5 min", {}) == {"burner_on_floor": True} and say("t-squared up to 1 MW within 5 minutes", {}) == {"growth_s": 300.0}
    assert say("A 2 MW burner in the middle of the floor", {}) == {"burner_on_floor": True}
    assert say("1 MW outdoors with 2 m/s wind", {}) == {"wind_m_s": 2.0} == say("a wind of 2 m/s from the west", {}) and say("wind, 3 m high", {}) == {}
    assert say("burner 0.5 m above the floor", {}) == {}


# ── releases ──

def test_the_table_and_its_lookups():
    assert V.table()["versions"][0] == "6.5.3" and len(V.table()["versions"]) >= 19
    assert V.history("GROUND_LEVEL") == {"MISC": "up to 6.5.3", "WIND": "since 6.6.0"} and V.reads("MISC", "DNS", "6.7.9") and not V.reads("MISC", "DNS", "6.8.0")
    assert V.pick("6.7.2")[0] == "6.7.1" and V.pick("6.7")[0] == "6.7.9" and V.pick("6.1.0")[0] is None and V.pick("6.99.0")[0] is None
    assert V.asked("from FDS 6.7.5 to 6.9.1") == ["6.7.5", "6.9.1"] and V.asked("a 6.5 m room") == [] and V.asked("FDS 6") == []


def test_a_script_is_compared_with_a_release():
    text = "&HEAD CHID='a' /\n&MISC GROUND_LEVEL=1., DNS=T /\n&WIND SPEED=2. /\n&TAIL /"
    old, new = V.check(text, "6.5.3"), V.check(text, "6.11.2")
    assert [(f["line"], f["group"], f["name"]) for f in old] == [(3, "WIND", "")]
    assert [f["name"] for f in new] == ["GROUND_LEVEL", "DNS"] and "on &WIND" in new[0]["text"]


def test_answers_from_the_table():
    assert "up to 6.7.9" in V.answer("In which FDS version was DNS removed?") and "VIEW_ANGLE" in V.answer("What changed between FDS 6.9.0 and 6.9.1?")
    assert "older than the first release" in V.answer("Is DNS available in FDS 6.2.0?")
    assert V.named("the ground level in FDS") == ["GROUND_LEVEL"] and V.named("a burner on the floor") == []
    assert V.answer("How do I set a burner in FDS 6.7.5?") is None and V.answer("What is the peak HRR?") is None


def test_namelists_with_directives_and_comments():
    assert V.namelists("NAMELIST /ABCD/ ID,XB,&   ! first\n#ifdef X\n  & QQ,&\n#endif\n   ZZ\n") == {"ABCD": {"ID", "XB", "QQ", "ZZ"}}


@pytest.mark.skipif(not (CFG.fds_versions_dir and CFG.fds_versions_dir.is_dir()), reason="the guides of other releases are not on this computer")
def test_the_guide_of_a_release_is_cited():
    hits = V.excerpts(CFG.fds_versions_dir, "6.7.5", "What does GROUND_LEVEL do on WIND?", 3)
    assert "WIND" in hits[0].chunk.section_path and all(h.chunk.fds_version == "6.7.5" for h in hits) and "GROUND_LEVEL" in hits[0].chunk.parameters


# ── tools of the repository ──

@pytest.mark.parametrize("question, tool", [
    ("Run fds_simple_chemistry for propane", "fds_simple_chemistry"), ("Give me TRNZ lines for a stretched mesh", "mesh_quad_stretch"), ("run blasius", "blasius"),
    ("What is a stretched mesh?", None), ("How do I switch on two-step simple chemistry?", None), ("Do the simple chemistry of propane", "fds_simple_chemistry"), ("Write an FDS input for a circular pool fire", None), ("Compare the two thermocouples", None), ("What was the peak HRR?", None)])
def test_a_message_chooses_a_tool(question, tool):
    if tool and tool not in U.TOOLS and not SOURCE:
        pytest.skip("the FDS source is not on this computer")
    assert U.choose(question, CFG) == tool


def test_only_stated_numbers_reach_a_tool():
    def chat(messages, **k):
        return NS(message=NS(content=json.dumps({"RAD": 0.15, "LIP_HEIGHT": 0.02, "X0": 7.0, "IBAR": "import os"})))
    assert U.values(U.TOOLS["pan_with_lip"], "a pan 0.3 m wide with a lip of 2 cm", chat) == {"RAD": 0.15, "LIP_HEIGHT": 0.02}


def test_a_script_gets_numbers_only():
    assert U.filled("m = 3\nEPUMO2 = 13100 # kJ/kg\n", {"m": 1.5, "EPUMO2": -1}) == "m = 1.5\nEPUMO2 = -1 # kJ/kg\n"
    for bad in ({"m": "__import__('os')"}, {"zz": 1}):
        with pytest.raises(U.ToolError):
            U.filled("m = 3\n", bad)
    assert U.formula("propane") == {"m": 3.0, "n": 8.0, "a": 0.0, "b": 0.0} and U.formula("fuel C5H8O2")["a"] == 2.0 and U.formula("no fuel") == {}


@needs_source
def test_chemistry_runs_and_leaves_the_repository_alone(tmp_path):
    box = U.Utilities(CFG.model_copy(update={"scratch_dir": tmp_path}))
    source = box.home / U.TOOLS["fds_simple_chemistry"].script
    before = source.read_bytes()
    r = box.script(source, {"m": 1, "n": 4, "y_Soot": 0.0, "y_CO": 0.0})
    assert r["ok"] and before == source.read_bytes() and r["folder"].is_relative_to(tmp_path)


@needs_source
def test_template_table_makes_files_beside_nothing_of_the_user(tmp_path):
    work = tmp_path / "mine"
    work.mkdir()
    (work / "T.fds").write_text("&HEAD CHID='param1' /\n")
    (work / "p.csv").write_text("T.fds,param1\na_1.fds,one\na_2.fds,two\n")
    agent = NS(cfg=CFG.model_copy(update={"scratch_dir": tmp_path / "s"}), analysis=NS(path=None), _chat=None)
    said = U.request(f"Create input files from the template with \"{work / 'p.csv'}\"", agent)
    assert "a_1.fds" in said and "CHID='two'" in said and sorted(p.name for p in work.iterdir()) == ["T.fds", "p.csv"]
    (work / "p.csv").write_text("T.fds,param1\n..\\evil.fds,one\n")
    assert "was not run" in U.request(f"Create input files from the template with \"{work / 'p.csv'}\"", agent)


def test_the_list_names_what_cannot_run():
    said = U.catalogue(CFG)
    assert all(f"`{n}`" in said for n in U.TOOLS) and "MATLAB" in said and "Linux cluster" in said


@pytest.mark.parametrize("question, tool", [("Convert the Cantera mechanism \"C:\\m\\a.yaml\" to FDS input, background N2", "cantera_yaml_2_fds"), ("Write an FDS input for a methane fire", None)])
def test_a_mechanism_can_be_turned_into_fds_input(question, tool):
    assert U.choose(question, CFG) == tool


@pytest.fixture
def repo(tmp_path):
    """A small FDS repository with one figure script."""
    root = tmp_path / "repo"
    (root / "Utilities" / "Python" / "scripts").mkdir(parents=True)
    (root / "Utilities" / "Data").mkdir()
    (root / "Verification").mkdir()
    (root / "Utilities" / "Data" / "m.yaml").write_text("x")
    (root / "Verification" / "a.csv").write_text("old")
    return U.Utilities(CFG.model_copy(update={"scratch_dir": tmp_path / "s", "fds_source_dir": root})), root / "Utilities" / "Python" / "scripts" / "t.py"


@needs_fds
def test_a_missing_mechanism_and_a_missing_folder_are_supplied(repo):
    box, script = repo
    script.write_text("import os\nf = os.path.abspath('../Data/m.yaml')\nif not os.path.isfile(f): raise SystemExit(f\"Input file '{f}' not found\")\n"
                      "d = '../../Verification'\nif not os.path.isdir(d): raise OSError(rf\"Cannot save file into a non-existent directory: '{d}'\")\nopen(d + '/a.csv', 'w').write('new')\n")
    r = box.script(script)
    assert r["ok"], r["output"]
    assert [p.name for p in r["files"]] == ["a.csv"]                              # written again, so it is listed
    assert (script.parents[3] / "Verification" / "a.csv").read_text() == "old"    # the repository keeps its own


@needs_fds
def test_an_error_with_exit_code_0_is_a_failure(repo):
    box, script = repo
    script.write_text("print('ERROR: yaml file not found')\n")
    assert not box.script(script)["ok"]


@needs_fds
def test_the_renamed_cantera_argument(repo):
    box, script = repo
    before = "def GasReactor(gas): print('gas', gas)\nGasReactor(contents=3)\n"
    script.write_text(before)
    assert box.script(script)["ok"] and script.read_text() == before


def test_a_parameter_that_moved_to_another_group_names_its_successor():
    from fds_agent import versions
    text = "&HEAD CHID='t' /\n&MISC SOLID_PHASE_ONLY=T, ASSUMED_GAS_TEMPERATURE=480., ASSUMED_GAS_TEMPERATURE_RAMP='r' /\n&TAIL /\n"
    found = {f["name"]: f["text"] for f in versions.check(text, "6.11.0")}
    assert "FDS 6.11.0 has TMP_GAS_FRONT on &SURF" in found["ASSUMED_GAS_TEMPERATURE"] and "no longer heated" in found["ASSUMED_GAS_TEMPERATURE"]
    assert "RAMP_TMP_GAS_FRONT on &SURF" in found["ASSUMED_GAS_TEMPERATURE_RAMP"]
    assert versions.check(text, "6.7.9") == []
