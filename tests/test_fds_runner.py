import json
import os
import sys
import threading
import time

import psutil
import pytest

from fds_agent import fds_runner as R
from fds_agent.config import ROOT, load_config
from fds_agent.system import PosixJob, find_fds
from fds_agent.tools import ToolError

GOOD = """&HEAD CHID='x', TITLE='a/b ! c' /
&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /
&TIME T_END=100. /
&TAIL /
"""
CFG = load_config(ROOT / "config.example.toml").model_copy(update=find_fds())
needs_fds = pytest.mark.skipif(not os.path.isfile(CFG.fds_command[-1]), reason="FDS is not installed")


@pytest.fixture(params=[R.Job] if R.Job is PosixJob else [R.Job, PosixJob], ids=lambda j: j.__name__)
def runner(tmp_path, request, monkeypatch):
    monkeypatch.setattr(R, "Job", request.param)          # the way of Linux and macOS also works on Windows
    return R.FdsRunner(CFG.model_copy(update={"scratch_dir": tmp_path / "scratch"}))


def check(runner, text, name="case"):
    assert runner.call("write_fds", {"name": name, "text": text, "overwrite": True})["ok"]
    r = runner.call("run_fds_check", {"name": name})
    assert len(json.dumps(r, ensure_ascii=False).encode()) <= 2000
    return r


# ── writing ──

@pytest.mark.parametrize("name", ["../x", r"..\x", "a/b", r"C:\x", r"\\srv\x", "", ".", "x.fds.exe", "a b", "nul", "COM1.fds",
                                  "x:stream", "a" * 41, "x\n"])
def test_unsafe_names_are_rejected(runner, name):
    for tool, args in (("write_fds", {"name": name, "text": GOOD}), ("run_fds_check", {"name": name})):
        r = runner.call(tool, args)
        assert r["ok"] is False and "name must be" in r["error"]
    assert not runner.cfg.scratch_dir.exists()


def test_no_overwrite_unless_asked(runner):
    first = runner.call("write_fds", {"name": "a.fds", "text": GOOD})
    assert first["result"]["path"] == str(runner.cfg.scratch_dir.resolve() / "a.fds") and len(first["result"]["sha256"]) == 64
    assert "exists" in runner.call("write_fds", {"name": "a", "text": "new"})["error"]
    assert (runner.cfg.scratch_dir / "a.fds").read_text() == GOOD
    assert runner.call("write_fds", {"name": "a", "text": "&HEAD /", "overwrite": True})["ok"]


@pytest.mark.parametrize("bad", [
    "&DUMP BINGEOM_DIR='x\" & calc & \"' /", "&dump bingeom_dir (1:3) = 'x' /", "&DUMP RESULTS_DIR='C:/' /",
    "&MISC RESTART_CHID='../x' /", "&CATF OTHER_FILES='a.fds' /", " &CSVF UVWFILE='a' /", "&MISC EXTERNAL_FILENAME='a' /"])
def test_inputs_that_reach_other_files_are_refused(runner, bad):
    assert "not allowed" in runner.call("write_fds", {"name": "a", "text": GOOD + bad})["error"]
    runner.cfg.scratch_dir.mkdir(parents=True, exist_ok=True)
    (runner.cfg.scratch_dir / "a.fds").write_text(GOOD + bad)
    assert "not allowed" in runner.call("run_fds_check", {"name": "a"})["error"]
    assert not (runner.cfg.scratch_dir / "checks").exists()


# ── reading the input ──

@pytest.mark.parametrize("text,cells", [
    ("&MESH IJK=10,20,30 /", 6000), ("&MESH ID='m' /", 1000), ("&MESH IJK = 10 20 30, XB=0,1 /\n&MESH IJK=1,1,1/", 6001),
    ("&MESH IJK=1,1,1, IJK=9,9,9 /", 729), ("&MESH XB=0,1 ! a / b\n IJK=50,50,50 /", 125000),
    ("&MULT ID='a', I_UPPER=1, J_LOWER=-1, K_UPPER=2 /\n&MESH IJK=10,10,10, MULT_ID='a' /", 12000),
    ("&MULT ID='a', N_LOWER=1, N_UPPER=5 /\n&MESH IJK=10,10,10, MULT_ID=\"a\" /", 5000)])
def test_cell_count(text, cells):
    assert R.total_cells(R.scan(text)) == cells


@pytest.mark.parametrize("text", ["&MESH IJK=3*500 /", "&MESH IJK(1:3)=5,5,5 /", "&MESH IJK=10,10,10",
                                  "&HEAD TITLE='open /\n&MESH IJK=900,900,900 /\n&TAIL FYI='x' /"])
def test_unclear_input_is_refused(text):
    with pytest.raises(ToolError):
        R.total_cells(R.scan(text))


def test_large_check_needs_the_users_approval(runner):
    text, asked = GOOD.replace("10,10,10", "1000,1000,1000"), []
    runner.call("write_fds", {"name": "big", "text": text})
    assert "exceed the limit" in runner.call("run_fds_check", {"name": "big"})["error"]
    runner.approve = lambda q: asked.append(q)
    assert "user declined" in runner.call("run_fds_check", {"name": "big"})["error"]
    assert "1,000,000,000 cells" in asked[0]


def test_setup_only_keeps_lines_and_wins_over_the_input():
    text, notes = R.setup_only("&HEAD CHID='../../x' /\n&MESH IJK=1,1,1, MPI_PROCESS=3, ID='a' /\n"
                               "&TIME T_BEGIN=-5., ! /\n T_END=100. /\n&TAIL /\n", "safe")
    assert text.count("\n") == 5 and "MPI_PROCESS" not in text and notes
    assert text.index("CHID='safe'") > text.index("../../x") and text.index("T_END=0.") > text.index("T_END=100.")
    assert R.setup_only("&HEAD CHID='x' /\n", "s")[0].endswith("&TIME T_BEGIN=0., T_END=0. /\n")


def test_contents_are_worked_out():
    from fds_agent.prompts import EXAMPLE
    c = R.contents(R.scan(EXAMPLE))
    assert c["total_fire_kW"] == 150 and [v["surface"] for v in c["vents"]] == ["FIRE", "OPEN", "OPEN"]
    assert c["vents"][1] == {"surface": "OPEN", "plane": "x=5", "y_m": [1.5, 2.4], "z_m": [0.0, 2.1], "size_y_m": 0.9, "size_z_m": 2.1, "area_m2": 1.89}
    assert c["devices"][0]["xyz_m"] == [2.25, 1.75, 2.95] and "not_evaluated" not in c
    odd = R.contents(R.scan("&SURF ID='F', HRRPUA=9 /\n&VENT MB='XMIN', SURF_ID='OPEN' /\n&OBST XB=0,1,0,1,0,1, SURF_IDS='F','A','A' /"))
    bad = R.contents(R.scan("&MESH XB=0,3,0,3,0,2 /\n&VENT XB=2,3,2,3,0,2, SURF_ID='OPEN' /\n&VENT XB=2.5,3.5,1,2,0,0, SURF_ID='F' /"))
    assert "2,3,2,3,0,2" in bad["not_flat"][0] and "2.5,3.5" in bad["outside_mesh"][0]
    assert odd["not_evaluated"] == ["VENT OPEN XMIN"] and odd["total_fire_kW"] == 9


def test_messages_keep_context_and_cuts_are_marked():
    text = "\n".join(f"line {i}" for i in range(50)) + "\nERROR(101): bad\nafter"
    assert R.messages(text) == ["line 48", "line 49", "ERROR(101): bad", "after"]
    res, notes = {"last_output_lines": ["x" * 150] * 20, "messages": ["y" * 150] * 20}, []
    R.fit(res, 1500, notes)
    assert len(json.dumps(res)) <= 1500 and len(notes) == 2 and all("[truncated]" in n for n in notes)


# ── processes, with a stand-in for FDS ──

CHILD = "import subprocess,sys,time; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); print(p.pid, flush=True); time.sleep({})"


def gone(pid, seconds=2.0):
    """Windows may list an id for some milliseconds after its process has ended."""
    end = time.monotonic() + seconds
    while psutil.pid_exists(pid) and time.monotonic() < end:
        time.sleep(0.01)
    return not psutil.pid_exists(pid)


def fake(runner, tmp_path, code, timeout):
    runner.cfg = runner.cfg.model_copy(update={"fds_command": [sys.executable, "-c", code], "check_timeout_s": timeout})
    runner._env = dict(os.environ)
    folder = tmp_path / "run"
    folder.mkdir()
    return folder


def test_a_child_whose_parent_has_gone_is_still_killed(runner, tmp_path):
    middle = "import subprocess,sys; print(subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']).pid, flush=True)"
    folder = fake(runner, tmp_path, f"import subprocess,sys,time; subprocess.run([sys.executable,'-c',{middle!r}]); time.sleep(60)", 2)
    assert runner._launch(folder, "x", grace=0)[2]
    assert gone(int((folder / "console.txt").read_text().split()[0]))


@pytest.mark.parametrize("parent_sleeps,timed_out", [(60, True), (1, False)])
def test_whole_process_tree_is_killed_and_nothing_else(runner, tmp_path, parent_sleeps, timed_out):
    import subprocess
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        folder = fake(runner, tmp_path, CHILD.format(parent_sleeps), 2)
        _, seconds, was = runner._launch(folder, "x", grace=0.2)
        assert was is timed_out and seconds < 8 and (folder / "x.stop").exists() is timed_out
        assert gone(int((folder / "console.txt").read_text().split()[0]))
        assert other.poll() is None
    finally:
        other.kill()


def test_stop_file_ends_a_run_without_killing(runner, tmp_path):
    folder = fake(runner, tmp_path, "import os,time\nwhile not os.path.exists('x.stop'): time.sleep(.05)\nprint('clean end')", 1)
    code, _, timed_out = runner._launch(folder, "x", grace=5)
    assert timed_out and code == 0 and "clean end" in (folder / "console.txt").read_text()


# ── the real FDS ──

@needs_fds
def test_valid_input_passes(runner):
    r = check(runner, GOOD.replace("T_END=100.", "T_BEGIN=-5., T_END=100."))
    assert r["result"]["passed"] and r["fds_version"].startswith("FDS-") and r["result"]["messages"] == []
    assert any("only that FDS accepts" in w for w in r["warnings"])


@needs_fds
def test_broken_input_returns_its_error(runner):
    r = check(runner, GOOD + "&SURF ID='F', HRRPUAX=100. /\n")
    assert r["ok"] and r["result"]["passed"] is False and r["result"]["return_code"] == 0
    assert any("ERROR(101)" in m and "line number 5" in m for m in r["result"]["messages"])


@needs_fds
def test_parallel_input_without_time_is_checked_in_one_process(runner):
    mesh = "&MESH IJK=5,5,5, XB={0},{1},0,1,0,1, MPI_PROCESS={0} /\n"
    r = check(runner, "&HEAD CHID='../out' /\n" + mesh.format(0, 1) + mesh.format(1, 2) + "&TAIL /\n")
    assert r["result"]["passed"] and any("MPI_PROCESS" in w for w in r["warnings"])
    assert {p.name for p in runner.cfg.scratch_dir.iterdir()} == {"case.fds", "checks"}


def running_in(folder):
    """Names of the FDS and MPI processes whose working directory is `folder`."""
    found = []
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower().startswith(("fds", "mpiexec", "hydra")):
            try:
                if os.path.samefile(p.cwd(), folder):
                    found.append(p.info["name"].lower())
            except (psutil.Error, OSError):
                pass
    return sorted(found)


@needs_fds
@pytest.mark.parametrize("grace", [0.0, 0.0, 0.0, 10.0])
def test_a_long_fds_run_is_stopped_with_its_tree(runner, grace):
    folder = runner.cfg.scratch_dir / "long"
    folder.mkdir(parents=True)
    (folder / "x.fds").write_text(GOOD.replace("T_END=100.", "T_END=1.E5"))
    runner.cfg = runner.cfg.model_copy(update={"check_timeout_s": 4})
    during = []
    watch = threading.Timer(2.5, lambda: during.extend(running_in(folder)))
    watch.start()
    _, _, timed_out = runner._launch(folder, "x", grace=grace)
    watch.join()
    time.sleep(0.3)
    if os.name == "nt":
        assert during == ["fds.exe", "hydra_pmi_proxy.exe", "mpiexec.exe"]
    assert any(n.startswith("fds") for n in during)
    assert timed_out and "Time Step" in (folder / "console.txt").read_text() and running_in(folder) == []
