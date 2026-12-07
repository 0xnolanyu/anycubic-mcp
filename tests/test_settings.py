"""Setup from a conversation: setup_status says what to ask, setup_save stores it.

The user never edits the config file, and the token never appears in it.
"""
import json
import os
import pathlib
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "src"))

from anycubic_mcp import config, server, settings  # noqa: E402

TOK = "eyJ" + "a" * 200 + ".sig"        # shaped like a session token; never sent anywhere
PRINTERS = [{"id": 7, "name": "Kobra X"}]
CONFIG = "config.toml"
TOKEN_FILE = "session_token.txt"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr(config, "DEFAULT_DIR", h)              # no file yet -> defaults live here
    monkeypatch.setenv("ANYCUBIC_MCP_CONFIG", str(h / CONFIG))
    for var in ("ANYCUBIC_TOKEN", "ANYCUBIC_PRINTER_ID", "VISION_BASE_URL", "VISION_MODELS",
                "VISION_API_KEY", "ANYCUBIC_MCP_HOME", "ANYCUBIC_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    return h


def _cloud(monkeypatch, valid=True, printers=PRINTERS):
    calls = {"validate": []}

    def validate(tok, **kw):
        calls["validate"].append(tok)
        return valid, ("valid" if valid else "expired")

    monkeypatch.setattr(server.token_scan, "validate", validate)
    monkeypatch.setattr(server.token_scan, "list_printers", lambda tok, **kw: list(printers))
    return calls


def _toml(h):
    return (h / CONFIG).read_text(encoding="utf-8")


# ---------------------------------------------------------------- settings.status
def test_status_lists_what_to_ask_for(home):
    st = settings.status(config.load())
    assert st["ok"] is False
    assert st["missing"] == ["token", "printer_id"]
    assert set(st["ask"]) == {"token", "printer_id"}
    assert "setup_save" in st["ask"]["token"] and "list_printers" in st["ask"]["printer_id"]
    assert "config file" in st["ask"]["token"]        # tells the agent not to send the user there
    assert st["required"]["token"]["masked"] is None
    assert st["config_path"] == str(home / CONFIG) and st["config_exists"] is False


def test_status_masks_the_token():
    st = settings.status({"token": TOK, "token_file": "t.txt", "printer_id": 7}, token_state="valid",
                         printers=PRINTERS)
    assert st["ok"] is True and st["missing"] == []
    assert st["required"]["token"]["masked"] == TOK[:8] + "…"
    assert TOK not in json.dumps(st)


def test_status_asks_again_for_an_expired_token_and_an_unknown_printer():
    st = settings.status({"token": TOK, "token_file": "t.txt", "printer_id": 99}, token_state="invalid",
                         printers=PRINTERS)
    assert st["missing"] == ["token", "printer_id"]
    assert st["required"]["printer_id"]["known_to_cloud"] is False


# ---------------------------------------------------------------- settings.save
def test_save_creates_the_file_and_load_reads_it_back(home, tmp_path):
    exe = str(tmp_path / "tools" / "kx_cam.exe")           # absolute on every platform
    path = str(home / CONFIG)
    res = settings.save(path, {
        "printer_id": "7", "vision_base_url": "http://127.0.0.1:4000/v1/",
        "vision_models": "glm-5.3-flash, other-model", "vision_api_key": "k3y",
        "camera_enabled": "false", "kx_cam_exe": exe, "camera_timeout_s": "30"})
    assert res["saved"] == sorted(["printer_id", "vision_base_url", "vision_models", "vision_api_key",
                                   "camera_enabled", "kx_cam_exe", "camera_timeout_s"])
    cfg = config.load()
    assert cfg["printer_id"] == 7
    assert cfg["vision_base_url"] == "http://127.0.0.1:4000/v1"
    assert cfg["vision_models"] == ["glm-5.3-flash", "other-model"]
    assert cfg["vision_api_key"] == "k3y"
    assert cfg["camera_enabled"] is False and cfg["camera_timeout_s"] == 30
    assert os.path.normcase(os.path.normpath(cfg["kx_cam_exe"])) == os.path.normcase(os.path.normpath(exe))


def test_save_keeps_unrelated_keys_and_leaves_the_file_alone_on_a_bad_value(home):
    path = home / CONFIG
    path.write_text('[cloud]\nsession_token_file = "mine.txt"\n\n[queue]\nfile = "q.json"\n\n'
                    '[extra]\nnote = "keep me"\n', encoding="utf-8")
    settings.save(path, {"printer_id": 7})
    import tomllib
    back = tomllib.loads(_toml(home))
    assert back == {"cloud": {"session_token_file": "mine.txt"}, "queue": {"file": "q.json"},
                    "extra": {"note": "keep me"}, "printer": {"id": 7}}
    text = _toml(home)
    for bad in ({"printer_id": 0}, {"vision_base_url": "ftp://x"}, {"no_such_field": 1}, {"vision_models": " "}):
        with pytest.raises(ValueError):
            settings.save(path, bad)
    assert _toml(home) == text                          # nothing was written
    assert not (home / (CONFIG + ".tmp")).exists()


def test_dump_keeps_backslashes_and_quotes():
    data = {"camera": {"kx_cam_exe": r"C:\tools\kx_cam.exe", "dir": r"C:\cam dir"},
            "vision": {"models": ["a", "b'c"], "base_url": ""}}
    import tomllib
    assert tomllib.loads(settings.dump(data)) == data


# ---------------------------------------------------------------- the tools
def test_setup_status_asks_for_the_printer_when_the_id_is_unknown(home, monkeypatch):
    calls = _cloud(monkeypatch)
    settings.save(str(home / CONFIG), {"printer_id": 99})
    server.token_scan.write_secret(str(home / TOKEN_FILE), TOK)
    st = server.setup_status()
    assert st["missing"] == ["printer_id"]
    assert st["printers"] == PRINTERS and calls["validate"] == [TOK]
    assert TOK not in json.dumps(st)


def test_setup_save_refuses_an_invalid_token_and_writes_nothing(home, monkeypatch):
    _cloud(monkeypatch, valid=False)
    r = server.setup_save(token=TOK)
    assert r["ok"] is False and r["stage"] == "token_invalid"
    assert not (home / TOKEN_FILE).exists()


def test_setup_save_stores_a_valid_token_in_its_own_file_only(home, monkeypatch):
    _cloud(monkeypatch)
    r = server.setup_save(token=TOK, printer_id=7, vision_base_url="http://127.0.0.1:4000/v1",
                          vision_models=["m1"])
    assert r["ok"] is True and r["missing"] == []
    assert r["token"]["saved"] is True and r["token"]["masked"] == TOK[:8] + "…"
    assert sorted(r["saved"]) == ["printer_id", "vision_base_url", "vision_models"]
    assert pathlib.Path(r["token"]["file"]).read_text(encoding="utf-8").strip() == TOK
    toml = _toml(home)
    assert TOK not in toml and "[printer]\nid = 7" in toml
    assert TOK not in json.dumps(r)


def test_setup_save_scan_that_finds_nothing_tells_the_agent_what_to_do(home, monkeypatch):
    monkeypatch.setattr(server.token_scan, "find_token", lambda **kw: None)
    r = server.setup_save(scan_token=True)
    assert r["ok"] is False and r["missing"] == ["token", "printer_id"]
    assert any("anycubic-token --show" in w for w in r["warnings"])
    assert "setup_save" in r["ask"]["token"]


def test_setup_save_scan_reads_the_token_from_the_running_app(home, monkeypatch):
    _cloud(monkeypatch)
    monkeypatch.setattr(server.token_scan, "find_token",
                        lambda **kw: {"token": TOK, "pid": 1, "process": "AnycubicSlicerNext.exe"})
    r = server.setup_save(scan_token=True, printer_id=7)
    assert r["ok"] is True and r["missing"] == []
    assert pathlib.Path(r["token"]["file"]).read_text(encoding="utf-8").strip() == TOK


def test_setup_save_without_any_field_is_an_error(home, monkeypatch):
    _cloud(monkeypatch)
    assert server.setup_save()["stage"] == "nothing_to_save"


def test_scan_token_is_bounded_by_the_progress_callback(monkeypatch):
    def slow(*, progress=None, **kw):
        progress(0, 100)                      # inside the deadline
        time.sleep(0.6)
        progress(50, 100)                     # past it: the callback aborts the scan
        raise AssertionError("the scan went on after the deadline")

    monkeypatch.setattr(server.token_scan, "find_token", slow)
    r = server._scan_token(0.2)
    assert r["stage"] == "token_scan_timeout" and "anycubic-token --show" in r["msg"]


def test_list_printers_needs_a_token(home, monkeypatch):
    _cloud(monkeypatch)
    assert server.list_printers()["stage"] == "token_missing"
    server.token_scan.write_secret(str(home / TOKEN_FILE), TOK)
    assert server.list_printers() == {"ok": True, "printers": PRINTERS, "configured_printer_id": 0}
