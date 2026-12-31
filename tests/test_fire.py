"""How the fire of an input is defined, and what in it can burn."""
import pytest

from fds_agent import agent as A
from fds_agent import fire
from fds_agent.correct import correct
from fds_agent.fds_runner import contents, scan

HEAD = "&HEAD CHID='a' /\n&MESH IJK=40,35,25, XB=0,4,0,3.5,0,2.5 /\n&REAC FUEL='POLYURETHANE', C=6.3, H=7.1, O=2.1, N=1, SOOT_YIELD=0.01 /\n"
FOAM = "&MATL ID='FOAM', DENSITY=40., CONDUCTIVITY=0.1, SPECIFIC_HEAT=1., NU_SPEC=1., SPEC_ID='{}', REFERENCE_TEMPERATURE=280., HEAT_OF_REACTION=800. /\n"
BED = "&OBST XB=1,3,1,2,0,0.5, {} / bed\n"


@pytest.mark.parametrize("text, kinds", [
    ("&SURF ID='F', HRRPUA=400. /\n&VENT XB=1,2,1,2,0,0, SURF_ID='F' /", ["prescribed"]),
    ("&SURF ID='F', MLRPUA=0.02 /\n&VENT XB=1,2,1,2,0,0, SURF_ID='F' /", ["prescribed"]),
    (FOAM.format("POLYURETHANE") + "&SURF ID='F', MATL_ID='FOAM', THICKNESS=0.1 /\n&OBST XB=1,2,1,2,0,1, SURF_ID='F' /", ["pyrolysis"]),
    ("&MATL ID='L', NU_SPEC=1., SPEC_ID='POLYURETHANE', BOILING_TEMPERATURE=78., HEAT_OF_REACTION=800. /\n&SURF ID='F', MATL_ID='L' /\n&VENT XB=1,2,1,2,0,0, SURF_ID='F' /", ["liquid"]),
    ("&SURF ID='F', SPEC_ID(1)='POLYURETHANE', MASS_FLUX(1)=0.01 /\n&VENT XB=1,2,1,2,0,0, SURF_ID='F' /", ["gas"]),
    ("&MATL ID='W', NU_SPEC=1., SPEC_ID='WATER VAPOR', REFERENCE_TEMPERATURE=100. /\n&SURF ID='F', MATL_ID='W' /\n&OBST XB=1,2,1,2,0,1, SURF_ID='F' /", []),
    ("&SURF ID='F', HRRPUA=400. /", []),
])
def test_kinds_of_fire(text, kinds):
    assert fire.fire(HEAD + text)["kinds"] == kinds


def test_a_bed_that_can_and_cannot_burn():
    said = lambda text: next(x for x in fire.in_words(HEAD + text) if x.startswith("bed"))
    plain = "&SURF ID='FIRE', HRRPUA=400. /\n"
    assert "it cannot catch fire" in said(BED.format("SURF_ID='INERT'"))
    top = said(plain + BED.format("SURF_IDS='FIRE','INERT','INERT'"))
    assert "material is not combustible" in top and "top (FIRE)" in top and "sides, bottom cannot burn" in top
    assert "only the burner on it" in said(plain + BED.format("COLOR='BLUE'") + "&VENT XB=1,2,1,2,0.5,0.5, SURF_ID='FIRE' /\n")
    assert "combustible, its material burns" in said(FOAM.format("POLYURETHANE") + "&SURF ID='S', MATL_ID='FOAM' /\n" + BED.format("SURF_ID='S'"))
    assert "once its surface is hot enough" in said("&SURF ID='S', HRRPUA=400., IGNITION_TEMPERATURE=300. /\n" + BED.format("SURF_ID='S'"))


def test_faults_that_fds_does_and_does_not_report():
    faults = lambda text: " ".join(fire.fire(text)["faults"])
    use = "&SURF ID='S', MATL_ID='FOAM'{} /\n" + BED.format("SURF_ID='S'")
    assert "is not the FUEL" in faults(HEAD + FOAM.format("METHANE") + use.format(""))
    assert "ERROR 357" in faults(HEAD + FOAM.format("POLYURETHANE") + use.format(", HRRPUA=400."))
    assert "ERROR 314" in faults("&SURF ID='F', HRRPUA=400. /\n&VENT XB=1,2,1,2,0,0, SURF_ID='F' /")
    assert "nothing" not in faults(HEAD) and "to ignite it" in faults(HEAD + FOAM.format("POLYURETHANE") + use.format(""))
    assert faults("&CATF OTHER_FILES='x.txt' /\n&SURF ID='F', HRRPUA=400. /") == ""


def test_the_side_of_a_bed_goes_and_not_its_top():
    text = HEAD + "&SURF ID='FIRE', HRRPUA=800. /\n" + BED.format("SURF_IDS='FIRE','INERT','INERT'") + "&VENT XB=1,3,2,2,0,0.5, SURF_ID='FIRE' /\n&TAIL /\n"
    want = {"fire_kW": 800, "fire_height_m": 0.5, "openings": []}
    for _ in range(2):
        text = correct(text, A.mismatches(want, contents(scan(text), full=True)), want)
    assert A.mismatches(want, contents(scan(text), full=True)) == []
    assert "&VENT" not in text and "HRRPUA=400" in text and "SURF_IDS='FIRE','INERT','INERT'" in text


def test_when_the_question_is_about_the_fire():
    for q in ("Is the bed combustible in this file?", "is this fire prescribed or pyrolysis", "What kind of fire is in this case?", "can the sofa catch fire in this script?", "is material combustable"):
        assert fire.ASKED.search(q) and not fire.CHANGES.search(q), q
    for q in ("How do I make the bed combustible?", "Write an FDS input for a prescribed fire", "What is the default of T_END?"):
        assert not fire.ASKED.search(q) or fire.CHANGES.search(q), q
    assert A.stated_words("a sofa fire with pyrolysis", {})["predicted_fire"] and "predicted_fire" not in A.stated_words("a 100 kW burner", {})


def test_an_object_gets_the_word_of_the_question():
    text = HEAD + "&SURF ID='FIRE', HRRPUA=400. /\n&OBST XB=1,3,1,2,0,0.5, SURF_IDS='FIRE','INERT','INERT' /\n"
    assert any(x.startswith("bed (line") for x in fire.in_words(text, called="is the bed combustible"))
    assert any(x.startswith("OBST (line") for x in fire.in_words(text, called="the bed and the table"))
    twice = [x for x in fire.in_words(text + "&OBST XB=0,1,1,2,0,0.5, SURF_IDS='FIRE','INERT','INERT' /\n") if x.startswith("OBST")]
    assert len(twice) == 1 and "lines 5, 6" in twice[0]


def test_the_burner_that_ignites_a_bed_stays_beside_it():
    text = (HEAD.replace(", C=6.3, H=7.1, O=2.1, N=1", "") + FOAM.format("POLYURETHANE") + "&SURF ID='S', MATL_ID='FOAM', THICKNESS=0.1 /\n&SURF ID='B', HRRPUA=555.556 /\n"
            + "&OBST XB=1,3,1,2,0,0.5, SURF_IDS='S','INERT','INERT' /\n&VENT XB={}, SURF_ID='B' /\n&TAIL /\n")
    want = {"fire_kW": 50, "burner_sides_m": [0.3, 0.3], "openings": [], "fire_height_m": 0.5, "predicted_fire": True}
    for given, x in (("3.3,3.6,1.2,1.2,0,0", (3.3, 3.6)), ("2,2.3,0,0,0,0", None)):
        fixed = correct(text.format(given), A.mismatches(want, contents(scan(text.format(given)), full=True)), want)
        assert A.mismatches(want, contents(scan(fixed), full=True)) == []
        xb = [float(v) for v in fixed.split("&VENT XB=")[1].split(", SURF")[0].split(",")]
        assert xb[4] == xb[5] == 0 and not (xb[0] < 3 and xb[1] > 1 and xb[2] < 2 and xb[3] > 1) and (x is None or xb[:2] == list(x))


def test_the_fuel_of_a_material():
    line = "&SPEC ID='POLYURETHANE', FORMULA='C6.3H7.1N1.0O2.1' /"
    p = f"the fuel POLYURETHANE needs its composition: add {line} as in FDS's own examples"
    text = "&REAC FUEL='POLYURETHANE', SOOT_YIELD=0.02 /\n&TAIL /\n"
    assert correct(text, [p]) == f"{line}\n{text}" and correct(f"{line}\n{text}", [p]) == f"{line}\n{text}"
    swapped = correct("&REAC FUEL='FURNITURE' /\n" + FOAM.format("FURNITURE") + "&TAIL /\n", ["FDS does not know the fuel FURNITURE: write FUEL='PROPANE', or give"])
    assert swapped.count("'PROPANE'") == 2 and "FURNITURE" not in swapped


def test_a_text_that_goes_round_in_circles_is_cut():
    once = "The input file defines a bedroom with a door in the wall at x=4 and a burner.\n\nThe bed burns."
    assert A.without_repeats("\n\n".join([once] * 5)) == once and A.without_repeats(once) == once


def test_a_bed_without_width_has_no_top_that_burns():
    text = HEAD + "&SURF ID='F', HRRPUA=400. /\n&OBST XB=1,3,{},0,0.5, SURF_IDS='F','INERT','INERT' / bed\n"
    assert "the bed on line 5 does not burn: its top (F) has no area" in " ".join(fire.fire(text.format("0.5,0.5"))["faults"])
    assert fire.fire(text.format("0.5,1.5"))["faults"] == []
    assert fire.fire(text.format("0.5,0.5").replace("SURF_IDS='F','INERT','INERT'", "SURF_ID='F'"))["faults"] == []


def test_a_material_used_as_a_surface_gets_its_surface():
    text = HEAD + FOAM.format("POLYURETHANE") + BED.format("SURF_IDS='FOAM','INERT','INERT'") + "&TAIL /\n"
    fault = next(f for f in fire.fire(text)["faults"] if "ERROR 605" in f)
    fixed = correct(text, [fault])
    assert "&SURF ID='FOAM', MATL_ID='FOAM', THICKNESS=0.5 /" in fixed and fire.fire(fixed)["kinds"] == ["pyrolysis"]
    assert not any("605" in f for f in fire.fire(fixed)["faults"])


def mended(text, *how):
    for _ in range(3):
        text = correct(text, fire.repairs(text, *how))
    assert fire.repairs(text, *how) == []
    return text


def test_a_high_object_does_not_lie_flat():
    text = HEAD + FOAM.format("POLYURETHANE") + "&SURF ID='S', MATL_ID='FOAM', THICKNESS=0.5 /\n&VENT XB=0,2,0,1,0,0, SURF_ID='S' / bed\n&TAIL /\n"
    fixed = mended(text, True, 0.5)
    assert "&OBST XB=0,2,0,1,0,0.5, SURF_IDS='S','INERT','INERT' /" in fixed and "&VENT" not in fixed
    assert fire.repairs(text, False, 0.5) == []
    assert fire.repairs(HEAD + "&SURF ID='B', HRRPUA=500. /\n&VENT XB=0,2,0,1,0,0, SURF_ID='B' /\n", True, 0.5) == []


def test_a_burner_stays_on_its_sofa_and_the_underside_does_not_burn():
    text = HEAD + "&SURF ID='FIRE', HRRPUA=375. /\n&OBST XB=1,3,1.6,2.4,0,0.4, SURF_IDS='INERT','INERT','FIRE' /\n&VENT XB=2,4,1.8,2.6,0.4,0.4, SURF_ID='FIRE' /\n&TAIL /\n"
    fixed = mended(text)
    assert "&VENT XB=1,3,1.6,2.4,0.4,0.4" in fixed and "SURF_IDS='INERT','INERT','INERT'" in fixed
    assert "SURF_IDS='FIRE','INERT','INERT'" in mended(text.replace("&VENT XB=2,4,1.8,2.6,0.4,0.4, SURF_ID='FIRE' /\n", ""))


def test_a_given_rate_goes_when_pyrolysis_was_asked_for():
    text = HEAD.replace("POLYURETHANE", "WOOD") + ("&MATL ID='W', DENSITY=500., CONDUCTIVITY=0.13, SPECIFIC_HEAT=2., N_REACTIONS=1, HEAT_OF_REACTION=430., REFERENCE_TEMPERATURE=350. /\n"
        "&SURF ID='T', MATL_ID='W', THICKNESS=0.02, HRRPUA=1.0, RAMP_Q='R' /\n&SURF ID='B', HRRPUA=750. /\n&OBST XB=1,2,1,2,0,0.7, SURF_ID='T' /\n&VENT XB=2,2.2,1,1.2,0,0, SURF_ID='B' /\n&TAIL /\n")
    assert fire.repairs(text) == []
    fixed = mended(text, True)
    assert "&SURF ID='T', MATL_ID='W', THICKNESS=0.02 /" in fixed and "HRRPUA=750." in fixed and "NU_SPEC=1., SPEC_ID='WOOD' /" in fixed
    assert fire.fire(fixed)["kinds"] == ["pyrolysis", "prescribed"] and not any("357" in f for f in fire.fire(fixed)["faults"])


def test_values_of_a_liquid_fuel():
    text = ("&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&REAC FUEL='ETHANOL' /\n&MATL ID='E', NU_SPEC=1., SPEC_ID='ETHANOL', HEAT_OF_REACTION=20000., BOILING_TEMPERATURE=351.4, "
            "REFERENCE_TEMPERATURE=300., DENSITY=789. /\n&SURF ID='P', MATL_ID='E', THICKNESS=0.01 /\n&VENT XB=0,1,0,1,0,0, SURF_ID='P' /\n&TAIL /\n")
    said = " ".join(fire.fire(text)["faults"])
    assert "looks like kelvin" in said and "is very high" in said
    fixed = mended(text, True)
    assert all(x in fixed for x in ("BOILING_TEMPERATURE=78.5", "HEAT_OF_REACTION=837", "CONDUCTIVITY=0.17", "SPECIFIC_HEAT=2.44", "DENSITY=789.")) and "REFERENCE_TEMPERATURE" not in fixed
    assert "HEAT_OF_REACTION=20000" in correct(text, fire.repairs(text, True, None, "use a heat of reaction of 20000 kJ/kg"))      # the user's own number stays
    water = text.replace("ID='E', NU_SPEC=1., SPEC_ID='ETHANOL'", "ID='E', NU_SPEC=1., SPEC_ID='WATER VAPOR'")
    assert fire.repairs(water, True) == []                      # a layer of water below the fuel keeps its values


@pytest.mark.parametrize("question, kind, word", [
    ("a wooden table that burns by pyrolysis", "pyrolysis", "CELLULOSE"), ("a foam sofa whose burning rate is predicted", "pyrolysis", "POLYURETHANE"),
    ("an ethanol pool whose evaporation FDS calculates", "liquid", "'ETHANOL'"), ("evaporation of heptane", "liquid", "N-HEPTANE")])
def test_examples_from_fds_are_sound(question, kind, word):
    lines = fire.example(question).split("]\n", 1)[1]
    text = "&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n" + lines.replace("XB=...", "XB=0,1,0,1,0,0") + ("\n&OBST XB=0,1,0,1,0,0.5, SURF_ID='OBJECT' /" if kind == "pyrolysis" else "")
    assert word in lines and fire.fire(text)["kinds"] == [kind] and fire.repairs(text, True) == []
    assert all("ignite" in f for f in fire.fire(text)["faults"])
    assert fire.example("a 100 kW propane burner") == ""


def test_a_division_ends_the_record():
    text = HEAD + "&SURF ID='F', HRRPUA=555.556/3.0, TAU_Q=-10., COLOR='RED' /\n&VENT XB=1,2,1,2,0,0, SURF_ID='F' /\n&TAIL /\n"
    assert any("ends at the slash" in f for f in fire.fire(text)["faults"])
    assert "HRRPUA=555.556, TAU_Q=-10., COLOR='RED' /" in mended(text)
    assert fire.cut_off("&VENT XB=1,2,1,2,0,0, SURF_ID='F' / 2 m wide, the door\n&SURF ID='A', TAU_Q=1. / 3.0 is too much\n") == []


def test_the_pool_takes_the_place_of_a_given_fire():
    text = "&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n" + fire.example("ethanol pool, evaporation").split("]\n", 1)[1].replace("XB=..., SURF_ID='POOL'", "XB=0,1,0,1,0,0, SURF_ID='F'") + "\n&SURF ID='F', HRRPUA=1000. /\n&TAIL /\n"
    assert fire.fire(mended(text, True, None, "an ethanol pool that evaporates"))["kinds"] == ["liquid"]
    assert fire.repairs(text, True, None, "a pool that evaporates, lit by 20 kW") == []


def test_a_missing_or_overwritten_reaction():
    text = "&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n{}&SURF ID='FIRE', HRRPUA=800. /\n&OBST XB=0,1,0,1,0,0.5, SURF_ID='FIRE','INERT','INERT' / bed\n&TAIL /\n"
    fixed = mended(text.format(""))
    assert fixed.count("&REAC FUEL='PROPANE', SOOT_YIELD=0.02 /") == 1 and "SURF_IDS='FIRE','INERT','INERT'" in fixed
    long = "&REAC FUEL='PROPANE', HEAT_OF_COMBUSTION=46000., SPEC_ID_NU='PROPANE','AIR','PRODUCTS','SOOT', NU=-1.,-5.8,1,0.135 /\n"
    assert "&REAC FUEL='PROPANE', SOOT_YIELD=0.02 /" in mended(text.format(long)) and "SPEC_ID_NU" not in mended(text.format(long))
    assert "SPEC_ID_NU" in correct(text.format(long), fire.repairs(text.format(long), said="use this stoichiometry"))


def test_an_object_that_ignites_at_a_temperature():
    ask = "a bed 2 m x 1 m, 0.4 m high, that starts to burn with 250 kW/m2 once its surface has reached 300 C. A 40 kW burner of 0.2 m x 0.2 m beside it"
    assert fire.ignition(ask) == 300 and fire.ignition("ignites at 320 °C") == 320 and fire.ignition("a sprinkler that opens at 100 C") is None
    assert "IGNITION_TEMPERATURE=300" in fire.example(ask) and A.stated_words(ask, {})["ignition_C"] == 300
    text = HEAD + "&SURF ID='BED', HRRPUA=250. /\n&SURF ID='B', HRRPUA=1000. /\n&OBST XB=1,3,1,2,0,0.4, SURF_IDS='BED','INERT','INERT' /\n&VENT XB=3.2,3.4,1,1.2,0,0, SURF_ID='B' /\n&TAIL /\n"
    fixed = mended(text, False, 0.4, ask, 300)
    assert "HRRPUA=250., IGNITION_TEMPERATURE=300, MATL_ID='STUFF', THICKNESS=0.1 /" in fixed and fixed.count("&MATL") == 1 and "HRRPUA=1000. /" in fixed
    want = {"fire_kW": 40, "burner_sides_m": [0.2, 0.2], "openings": [], "fire_height_m": 0.4, "ignition_C": 300}
    assert A.mismatches(want, contents(scan(fixed), full=True)) == []
    never = text.replace("HRRPUA=250.", "HRRPUA=250., IGNITION_TEMPERATURE=300.")
    assert any("never ignites" in f for f in fire.fire(never)["faults"]) and not fire.fire(fixed)["faults"]


def fixed_for(text, want, said=""):
    text = correct(text, fire.repairs(text, False, want.get("fire_height_m"), said) + A.mismatches(want, contents(scan(text), full=True)), want)
    return mended(text, False, want.get("fire_height_m"), said)


def test_side_and_power_of_a_bed_are_put_right_in_one_step():
    text = HEAD + "&SURF ID='FIRE', HRRPUA=800. /\n" + BED.format("SURF_IDS='FIRE','INERT','INERT'") + "&VENT XB=1,3,2,2,0,0.5, SURF_ID='FIRE' /\n&TAIL /\n"
    want = {"fire_kW": 800, "burner_sides_m": [2, 1], "fire_height_m": 0.5, "openings": []}
    assert A.mismatches(want, contents(scan(fixed_for(text, want)), full=True)) == []


def test_a_door_starts_at_the_floor():
    text = HEAD + "&VENT XB=1,2.2,2.5,2.5,0.9,1.9, SURF_ID='OPEN' /\n&TAIL /\n"
    said = " ".join(A.mismatches({"openings": [{"width_m": 0.8, "height_m": 2, "sill_m": None}]}, contents(scan(text), full=True)))
    assert "XB=1,1.8,3.5,3.5,0,2," in said


def test_a_bed_does_not_float():
    text = HEAD + "&SURF ID='F', HRRPUA=400. /\n&OBST XB=1,3,1,2,0.4,0.5, SURF_IDS='F','INERT','INERT' /\n&TAIL /\n"
    assert "XB=1,3,1,2,0,0.5" in mended(text, False, 0.5, "a bed 0.5 m high burns")
    assert fire.repairs(text, False, 0.5, "a desk top 0.5 m high burns") == []


def test_a_fan_in_the_ceiling():
    said = "room 4 m x 3.5 m x 2.5 m, burner 1 m x 0.5 m. A supply fan in the ceiling blows in 0.3 m3/s through a 0.5 m x 0.5 m grille. 10 cm cells"
    for vent in ("XB=2,2.5,3,3,1,1, SURF_ID='S', VOLUME_FLOW=-0.3", "XB=1.75,2.25,3.5,3.5,1.5,2, SURF_ID='S'"):
        text = HEAD + "&SURF ID='FIRE', HRRPUA=400. /\n&SURF ID='S', VOLUME_FLOW=-0.3 /\n&VENT XB=1.5,2.5,1.75,1.75,0,0, SURF_ID='FIRE' /\n&VENT " + vent + " /\n&TAIL /\n"
        want = {"fire_kW": 200, "burner_sides_m": [1, 0.5], "openings": []}
        fixed = fixed_for(text, want, said)
        assert ",2.5,2.5, SURF_ID='S' /" in fixed and A.mismatches(want, contents(scan(fixed), full=True)) == [], fixed
        assert mended(text.replace("VOLUME_FLOW=-0.3 /\n&TAIL", "/\n&TAIL"), False, None, said.replace("ceiling", "wall")).count("2.5,2.5, SURF_ID='S'") == 0


def test_longer_sums_end_the_record_too():
    for sum_ in ("500./(1.4*0.7)", "250/2.0/0.9", "800/2"):
        text = HEAD + "&SURF ID='F', HRRPUA=" + sum_ + ", TAU_Q=-10., COLOR='RED' /\n&TAIL /\n"
        assert fire.cut_off(text), sum_
        assert f"HRRPUA={sum_.split('/')[0]}, TAU_Q=-10., COLOR='RED' /" in mended(text)
    assert fire.cut_off("&VENT XB=0,1,0,1,0,0, SURF_ID='F' / 1 m x 1 m, SURF_ID=F\n&SURF ID='A', TAU_Q=1. / (2 m wide), HRRPUA=3\n") == []


def test_no_second_burner_next_to_a_bed_that_burns_on_top():
    text = HEAD + "&SURF ID='FIRE', HRRPUA=322.581 /\n&VENT XB=3.2,4,1.8,2.4,0,0, SURF_ID='FIRE' /\n&OBST XB=0,2,1,2,0,0.5, SURF_IDS='FIRE','INERT','INERT' /\n&TAIL /\n"
    want = {"fire_kW": 800, "burner_sides_m": [2, 1], "fire_height_m": 0.5, "openings": []}
    assert A.mismatches(want, contents(scan(text), full=True))
    fixed = fixed_for(text, want, "a mattress 0.5 m high burns on top")
    sliver = fixed.replace("&TAIL", "&VENT XB=2,2,1,2,0.5,0.51, SURF_ID='FIRE' /\n&TAIL")
    assert "&VENT" not in fixed_for(sliver, want, "a mattress 0.5 m high burns on top")
    assert "&VENT" not in fixed and "HRRPUA=400" in fixed and A.mismatches(want, contents(scan(fixed), full=True)) == []


def test_only_the_top_of_a_bed_burns():
    text = HEAD + "&SURF ID='FIRE', HRRPUA=800. /\n&OBST XB=1,3,1,2,0,0.5, SURF_ID='FIRE' /\n&TAIL /\n"
    assert "SURF_IDS='FIRE','INERT','INERT'" in mended(text, False, 0.5, "a mattress 0.5 m high burns on top with 800 kW")
    assert fire.repairs(text, False, 0.5, "a mattress 0.5 m high burns on all sides") == []


def test_a_wall_fan_gets_its_area():
    text = HEAD + "&SURF ID='S', VOLUME_FLOW=-0.2 /\n&VENT XB=0,0,0.8,1.2,0,0, SURF_ID='S' /\n&TAIL /\n"
    assert "&VENT XB=0,0,0.8,1.2,1.1,1.5, SURF_ID='S' /" in mended(text, False, None, "A supply fan in the wall blows in 0.2 m3/s through a 0.4 m x 0.4 m grille")


def test_a_slip_in_a_number_does_not_stop_the_program():
    from fds_agent.fds_runner import reals, settings, value
    for slip in ("0..5", "1.0-0.5", "-", "2e"):
        text = HEAD + f"&SURF ID='F', HRRPUA={slip} /\n&VENT XB=1,2,1,{slip},0,0, SURF_ID='F' /\n&TAIL /\n"
        assert value(f"HRRPUA={slip} ", "HRRPUA") is None and reals(f"XB=1,{slip} ", "XB", 2) is None
        contents(scan(text), full=True), settings(scan(text)), fire.answer(text), fire.repairs(text, True, 0.5, "a bed")
    contents(scan("&MESH IJK=0,10,10, XB=0,1,0,1,0,1 /"), full=True)


def test_a_pool_is_the_burner_when_fds_works_out_the_burning():
    text = HEAD + "&MATL ID='L', NU_SPEC=1., SPEC_ID='POLYURETHANE', BOILING_TEMPERATURE=78. /\n&SURF ID='POOL', MATL_ID='L', THICKNESS=0.05 /\n&VENT XB=1,1.4,1,1.4,0,0, SURF_ID='POOL' /\n&TAIL /\n"
    want = {"burner_sides_m": [0.4, 0.4], "openings": [], "predicted_fire": True}
    assert A.mismatches(want, contents(scan(text), full=True)) == []
    assert A.mismatches(want | {"burner_sides_m": [0.6, 0.6]}, contents(scan(text), full=True))


def test_a_reply_that_repeats_itself_is_stopped():
    from types import SimpleNamespace as N
    given = []

    def stream():
        for i in range(8000):
            given.append(i)
            yield N(message=N(content="The burner is in the middle of the room and the door is open. ", tool_calls=None), done_reason=None, eval_count=None)
    r = A.joined(stream())
    assert len(given) == 100 and r.done_reason == "length" and A.without_repeats(r.message.content).count("burner") < 4
    r = A.joined(iter([N(message=N(content="a", tool_calls=None), done_reason=None), N(message=N(content="b", tool_calls=[1]), done_reason="stop")]))
    assert (r.message.content, r.message.tool_calls, r.done_reason) == ("ab", [1], "stop")


def test_a_long_text_is_shortened_and_not_lost():
    from fds_agent.tools import shrink
    out = shrink({"ok": True, "warnings": [], "result": {"excerpts": [{"text": "word " * 4000}]}}, 6000)
    assert out["ok"] and out["result"]["excerpts"][0]["text"].startswith("word word") and out["warnings"]


def test_questions_that_need_no_case():
    for q in ("Does running one mesh with eight OpenMP threads make FDS eight times faster?", "Which mode couples wind and fire fully in a wildland fire simulation?"):
        assert not A._OWN_RUN.search(q), q
    for q in ("What pressure did my simulation tower_100m show at 99 m?", "How hot does it get in the last run?", "plot the HRR", "what is the peak HRR of this case"):
        assert A._OWN_RUN.search(q), q


def test_openings_without_area_and_misspelt_quantities_are_put_right():
    door = "&VENT XB=4,4,0,0.8,0,2, SURF_ID='OPEN' /\n"
    line = "&VENT XB=0,4,3,3,0,0, SURF_ID='OPEN' / ceiling\n"
    p = "the VENT of OPEN with XB=0,4,3,3,0,0 is a line without area"
    assert correct(HEAD + line + door + "&TAIL /", [p]) == HEAD + door + "&TAIL /"
    assert correct(HEAD + line + "&TAIL /", [p]) == HEAD + line + "&TAIL /"         # the only opening is not lost
    p = "FDS has no QUANTITY 'THERMOCOUBLE': write 'THERMOCOUPLE'"
    assert "QUANTITY='THERMOCOUPLE'" in correct(HEAD + "&DEVC ID='A', XYZ=1,1,1, QUANTITY='THERMOCOUBLE' /\n&TAIL /", [p])


def test_a_material_that_burns_only_in_its_second_step():
    text = HEAD + ("&MATL ID='A', N_REACTIONS=1, MATL_ID(1,1)='B', NU_MATL(1,1)=0.9, SPEC_ID(1,1)='STEAM', NU_SPEC(1,1)=0.1, REFERENCE_TEMPERATURE=100. /\n"
                   "&MATL ID='B', SPEC_ID='POLYURETHANE', NU_SPEC=1., REFERENCE_TEMPERATURE=300. /\n&SURF ID='S', MATL_ID='A', THICKNESS=0.1 /\n&OBST XB=1,2,1,2,0,1, SURF_ID='S' /\n&TAIL /\n")
    found = fire.fire(text)
    assert found["kinds"] == ["pyrolysis"] and "gives off POLYURETHANE" in found["burning"]["S"]["why"] and not any("does not burn" in x for x in found["faults"])


def test_the_examples_that_the_model_is_given_can_be_read():
    for _, lines in fire.SOLIDS.values():
        records = scan(lines)
        names = {fire.value(r.body, "ID") for r in records}
        assert all(fire.value(r.body, "ID") or r.group == "REAC" for r in records) and ", =" not in lines
        assert all(n in names for r in records for _, v in fire._strings(r.body, "MATL_ID") for n in v)
