"""What differs between Windows, Linux and macOS: the environment of FDS, where programs are, and ending a program with all it started."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import psutil

from .tools import ToolError

WINDOWS = os.name == "nt"
# A path in a message: quoted, or up to the next space. C:\x and C:/x on Windows; /home/x and ~/x elsewhere
_ROOTED = r"(?:[A-Za-z]:[\\/]|~?/(?=[\w.-]))"
_PATHS = re.compile(rf"\"({_ROOTED}[^\"\n]+)\"|'({_ROOTED}[^'\n]+)'|((?<!\w)[A-Za-z]:[\\/][^\s\"'<>|?*,;]+)|((?<!\S)~?/(?:[\w.+@-]+/)*[\w.+@-]*[\w+@-]/?)")


def paths(text: str) -> list[str]:
    """The absolute paths in a message, with ~ replaced by the home folder."""
    found = [next(g for g in m if g).rstrip(".,;?!") for m in _PATHS.findall(text)]
    # one level such as "/s" is usually a unit, so a bare word after a slash counts only if it exists
    return [os.path.expanduser(p) for p in found if not re.fullmatch(r"/[^/]*", p) or os.path.exists(p)]


# ── programs ──

def _search(name: str, env: dict[str, str]) -> str | None:
    return shutil.which(name, path=env.get("PATH", ""))


def program(name: str, folders: list[Path], env: dict[str, str]) -> Path:
    """An installed program: in one of `folders`, or on the PATH of `env`."""
    for d in folders:
        p = d / (f"{name}.exe" if WINDOWS else name)
        if p.is_file():
            return p
    if found := _search(name, env):
        return Path(found)
    raise ToolError(f"{name} is not installed with FDS or Smokeview")


def environment(setup: Path | None) -> dict[str, str]:
    """This process's environment after the set-up script of FDS: fdsinit.bat on Windows, FDS6VARS.sh on Linux and macOS.

    Without a script, FDS must work in the environment that the assistant was started in.
    """
    if setup is None:
        return dict(os.environ)
    if not setup.is_file():
        raise ToolError(f"{setup} not found: correct fdsinit_path in config.toml")
    if WINDOWS:
        r = subprocess.run(f'cmd /d /c ""{setup}" >nul && set"', capture_output=True, text=True, errors="replace", timeout=30, stdin=subprocess.DEVNULL)
        env = dict(ln.split("=", 1) for ln in r.stdout.splitlines() if "=" in ln[1:])
        if "I_MPI_ROOT" not in env:
            raise ToolError(f"{setup} did not set up the FDS environment")
        return env
    # Python prints the result, not `env`: macOS removes DYLD_* from what its own programs inherit
    show = "import json, os; print('\\n<<env>>' + json.dumps(dict(os.environ)))"
    r = subprocess.run([shutil.which("bash") or "/bin/sh", "-c", '. "$1" >/dev/null 2>&1; exec "$2" -c "$3"', "sh", str(setup), sys.executable, show],
                       capture_output=True, text=True, errors="replace", timeout=30, stdin=subprocess.DEVNULL)
    try:
        return json.loads(r.stdout.split("<<env>>", 1)[1])
    except (IndexError, ValueError):
        raise ToolError(f"{setup} did not set up the FDS environment") from None


def find_fds() -> dict:
    """`fds_command` and `fdsinit_path` for the FDS installed here; empty if there is none."""
    home = Path.home()
    if WINDOWS:
        fds6 = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "firemodels" / "FDS6"
        fds, mpi, setup = fds6 / "bin" / "fds.exe", fds6 / "bin" / "mpi" / "mpiexec.exe", fds6 / "bin" / "fdsinit.bat"
        return {"fds_command": [str(mpi), "-localonly", "-n", "1", str(fds)], "fdsinit_path": setup} if all(p.is_file() for p in (fds, mpi, setup)) else {}
    roots = [home / "FDS" / "FDS6", home / "FDS6", Path("/Applications/FDS/FDS6"), Path("/opt/FDS/FDS6"), Path("/usr/local/FDS/FDS6")]
    setup = next((p for r in roots if (p := r / "bin" / "FDS6VARS.sh").is_file()), None)
    env = environment(setup)
    fds = str(setup.parent / "fds") if setup and (setup.parent / "fds").is_file() else _search("fds", env)
    if not fds:
        return {}
    mpi = _search("mpiexec", env) or _search("mpirun", env)
    return {"fds_command": [mpi, "-n", "1", fds] if mpi else [fds], "fdsinit_path": setup}


# ── processes ──

def apart(detached: bool = True) -> dict:
    """Arguments for Popen that let a program outlive this one and its console."""
    if not WINDOWS:
        return {"start_new_session": True}
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | (subprocess.DETACHED_PROCESS if detached else 0)}


def hidden() -> dict:
    """Arguments for Popen that open no console window."""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}


class PosixJob:
    """Starts a program and ends it together with everything it started, on Linux and macOS.

    MPI launchers put FDS into sessions of their own and may exit before it, so neither the process group nor
    parent ids are enough: every process that inherits the marker in the environment belongs to the job.
    """

    MARK = "FDS_AGENT_JOB"

    def __init__(self):
        self.id, self.root = uuid.uuid4().hex, None

    def start(self, args: list[str], env: dict[str, str] | None = None, **popen) -> subprocess.Popen:
        self.root = subprocess.Popen(args, env=(dict(os.environ) if env is None else env) | {self.MARK: self.id}, start_new_session=True, **popen)
        return self.root

    def _members(self) -> list[psutil.Process]:
        if self.root is None:
            return []
        try:
            below = {p.pid for p in psutil.Process(self.root.pid).children(recursive=True)} | {self.root.pid}
        except psutil.Error:
            below = set()
        out = []
        for p in psutil.process_iter():
            try:
                if p.pid != os.getpid() and (p.pid in below or p.environ().get(self.MARK) == self.id) and p.status() != psutil.STATUS_ZOMBIE:
                    out.append(p)
            except (psutil.Error, OSError):          # it has ended, or belongs to someone else
                continue
        return out

    def active(self) -> int:
        return len(self._members())

    def kill(self, timeout: float = 10.0) -> None:
        """End everything in the job and wait until it is gone."""
        end = time.monotonic() + timeout
        while found := self._members():
            for p in found:
                try:
                    p.kill()
                except psutil.Error:
                    pass
            if self.root is not None:
                self.root.poll()                     # collects the ended launcher
            if time.monotonic() > end:
                raise ToolError("some FDS processes could not be stopped")
            time.sleep(0.05)

    def __enter__(self) -> "PosixJob":
        return self

    def __exit__(self, *exc) -> None:
        self.kill()


if WINDOWS:
    from .windows_job import WindowsJob as Job
else:
    Job = PosixJob
