"""Full runs, their diagnosis, and the case library. No real simulation is started: a script plays FDS."""
import os
import struct
import sys
import time
from types import SimpleNamespace as NS

import numpy as np
import pytest
from flask import Flask

from fds_agent import diagnose, jobs, library, web
from fds_agent.agent import Agent
from fds_agent.config import ROOT, load_config
from fds_agent.fds_runner import setup_only
from fds_agent.geometry import geometry
from fds_agent.tools import ToolError

LOCAL = {"Origin": "http://localhost"}
INPUT = "&HEAD CHID='room' /\n&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&TIME T_END=10. /\n&TAIL /\n"
FDS = '''import pathlib, sys, time
f = pathlib.Path(sys.argv[-1]); chid = f.stem; mode = f.read_text()
out = open(chid + ".out", "w")
for i in range(1, 11):
    out.write(f"       Time Step {i:8d}   December 25, 2026\\n       Step Size: 1.0 s, Total Time: {i:.5f} s\\n"); out.flush()
    if "FAIL" in mode and i == 4:
        out.write("\\nERROR(374): Numerical Instability - FDS stopped (CHID: room)\\n"); sys.exit(0)
    if pathlib.Path(chid + ".stop").exists():
        out.write("\\nSTOP: FDS stopped by user (CHID: room)\\n"); sys.exit(0)
    if "SLOW" in mode: time.sleep(0.4)
out.write("\\nSTOP: FDS completed successfully (CHID: room)\\n")
'''


@pytest.fixture
def cfg(tmp_path):
    fake = tmp_path / "fake_fds.py"
    fake.write_text(FDS)
    source = tmp_path / "fds"
    (source / "Verification" / "Fires").mkdir(parents=True)
    (source / "Verification" / "Fires" / "burner.fds").write_text(INPUT.replace("CHID='room'", "CHID='burner', TITLE='A gas burner'"))
    (source / "Source").mkdir()
    (source / "Source" / "main.f90").write_text("IF (BAD) THEN\n   MESSAGE = 'ERROR(374): Numerical Instability - FDS stopped'\nENDIF\n")
    mine = tmp_path / "mine"
    (mine / "hill").mkdir(parents=True)
    (mine / "hill" / "hill.fds").write_text(INPUT + "&GEOM ID='g', SURF_ID='A','B', BINARY_FILE='hill.bingeom' /\n&SURF ID='A' /\n&SURF ID='B' /\n")
    (mine / "secret.txt").write_text("x")
    bingeom(mine / "hill" / "hill.bingeom")
    return load_config(ROOT / "config.example.toml").model_copy(update={
        "scratch_dir": tmp_path / "scratch", "fds_command": [sys.executable, str(fake)], "fdsinit_path": None,
        "fds_source_dir": source, "case_dirs": [mine]})


def bingeom(path, z=(0.1, 0.1, 0.4, 0.4)):
    verts = np.array([[0, 0, z[0]], [1, 0, z[1]], [1, 1, z[2]], [0, 1, z[3]]], "<f8")
    parts = [struct.pack("<i", 2), struct.pack("<4i", 4, 2, 2, 0), verts.tobytes(), np.array([[1, 2, 3], [1, 3, 4]], "<i4").tobytes(), np.array([1, 2], "<i4").tobytes(), b""]
    path.write_bytes(b"".join(struct.pack("<i", len(p)) + p + struct.pack("<i", len(p)) for p in parts))


def wait(j, name, *states):
    for _ in range(150):
        if (r := j.status(name))["state"] in states:
            return r
        time.sleep(0.1)
    raise AssertionError(r)


# ── runs ──

def test_nothing_runs_without_a_yes(cfg):
    asked = []
    with pytest.raises(ToolError, match="not approved"):
        jobs.Jobs(cfg).start(INPUT, lambda q: asked.append(q))
    assert "0 to 10 s, 1,000 cells" in asked[0] and not (cfg.scratch_dir / "runs").exists()


def test_a_run_finishes_and_is_reported(cfg):
    j = jobs.Jobs(cfg)
    r = wait(j, j.start(INPUT, lambda q: True)["name"], "finished")
    assert r["time_s"] == 10 and [x["name"] for x in j.list()] == [r["name"]]
    assert jobs.Jobs(cfg).status(r["name"])["state"] == "finished"      # also after a restart of the webapp


def test_a_run_can_be_stopped_and_a_second_one_is_the_users_decision(cfg):
    j = jobs.Jobs(cfg)
    r = j.start(INPUT + "SLOW\n", lambda q: True)
    asked = []
    with pytest.raises(ToolError, match="not approved"):        # the question says what is running; the answer here is no
        j.start(INPUT, lambda q: asked.append(q) or False)
    assert "Still running from here: room (1 process)" in asked[0] and len(j.list()) == 1
    wait(j, r["name"], "running")
    assert j.stop(r["name"])["state"] in ("stopping", "stopped")
    assert wait(j, r["name"], "stopped")["time_s"] < 10


@pytest.mark.parametrize("text,why", [
    (INPUT.replace("10. /", "0. /"), "T_END"), (INPUT + "&MISC RESTART=T /", "RESTART"), (INPUT + "&DUMP RESULTS_DIR='C:/' /", "not allowed"),
    (INPUT.replace("'room'", "'../x'"), "CHID"), (INPUT.replace("0,1 /", "0,1, MPI_PROCESS=99 /"), "MPI processes")])
def test_unsuitable_inputs_are_refused_before_asking(cfg, text, why):
    with pytest.raises(ToolError, match=why):
        jobs.Jobs(cfg).start(text, lambda q: pytest.fail("asked"))


@pytest.mark.parametrize("name", ["..", "../x", "nothing", "a/b"])
def test_only_own_runs_are_read(cfg, name):
    with pytest.raises(ToolError, match="no such run"):
        jobs.Jobs(cfg).status(name)


@pytest.mark.parametrize("message,run", [
    ("run it", True), ("please start the simulation", True), ("Run this file\n\n" + INPUT, True), ("How do I run FDS with MPI?", False),
    ("Write an input for a room fire", False), ("run the set-up check on it", False), ("What does T_END do?", False)])
def test_messages_that_start_a_run(cfg, message, run):
    asked = []
    agent = NS(cfg=cfg, last_input=INPUT, analysis=NS(path=None), fds=NS(approve=lambda q: asked.append(q)))
    said = jobs.command(message, agent)
    assert bool(asked) == run and (said is not None) == run
    if run:
        assert "not approved" in said


# ── diagnosis ──

def test_an_unstable_run_is_explained(cfg):
    j = jobs.Jobs(cfg)
    r = wait(j, j.start(INPUT + "FAIL\n", lambda q: True)["name"], "failed")
    assert "374" in r["error"]
    d = diagnose.report(r["folder"], cfg.fds_source_dir)
    assert d["state"] == "stopped with an error" and "374" in d["findings"][0]["text"] and d["findings"][0]["certain"]
    assert d["errors"][0]["source"][0]["at"] == "main.f90:2" and "IF (BAD)" in d["errors"][0]["source"][0]["code"]
    assert "last simulated time 4 s of 10 s" in " ".join(d["facts"])


def test_the_worst_cell_is_placed_and_the_time_step_followed(tmp_path):
    (tmp_path / "a.fds").write_text("&HEAD CHID='a' /\n&MESH ID='L', IJK=10,10,10, XB=0,1,0,1,0,1 /\n&MESH ID='R', IJK=10,10,10, XB=1,2,0,1,0,1 /\n"
                                    "&OBST ID='crib', XB=0.8,0.9,0.4,0.6,0,0.5 /\n&TIME T_END=9. /\n")
    (tmp_path / "a.out").write_text("\n       Time Step     50   December 25, 2026\n       Step Size: 0.1E-04 s, Total Time: 3.0 s\n       Pressure Iterations: 10\n"
                                    "       Maximum Velocity Error:  0.90E+00 on Mesh 1 at (10,5,3)\n\nERROR(374): Numerical Instability - FDS stopped (CHID: a)\n")
    (tmp_path / "a_steps.csv").write_text(",,s,s,s\nTime Step,Wall Time,Step Size,Simulation Time,CPU Time\n" + "".join(
        f"{i},x,{dt},{t},1\n" for i, (t, dt) in enumerate([(0.5, .01), (1, .01), (1.5, .01), (2, .001), (2.5, 1e-4), (3, 1e-5), (3, 1e-5)])))
    d = diagnose.report(tmp_path / "a.out")
    said = " ".join(f["text"] for f in d["findings"])
    assert "x=0.95" in said and "boundary of mesh 1" in said and "near t=2 s" in said
    assert any("crib" in r["text"] for r in d["records"])
    assert all(not f["certain"] for f in d["findings"] if "velocity error" in f["text"])


def test_logs_of_powershell_are_read(tmp_path):
    (tmp_path / "a.fds").write_text(INPUT.replace("room", "a"))
    (tmp_path / "a.log").write_text("forrtl: severe (157): Program Exception - access violation\n", encoding="utf-16")
    assert "memory access violation" in diagnose.report(tmp_path)["findings"][0]["text"]


def mesh(*parts):
    return "".join(f"&MESH IJK={n}, XB={x} /\n" for n, x in parts)


@pytest.mark.parametrize("parts,bad", [        # each compared with CHECK_MESH_ALIGNMENT of FDS 6.11.0
    ((("8,8,8", "0,1,0,1,0,1"), ("8,16,16", "1,2,0,1,0,1")), False), ((("9,9,9", "0,1,0,1,0,1"), ("4,16,8", "1,2,0,1,0,1")), True),
    ((("8,8,8", "0,1,0,1,0,1"), ("8,12,12", "1,2,0,1,0,1")), True), ((("8,8,8", "0,1,0,1,0,1"), ("8,16,4", "1,2,0,1,0,1")), True),
    ((("8,8,8", "0,1,0,1,0,1"), ("8,8,8", "3,4,0,1,0,1")), False)])
def test_neighbouring_meshes(parts, bad):
    r = diagnose.mesh_report(mesh(*parts))
    assert bool(r["faults"]) == bad


def test_the_suggested_mesh_fits_all_neighbours():
    import itertools
    import re
    tried = 0
    for a, b, shift in itertools.product(["8,8,8", "10,10,10", "20,20,20"], ["10,7,10", "9,16,12", "20,5,20"], [0, 0.25]):
        text = "&HEAD CHID='x' /\n" + mesh((a, "0,1,0,1,0,1"), (b, f"1,2,{shift},{1 + shift},0,1"), (a, "0,1,0,1,1,2"))
        f = diagnose.mesh_report(text)["faults"]
        m = re.search(r"This fits: IJK=([\d,]+) for mesh (\d)", f[0]["text"]) if f else None
        if m and len(f) == 1:
            lines = text.split("\n")
            lines[int(m[2])] = re.sub(r"IJK=[\d,]+", f"IJK={m[1]},", lines[int(m[2])])
            assert not diagnose.mesh_report("\n".join(lines))["faults"], text
            tried += 1
    assert tried > 5


def test_proposed_lines_are_put_in_place():
    script = INPUT + "&SURF ID='A', HRRPUA=1. /\n&SURF ID='B', HRRPUA=2. /\n"
    new, changed = diagnose.with_changes(script, "Use `&SURF ID='B', HRRPUA=3. /` and\n```\n&TIME T_END=5. /\n&SURF ID='C' /\n```")
    assert len(changed) == 2 and "HRRPUA=3." in new and "HRRPUA=1." in new and "T_END=5." in new and "'C'" not in new


def test_the_check_compares_meshes():
    two = "&HEAD CHID='a' /\n" + mesh(("8,8,8", "0,1,0,1,0,1"), ("8,8,8", "1,2,0,1,0,1"))
    assert "CHECK_MESH_ALIGNMENT=T" in setup_only(two, "b")[0] and "ALIGNMENT" not in setup_only(INPUT, "b")[0]


def test_the_assistant_reads_the_run_before_it_answers(cfg, tmp_path):
    seen = []
    client = NS(show=lambda m: NS(capabilities=["tools"]), chat=lambda **k: seen.append(k["messages"][-1]["content"]) or NS(
        message=NS(content="Refine the mesh there [doc:1].", tool_calls=[]), done_reason="stop", prompt_eval_count=1, eval_count=1))
    hit = NS(chunk=NS(id="c", text="Numerical instability", citation="x", doc_type="guide", fds_version="6.11.0", source="g", section_path="s", page_or_lines="1", url=""), score=1, citation="x")
    a = Agent(cfg.model_copy(update={"log_dir": tmp_path / "logs"}), client=client, retriever=NS(search=lambda *x, **k: [hit]))
    j = jobs.Jobs(cfg)
    r = wait(j, j.start(INPUT + "FAIL\n", lambda q: True)["name"], "failed")
    said = a.ask(f"debug the run \"{r['folder']}\"").text
    assert "Numerical Instability" in seen[0] and "What to do" in said and said.index("What the files show") < said.index("Refine the mesh")
    assert "finished" in j.status(wait(j, j.start(INPUT, lambda q: True)["name"], "finished")["name"])["state"]
    before = len(seen)
    assert "completed" in a.ask(f"check the run {j.list()[0]['folder']}").text and len(seen) == before       # nothing to explain


def test_a_mesh_fault_is_repaired_without_the_model(cfg, tmp_path):
    client = NS(show=lambda m: NS(capabilities=["tools"]), chat=lambda **k: pytest.fail("the model was asked"))
    a = Agent(cfg.model_copy(update={"log_dir": tmp_path / "logs"}), client=client, retriever=NS())
    a._try = lambda script, lines: ["**Tried:** ok"]
    (tmp_path / "m.fds").write_text("&HEAD CHID='m' /\n" + mesh(("20,20,20", "0,1,0,1,0,1"), ("10,7,10", "1,2,0,1,0,1")))
    said = a.ask(f"debug {tmp_path / 'm.fds'}").text
    assert "&MESH IJK=10,10,10, XB=1,2,0,1,0,1 /" in said and "**Tried:** ok" in said


# ── library and pages ──

@pytest.mark.parametrize("case", ["ver/../../mine/hill/hill.fds", "my0/../secret.txt", "my0/secret.txt", "zz/a.fds", "my0/C:/a.fds", "", "ver/"])
def test_only_listed_cases_are_opened(cfg, case):
    with pytest.raises(ToolError, match="no such case"):
        library.read(cfg, case)


def test_cases_are_found_by_name_and_text(cfg):
    library._seen.clear()
    assert [c["title"] for c in library.search(cfg, "gas burner")["cases"]] == ["A gas burner"]
    r = library.read(cfg, "my0/hill/hill.fds")
    assert library.search(cfg, "bingeom")["cases"][0]["id"] == "my0/hill/hill.fds" and r["companions"] == ["hill.bingeom"]


@pytest.fixture
def client(cfg):
    app = Flask("t", template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    app.secret_key = "t"
    s = web.Service(None, None)
    s._cfg = cfg
    web.register_agent(app, None, s)
    return app.test_client()


def post(c, url, **d):
    r = c.post("/api/agent/" + url, json=d, headers=LOCAL)
    return r.status_code, r.get_json()


def test_run_from_the_editor(client):
    code, r = post(client, "runs", text=INPUT)
    assert code == 200 and "0 to 10 s" in r["approve"] and client.get("/api/agent/runs").get_json()["runs"] == []
    assert "run" in post(client, "runs", text=INPUT, approved=True)[1]
    assert post(client, "runs", text=INPUT, approved="yes")[1].get("run") is None
    assert client.post("/api/agent/runs", json={"text": INPUT, "approved": True}, headers={"Origin": "http://evil"}).status_code == 403


def test_terrain_is_drawn_and_goes_with_the_run(client, cfg):
    text = library.read(cfg, "my0/hill/hill.fds")["text"]
    geom = lambda g: next(o for o in g["objects"] if o["kind"] == "GEOM")
    assert len(geom(post(client, "geometry", text=text, case="my0/hill/hill.fds")[1])["face_colours"]) == 2
    bare = post(client, "geometry", text=text)[1]
    assert geom(bare)["faces"] == [] and any("not at hand" in n for n in bare["notes"])
    assert "not allowed" in post(client, "runs", text=text)[1]["error"]
    r = post(client, "runs", text=text, case="my0/hill/hill.fds", approved=True)[1]["run"]
    assert (cfg.scratch_dir / "runs" / r["name"] / "hill.bingeom").is_file()


def test_pages_open_and_network_paths_are_refused(client):
    assert all(client.get(p).status_code == 200 for p in ("/runs", "/editor"))
    assert post(client, "diagnose", path=r"\\server\share")[0] == 422


# ── GEOM shapes ──

def test_geom_shapes():
    shape = lambda line, more="": next(o for o in geometry(INPUT + line + more)["objects"] if o["kind"] == "GEOM")
    pts = lambda o: np.array(o["verts"]).reshape(-1, 3)
    s = pts(shape("&GEOM SPHERE_ORIGIN=1,2,3, SPHERE_RADIUS=0.5 /\n"))
    assert np.allclose(np.linalg.norm(s - [1, 2, 3], axis=1), 0.5)
    c = pts(shape("&GEOM CYLINDER_ORIGIN=0,0,0, CYLINDER_AXIS=1,0,0, CYLINDER_LENGTH=4, CYLINDER_RADIUS=0.5, CYLINDER_NSEG_THETA=16 /\n"))
    assert np.allclose(abs(c[:, 0]), 2) and np.allclose(np.hypot(c[:, 1], c[:, 2]), 0.5)
    z = pts(shape("&GEOM IJK=2,2, XB=-5,5,0,10, ZVALS=1,2,3,4 /\n"))
    assert z.tolist() == [[-5, 0, 1], [5, 0, 2], [-5, 10, 3], [5, 10, 4]]
    m = pts(shape("&GEOM VERTS=1,0,0, 0,1,0, 0,0,0, FACES=1,2,3,1, MOVE_ID='m' /\n", "&MOVE ID='m', AXIS=0,0,1, ROTATION_ANGLE=90., DX=2. /\n"))
    assert np.allclose(m, [[2, 1, 0], [1, 0, 0], [2, 0, 0]])


def test_a_mesh_boundary_vent_is_not_drawn_between_meshes():
    two = "&HEAD CHID='a' /\n" + mesh(("8,8,8", "0,1,0,1,0,1"), ("8,4,8", "1,2,0,0.5,0,1")) + "&VENT MB='XMAX', SURF_ID='OPEN' /\n&VENT MB='ZMAX', SURF_ID='OPEN' /\n"
    east, top = [o["boxes"] for o in geometry(two)["objects"] if o["kind"] == "VENT"]
    assert sorted(east) == [[1, 1, 0.5, 1, 0, 1], [2, 2, 0, 0.5, 0, 1]] and len(top) == 2


def test_a_process_count_must_be_one_per_mesh(cfg):
    mult = INPUT.replace("&MESH ", "&MULT ID='m', DX=10., I_UPPER=2 /\n&MESH MULT_ID='m', ", 1)
    with pytest.raises(ToolError, match="on 1 process or on 3, one per mesh"):
        jobs.Jobs(cfg).start(mult, lambda q: pytest.fail("asked"), processes=2)
    asked = []
    with pytest.raises(ToolError, match="not approved"):
        jobs.Jobs(cfg).start(mult, lambda q: asked.append(q), processes=3)
    assert "3 MPI processes" in asked[0]
    with pytest.raises(ToolError, match="do not fit"):
        jobs.Jobs(cfg).start(INPUT, lambda q: pytest.fail("asked"), processes=2)


def test_curves_of_several_runs_are_read_for_comparison(tmp_path):
    import json as _json
    from fds_agent.jobs import Jobs
    from fds_agent.tools import ToolError
    jobs = Jobs.__new__(Jobs)
    jobs.root = tmp_path
    for name, peak in (("a_1", 50.0), ("b_1", 80.0)):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "run.json").write_text(_json.dumps({"chid": name[0], "pid": 0, "born": 0, "t_begin": 0.0, "t_end": 10.0, "processes": 1, "started": 0}))
        rows = ["s,kW,kW", "Time,HRR,Q_RADI"] + [f"{t / 100:.2f},{peak if t == 501 else t / 100:.3f},-1" for t in range(1001)]
        (folder / f"{name[0]}_hrr.csv").write_text("\n".join(rows))
    (tmp_path / "c_1").mkdir()
    (tmp_path / "c_1" / "run.json").write_text(_json.dumps({"chid": "c", "pid": 0, "born": 0, "t_begin": 0.0, "t_end": 10.0, "processes": 1, "started": 0}))
    d = jobs.curves(["a_1", "b_1", "c_1"])
    assert (d["column"], d["unit"], d["columns"]) == ("HRR", "kW", ["HRR", "Q_RADI"])
    a, b, c = d["series"]
    assert a["peak"] == 50.0 and b["peak"] == 80.0 and len(a["t"]) <= 501 and a["t"][0] == 0.0     # the peak lies between the points kept
    assert c["note"] == "no heat release file yet" and "t" not in c
    assert jobs.curves(["a_1"], "NOPE")["series"][0]["note"].endswith("no column NOPE")
    for bad in ([], ["../a_1"], ["missing"]):
        with pytest.raises(ToolError):
            jobs.curves(bad)


def test_the_floor_plan_page_opens_and_asks_nothing_of_the_network(client):
    page = client.get("/floorplan")
    assert page.status_code == 200 and b'id="fpRoot"' in page.data and b"/static/js/floorplan.js" in page.data
    script = (ROOT / "static" / "js" / "floorplan.js").read_text(encoding="utf-8")
    assert "http://" not in script and "https://" not in script and "/api/agent/model/drawing" in script


def test_a_plan_is_read_from_what_the_browser_sends(client):
    import base64
    pymupdf = pytest.importorskip("pymupdf")
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=400)
    for box in ((100, 100, 400, 106), (100, 294, 400, 300), (100, 106, 106, 294), (394, 106, 400, 294)):
        page.draw_rect(pymupdf.Rect(*box), width=1.2)
    page.insert_text((100, 380), "Plan 1:100")
    r = client.post("/api/agent/model/floorplan", json={"content": base64.b64encode(doc.tobytes()).decode()})
    assert r.status_code == 200 and r.get_json()["scale"] == 100 and len(r.get_json()["layers"][0]["rects"]) == 4
    assert client.post("/api/agent/model/floorplan", json={"content": "not base64 !"}).status_code == 400
    assert client.post("/api/agent/model/floorplan", json={}).status_code == 400


def test_the_folder_browser_shows_the_folder_of_a_case_file(tmp_path):
    from fds_utils import list_directory
    (tmp_path / "room.smv").write_text("")
    got = list_directory(str(tmp_path / "room.smv"))
    assert os.path.samefile(got["path"], tmp_path) and got["has_smv"]


def test_fds_started_elsewhere_is_listed_by_its_folder_and_only_looked_at(cfg, tmp_path, monkeypatch):
    from fds_agent import jobs

    class P:
        def __init__(self, name, folder, args):
            self.info, self._folder, self._args = {"name": name}, folder, args

        def cwd(self):
            if self._folder is None:
                raise jobs.psutil.AccessDenied()
            return self._folder

        def cmdline(self):
            return self._args
    house = str(tmp_path / "house")
    monkeypatch.setattr(jobs.psutil, "process_iter", lambda attrs=None: [
        P("fds_openmp.exe", house, ["fds_openmp", "house.fds"]), P("fds_openmp.exe", house, ["fds_openmp", "house.fds"]),
        P("FDS.exe", None, []), P("mpiexec.exe", house, []), P("python.exe", house, [])])
    got = jobs.Jobs(cfg).outside()
    assert {"folder": house, "processes": 2, "input": "house.fds"} in got and {"folder": "", "processes": 1, "input": ""} in got and len(got) == 2
