import shutil

import pytest
from pydantic import ValidationError

from fds_agent.config import ROOT, load_config

EXAMPLE = ROOT / "config.example.toml"


def test_example_loads_and_folders_follow_the_file(tmp_path):
    f = tmp_path / "config.toml"
    shutil.copy(EXAMPLE, f)
    cfg = load_config(f)
    assert cfg.num_ctx == 32768
    assert cfg.scratch_dir == (tmp_path / "agent_data" / "scratch").resolve()


@pytest.mark.parametrize("old,new", [("top_k = 5", ""), ("top_k = 5", "top_k = 5\ntypo = 1"), ("top_k = 5", "top_k = 0")])
def test_missing_unknown_or_invalid_key_is_rejected(tmp_path, old, new):
    f = tmp_path / "config.toml"
    f.write_text(EXAMPLE.read_text().replace(old, new))
    with pytest.raises(ValidationError):
        load_config(f)


def test_missing_file_says_what_to_do(tmp_path):
    with pytest.raises(FileNotFoundError, match="config.example.toml"):
        load_config(tmp_path / "config.toml")


def test_a_fresh_clone_gets_its_settings_on_first_use(tmp_path, monkeypatch):
    from fds_agent import config
    (tmp_path / "config.example.toml").write_text((config.ROOT / "config.example.toml").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(config, "ROOT", tmp_path)
    cfg = config.load_config(tmp_path / "config.toml")
    assert (tmp_path / "config.toml").is_file() and cfg.scratch_dir == (tmp_path / "agent_data" / "scratch").resolve()
    with pytest.raises(FileNotFoundError):
        config.load_config(tmp_path / "other.toml")


def test_missing_fds_sources_name_the_command_to_fetch_them(tmp_path):
    from fds_agent.config import load_config, sources_missing
    cfg = load_config().model_copy(update={"fds_source_dir": tmp_path})
    said = sources_missing(cfg)
    assert "git clone" in said and str(tmp_path) in said and f"FDS-{cfg.fds_doc_version}" in said
    guide = tmp_path / "Manuals" / "FDS_User_Guide" / "FDS_User_Guide.tex"
    guide.parent.mkdir(parents=True)
    guide.write_text("x", encoding="utf-8")
    assert sources_missing(cfg) == ""
