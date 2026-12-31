"""A repair keeps to the lines that were faulted."""
from pathlib import Path

from fds_agent.repair import faulted_lines, only_where_faulted

ROOT = Path(__file__).resolve().parents[1]
GOOD = (ROOT / "static" / "examples" / "first_fire.fds").read_text(encoding="utf-8")
BAD = GOOD.replace("HRRPUA=600.", "HRRPUAA=600.")
VERSION = "6.11.0"


def line_of(text: str, start: str) -> int:
    return next(n for n, ln in enumerate(text.split("\n"), 1) if ln.startswith(start))


def test_line_numbers_names_and_own_checks_point_to_records():
    surf, vent = line_of(BAD, "&SURF ID='Burner'"), line_of(BAD, "&VENT ID='Fire'")
    said = [f"ERROR(101): Problem with SURF number 1, line number {surf} (CHID: first_fire)", "ERROR: FDS was improperly set-up - FDS stopped (CHID: first_fire)"]
    assert faulted_lines(BAD, said, VERSION) == {surf}
    assert faulted_lines(GOOD, ["ERROR(818): VENT Fire is not attached to a solid or may require an orientation index, IOR. (MPI Process: 0, CHID: first_fire)"], VERSION) == {vent}
    assert faulted_lines(GOOD, [], VERSION) == set()
    assert faulted_lines(BAD, [], VERSION) == {surf}                  # the assistant's own check of the names
    assert faulted_lines(GOOD, ["Reading FDS input file ...", "Fire Dynamics Simulator"], VERSION) == set()


def test_a_number_inside_a_record_of_several_lines_means_the_whole_record():
    text = "&HEAD CHID='a' /\n&SURF ID='W',\n      MATL_ID='M',\n      THICKNESS=0.1 /\n&TAIL /\n"
    assert faulted_lines(text, ["ERROR(101): Problem with SURF number 1, line number 4"], VERSION) >= {2, 3, 4}


def test_only_the_faulted_line_is_taken_from_the_new_version():
    surf = line_of(BAD, "&SURF ID='Burner'")
    # what the model made of it: the name is corrected, the door became a vent, a comment and a blank line went
    new = (GOOD.replace("&HOLE ID='Door', XB=4.59,4.81,1.4,2.4,0.0,2.0 /", "&VENT ID='Door', XB=4.59,4.81,1.4,2.4,0.0,2.0, SURF_ID='OPEN' /")
           .replace("Walls and ceiling, two cells thick. The floor is the lower mesh boundary.\n", "").replace("&MISC TMPA=20. /\n\n", "&MISC TMPA=20. /\n"))
    assert new != GOOD
    text, kept = only_where_faulted(BAD, new, {surf})
    assert text == GOOD
    assert "&HOLE ID='Door', XB=4.59,4.81,1.4,2.4,0.0,2.0 /" in kept and any(k.startswith("Walls and ceiling") for k in kept)


def test_added_records_stay_and_spacing_is_the_users():
    old = "&HEAD CHID='a' /\n&MESH   IJK=10,10,10, XB=0,1,0,1,0,1 /\n&SURF ID='F', HRRPUA=100. /\n&TAIL /"
    new = "&HEAD CHID='a' /\n&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&REAC FUEL='PROPANE' /\n&SURF ID='F', HRRPUA=100. /\n&TAIL /"
    text, kept = only_where_faulted(old, new, {3})
    assert text == "&HEAD CHID='a' /\n&MESH   IJK=10,10,10, XB=0,1,0,1,0,1 /\n&REAC FUEL='PROPANE' /\n&SURF ID='F', HRRPUA=100. /\n&TAIL /" and kept == []


def test_without_a_faulted_line_the_new_version_stands():
    assert only_where_faulted(GOOD, "&HEAD CHID='other' /", set()) == ("&HEAD CHID='other' /", [])


def test_unreadable_text_does_not_stop_it():
    assert faulted_lines("&OBST XB=1,2\nno end", ["ERROR: line number 1"], VERSION) == {1} or faulted_lines("&OBST XB=1,2\nno end", ["ERROR: line number 1"], VERSION) == set()
    assert only_where_faulted("", "&HEAD /", {1})[0] == "&HEAD /"


def test_a_changed_stretch_with_faulted_and_other_lines_is_taken_apart():
    old = "&HEAD CHID='a' /\n! my note\n&SURF ID='F', HRRPUAA=400. /\n&OBST XB=0,.2,0,.2,0,.2 /\n&TAIL /"
    new = "&HEAD CHID='a' /\n&REAC FUEL='PROPANE' /\n&SURF ID='F', HRRPUA=400. /\n&TAIL /"
    text, kept = only_where_faulted(old, new, {3})
    assert text == "&HEAD CHID='a' /\n! my note\n&REAC FUEL='PROPANE' /\n&SURF ID='F', HRRPUA=400. /\n&OBST XB=0,.2,0,.2,0,.2 /\n&TAIL /"
    assert kept == ["! my note", "&OBST XB=0,.2,0,.2,0,.2 /"]
    # a faulted record that the model takes out stays out, and its neighbour is still the user's
    text, kept = only_where_faulted(old, "&HEAD CHID='a' /\n&OBST XB=0,.3,0,.2,0,.2 /\n&TAIL /", {3})
    assert text == "&HEAD CHID='a' /\n! my note\n&OBST XB=0,.2,0,.2,0,.2 /\n&TAIL /"
