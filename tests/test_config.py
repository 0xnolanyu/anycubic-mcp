import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "src"))

from anycubic_mcp import config  # noqa: E402

TOML = """
[cloud]
session_token_file = "session_token.txt"

[queue]
file = "queue.json"
"""


def _write(tmp_path, text):
    p = tmp_path / "config.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_relative_paths_resolve_against_the_config_dir(tmp_path, monkeypatch):
    """Regression: token_file and queue_file came back as "" for every config."""
    monkeypatch.delenv("ANYCUBIC_TOKEN", raising=False)
    cfg = config.load(_write(tmp_path, TOML))
    assert cfg["token_file"] == str(tmp_path / "session_token.txt")
    assert cfg["queue_file"] == str(tmp_path / "queue.json")


def test_token_is_read_from_the_session_token_file(tmp_path, monkeypatch):
    monkeypatch.delenv("ANYCUBIC_TOKEN", raising=False)
    (tmp_path / "session_token.txt").write_text("  a.b.c \n", encoding="utf-8")
    assert config.load(_write(tmp_path, TOML))["token"] == "a.b.c"


def test_env_token_wins_over_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("ANYCUBIC_TOKEN", "from-env")
    (tmp_path / "session_token.txt").write_text("from-file", encoding="utf-8")
    assert config.load(_write(tmp_path, TOML))["token"] == "from-env"


def test_absolute_token_file_is_kept_as_is(tmp_path, monkeypatch):
    """Regression: a Windows path written as a basic TOML string broke tomllib."""
    monkeypatch.delenv("ANYCUBIC_TOKEN", raising=False)
    other = tmp_path / "elsewhere" / "tok.txt"
    other.parent.mkdir()
    other.write_text("xyz", encoding="utf-8")
    cfg = config.load(_write(tmp_path, f"[cloud]\nsession_token_file = '{other.as_posix()}'\n"))
    assert cfg["token_file"] == str(other) and cfg["token"] == "xyz"


def test_token_in_config_is_used_when_no_file(tmp_path, monkeypatch):
    monkeypatch.delenv("ANYCUBIC_TOKEN", raising=False)
    cfg = config.load(_write(tmp_path, '[cloud]\nsession_token = "inline"\n'))
    assert cfg["token"] == "inline"


def test_vision_and_camera_keys_have_defaults(tmp_path, monkeypatch):
    monkeypatch.delenv("ANYCUBIC_TOKEN", raising=False)
    monkeypatch.delenv("VISION_BASE_URL", raising=False)
    cfg = config.load(_write(tmp_path, TOML))
    assert cfg["vision_base_url"] == "" and cfg["vision_models"] == []
    assert cfg["camera_enabled"] is True
    assert cfg["camera_dir"] == str(tmp_path / "camera")
    assert cfg["kx_cam_exe"] == str(tmp_path / "kx_cam.exe")
    assert cfg["printer_id"] == 0


def test_printer_id_env_overrides_config(tmp_path, monkeypatch):
    monkeypatch.setenv("ANYCUBIC_PRINTER_ID", "7")
    cfg = config.load(_write(tmp_path, "[printer]\nid = 3\n"))
    assert cfg["printer_id"] == 7
    monkeypatch.delenv("ANYCUBIC_PRINTER_ID")
    assert config.load(tmp_path / "config.toml")["printer_id"] == 3


def test_defaults_when_no_config_exists(tmp_path, monkeypatch):
    """With no config file everything falls back to the default directory.

    The default directory is patched to a temp one: the test must never read a
    real ~/.anycubic-mcp/session_token.txt, and must never print one on failure.
    """
    home = tmp_path / "home"
    monkeypatch.setattr(config, "DEFAULT_DIR", home)
    monkeypatch.setattr(config, "DEFAULT_CONFIG", home / "config.toml")
    monkeypatch.delenv("ANYCUBIC_TOKEN", raising=False)
    cfg = config.load(tmp_path / "missing.toml")
    assert cfg["token"] == ""
    assert cfg["token_file"] == str(home / "session_token.txt")
    assert cfg["queue_file"] == str(home / "queue.json")


def test_write_example_round_trips(tmp_path, monkeypatch):
    monkeypatch.delenv("ANYCUBIC_TOKEN", raising=False)
    p = tmp_path / "config.toml"
    config.write_example(p)
    cfg = config.load(p)
    assert cfg["camera_enabled"] is True
    assert "base_url" in p.read_text(encoding="utf-8")
