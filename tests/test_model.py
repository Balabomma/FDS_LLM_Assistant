"""The model workspace: its checks, its page and the files the page loads."""
from __future__ import annotations

import re
import threading
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from flask import Flask

from fds_agent import model, web

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = sorted((ROOT / "static" / "examples").glob("*.fds"))
VERSION = "6.11.0"


def example(name: str) -> str:
    return (ROOT / "static" / "examples" / f"{name}.fds").read_text(encoding="utf-8")


@pytest.fixture
def client(tmp_path):
    app = Flask("t", template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    app.secret_key = "t"
    lock = threading.RLock()
    s = web.Service(lock, lambda: None)
    s._cfg = NS(plots_dir=tmp_path, fds_doc_version=VERSION)
    web.register_agent(app, lock, s)
    return app.test_client()


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
def test_examples_give_no_finding(path):
    assert model.checks(path.read_text(encoding="utf-8"), VERSION) == []


def test_there_are_examples_for_every_menu_entry():
    page = (ROOT / "templates" / "model.html").read_text(encoding="utf-8")
    assert sorted(re.findall(r'data-example="(\w+)"', page)) == [p.stem for p in EXAMPLES]


def test_unknown_parameter_is_an_error_on_its_line():
    text = example("first_fire").replace("HRRPUA=600.", "HRRPUA=600., HRRPUAA=5.")
    found = model.checks(text, VERSION)
    line = next(n for n, ln in enumerate(text.split("\n"), 1) if "HRRPUAA" in ln)
    assert [(f["severity"], f["line"], f["source"]) for f in found] == [("error", line, "names")]
    assert "HRRPUAA" in found[0]["text"] and "HRRPUA" in found[0]["text"]


def test_door_leaf_that_its_hole_cuts_away_is_reported():
    text = example("protection").replace(" PERMIT_HOLE=.FALSE.,", "")
    found = model.checks(text, VERSION)
    line = next(n for n, ln in enumerate(text.split("\n"), 1) if ln.startswith("&OBST ID='Door leaf'"))
    assert [(f["severity"], f["line"]) for f in found] == [("warning", line)]
    assert "hole" in found[0]["text"]


def test_meshes_that_do_not_fit_are_an_error():
    text = example("first_fire").replace("&MESH ID='Mesh', IJK=60,48,30, XB=0.0,6.0,-0.6,4.2,0.0,3.0 /",
                                         "&MESH ID='A', IJK=60,48,30, XB=0.0,6.0,-0.6,4.2,0.0,3.0 /\n&MESH ID='B', IJK=10,25,15, XB=6.0,8.0,-0.6,4.2,0.0,3.0 /")
    assert text != example("first_fire")
    found = model.checks(text, VERSION)
    assert found and found[0]["severity"] == "error" and found[0]["source"] == "mesh"


def test_burner_that_stands_in_the_air_is_reported():
    text = example("first_fire").replace("XB=1.0,2.0,1.4,2.4,0.0,0.0, SURF_ID='Burner'", "XB=1.0,1.0,1.4,2.4,0.6,1.6, SURF_ID='Burner'")
    found = model.checks(text, VERSION)
    line = next(n for n, ln in enumerate(text.split("\n"), 1) if ln.startswith("&VENT ID='Fire'"))
    assert [(f["severity"], f["line"], f["source"]) for f in found] == [("error", line, "layout")] and "ERROR 818" in found[0]["text"]


@pytest.mark.parametrize("text", ["", "no records here", "&OBST XB=1,2", "&MESH IJK=0,0,0, XB=0,0,0,0,0,0 /", "&MESH IJK=a /\n&VENT XB=1 /", "\x00&HEAD /"])
def test_text_that_cannot_be_read_gives_a_list(text):
    assert isinstance(model.checks(text, VERSION), list)


def test_route_returns_findings(client):
    r = client.post("/api/agent/model/checks", json={"text": example("first_fire").replace("T_END", "T_ENDD")})
    assert r.status_code == 200
    found = r.get_json()["findings"]
    assert found and found[0]["severity"] == "error" and "T_ENDD" in found[0]["text"]
    assert client.post("/api/agent/model/checks", json={"text": example("first_fire")}).get_json() == {"findings": []}


@pytest.mark.parametrize("body", [{}, {"text": 5}, {"text": ["a"]}, {"text": "x" * 3_000_000}, [1, 2], "text"])
def test_route_refuses_what_is_not_text(client, body):
    r = client.post("/api/agent/model/checks", json=body)
    assert r.status_code == 400 and "error" in r.get_json()
    assert client.post("/api/agent/model/checks", data="&HEAD /", content_type="text/plain").status_code == 415      # only JSON, as on every route


def test_page_is_served_with_the_local_policy(client):
    r = client.get("/model")
    assert r.status_code == 200 and b'id="moTree"' in r.data
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    with client.session_transaction() as s:         # without it the assistant in the page answers "reload this page"
        assert s.get("agent_id")


def test_page_and_its_files_use_nothing_external():
    page = (ROOT / "templates" / "model.html").read_text(encoding="utf-8")
    files = re.findall(r'(?:href|src)="/(static/[^"]+)"', page)
    assert len(files) == 13 and all((ROOT / f).is_file() for f in files)
    ours = page + "".join((ROOT / "static" / p).read_text(encoding="utf-8") for p in ("js/model.js", "js/model_doc.js", "js/model_results.js", "js/model_run.js", "js/model_tools.js", "js/model_clear.js", "css/model.css"))
    # the name of the SVG namespace is a name, not an address that is loaded
    assert not re.search(r"https?://(?!www\.w3\.org/2000/svg')|//cdn|innerHTML|insertAdjacentHTML|document\.write|eval\(", ours)
    # the copied viewer draws and reads text; it must not load anything
    for f in ("viewer.js", "fds-parser.js", "fds-linter.js"):
        copied = (ROOT / "static" / "vendor" / "fds-viewer" / f).read_text(encoding="utf-8")
        assert not re.search(r"https?://|fetch\(|XMLHttpRequest|importScripts|innerHTML|eval\(|Loader\(", copied), f


def test_copied_files_keep_their_licences():
    for folder, owner in (("fds-viewer", "Lovreglio"), ("three", "three.js authors")):
        licence = (ROOT / "static" / "vendor" / folder / "LICENSE").read_text(encoding="utf-8")
        assert "MIT" in licence and owner in licence


def test_results_use_the_routes_that_the_app_has():
    """The results part of the page adds no route: it reads runs and cases through those of the viewers and the Runs page."""
    import app as webapp
    have = {str(r) for r in webapp.app.url_map.iter_rules()}
    code = (ROOT / "static" / "js" / "model_results.js").read_text(encoding="utf-8")
    used = set(re.findall(r"'(/(?:api/[a-z/_]+|[a-z0-9]+))[?']", code))
    assert {"/api/agent/runs", "/api/load", "/api/hrr", "/api/devices", "/api/hrr/render", "/api/device/render", "/api/reload", "/api/agent/runs/stop"} <= used
    assert used <= have, used - have
    page = (ROOT / "templates" / "model.html").read_text(encoding="utf-8")
    assert 'data-tab="results"' in page and 'href="/runs"' in page


# ── boundaries and the plan of a run ──

def test_boundaries_of_the_examples_are_drawn_up_without_a_finding():
    from fds_agent import boundary
    for f in sorted((ROOT / "static" / "examples").glob("*.fds")):
        r = boundary.report(f.read_text(encoding="utf-8"))
        assert [s["side"] for s in r["sides"]] == list(boundary.SIDES) and not r["findings"] and not r["not_evaluated"], f.name
        top = next(s for s in r["sides"] if s["side"] == "z max")
        assert top["parts"][0] == {"kind": "open", "surface": "OPEN", "share": 1.0} and top["area_m2"] == 28.8
        floor = {p["kind"]: p["share"] for p in next(s for s in r["sides"] if s["side"] == "z min")["parts"]}
        assert abs(floor["fire"] - 1.0 / 28.8) < 1e-3 and abs(sum(floor.values()) - 1) < 1e-6


SEALED = ("&HEAD CHID='box' /\n&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&TIME T_END=10. /\n&REAC FUEL='PROPANE' /\n&SURF ID='FIRE', HRRPUA=100. /\n"
          "&VENT XB=0.4,0.6,0.4,0.6,0,0, SURF_ID='FIRE' /\n&TAIL /\n")


@pytest.mark.parametrize("change, said, severity", [
    (lambda t: t, "the domain is sealed", "warning"),
    (lambda t: t.replace("&TAIL", "&VENT MB='XMAX', SURF_ID='OPEN' /\n&TAIL"), None, None),
    (lambda t: t.replace("&TAIL", "&ZONE XB=0,1,0,1,0,1, LEAK_AREA(0)=0.01 /\n&TAIL"), None, None),
    (lambda t: t.replace("&TAIL", "&SURF ID='IN', VEL=-1. /\n&VENT XB=0,0,0,1,0,1, SURF_ID='IN' /\n&TAIL"), "air is blown into the domain", "warning"),
    (lambda t: t.replace("&TAIL", "&SURF ID='OUT', VEL=1. /\n&VENT XB=0,0,0,1,0,1, SURF_ID='OUT' /\n&TAIL"), "air is drawn out of the domain", "warning"),
    (lambda t: t.replace("SURF_ID='FIRE' /", "SURF_ID='FIER' /"), "ERROR 812", "error"),
    (lambda t: t.replace("&TAIL", "&OBST XB=0,.2,0,.2,0,.2, SURF_ID='BRICK' /\n&VENT MB='XMAX', SURF_ID='OPEN' /\n&TAIL"), "ERROR 605", "error"),
    (lambda t: t.replace("&TAIL", "&VENT XB=0.5,0.5,0,1,0,1, SURF_ID='OPEN' /\n&VENT MB='XMAX', SURF_ID='OPEN' /\n&TAIL"), "ERROR 818", "error"),
    (lambda t: t.replace("&TAIL", "&OBST XB=0.5,0.6,0,1,0,1 /\n&VENT XB=0.5,0.5,0.2,0.8,0,0.8, SURF_ID='OPEN' /\n&VENT MB='XMAX', SURF_ID='OPEN' /\n&TAIL"), "ERROR 819", "error"),
    (lambda t: t.replace("&TAIL", "&VENT MB='XMIN', SURF_ID='PERIODIC' /\n&TAIL"), "is PERIODIC but x max is not", "warning")])
def test_what_stands_out_at_the_boundaries(change, said, severity):
    from fds_agent import boundary
    found = boundary.report(change(SEALED))["findings"]
    if said is None:
        assert not found
    else:
        assert any(said in f["text"] and f["severity"] == severity for f in found), found
        assert any(said in f["text"] and f["source"] == "boundary" for f in model.checks(change(SEALED), VERSION))


def test_a_mesh_beside_another_has_no_outer_face_between_them():
    from fds_agent import boundary
    two = SEALED.replace("&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /", "&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&MESH IJK=10,10,10, XB=1,2,0,1,0,1 /")
    r = boundary.report(two + "")
    assert {s["side"]: s["area_m2"] for s in r["sides"]} == {"x min": 1.0, "x max": 1.0, "y min": 2.0, "y max": 2.0, "z min": 2.0, "z max": 2.0}


def test_files_that_are_not_boxes_are_not_judged():
    from fds_agent import boundary
    r = boundary.report(SEALED.replace("&TAIL", "&GEOM ID='g', SURF_ID='INERT' /\n&TAIL"))
    assert "GEOM" in r["not_evaluated"] and not r["sides"] and not r["findings"]
    assert boundary.findings("&MESH IJK=1,1 /") == []


def test_plan_proposes_processes_from_meshes_and_free_cores(monkeypatch):
    import psutil
    from fds_agent import model
    four = SEALED.replace("&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /", "\n".join(f"&MESH ID='m{i}', IJK=10,10,10, XB={i},{i + 1},0,1,0,1 /" for i in range(4)))
    jobs = type("J", (), {"list": lambda self: []})()
    monkeypatch.setattr(psutil, "cpu_count", lambda logical=True: 8)
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: [type("P", (), {"info": {"name": "fds.exe"}})() for _ in range(5)])
    p = model.plan(four, jobs)
    assert (p["cells"], p["cores"], p["fds_running"], p["free_cores"], p["most_processes"], p["proposed"], p["assigned"]) == (4000, 8, 5, 3, 4, 3, False)
    assert [m["id"] for m in p["meshes"]] == ["m0", "m1", "m2", "m3"] and p["boundaries"]["sides"]
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: [])
    assert model.plan(four, jobs)["proposed"] == 4 and model.plan(SEALED, jobs)["proposed"] == 1


def test_plan_offers_one_process_per_mesh_for_meshes_made_with_mult(monkeypatch):
    import psutil
    from fds_agent import model
    mult = SEALED.replace("&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /", "&MESH IJK=10,10,10, XB=0,1,0,1,0,1, MULT_ID='m' /\n&MULT ID='m', DX=1., I_UPPER=3 /")
    jobs = type("J", (), {"list": lambda self: []})()
    monkeypatch.setattr(psutil, "cpu_count", lambda logical=True: 8)
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: [])
    p = model.plan(mult, jobs)
    assert (p["mesh_count"], p["cells"], p["choices"], p["proposed"]) == (4, 4000, [1, 4], 4)
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: [type("P", (), {"info": {"name": "fds.exe"}})() for _ in range(6)])
    assert model.plan(mult, jobs)["proposed"] == 1                      # four do not fit on two free cores
    assert model.plan(mult.replace("MULT_ID='m'", "MULT_ID='m', MPI_PROCESS=0"), jobs)["choices"] == [1]


MESHES = "&HEAD CHID='m' /\n{meshes}\n&TIME T_END=1. /\n{more}&TAIL /\n"


def _mesh_rules(meshes: str, more: str = "") -> list[str]:
    from fds_agent import model
    return [f["text"] for f in model.checks(MESHES.format(meshes=meshes, more=more), "6.11.0") if f["source"] == "mesh" and f["severity"] == "warning"]


def test_meshes_that_follow_the_rules_of_the_guide_give_no_warning():
    fine_first = "&MESH IJK=20,20,20, XB=0,1,0,1,0,1 /\n&MESH IJK=10,10,10, XB=1,2,0,1,0,1 /"
    assert _mesh_rules(fine_first, "&OBST XB=1,1,0.2,0.8,0,0.5 /\n") == []
    assert _mesh_rules("&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&MESH IJK=10,10,10, XB=1,2,0,1,0,1 /") == []


@pytest.mark.parametrize("meshes,more,word", [
    ("&MESH IJK=10,10,10, XB=1,2,0,1,0,1 /\n&MESH IJK=20,20,20, XB=0,1,0,1,0,1 /", "", "from finest to coarsest"),
    ("&MESH IJK=20,20,20, XB=0.25,0.75,0.25,0.75,0,0.5 /\n&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /", "", "exchange data only at their outer boundaries"),
    ("&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&MESH IJK=20,20,20, XB=0.25,0.75,0.25,0.75,0,0.5 /", "", "precedence, here the coarse one"),
    ("&MESH IJK=80,80,80, XB=0,1,0,1,0,1 /\n&MESH IJK=10,10,10, XB=1,2,0,1,0,1 /", "", "more than 4:1"),
    ("&MESH IJK=40,40,40, XB=0,1,0,1,0,1, MPI_PROCESS=0 /\n&MESH IJK=20,20,20, XB=1,2,0,1,0,1, MPI_PROCESS=1 /", "", "times the mean"),
    ("&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&MESH IJK=10,10,10, XB=1,2,0,1,0,1 /", "&OBST XB=1.001,1.001,0.2,0.8,0,0.5 /\n", "only one of the two meshes sees it"),
])
def test_meshes_that_leave_the_rules_of_the_guide_are_told(meshes, more, word):
    assert any(word in t for t in _mesh_rules(meshes, more)), _mesh_rules(meshes, more)


def test_a_device_name_with_a_plus_sign_is_an_error():
    from fds_agent import model
    text = "&HEAD CHID='d' /\n&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&TIME T_END=1. /\n&DEVC ID='T_IOR=+1', XYZ=0.5,0.5,0.5, QUANTITY='TEMPERATURE' /\n&DEVC ID='T-1', XYZ=0.5,0.5,0.6, QUANTITY='TEMPERATURE' /\n&TAIL /\n"
    found = [f for f in model.checks(text, "6.11.0") if "ERROR(899)" in f["text"]]
    assert [(f["severity"], f["line"]) for f in found] == [("error", 4)]


def test_overview_gives_meshes_and_layers(client):
    text = ("&MESH ID='fine', IJK=20,20,20, XB=0,1,0,1,0,1 /\n&MESH IJK=10,10,10, XB=1,2,0,1,0,1 /\n&MATL ID='B', CONDUCTIVITY=1, SPECIFIC_HEAT=1, DENSITY=1 /\n"
            "&SURF ID='W', MATL_ID='B', THICKNESS=0.02 /\n&OBST XB=0.2,0.8,0.2,0.8,0,0.6, SURF_ID='W' /\n&TAIL /\n")
    r = client.post("/api/agent/model/overview", json={"text": text}).get_json()
    assert r["mesh"]["kind"] == "hybrid: 2 cell sizes" and r["mesh"]["pairs"][0]["ratio"] == 2.0
    assert r["layers"]["surfaces"][0]["backing"] == "EXPOSED" and "VOID" in r["layers"]["surfaces"][0]["notes"][0]
    found = client.post("/api/agent/model/checks", json={"text": text}).get_json()["findings"]
    assert any(f["source"] == "layers" and f["line"] == 4 for f in found)
    assert client.post("/api/agent/model/overview", json={"text": 5}).status_code == 400


def test_the_wildfire_page_is_gone(client):
    assert '/wildfire' not in client.get("/model").get_data(as_text=True)
    assert client.get("/wildfire").status_code == 404 and client.get("/api/agent/wui").status_code == 404


def test_the_boundary_check_is_quick_with_thousands_of_obstructions():
    import time
    from fds_agent import boundary
    boxes = "".join(f"&OBST XB={i % 40},{i % 40 + 0.5},{i // 40},{i // 40 + 0.5},{1 + i % 7},{1.5 + i % 7} /\n" for i in range(3000))
    text = "&HEAD CHID='big' /\n&MESH IJK=80,150,20, XB=0,40,0,75,0,10 /\n&TIME T_END=0. /\n" + boxes + "&OBST XB=0,40,0,75,0,0.5 /\n&TAIL /\n"
    began = time.monotonic()
    found = boundary.findings(text)
    assert time.monotonic() - began < 20 and isinstance(found, list)
