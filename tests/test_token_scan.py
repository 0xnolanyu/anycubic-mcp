"""Pure-logic tests for anycubic_mcp.token_scan: ranking, validation with a
faked cloud, find_token selection, and CLI masking. No real process is
started and no network call is made — every external touch point is
monkeypatched."""
import base64
import json
import pathlib
import sys

import pytest
import requests

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "src"))

from anycubic_mcp import token_scan as ts  # noqa: E402


def _b64(obj: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode().rstrip("=")


def _jwt_of_length(total: int, payload: dict | None = None) -> str:
    """A JWT-looking string of exactly ``total`` characters."""
    head = _b64({"alg": "HS512", "typ": "JWT"})
    pay = _b64(payload if payload is not None else {"user_id": 1, "exp": 1804327002})
    sig_len = total - len(head) - len(pay) - 2
    assert sig_len > 0, "target length too short for a 3-segment JWT"
    return f"{head}.{pay}.{'S' * sig_len}"


TOK_236 = _jwt_of_length(236)
TOK_238 = _jwt_of_length(238)
TOK_210 = _jwt_of_length(210)
TOK_211 = _jwt_of_length(211)
NOISE_1195 = _jwt_of_length(1195, {"iss": "ucl.makeronline.cn", "user_id": 2})
OPAQUE = "a1" * 60  # 120 chars: a plausible non-JWT session token


# -- rank -----------------------------------------------------------------


def test_rank_prefers_the_236_char_jwt():
    ranked = ts.rank([{"token": NOISE_1195, "kind": "jwt", "len": 1195},
                      {"token": TOK_210, "kind": "jwt", "len": 210},
                      {"token": TOK_238, "kind": "jwt", "len": 238},
                      {"token": TOK_236, "kind": "jwt", "len": 236},
                      {"token": OPAQUE, "kind": "run", "len": 120}])
    assert ranked[0]["token"] == TOK_236
    assert [c["token"] for c in ranked] == [TOK_236, TOK_210, TOK_238, NOISE_1195, OPAQUE]


def test_rank_236_beats_1195_and_210_and_238():
    toks = [NOISE_1195, TOK_210, TOK_238, TOK_236]
    ranked = ts.rank([{"token": t, "kind": "jwt", "len": len(t)} for t in toks])
    order = [c["token"] for c in ranked]
    assert order.index(TOK_236) < order.index(NOISE_1195)
    assert order.index(TOK_236) < order.index(TOK_210)
    assert order.index(TOK_236) < order.index(TOK_238)
    assert order.index(TOK_210) < order.index(TOK_238) < order.index(NOISE_1195)  # by length


def test_rank_is_stable_within_groups():
    a = {"token": OPAQUE, "kind": "run", "len": 120}
    b = {"token": "b2" * 60, "kind": "run", "len": 120}
    x = {"token": TOK_210, "kind": "jwt", "len": 210}
    y = {"token": TOK_211, "kind": "jwt", "len": 211}
    ranked = ts.rank([a, b, x, y])
    assert [id(c) for c in ranked] == [id(x), id(y), id(a), id(b)]


def test_mask():
    assert ts.mask(TOK_236) == TOK_236[:8] + "..."
    assert ts.mask("short") == "*****"


# -- validate (fake cloud, no network) ------------------------------------


class FakeCloud:
    """Stands in for AnycubicCloud; behaviour is keyed on the token's prefix."""

    def __init__(self, token: str = "", **_kw):
        self.token = token

    def call(self, method: str, path: str, **_kw) -> dict:
        if self.token.startswith("ok"):
            return {"code": 1, "data": []}
        if self.token.startswith("expired"):
            raise ts.AuthExpired("code 10001: login expired")
        if self.token.startswith("clouderr"):
            raise ts.CloudError("http 500")
        if self.token.startswith("transport"):
            raise requests.ConnectionError("boom")
        return {"code": 42, "msg": "weird"}


@pytest.fixture
def fake_cloud(monkeypatch):
    monkeypatch.setattr(ts, "AnycubicCloud", FakeCloud)


def test_validate_ok(fake_cloud):
    ok, msg = ts.validate("ok" + "x" * 100)
    assert ok and "code 1" in msg


def test_validate_auth_expired(fake_cloud):
    ok, msg = ts.validate("expired" + "x" * 100)
    assert not ok and "10001" in msg


def test_validate_cloud_error(fake_cloud):
    ok, msg = ts.validate("clouderr" + "x" * 100)
    assert not ok and "cloud API error" in msg


def test_validate_transport_error(fake_cloud):
    ok, msg = ts.validate("transport" + "x" * 100)
    assert not ok and "transport error" in msg


def test_validate_unexpected_code(fake_cloud):
    ok, msg = ts.validate("other" + "x" * 100)
    assert not ok and "code=42" in msg


def test_validate_empty_token(fake_cloud):
    assert ts.validate("") == (False, "empty token")


# -- find_token (processes and scanning faked) -----------------------------


@pytest.fixture
def fake_env(monkeypatch):
    """Install fake find_processes/scan_process/validate; returns the list of
    tokens validate was called with (and lets each test decide the outcome)."""
    calls: list[str] = []

    def install(candidates, processes=None, valid=None):
        procs = processes if processes is not None else [(100, "AnycubicSlicerNext.exe")]
        cands = [{"token": t, "kind": "jwt" if t.startswith("eyJ") else "run", "len": len(t)}
                 if isinstance(t, str) else t for t in candidates]

        def fake_find_processes(names=ts.DEFAULT_PROCESS_NAMES):
            return list(procs)

        def fake_scan_process(pid, **_kw):
            return list(cands)

        def fake_validate(token, **_kw):
            calls.append(token)
            ok = token in valid if valid is not None else True
            return ok, "valid" if ok else "invalid"

        monkeypatch.setattr(ts, "find_processes", fake_find_processes)
        monkeypatch.setattr(ts, "scan_process", fake_scan_process)
        monkeypatch.setattr(ts, "validate", fake_validate)
        return calls

    return install


def test_find_token_picks_the_validated_candidate(fake_env):
    calls = fake_env([NOISE_1195, TOK_238, TOK_236, TOK_211], valid={TOK_236})
    found = ts.find_token()
    assert found["token"] == TOK_236
    assert found["pid"] == 100
    assert found["process"] == "AnycubicSlicerNext.exe"
    assert found["kind"] == "jwt" and found["len"] == 236
    assert found["validated"] is True
    assert NOISE_1195 not in calls  # known-noise issuers are never validated


def test_find_token_walks_past_invalid_candidates(fake_env):
    calls = fake_env([NOISE_1195, TOK_238, TOK_236, TOK_211], valid={TOK_211})
    found = ts.find_token()
    assert found is not None and found["token"] == TOK_211
    assert TOK_236 in calls  # the higher-ranked candidate was tried first and rejected
    assert TOK_238 not in calls  # the walk stopped at the first valid candidate
    assert NOISE_1195 not in calls


def test_find_token_returns_none_when_all_invalid(fake_env):
    fake_env([TOK_238, TOK_236], valid=set())
    assert ts.find_token() is None


def test_find_token_returns_none_on_noise_only(fake_env):
    calls = fake_env([NOISE_1195], valid=set())
    assert ts.find_token() is None
    assert calls == []


def test_find_token_returns_none_without_processes(fake_env):
    fake_env([], processes=[])
    assert ts.find_token() is None


# -- CLI (masking, flags, exit codes) --------------------------------------


def test_cli_masks_by_default(fake_env, capsys):
    fake_env([TOK_236])
    assert ts.main([]) == 0
    out = capsys.readouterr().out
    assert TOK_236[:8] in out
    assert TOK_236 not in out


def test_cli_show_prints_the_full_token(fake_env, capsys):
    fake_env([TOK_236])
    assert ts.main(["--show"]) == 0
    assert TOK_236 in capsys.readouterr().out


def test_cli_json_output(fake_env, capsys):
    fake_env([TOK_236])
    assert ts.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["found"] is True
    assert data["token"] == ts.mask(TOK_236)
    assert data["token_len"] == 236 and data["pid"] == 100


def test_cli_pid_scans_one_process(fake_env, capsys, monkeypatch):
    seen: list[int] = []

    def fake_scan(pid, **_kw):
        seen.append(pid)
        return [{"token": TOK_236, "kind": "jwt", "len": 236}]

    fake_env([TOK_236])
    monkeypatch.setattr(ts, "scan_process", fake_scan)
    assert ts.main(["--pid", "321"]) == 0
    assert seen == [321]  # only the requested pid, no find_processes call
    assert TOK_236[:8] in capsys.readouterr().out


def test_cli_pid_error_is_exit_2(fake_env, capsys, monkeypatch):
    def boom(pid, **_kw):
        raise RuntimeError("OpenProcess(pid 321) failed with Windows error 5")

    fake_env([TOK_236])
    monkeypatch.setattr(ts, "scan_process", boom)
    assert ts.main(["--pid", "321"]) == 2
    assert "cannot scan pid 321" in capsys.readouterr().err


def test_cli_exit_1_when_no_process(fake_env, capsys):
    fake_env([], processes=[])
    assert ts.main([]) == 1
    out = capsys.readouterr().out
    assert "no Anycubic app process found" in out
    assert ts.NOT_FOUND_HINT.split(".")[0] in out


def test_cli_exit_1_when_nothing_validates(fake_env, capsys):
    fake_env([TOK_238, TOK_236], valid=set())
    assert ts.main([]) == 1
    assert "none validated" in capsys.readouterr().out


def test_cli_no_validate_skips_the_api(fake_env, capsys):
    calls = fake_env([NOISE_1195, OPAQUE])
    assert ts.main(["--no-validate"]) == 0
    assert calls == []  # no request was made
    assert "NOT validated" in capsys.readouterr().out


def test_cli_no_validate_skips_noise(fake_env, capsys):
    calls = fake_env([NOISE_1195, OPAQUE])
    assert ts.main(["--no-validate"]) == 0
    out = capsys.readouterr().out
    assert ts.mask(OPAQUE) in out  # the noise JWT was skipped, the run was chosen
    assert "NOT validated" in out


def test_cli_all_prints_every_candidate_masked(fake_env, capsys):
    fake_env([NOISE_1195, TOK_238, TOK_236])
    assert ts.main(["--all"]) == 0
    out = capsys.readouterr().out
    assert "candidates (3, ranked)" in out
    assert ts.mask(TOK_236) in out and ts.mask(NOISE_1195) in out and ts.mask(TOK_238) in out
    assert TOK_236 not in out and NOISE_1195 not in out


def test_cli_write_stores_the_token(fake_env, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("ANYCUBIC_MCP_CONFIG", str(tmp_path / "config.toml"))
    fake_env([TOK_236])
    assert ts.main(["--write"]) == 0
    token_file = tmp_path / "session_token.txt"
    assert token_file.read_text(encoding="utf-8").strip() == TOK_236
    assert (tmp_path / "config.toml").exists()  # example config was created
    out = capsys.readouterr().out
    assert str(token_file) in out
    assert TOK_236 not in out  # still masked on stdout


def test_cli_list_printers(fake_env, capsys, monkeypatch):
    fake_env([TOK_236])
    monkeypatch.setattr(ts, "list_printers",
                        lambda token, **_kw: [{"id": 501, "name": "Kobra X"}])
    assert ts.main(["--list-printers"]) == 0
    out = capsys.readouterr().out
    assert "501  Kobra X" in out
    assert "id = 501" in out


def test_cli_list_printers_api_error_is_exit_2(fake_env, capsys, monkeypatch):
    fake_env([TOK_236])

    def boom(token, **_kw):
        raise ts.CloudError("http 502")

    monkeypatch.setattr(ts, "list_printers", boom)
    assert ts.main(["--list-printers"]) == 2
    assert "cannot list printers" in capsys.readouterr().err
