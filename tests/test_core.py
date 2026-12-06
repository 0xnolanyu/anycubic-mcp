import base64
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "src"))

from anycubic_mcp.cloud import AnycubicCloud, AuthExpired, CloudError, SALT1, SALT2, sign  # noqa: E402


def test_sign_format():
    s = sign("1700000000000", "00000000-0000-0000-0000-000000000000")
    assert len(s) == 32 and s == s.upper()
    int(s, 16)  # hex


def test_sign_deterministic():
    assert sign("1", "n") == sign("1", "n")
    assert sign("1", "n") != sign("2", "n")


def test_salts_present():
    assert len(SALT1) == 32 and len(SALT2) == 32


def test_cloud_headers_carry_version_and_device():
    """Regression: printersStatus 51000 without Xx-Device-Type: pcf + XX-Version."""
    h = AnycubicCloud("t", version="2.0.0.6")._headers()
    assert h["Xx-Device-Type"] == "pcf"
    assert h["XX-Version"] == "2.0.0.6"
    assert h["Xx-Signature"] and h["Xx-Nonce"] and h["Xx-Timestamp"]      # names as sent by the vendor app
    assert h["XX-Token"] == "t"
    assert int(h["Xx-Timestamp"]) > 10 ** 12  # milliseconds, not seconds


def test_web_device_header_for_camera():
    h = AnycubicCloud("t")._headers(device="web")
    assert h["Xx-Device-Type"] == "web"


def test_slot_mapping_paint_index_follows_tool_number():
    """Regression (2025-11-18): paint_index set to the physical slot swapped colours."""
    m = AnycubicCloud.slot_mapping([2, 0], [[255, 0, 0], [0, 0, 255], [0, 255, 0], [1, 1, 1]])
    assert [x["paint_index"] for x in m] == [0, 1]
    assert [x["ams_index"] for x in m] == [2, 0]
    assert m[0]["ams_color"] == [0, 255, 0] and m[1]["ams_color"] == [255, 0, 0]
    with pytest.raises(ValueError):
        AnycubicCloud.slot_mapping([4], [[0, 0, 0]] * 4)


def test_missing_token_is_auth_expired():
    import requests
    with pytest.raises(AuthExpired):
        AnycubicCloud("").printer_status()
    assert requests  # keep the import meaningful for linters


def test_non_json_response_is_cloud_error(monkeypatch):
    import requests
    r = requests.Response()
    r.status_code = 502
    r._content = b"<html>bad gateway</html>"
    monkeypatch.setattr(requests, "request", lambda *a, **k: r)
    with pytest.raises(CloudError):
        AnycubicCloud("t").printer_status()


def test_code_10001_is_auth_expired(monkeypatch):
    import requests
    r = requests.Response()
    r.status_code = 200
    r._content = b'{"code": 10001, "msg": "login expired"}'
    monkeypatch.setattr(requests, "request", lambda *a, **k: r)
    with pytest.raises(AuthExpired):
        AnycubicCloud("stale").printer_status()


def test_vision_parse_verdict():
    from anycubic_mcp.vision import parse_verdict
    assert parse_verdict("true\nbed is empty")[0] is True
    assert parse_verdict("FALSE\na part is on the bed")[0] is False
    assert parse_verdict("unknown\nbed not visible")[0] is None
    assert parse_verdict("The bed looks empty to me")[0] is None  # no first-line verdict


def test_vision_votes(monkeypatch, tmp_path):
    from anycubic_mcp.vision import VisionChecker
    v = VisionChecker("http://x/v1", ["a", "b"], api_key="")
    assert v.enabled
    assert VisionChecker("http://x/v1", [], api_key="").enabled is False
    jpg = tmp_path / "bed.jpg"
    jpg.write_bytes(b"jpeg")
    monkeypatch.setattr(v, "_ask", lambda m, b: {"a": "true\nok", "b": "true\nempty"}[m])
    r = v.check(str(jpg))
    assert r["bed_clear"] is True and r["verdict"] == "TRUE" and r["fallback"] is False
    monkeypatch.setattr(v, "_ask", lambda m, b: {"a": "true\nok", "b": "false\na part"}[m])
    r = v.check(str(jpg))
    assert r["bed_clear"] is False and r["verdict"] == "FALSE"
    monkeypatch.setattr(v, "_ask", lambda m, b: "unknown\nbed not visible")
    r = v.check(str(jpg))
    assert r["bed_clear"] is None and r["verdict"] == "UNKNOWN"
    def boom(m, b):
        raise RuntimeError("HTTP 400: subscription expired")
    monkeypatch.setattr(v, "_ask", boom)
    r = v.check(str(jpg))
    assert r["bed_clear"] is None and r["verdict"] == "UNVERIFIED" and r["fallback"] is True
