"""The layers of surfaces, read in every way FDS lets them be written."""
from fds_agent.diagnose import mesh_report
from fds_agent.layers import _layers, report

BASE = ("&MESH IJK=20,20,20, XB=0,2,0,2,0,2 /\n&MATL ID='BRICK', CONDUCTIVITY=0.7, SPECIFIC_HEAT=0.8, DENSITY=1600. /\n"
        "&MATL ID='WATER', CONDUCTIVITY=0.6, SPECIFIC_HEAT=4.19, DENSITY=1000. /\n&MATL ID='INS', CONDUCTIVITY_RAMP='k', SPECIFIC_HEAT=1., DENSITY=100. /\n")


def test_layers_are_read_in_each_form():
    plain = _layers("ID='W', MATL_ID='BRICK','INS', THICKNESS=0.1,0.05")[0]
    assert [(x["materials"][0]["id"], x["thickness_m"]) for x in plain] == [("BRICK", 0.1), ("INS", 0.05)]
    mixed, clear = _layers("ID='W', MATL_ID(1,1:2)='BRICK','WATER', MATL_MASS_FRACTION(1,1:2)=0.95,0.05, MATL_ID(2,1)='INS', THICKNESS(1:2)=0.1,0.05")
    assert clear and [p["id"] for p in mixed[0]["materials"]] == ["BRICK", "WATER"] and [p["share"] for p in mixed[0]["materials"]] == [0.95, 0.05]
    assert mixed[1] == {"materials": [{"id": "INS", "share": 1.0}], "thickness_m": 0.05}
    along = _layers("ID='F', MATL_ID(1:2,1)='CARPET','CONCRETE', THICKNESS=0.0125,0.5")[0]            # the range is in the layers
    assert [(x["materials"][0]["id"], x["thickness_m"]) for x in along] == [("CARPET", 0.0125), ("CONCRETE", 0.5)]
    assert [p["id"] for p in _layers("MATL_ID(1,:)='A','B', THICKNESS(1)=0.01")[0][0]["materials"]] == ["A", "B"]


def test_report_names_backing_use_and_what_is_missing():
    text = BASE + ("&SURF ID='WALL', MATL_ID='BRICK','INS', THICKNESS=0.1,0.05 /\n&SURF ID='THIN', MATL_ID='BRICK', THICKNESS=0.02, BACKING='INSULATED' /\n"
                   "&SURF ID='HOT', TMP_FRONT=500., THICKNESS=1. /\n&SURF ID='BAD', MATL_ID='FOAM', THICKNESS=0.01 /\n"
                   "&OBST XB=1,1.1,0,2,0,2, SURF_ID='WALL' /\n&OBST XB=0.2,0.8,0.2,0.8,0,0.6, SURF_ID='THIN' /\n&OBST XB=1.5,1.5,0,2,0,2, SURF_ID='THIN' /\n&TAIL /\n")
    r = report(text)
    s = {x["id"]: x for x in r["surfaces"]}
    assert s["WALL"]["backing"] == "EXPOSED" and not s["WALL"]["backing_stated"] and abs(s["WALL"]["total_m"] - 0.15) < 1e-9 and s["WALL"]["used"]["OBST"] == 1
    assert any("layers differ front and back" in n for n in s["WALL"]["notes"])           # one SURF on both faces of a wall of two layers
    assert s["HOT"]["kind"] == "fixed temperature" and s["HOT"]["layers"] == [] and s["HOT"]["notes"] == []
    assert any("names the material FOAM, which no &MATL defines" in n for n in s["BAD"]["notes"])
    assert any("obstruction without thickness (line 11) with BACKING='INSULATED'" in n for n in s["THIN"]["notes"])
    m = {x["id"]: x for x in r["materials"]}
    assert m["BRICK"]["used_by"] == ["WALL", "THIN"] and m["INS"]["conductivity_W_mK"] == {"ramp": "k"} and m["WATER"]["notes"] == ["no surface uses this material"]


def test_exposed_on_a_thick_obstruction_is_said_to_become_void():
    text = BASE + "&SURF ID='S', MATL_ID='BRICK', THICKNESS=0.02 /\n&OBST XB=0.2,0.8,0.2,0.8,0,0.6, SURF_ID='S' /\n&TAIL /\n"
    assert any("takes BACKING='VOID' in place of 'EXPOSED'" in n for n in report(text)["surfaces"][0]["notes"])
    assert not any("VOID" in n for n in report(text.replace("XB=0.2,0.8,0.2,0.8,0,0.6", "XB=0.2,0.8,0.2,0.8,0,0.1"))["surfaces"][0]["notes"])   # within one cell of the layers
    assert not any("VOID" in n for n in report(text.replace("THICKNESS=0.02", "THICKNESS=0.02, BACKING='VOID'"))["surfaces"][0]["notes"])


def test_materials_in_other_files_are_not_called_missing():
    text = BASE + "&CATF OTHER_FILES='matl.fds' /\n&SURF ID='S', MATL_ID='ELSEWHERE', THICKNESS=0.02 /\n&TAIL /\n"
    r = report(text)
    assert not any("no &MATL" in n for n in r["surfaces"][0]["notes"]) and "CATF" in r["notes"][0]


def test_mesh_report_gives_levels_and_interfaces():
    text = "&MESH ID='fine', IJK=20,20,20, XB=0,1,0,1,0,1 /\n&MESH ID='coarse', IJK=10,10,10, XB=1,2,0,1,0,1 /\n&MESH IJK=10,10,10, XB=2,3,0,1,0,1 /\n&TAIL /\n"
    r = mesh_report(text)
    assert r["kind"] == "hybrid: 2 cell sizes" and [m["level"] for m in r["table"]] == [1, 2, 2]
    assert r["pairs"][0] == {"meshes": [1, 2], "state": "aligned", "axis": "x", "at_m": 1.0, "ratio": 2.0, "finer": 1}
    assert r["pairs"][1]["ratio"] == 1.0 and r["pairs"][1]["finer"] is None and len(r["pairs"]) == 2
    assert mesh_report("&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&TAIL /\n")["kind"] == "one mesh"
    assert mesh_report(text.replace("IJK=20,20,20", "IJK=10,10,10"))["kind"] == "several meshes of one cell size"
    assert mesh_report(text.replace("IJK=20,20,20", "IJK=15,15,15"))["pairs"][0]["state"] == "not aligned"
