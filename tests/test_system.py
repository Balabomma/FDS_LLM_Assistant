"""What differs between Windows, Linux and macOS."""

import os
import shutil
import sys

import pytest

from fds_agent import config, system
from fds_agent.config import ROOT, load_config
from fds_agent.tools import ToolError

posix = pytest.mark.skipif(system.WINDOWS, reason="Linux and macOS only")
SETUP = "export I_MPI_ROOT=/opt/mpi\nexport PATH=/opt/mpi/bin:$PATH\nexport ODD='two\nlines = x'\necho noise\n"


@pytest.mark.parametrize("text, found", [
    (r"debug C:\runs\a.fds, please", [r"C:\runs\a.fds"]), ('open "C:\\my runs\\a.smv"', [r"C:\my runs\a.smv"]), ("check C:/runs/a.", ["C:/runs/a"]),
    ("debug /home/me/runs/a.fds.", ["/home/me/runs/a.fds"]), ("open '/data/my runs/a.smv' now", ["/data/my runs/a.smv"]),
    ("compare /data/a and /data/b", ["/data/a", "/data/b"]),
    ("5 m/s, 400 kW/m2/s and and/or", []), ("a fire of 20 kW /m2", []), ("read /s", []), ("https://a.b/c/d", []), ("&TIME T_END=1. /", [])])
def test_paths_in_a_message(text, found):
    assert system.paths(text) == found


def test_the_home_folder():
    assert system.paths("debug ~/runs/a.fds") == [os.path.expanduser("~/runs/a.fds")]


def test_programs_are_looked_for_in_the_folders_then_on_the_path(tmp_path):
    name = "tool.exe" if system.WINDOWS else "tool"
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        shutil.copy(sys.executable, tmp_path / d / name)
    env = {"PATH": str(tmp_path / "b")}
    assert system.program("tool", [tmp_path / "a"], env) == tmp_path / "a" / name
    assert os.path.samefile(system.program("tool", [tmp_path / "none"], env), tmp_path / "b" / name)
    with pytest.raises(ToolError, match="not installed"):
        system.program("tool", [], {"PATH": ""})


def test_no_script_means_this_environment(tmp_path):
    assert system.environment(None) == dict(os.environ)
    with pytest.raises(ToolError, match="fdsinit_path"):
        system.environment(tmp_path / "none")


@posix
def test_the_setup_script_is_read(tmp_path):
    (tmp_path / "FDS6VARS.sh").write_text(SETUP)
    env = system.environment(tmp_path / "FDS6VARS.sh")
    assert env["I_MPI_ROOT"] == "/opt/mpi" and env["PATH"].startswith("/opt/mpi/bin:") and env["ODD"] == "two\nlines = x"


@posix
def test_an_installation_is_found(tmp_path, monkeypatch):
    home = tmp_path / "me"
    (home / "FDS" / "FDS6" / "bin" / "mpi").mkdir(parents=True)
    for p in ("fds", "mpi/mpiexec"):
        (home / "FDS" / "FDS6" / "bin" / p).write_text("#!/bin/sh\n")
        (home / "FDS" / "FDS6" / "bin" / p).chmod(0o755)
    (home / "FDS" / "FDS6" / "bin" / "FDS6VARS.sh").write_text(f"export PATH='{home}/FDS/FDS6/bin/mpi':$PATH\n")
    monkeypatch.setenv("HOME", str(home))
    b = home / "FDS" / "FDS6" / "bin"
    assert system.find_fds() == {"fds_command": [str(b / "mpi" / "mpiexec"), "-n", "1", str(b / "fds")], "fdsinit_path": b / "FDS6VARS.sh"}


@pytest.mark.parametrize("found", [{}, {"fds_command": ["/x/mpiexec", "-n", "1", "/x/FDS6/bin/fds"], "fdsinit_path": config.Path("/x/FDS6/bin/FDS6VARS.sh")},
                                   {"fds_command": ["fds"], "fdsinit_path": None}])
def test_a_settings_file_is_made_once(tmp_path, monkeypatch, found):
    monkeypatch.setattr(system, "find_fds", lambda: found)
    f = tmp_path / "config.toml"
    assert "written" in config.create(f)
    cfg = load_config(f)
    if found:
        assert cfg.fds_command == found["fds_command"] and cfg.fdsinit_path == found["fdsinit_path"]
    before = f.read_bytes()
    assert "not changed" in config.create(f) and f.read_bytes() == before


def test_folders_written_with_backslashes(tmp_path):
    f = tmp_path / "config.toml"
    f.write_text((ROOT / "config.example.toml").read_text(encoding="utf-8").replace("'agent_data/scratch'", r"'agent_data\scratch'"), encoding="utf-8")
    assert load_config(f).scratch_dir == (tmp_path / "agent_data" / "scratch").resolve()
