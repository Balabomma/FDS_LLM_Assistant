"""Settings from config.toml. `python -m fds_agent.config` checks them; with --create it writes the file for this computer first."""

from __future__ import annotations

import os
import re
import sys
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ROOT = Path(__file__).resolve().parent.parent
OLLAMA_HOST = "http://127.0.0.1:11434"   # the only network address the agent may use


class Config(BaseModel):
    """All settings are required, so a missing or misspelt key fails at start-up."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fds_command: list[str] = Field(min_length=1)
    fdsinit_path: Path | None = None      # fdsinit.bat on Windows, FDS6VARS.sh on Linux and macOS; none if FDS runs without it
    fds_doc_version: str
    fds_source_dir: Path
    fds_pdf_dir: Path
    lecture_dir: Path | None = None       # clone of FireDynamics/LectureFireSimulation, optional
    lecture_fds_version: str = "n/a"
    lab_data_dir: Path | None = None      # TGA and cone calorimeter files, optional
    case_dirs: list[Path] = []            # your own FDS cases, to open in the editor; optional
    own_material: list[Path] = []         # your slides, papers, transcripts and FDS files for the search index; optional
    fds_versions_dir: Path | None = None  # User's Guides of other releases: <tag>/FDS_User_Guide.tex; optional
    scratch_dir: Path
    plots_dir: Path
    index_dir: Path
    log_dir: Path
    chat_model: str
    fallback_model: str
    compute: Literal["auto", "gpu", "cpu", "none"] = "auto"    # auto: the model and sizes that fit this computer, see hardware.py
    # the model first works a request out in notes, then answers with them. auto: only where it measured better
    reasoning: Literal["auto", "always", "never"] = "auto"
    attempts: int = Field(3, ge=1, le=5)  # fresh drafts of an input file that FDS still refuses after max_fix_iterations

    @field_validator("reasoning", mode="before")
    @classmethod
    def _yes_or_no(cls, v):
        """true and false, as an earlier version wrote them."""
        return {True: "always", False: "never"}.get(v, v) if isinstance(v, bool) else v
    prefer: Literal["quality", "speed"] = "quality"     # on a small computer: the same model, slower; or a small model, quicker and weaker
    light_model: str | None = None        # the model for a small GPU or the CPU alone; the fallback model if not set
    light_num_ctx: int = Field(default=16384, gt=4096)
    vision_model: str | None = None       # reads the room names on scanned floor plans; none are read if not set
    embed_model: str
    num_ctx: int = Field(gt=0)
    temperature: float = Field(ge=0, le=2)
    keep_alive: str
    max_tool_steps: int = Field(gt=0)
    max_fix_iterations: int = Field(gt=0)
    check_timeout_s: float = Field(gt=0)
    max_cells_check: int = Field(gt=0)
    tool_output_max_bytes: int = Field(gt=0)
    top_k: int = Field(gt=0)


def load_config(path: str | Path = ROOT / "config.toml") -> Config:
    """Read and validate a TOML file; relative folders are taken from the file's folder."""
    path = Path(path).resolve()
    if not path.is_file() and path == (ROOT / "config.toml").resolve() and (ROOT / "config.example.toml").is_file():
        create(path)                    # first use after a clone: the example, with the FDS found on this computer
    if not path.is_file():
        raise FileNotFoundError(f"{path} not found: copy config.example.toml to config.toml")
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    for key in ("scratch_dir", "plots_dir", "index_dir", "log_dir", "lecture_dir", "lab_data_dir", "fds_versions_dir"):
        if key in data:
            # a file written on Windows may have backslashes in its relative folders
            name = data[key] if os.name == "nt" else data[key].replace("\\", "/")
            data[key] = (path.parent / Path(name).expanduser()).resolve()
    for key in ("fdsinit_path", "fds_source_dir", "fds_pdf_dir"):
        if key in data:
            data[key] = Path(data[key]).expanduser()
    for key in ("case_dirs", "own_material"):
        if isinstance(data.get(key), list):
            data[key] = [Path(d).expanduser() for d in data[key]]
    if isinstance(data.get("fds_command"), list):
        data["fds_command"] = [os.path.expanduser(a) for a in data["fds_command"]]
    return Config(**data)


def create(to: Path = ROOT / "config.toml") -> str:
    """Write config.toml from the example, with the FDS found on this computer. An existing file is left alone."""
    from .system import find_fds
    if to.exists():
        return f"{to} exists and was not changed"
    text, fds = (ROOT / "config.example.toml").read_text(encoding="utf-8"), find_fds()
    lines = {"fds_source_dir": f"fds_source_dir = '{Path.home() / 'fds-source'}'"}
    if fds:
        setup = fds["fdsinit_path"]
        lines["fds_command"] = "fds_command = [" + ", ".join(f"'{a}'" for a in fds["fds_command"]) + "]"
        lines["fdsinit_path"] = f"fdsinit_path = '{setup}'" if setup else "# fdsinit_path: FDS runs here without a set-up script"
        lines["fds_pdf_dir"] = f"fds_pdf_dir = '{(setup or Path(fds['fds_command'][-1])).parent.parent / 'Documentation' / 'Guides_and_Release_Notes'}'  # page numbers only"
    for key, line in lines.items():
        text, n = re.subn(rf"^{key} = .*$", lambda _: line, text, flags=re.M)
        assert n == 1, key
    to.write_text(text, encoding="utf-8")
    return f"{to} written" + ("" if fds else ". FDS was not found: set fds_command and fdsinit_path in it")


def main() -> int:
    """Import every pinned package, compare versions, and check the configured paths."""
    import importlib
    import platform
    import shutil
    from .system import environment
    from importlib.metadata import version

    modules = {
        "llama-index-core": "llama_index.core",
        "llama-index-embeddings-ollama": "llama_index.embeddings.ollama",
        "llama-index-vector-stores-chroma": "llama_index.vector_stores.chroma",
        "rank-bm25": "rank_bm25",
    }
    failed = False
    for line in (ROOT / "requirements-agent.txt").read_text(encoding="ascii").splitlines():
        if "==" not in line or line.startswith("#"):
            continue
        if "platform_machine" in line and sys.platform == "darwin" and platform.machine() == "x86_64":
            continue                                # not available for this computer, and not needed
        name, pin = line.split(";")[0].strip().split("==")
        try:
            importlib.import_module(modules.get(name, name))
            ok, found = version(name) == pin, version(name)
        except Exception as e:
            ok, found = False, f"{type(e).__name__}: {e}"
        failed |= not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name}=={pin}" + ("" if ok else f" (found {found})"))
    cfg = load_config()
    if cfg.fdsinit_path:
        failed |= not cfg.fdsinit_path.is_file()
        print(f"{'ok  ' if cfg.fdsinit_path.is_file() else 'FAIL'} {cfg.fdsinit_path}")
    try:
        env = environment(cfg.fdsinit_path)
    except Exception as e:
        env, failed = {}, True
        print(f"FAIL {e}")
    for name in dict.fromkeys((cfg.fds_command[0], cfg.fds_command[-1])):
        found = shutil.which(name, path=env.get("PATH", ""))
        failed |= not found
        print(f"{'ok  ' if found else 'FAIL'} {name}")
    if missing := sources_missing(cfg):
        failed = True
        print(f"FAIL {missing}")
    else:
        print(f"ok   {cfg.fds_source_dir} (manuals and example inputs for the search index)")
    try:
        import ollama
        from . import hardware
        print(f"ok   {hardware.describe(hardware.plan(cfg, ollama.Client(OLLAMA_HOST, trust_env=False, timeout=30)))}")
    except Exception as e:
        print(f"note the model plan could not be worked out ({type(e).__name__}): is Ollama running?")
    if not cfg.fds_pdf_dir.is_dir():
        print(f"note {cfg.fds_pdf_dir} not found: answers will name the section of a guide without its PDF page")
    if cfg.lecture_dir and not (cfg.lecture_dir / "book").is_dir():
        print(f"note {cfg.lecture_dir} not found: the index is built without the lecture, which is optional")
    return int(failed)


def sources_missing(cfg: Config) -> str:
    """What to do if the FDS manuals that the search index is built from are not where the settings say; '' if they are."""
    guide = cfg.fds_source_dir / "Manuals" / "FDS_User_Guide" / "FDS_User_Guide.tex"
    if guide.is_file():
        return ""
    return (f"{guide} not found. The search index is built from the FDS repository. Fetch it with\n"
            f"       git clone --depth 1 --branch FDS-{cfg.fds_doc_version} https://github.com/firemodels/fds.git \"{cfg.fds_source_dir}\"\n"
            "     or set fds_source_dir in config.toml to a copy that you have")


if __name__ == "__main__":
    if "--create" in sys.argv[1:]:
        print(create())
    raise SystemExit(main())
