"""Faults in the layout that FDS accepts without an error."""

import pytest

from fds_agent import fire
from fds_agent.agent import mismatches, surface_faults
from fds_agent.correct import correct
from fds_agent.fds_runner import contents, scan
from fds_agent.layout import faults, tidy

HEAD = "&HEAD CHID='a' /\n&MESH IJK=40,30,24, XB=0,4,0,3,0,2.4 /\n&TIME T_END=1. /\n&SURF ID='FIRE', HRRPUA=400. /\n&MATL ID='M', DENSITY=1., CONDUCTIVITY=1., SPECIFIC_HEAT=1. /\n&SURF ID='WALL', MATL_ID='M', THICKNESS=0.01 /\n&SURF ID='FAN', VOLUME_FLOW=0.2 /\n"
FIRE = "&VENT XB=2,2.5,1,1.5,0,0, SURF_ID='FIRE' / burner\n"
DOOR = "&VENT XB=4,4,1,2,0,2, SURF_ID='OPEN' / door\n"
TAIL = "&TAIL /\n"


def test_a_sound_file_is_left_alone():
    lining = "&VENT XB=0,4,0,3,0,0, SURF_ID='WALL' /\n"
    text = HEAD + FIRE + DOOR + lining + "&OBST XB=1,2,1,2,0,0.4 /\n" + TAIL
    text = text.replace("XB=1,2,1,2,0,0.4", "XB=0,1,0,1,0,0.4")
    assert tidy(text, "a room") == (text, [])


def test_a_burner_after_the_lining_of_the_floor_is_put_before_it():
    new, said = tidy(HEAD + "&VENT XB=0,4,0,3,0,0, SURF_ID='WALL' /\n" + FIRE + DOOR + TAIL)
    assert len(said) == 1 and new.index("'FIRE' / burner") < new.index("SURF_ID='WALL' /") and tidy(new)[1] == []


def test_a_fan_is_moved_out_of_the_door():
    new, said = tidy(HEAD + FIRE + DOOR + "&VENT XB=4,4,1.5,2,0,0.5, SURF_ID='FAN' /\n" + TAIL)
    assert len(said) == 1 and "XB=4,4,2,2.5,0,0.5" in new and tidy(new)[1] == []


def test_a_buried_burner_and_thermocouple_come_out():
    new, said = tidy(HEAD + FIRE + DOOR + "&OBST XB=1.8,3,0.8,1.8,0,0.5 /\n&DEVC ID='T', XYZ=2,1,0.2, QUANTITY='THERMOCOUPLE' /\n" + TAIL)
    assert len(said) == 2 and "XB=1.3,1.8,1,1.5,0,0" in new and "XYZ=2,1,0.55" in new


def test_a_solid_room_becomes_a_lined_one():
    new, said = tidy(HEAD + FIRE + DOOR + "&OBST XB=0,4,0,3,0,2.4, SURF_ID='WALL' /\n" + TAIL)
    assert len(said) == 1 and "&OBST" not in new and new.count("SURF_ID='WALL'") == 4 and new.index("OPEN") < new.index("SURF_ID='WALL'")
    assert [r.group for r in scan(new)][-1] == "TAIL"


def test_a_pool_lies_on_the_floor():
    text = HEAD.replace("&SURF ID='FAN'", "&MATL ID='L', BOILING_TEMPERATURE=78. /\n&SURF ID='POOL', MATL_ID='L' /\n&SURF ID='FAN'") + "&VENT XB=4,4,1,3,0,2, SURF_ID='POOL' /\n" + DOOR + TAIL
    new, _ = tidy(text, "a room with an ethanol spill of 1 m x 0.6 m")
    assert "XB=1.5,2.5,1.2,1.8,0,0, SURF_ID='POOL'" in new


def test_an_ambient_temperature_that_nobody_asked_for():
    text = HEAD + "&MISC TMPA=0. /\n" + FIRE + DOOR + TAIL
    assert "TMPA=20." in tidy(text, "a hotel room 4 m x 3 m")[0]
    for said, ambient in (("a room at 0 °C", None), ("a cold room", None), ("a hotel room", 0.0), ("", None)):
        assert tidy(text, said, ambient)[1] == []


def test_example_records_on_surfaces():
    assert "IOR" in surface_faults("&DEVC ID='a', QUANTITY='RADIATIVE HEAT FLUX', XYZ=1,2,3 /")[0]
    assert not surface_faults("&DEVC ID='a', QUANTITY='RADIATIVE HEAT FLUX', XYZ=1,2,3, IOR=1 /\n&DEVC QUANTITY='TEMPERATURE', XYZ=1,2,3 /")
    assert "MATL_ID(1:2,1)" in surface_faults("&SURF ID='W', MATL_ID(1,1:2)='A','B', MATL_MASS_FRACTION(1,1:2)=0.7,0.3, THICKNESS(1:2)=0.01,0.05 /")[0]
    assert not surface_faults("&SURF ID='W', MATL_ID(1:2,1)='A','B', THICKNESS(1:2)=0.01,0.05 /\n&SURF ID='V', MATL_ID(1,1:2)='A','B', MATL_MASS_FRACTION(1,1:2)=0.7,0.3, THICKNESS=0.01 /")


def test_a_fan_without_a_surface_gets_one_in_the_ceiling():
    text = HEAD.replace("&SURF ID='FAN', VOLUME_FLOW=0.2 /\n", "") + DOOR + "&VENT XB=1.75,2.25,2.5,2.5,0,0, SURF_ID='SUPPLY' /\n" + TAIL
    said = "A room 4 m x 3 m. A supply fan in the ceiling blows in 0.3 m3/s through a 0.5 m x 0.5 m grille."
    for _ in range(2):
        text = correct(text, fire.repairs(text, said=said))
    assert "&SURF ID='SUPPLY', VOLUME_FLOW=-0.3 /" in text and "2.4,2.4, SURF_ID='SUPPLY'" in text


def test_a_second_fan_without_area_goes():
    text = HEAD + "&SURF ID='INLET', VOLUME_FLOW=0.2 /\n&VENT XB=1,1.5,1,1.5,2.4,2.4, SURF_ID='FAN' /\n&VENT XB=4,4,1,3,0,0, SURF_ID='INLET' /\n" + DOOR + TAIL
    said = "a fan extracts 0.2 m3/s through a 0.5 m x 0.5 m grille in the ceiling."
    assert "SURF_ID='INLET'" not in correct(text, fire.repairs(text, said=said))
    assert "SURF_ID='INLET'" in correct(text, fire.repairs(text, said="two fans move 0.2 m3/s through a 0.5 m x 0.5 m grille in the ceiling."))


def test_a_burner_too_many_goes():
    text = HEAD + "".join(f"&VENT XB={x},{x + 0.4:g},1,1.4,0,0, SURF_ID='FIRE' /\n" for x in (0, 1, 2)) + "&VENT XB=3,3.5,2,2.5,0,0, SURF_ID='FIRE' /\n" + TAIL
    want = {"fire_kW": 192, "burners": 3, "burner_sides_m": [0.4, 0.4], "openings": []}
    new = correct(text, mismatches(want, contents(scan(text), full=True)), want)
    assert "XB=3,3.5" not in new and mismatches(want, contents(scan(new), full=True)) == []


def test_a_given_file_is_told_its_faults_with_their_lines():
    text = HEAD + "&VENT XB=0,4,0,3,0,0, SURF_ID='WALL' /\n" + FIRE + DOOR + "&OBST XB=1,3,1,2,0,0.5 /\n&DEVC ID='T', XYZ=2,1.5,0.2, QUANTITY='TEMPERATURE' /\n" + TAIL
    found = faults(text)
    assert len(found) == 3 and "line 9 is covered by the OBST on line 11" in found[0] and "line 9 is hidden by the VENT of WALL on line 8" in found[1] and found[2].startswith("T measures")
    assert all(any(x in said for said in fire.in_words(text)) for x in found)
    assert "fills the whole domain" in faults(HEAD + "&OBST XB=0,4,0,3,0,2.4 /\n" + TAIL)[0]


def test_a_given_file_that_is_meant_so_is_left_in_peace():
    lining = "&VENT XB=4,4,0,3,0,2.4, SURF_ID='WALL' /\n"
    assert faults(HEAD + FIRE + DOOR + lining + TAIL) == []
    two = HEAD.replace("&TIME", "&MESH IJK=40,30,24, XB=4,8,0,3,0,2.4 /\n&TIME")
    assert faults(two + FIRE + "&OBST XB=0,4,0,3,0,2.4 /\n&HOLE XB=1,3.5,0.5,2.5,0,2 /\n" + TAIL) == []
    assert faults(two + "&VENT XB=2,3,1,2,1,1, SURF_ID='FIRE', IOR=-3 /\n&OBST XB=2,3,1,2,1,1.5 /\n" + TAIL) == []     # burns on the underside
    assert "covered" in faults(two + FIRE.replace("2,2.5", "5,5.5") + "&OBST XB=4.5,6,0,3,0,1 /\n" + TAIL)[0]
    assert faults(two + FIRE + "&OBST XB=1,3,1,2,0,0.5, DEVC_ID='D' /\n" + TAIL) == []


def test_a_device_is_judged_after_fds_has_moved_the_solid_to_the_cells():
    text = HEAD + "&OBST XB=1,3,1,2,0.925,1.025 /\n&DEVC ID='T', XYZ=2.05,1.55,{}, QUANTITY='TEMPERATURE' /\n" + TAIL
    assert faults(text.format(1.01)) == []          # the solid ends at 1.0 on cells of 0.1 m
    assert len(faults(text.format(0.95))) == 1


def test_what_only_asks_for_a_check():
    from fds_agent.agent import CHECKING, MENDING
    for q in ("Check this script for mistakes:", "Why is there no fire in this script?", "Is this input correct?", "What is wrong with this deck?", "why doesn't the bed burn", "Any errors in this file?"):
        assert CHECKING.search(q) and not MENDING.search(q), q
    for q in ("Check and fix this script:", "Correct the error in this input file and check it:", "FDS rejects this input. What is wrong? Please fix it:", "This does not run, please correct it:",
              "FDS stops with an error for this file, please repair it:"):
        assert MENDING.search(q), q
    assert not CHECKING.search("How do I define a heat detector?")


def test_a_burner_that_stands_in_the_air_is_laid_on_the_floor():
    text = HEAD + "&VENT XB=2,3,1.5,1.5,0,1, SURF_ID='FIRE' / upright in the middle of the room\n" + DOOR + TAIL
    new, said = tidy(text, "a room with a 1 m x 1 m fire")
    assert "stands upright in the air" in said[0] and "XB=2,3,1,2,0,0" in new.replace(".0", "").replace(" ", "")
    wall = HEAD + "&VENT XB=0,0,1,2,0,1, SURF_ID='FIRE' / on the wall\n&OBST XB=2,2.2,0,3,0,2.4 /\n&VENT XB=2.2,2.2,1,2,0,1, SURF_ID='FIRE' / on the partition\n" + DOOR + TAIL
    assert tidy(wall, "a room") == (wall, [])


def test_a_vent_that_touches_nothing_is_told_as_fds_tells_it():
    # FDS 6.11 stops with ERROR 818 for the first three and accepts the last three
    wall = "&OBST XB=0,0.2,0,3,0,2.4 /\n"
    for vent in ("&VENT XB=2,2.5,1,1.5,1,1, SURF_ID='FIRE' /", "&VENT XB=2,2,1,1.5,1,1.5, SURF_ID='FIRE' /", "&VENT XB=0.4,0.4,1,2,1,2, SURF_ID='WALL' /"):
        found = faults(HEAD + wall + vent + "\n" + TAIL)
        assert len(found) == 1 and "ERROR 818" in found[0] and "line 9" in found[0], vent
    for vent in ("&VENT XB=0.2,0.2,1,2,1,2, SURF_ID='FIRE' /", "&VENT XB=0.24,0.24,1,2,1,2, SURF_ID='FIRE' /", "&VENT XB=2,2.5,1,1.5,2.4,2.4, SURF_ID='FAN' /",
                 "&VENT XB=2,2.5,1,1.5,1,1, SURF_ID='FIRE', DEVC_ID='t' /", "&VENT MB='XMAX', SURF_ID='OPEN' /"):
        assert faults(HEAD + wall + vent + "\n" + TAIL) == [], vent
    # what repeats or bends the layout is not judged from the coordinates
    assert faults(HEAD + "&MULT ID='m', DX=1., I_UPPER=2 /\n&OBST XB=0,0.2,0,3,0,2.4, MULT_ID='m' /\n&VENT XB=2,2,1,1.5,1,1.5, SURF_ID='FIRE' /\n" + TAIL) == []


FAN = ("&MESH IJK=100,20,20, XB=0,20,0,4,0,4 /\n&SURF ID='FIRE', HRRPUA=1000. /\n&SURF ID='BLOW', {flow} /\n"
       "&VENT XB={xb}, SURF_ID='BLOW' /\n&VENT XB=9,11,1.5,2.5,0,0, SURF_ID='FIRE' /\n&VENT XB=20,20,0,4,0,4, SURF_ID='OPEN' /\n&TAIL /\n")


@pytest.mark.parametrize("flow,xb,new", [
    ("VEL=-2.", "0,0,0,4,0,0", "0,0,0,4,0,4"),              # along the edge of the end and the floor, where the burner is: the end
    ("VEL=-2.", "0,0,0,0,0,4", "0,0,0,4,0,4"),              # the end has no other vent, the side wall neither: the first of them
    ("VEL=-2.", "0,20,0,4,4,4", None),                      # an area already
    ("VEL=-2.", "0,0,1,2,0,0", "0,0,0,4,0,4"),              # a short line opposite the end that is wholly open: air passes through
    ("VOLUME_FLOW=-1.", "0,0,1,2,1,1", "0,0,0,4,0,4"),      # the same for a set flow
    ("VOLUME_FLOW=-1.", "5,5,1,2,1,1", None),               # inside the room, on no outer face
])
def test_a_fan_written_as_a_line_gets_its_area(flow, xb, new):
    text = FAN.format(flow=flow, xb=xb)
    got = correct(text, [f"the VENT of BLOW with XB={xb} is a line without area"])
    assert got == (text.replace(f"XB={xb}, SURF_ID='BLOW'", f"XB={new}, SURF_ID='BLOW'") if new else text)


def test_lines_at_both_ends_of_a_tunnel_become_the_ends():
    text = FAN.format(flow="VEL=-2.", xb="0,0,1.5,2.5,0,0").replace("XB=20,20,0,4,0,4, SURF_ID='OPEN'", "XB=20,20,1.5,2.5,0,0, SURF_ID='OPEN'")
    got = correct(text, ["the VENT of BLOW with XB=0,0,1.5,2.5,0,0 is a line without area", "the VENT of OPEN with XB=20,20,1.5,2.5,0,0 is a line without area",
                         "0 outer faces are completely open, requested 1: open the sides that the request names"])
    assert "XB=0,0,0,4,0,4, SURF_ID='BLOW'" in got and "XB=20,20,0,4,0,4, SURF_ID='OPEN'" in got
    closed = text.replace("&VENT XB=20,20,1.5,2.5,0,0, SURF_ID='OPEN' /\n", "")
    assert "XB=0,0,1.5,2.5,0,1, SURF_ID='BLOW'" in correct(closed, ["the VENT of BLOW with XB=0,0,1.5,2.5,0,0 is a line without area"])     # no open end: a square


def test_a_door_becomes_the_open_end_only_when_it_is_clear_which():
    text = FAN.format(flow="VEL=-2.", xb="0,0,0,4,0,4").replace("XB=20,20,0,4,0,4, SURF_ID='OPEN' /", "XB=20,20,1.5,2.5,0,4, SURF_ID='OPEN' /  1 m wide")
    said = ["0 outer faces are completely open, requested 1: open the sides that the request names"]
    assert "&VENT XB=20,20,0,4,0,4, SURF_ID='OPEN' /\n" in correct(text, said)
    two = text.replace("&TAIL", "&VENT XB=0,20,4,4,1,2, SURF_ID='OPEN' /\n&TAIL")
    assert correct(two, said) == two                # two sides hold an opening, one is asked for: not ours to choose
    assert correct(text, ["1 outer faces are completely open, requested 1"]) == text


def test_a_line_that_is_no_fan_is_left_alone():
    text = FAN.format(flow="COLOR='BLUE'", xb="0,0,0,4,0,0")
    assert correct(text, ["the VENT of BLOW with XB=0,0,0,4,0,0 is a line without area"]) == text


def test_a_parameter_that_fds_does_not_read_is_taken_out():
    text = ("&SURF ID='WATER', QUANTITIES='PARTICLE DIAMETER', DIAMETER=750. /\n&SURF ID='A', COLOR='RED', DIAMETER(1)=2., 3. /  DIAMETER=1\n"
            "&PART ID='DROPS', DIAMETER=750. /\n&TAIL /\n")
    said = ["QUANTITIES on &SURF is not read by FDS 6.11.0; it is read in no release. FDS 6.11.0 has QUANTITIES on &PART: remove or replace it",
            "DIAMETER on &SURF is not read by FDS 6.11.0. FDS 6.11.0 has DIAMETER on &PART: remove or replace it"]
    assert correct(text, said) == "&SURF ID='WATER' /\n&SURF ID='A', COLOR='RED' /  DIAMETER=1\n&PART ID='DROPS', DIAMETER=750. /\n&TAIL /\n"
    slip = "&SURF ID='A', HRRPUAA=500. /\n"
    assert correct(slip, ["HRRPUAA on &SURF is not read by FDS 6.11.0 or any other release in the table; similar: HRRPUA: remove or replace it"]) == slip


def test_device_names_that_fds_refuses_are_renamed_with_what_refers_to_them():
    text = ("&DEVC ID='T=+1', XYZ=1,1,1, QUANTITY='TEMPERATURE' /\n&DEVC ID='T=+2', XYZ=1,1,2, QUANTITY='TEMPERATURE' /\n"
            "&CTRL ID='c', FUNCTION_TYPE='ANY', INPUT_ID='T=+1','T=+2' /\n&OBST XB=0,1,0,1,0,1, DEVC_ID='T=+1' /\n&TAIL /\n")
    got = correct(text, ["the device name 'T=+1' has a character that FDS refuses: write ID='T=1' and the same wherever the device is named"])
    assert got == text.replace("T=+1", "T=1").replace("T=+2", "T=2")


def test_of_two_fan_surfaces_the_one_on_a_vent_gets_the_requested_flow():
    text = ("&MESH IJK=40,40,30, XB=0,4,0,4,0,3 /\n&SURF ID='EXTRACT', VOLUME_FLOW=-0.5 /\n&SURF ID='SUPPLY', VOLUME_FLOW=1.0 /\n"
            "&VENT XB=1.8,2.3,1.8,2.3,3,3, SURF_ID='SUPPLY' /\n&VENT XB=4,4,1.5,2.5,0,2, SURF_ID='OPEN' /\n&TAIL /\n")
    got = correct(text, ["no VENT moves air out as requested: use a SURF with VOLUME_FLOW=0.5 (negative is into the domain) on a VENT that lies on an outer face of the mesh, separate from the open door"])
    assert "&SURF ID='SUPPLY', VOLUME_FLOW=0.5 /" in got and "&SURF ID='EXTRACT', VOLUME_FLOW=-0.5 /" in got


def test_meshes_of_equal_cells_that_fill_one_box_are_one_room():
    from fds_agent.layout import faults, tidy
    two = ("&HEAD CHID='r' /\n&MESH IJK=30,30,24, XB=0,3,0,3,0,2.4 /\n&MESH IJK=30,30,24, XB=3,6,0,3,0,2.4 /\n&TIME T_END=30. /\n&REAC FUEL='PROPANE' /\n"
           "&SURF ID='FIRE', HRRPUA=500. /\n&VENT XB=2.8,3.3,1.2,1.2,0,0.5, SURF_ID='FIRE' /\n&VENT XB=6,6,1,2,0,2, SURF_ID='OPEN' /\n&TAIL /\n")
    assert any("hangs in the air" in x for x in faults(two))            # it crosses the interface of the meshes
    new, said = tidy(two)
    assert "laid on the floor" in said[0] and "&VENT XB=2.8,3.3,0.9,1.4,0,0, SURF_ID='FIRE' /" in new and not faults(new)
    # meshes of different cells, or with a gap between them, are not taken as one room
    assert tidy(two.replace("IJK=30,30,24, XB=3,6", "IJK=15,15,12, XB=3,6"))[1] == []
    assert tidy(two.replace("XB=3,6,0,3,0,2.4", "XB=4,7,0,3,0,2.4"))[1] == []


def test_a_requested_door_with_the_burning_surface_becomes_open_and_the_line_burner_gets_its_area():
    text = ("&MESH IJK=40,40,24, XB=0,4,0,4,0,2.4 /\n&SURF ID='FIRE', HRRPUA=90 /\n&VENT XB=1.5,2.5,0,0,0,2, SURF_ID='FIRE' /\n"
            "&VENT XB=1.7,2.3,0,0,0,0, SURF_ID='FIRE' /\n&TAIL /\n")
    wanted = {"openings": [{"width_m": 1, "height_m": 2}], "burner_sides_m": [0.6, 0.5]}
    said = ["the VENT of FIRE with XB=1.7,2.3,0,0,0,0 is a line without area", "the burner is 1 m x 2 m, requested 0.6 m x 0.5 m"]
    new = correct(text, said, wanted)
    assert "&VENT XB=1.5,2.5,0,0,0,2, SURF_ID='OPEN' /" in new and "&VENT XB=1.7,2.3,0,0.5,0,0, SURF_ID='FIRE' /" in new
    # a burning wall panel of another size, or one without a burner on the floor, is what the user may have meant: it stays
    assert "XB=1.5,2.5,0,0,0,2, SURF_ID='FIRE'" in correct(text, said, wanted | {"openings": [{"width_m": 0.9, "height_m": 2.1}]})
    alone = text.replace("&VENT XB=1.7,2.3,0,0,0,0, SURF_ID='FIRE' /\n", "")
    assert "XB=1.5,2.5,0,0,0,2, SURF_ID='FIRE'" in correct(alone, said[1:], wanted)


def test_a_device_that_was_not_asked_for_and_names_a_missing_prop_is_removed():
    text = "&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&DEVC ID='D1', PROP_ID='SMOKE', XYZ=0.5,0.5,0.9 /\n&DEVC ID='T', QUANTITY='TEMPERATURE', XYZ=0.5,0.5,0.5 /\n&TAIL /\n"
    new = correct(text, ["the device with PROP_ID='SMOKE' names a &PROP that the file does not have: it was not asked for, so the device is removed"])
    assert "PROP_ID" not in new and "ID='T'" in new
    assert correct(text, ["the device with PROP_ID='SMOKE' names a &PROP that the file does not have: add that &PROP. A detector is"]) == text


def test_a_vent_written_as_a_block_is_laid_flat():
    from fds_agent.layout import faults, tidy
    text = ("&MESH IJK=30,30,24, XB=0,3,0,3,0,2.4 /\n&MESH IJK=30,30,24, XB=3,6,0,3,0,2.4 /\n&REAC FUEL='PROPANE' /\n&SURF ID='FIRE', HRRPUA=500. /\n"
            "&VENT XB=3.0,3.5,1.5,2.0,0.0,0.5, SURF_ID='FIRE' /\n&TAIL /\n")
    assert any("ERROR 810" in x for x in faults(text))
    new, said = tidy(text)
    assert "is a block" in said[0] and "&VENT XB=3,3.5,1.5,2,0,0, SURF_ID='FIRE' /" in new and not any("810" in x for x in faults(new))
    hanging = text.replace("XB=3.0,3.5,1.5,2.0,0.0,0.5", "XB=3.0,3.5,1.5,2.0,1.0,1.5")       # it stands on nothing: where to lay it is not known
    assert tidy(hanging)[0] == hanging


def test_the_door_with_the_burning_surface_is_opened_in_a_room_of_two_meshes():
    text = ("&MESH IJK=30,30,24, XB=0,3,0,3,0,2.4 /\n&MESH IJK=30,30,24, XB=3,6,0,3,0,2.4 /\n&SURF ID='FIRE', HRRPUA=500. /\n"
            "&VENT XB=2.5,3.5,0,0,0,2, SURF_ID='FIRE' /\n&VENT XB=3,3.5,1.5,2,0,0, SURF_ID='FIRE' /\n&TAIL /\n")
    new = correct(text, ["the total fire is 1125 kW, requested 125 kW"], {"openings": [{"width_m": 1, "height_m": 2}], "burner_sides_m": [0.5, 0.5]})
    assert "&VENT XB=2.5,3.5,0,0,0,2, SURF_ID='OPEN' /" in new and "&VENT XB=3,3.5,1.5,2,0,0, SURF_ID='FIRE' /" in new


def test_a_block_of_material_written_as_a_vent_becomes_an_obstruction():
    from fds_agent.layout import faults, tidy
    text = ("&MESH IJK=50,40,25, XB=0,5,0,4,0,2.5 /\n&REAC FUEL='PROPANE' /\n&MATL ID='FOAM', DENSITY=40., CONDUCTIVITY=0.1, SPECIFIC_HEAT=1. /\n"
            "&SURF ID='CHAIR', MATL_ID='FOAM', THICKNESS=0.1 /\n&VENT XB=2.4,3.2,1.8,2.6,0.0,0.5, SURF_ID='CHAIR', IOR=3 /  armchair\n&TAIL /\n")
    new, said = tidy(text)
    assert "solid object is an &OBST" in said[0] and "&OBST XB=2.4,3.2,1.8,2.6,0.0,0.5, SURF_ID='CHAIR' /  armchair" in new and "&VENT" not in new
    assert not any("810" in x for x in faults(new))


def test_a_burning_top_given_twice_is_counted_once():
    from fds_agent.layout import tidy
    text = ("&MESH IJK=50,35,26, XB=0,5,0,3.5,0,2.6 /\n&REAC FUEL='PROPANE' /\n&SURF ID='FIRE', HRRPUA=250. /\n"
            "&OBST XB=1.5,3.5,1.2,2.8,0.5,0.6, SURF_IDS='FIRE','INERT','INERT' /\n&VENT XB=1.5,3.5,1.2,2.8,0.6,0.6, SURF_ID='FIRE' /\n&TAIL /\n")
    new, said = tidy(text)
    assert "counted twice" in said[0] and "&VENT" not in new and "SURF_IDS='FIRE'" in new
    other = text.replace("SURF_IDS='FIRE','INERT','INERT'", "SURF_ID='INERT'")        # the object does not burn: the VENT is the fire
    assert "&VENT XB=1.5,3.5,1.2,2.8,0.6,0.6" in tidy(other)[0]


def test_an_open_face_listed_before_the_fan_on_it_is_taken_out():
    text = ("&HEAD CHID='t' /\n&MESH IJK=80,16,12, XB=0,40,0,8,0,6 /\n&TIME T_END=10. /\n&SURF ID='VELIN', VEL=-2.5 /\n"
            "&VENT DB='XMIN', SURF_ID='OPEN' /\n&VENT DB='XMAX', SURF_ID='OPEN' /\n&VENT MB='XMIN', SURF_ID='VELIN' /\n&TAIL /\n")
    new, notes = tidy(text)
    assert "&VENT DB='XMIN', SURF_ID='OPEN' /" not in new and "&VENT DB='XMAX', SURF_ID='OPEN' /" in new and "MB='XMIN', SURF_ID='VELIN'" in new
    assert len(notes) == 1 and "FDS takes the first of two VENTs" in notes[0]
    assert tidy(new) == (new, [])
    # written with coordinates it is the same
    xb = text.replace("DB='XMIN'", "XB=0,0,0,8,0,6").replace("MB='XMIN'", "XB=0,0,0,8,0,6")
    assert "XB=0,0,0,8,0,6, SURF_ID='OPEN'" not in tidy(xb)[0]


ROOM = ("&HEAD CHID='r' /\n&MESH IJK=50,40,25, XB=0,5,0,4,0,2.5 /\n&REAC FUEL='PROPANE' /\n&SURF ID='FIRE', HRRPUA=1111.11 /\n"
        "&MATL ID='FOAM', DENSITY=40., CONDUCTIVITY=0.05, SPECIFIC_HEAT=1. /\n&SURF ID='FOAM_SURF', MATL_ID='FOAM', THICKNESS=0.1 /\n"
        "&VENT XB=1,1.9,4,4,0,2, SURF_ID='OPEN' /\n&VENT XB=1.0,2.2,4,4,1.0,2.0, SURF_ID='OPEN' /\n"
        "&VENT XB=2.4,2.7,1.2,1.5,0,0, SURF_ID='FIRE' /\n&OBST XB=2.0,4.0,1.5,2.4,0.0,0.5, SURF_ID='FOAM_SURF' /  sofa\n&TAIL /\n")
SAID = "A sofa of 2 m x 0.9 m x 0.5 m of foam stands against a wall and a 100 kW burner of 0.3 m x 0.3 m on its seat ignites it."


def test_what_the_request_places_is_put_there():
    from fds_agent import layout
    new, what = layout.tidy(ROOM, SAID)
    assert any("against a wall" in w for w in what) and any("on its top" in w for w in what) and any("runs into the opening" in w for w in what)
    assert "&OBST XB=2,4,0,0.9,0,0.5, SURF_ID='FOAM_SURF' /  sofa" in new          # its long side along the wall y=0
    assert "&VENT XB=2.8,3.1,0.3,0.6,0.5,0.5, SURF_ID='FIRE' /" in new              # the burner in the middle of its top
    assert "&VENT XB=1.9,3.1,4,4,1,2, SURF_ID='OPEN' /" in new                      # the window beside the door, its sill kept
    assert layout.tidy(new, SAID)[1] == []
    # without those words the layout stays as it is
    assert layout.tidy(ROOM.replace("&VENT XB=1.0,2.2,4,4,1.0,2.0, SURF_ID='OPEN' /\n", ""), "a sofa and a burner in a room")[1] == []


def test_middle_duplicate_and_an_object_without_volume():
    from fds_agent import layout
    atrium = ("&MESH IJK=20,20,24, XB=0,10,0,10,0,12 /\n&REAC FUEL='PROPANE' /\n&SURF ID='FIRE', HRRPUA=750 /\n&VENT XB=0,2,0,2,0,0, SURF_ID='FIRE' /\n"
              "&VENT XB=10,10,2.5,4.5,0,2.5, SURF_ID='OPEN' /\n&VENT XB=10,10,2.5,4.5,0,2.5, SURF_ID='OPEN' /\n&TAIL /\n")
    new, what = layout.tidy(atrium, "A 3 MW fire of 2 m x 2 m burns on the floor in the middle. A roof vent in the middle of the ceiling.")
    assert "&VENT XB=4,6,4,6,0,0, SURF_ID='FIRE' /" in new and new.count("SURF_ID='OPEN'") == 1 and len(what) == 2
    room = ("&MESH IJK=50,40,25, XB=0,5,0,4,0,2.5 /\n&MATL ID='FOAM', DENSITY=40. /\n&OBST XB=0.0,0.0,0.0,0.0,2.0,0.9, MATL_ID='FOAM' /\n&TAIL /\n")
    new, what = layout.tidy(room, "A living room 5 m x 4 m x 2.5 m. A sofa of 2 m x 0.9 m x 0.5 m of foam stands in it.")
    assert "&OBST XB=1.5,3.5,1.6,2.5,0,0.5, MATL_ID='FOAM' /" in new and len(what) == 1


def test_a_fire_written_as_openings_in_the_floor_gets_its_surface():
    from fds_agent import layout
    text = ("&MESH IJK=20,20,24, XB=0,10,0,10,0,12 /\n&REAC FUEL='PROPANE' /\n&SURF ID='FIRE', HRRPUA=750. /\n&VENT XB=0,2,0,2,0,0, SURF_ID='OPEN' /\n"
            "&VENT XB=4,6,4,6,12,12, SURF_ID='OPEN' /\n&TAIL /\n")
    new, what = layout.tidy(text, "A 3 MW fire of 2 m x 2 m burns on the floor in the middle.")
    assert "&VENT XB=4,6,4,6,0,0, SURF_ID='FIRE' /" in new and "XB=4,6,4,6,12,12, SURF_ID='OPEN'" in new
    assert layout.tidy(text, "a fire and a grille in the floor that is open")[1] == []


def test_openings_in_the_floor_and_vents_outside_the_mesh_go():
    from fds_agent import layout
    text = ("&MESH IJK=20,20,24, XB=0,10,0,10,0,12 /\n&REAC FUEL='PROPANE' /\n&SURF ID='FIRE', HRRPUA=750. /\n&VENT XB=4,6,4,6,0,0, SURF_ID='FIRE' /\n"
            "&VENT XB=0,2,0,2,0,0, SURF_ID='OPEN' /\n&VENT XB=0,10,10,12,0,0, SURF_ID='OPEN' /\n&VENT XB=4,6,4,6,12,12, SURF_ID='OPEN' /\n&TAIL /\n")
    new, what = layout.tidy(text, "An atrium with a roof vent that is open and a 3 MW fire of 2 m x 2 m in the middle.")
    assert new.count("&VENT") == 2 and "12,12, SURF_ID='OPEN'" in new and len(what) == 2
    assert layout.tidy(text, "an inlet in the floor of 2 m x 2 m supplies the fire with air")[1] == ["the VENT of OPEN with XB=0,10,10,12,0,0 lies outside the mesh, where FDS has nothing to apply it to: it is taken out"]


def test_lines_go_and_one_of_them_becomes_the_object_that_is_asked_for():
    from fds_agent import layout
    room = ("&MESH IJK=50,40,25, XB=0,5,0,4,0,2.5 /\n&MATL ID='FOAM', DENSITY=40. /\n&MATL ID='BRICK', DENSITY=1600. /\n"
            "&OBST XB=0,0,0,0,2,0.9, MATL_ID='BRICK' /\n&OBST XB=0,4,0,0,2,0.9, MATL_ID='BRICK' /\n"
            "&OBST XB=0,0,2.5,2.5,0,0.5, MATL_ID='FOAM' /\n&OBST XB=0,0,2.5,2.5,0.5,0.9, MATL_ID='FOAM' /\n&TAIL /\n")
    new, what = layout.tidy(room, "A living room 5 m x 4 m x 2.5 m with walls of brick. A sofa of 2 m x 0.9 m x 0.5 m of polyurethane foam stands in it.")
    assert new.count("&OBST") == 1 and "&OBST XB=1.5,3.5,1.6,2.5,0,0.5, MATL_ID='FOAM' /" in new and len(what) == 4


def test_a_side_of_an_object_that_burns_on_its_top_is_not_lit_as_well():
    from fds_agent import layout
    text = ("&MESH IJK=50,35,27, XB=0,5,0,3.5,0,2.7 /\n&REAC FUEL='PROPANE' /\n&SURF ID='FIRE', HRRPUA=300. /\n&VENT XB=2,2,0,0.9,0,0.5, SURF_ID='FIRE' /\n"
            "&OBST XB=0,2,0,0.9,0,0.5, SURF_IDS='FIRE','INERT','INERT' /\n&TAIL /\n")
    new, what = layout.tidy(text, "A mattress of 2 m x 0.9 m lies 0.5 m above the floor and burns over its top with 300 kW/m2.")
    assert "&VENT" not in new and len(what) == 1 and layout.tidy(text, "it burns on its top and its sides")[1] == []


def test_a_wind_given_twice_and_a_second_vent_over_a_whole_face():
    from fds_agent import layout
    text = ("&MESH IJK=80,16,12, XB=0,40,0,8,0,6 /\n&SURF ID='WIND_IN', VEL=-2.5 /\n&VENT DB='XMIN', SURF_ID='WIND_IN' /\n&VENT DB='XMIN', SURF_ID='OPEN' /\n"
            "&VENT DB='XMAX', SURF_ID='OPEN' /\n&WIND SPEED=2.5 /\n&TAIL /\n")
    new, what = layout.tidy(text, "a tunnel with a wind of 2.5 m/s blowing in over the whole cross-section at one end")
    assert "&WIND" not in new and new.count("XMIN") == 1 and "SURF_ID='WIND_IN'" in new and "XMAX" in new and len(what) == 2


def test_a_new_object_in_the_middle_does_not_move_the_one_that_is_there():
    from fds_agent import layout
    text = ("&MESH IJK=50,40,25, XB=0,5,0,4,0,2.5 /\n&MATL ID='FOAM', DENSITY=40. /\n&MATL ID='WOOD', DENSITY=500. /\n"
            "&OBST XB=1.5,3.5,3.1,4,0,0.5, MATL_ID='FOAM' /\n&OBST XB=2.0,3.2,0.0,0.0,0.0,0.75, MATL_ID='WOOD' /\n&TAIL /\n")
    new, what = layout.tidy(text, "Add a wooden table 1.2 m x 0.8 m, 0.75 m high, in the middle of the room, wood with density 500.")
    assert "&OBST XB=1.5,3.5,3.1,4,0,0.5, MATL_ID='FOAM' /" in new and "&OBST XB=1.9,3.1,1.6,2.4,0,0.75, MATL_ID='WOOD' /" in new and len(what) == 1


def test_a_fan_over_a_whole_end_is_kept_when_another_vent_stands_before_it():
    from fds_agent import layout
    text = ("&MESH IJK=60,10,10, XB=0,12,0,2,0,2 /\n&SURF ID='BLOW', VEL=-3. /\n&VENT XB=0,0,0,2,0,2, SURF_ID='INERT' /\n"
            "&VENT XB=0,0,0,2,0,2, SURF_ID='BLOW' /\n&VENT XB=12,12,0,2,0,2, SURF_ID='OPEN' /\n&TAIL /\n")
    new, what = layout.tidy(text, "A duct 12 m x 2 m x 2 m with air blown in at one end.")
    assert "SURF_ID='BLOW'" in new and "SURF_ID='INERT'" not in new and what
