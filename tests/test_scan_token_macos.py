import base64
import ctypes
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "scripts"))

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="uses the Mach task APIs")

import scan_token_macos as stm  # noqa: E402


def _b64(obj: dict) -> str:
    return base64.urlsafe_b64encode(__import__("json").dumps(obj, separators=(",", ":")).encode()).decode().rstrip("=")


SESSION = ".".join([_b64({"alg": "HS512", "typ": "JWT"}),
                    _b64({"user_id": 1, "mode": "prod", "isCN": True, "exp": 1804327002}),
                    "S" * 86])
OPAQUE = "a1" * 60  # 120 chars, hex: a plausible non-JWT session token


def test_collect_finds_ascii_and_utf16_jwt_and_opaque_runs():
    payload = bytearray(b"\x00noise\x00" + SESSION.encode() + b"|sep|" + SESSION.encode("utf-16-le")
                        + b"|" + OPAQUE.encode() + b"|" + SESSION.encode() + b"\x00end")
    hits: dict = {}
    stm.collect(bytes(payload), hits, jwt_only=False)
    # Each occurrence counts twice: once as an eyJ-shaped JWT and once as a long
    # token-charset run (ASCII twice, UTF-16LE once).
    assert hits[SESSION] == {"jwt": 3, "run": 3}
    assert hits[OPAQUE] == {"jwt": 0, "run": 1}
    assert all(len(t) >= stm.MIN_LEN for t in hits)


def test_collect_jwt_only_skips_opaque_runs():
    hits: dict = {}
    stm.collect(b"x" + SESSION.encode() + b"|" + OPAQUE.encode(), hits, jwt_only=True)
    assert set(hits) == {SESSION}


def test_plausible_rejects_noise():
    assert not stm.plausible("a" * 150)              # letters only
    assert not stm.plausible("1" * 150)              # digits only
    assert not stm.plausible("ab12" * 10)            # too short (40)
    assert not stm.plausible("a1." * 50)             # sentence-like: too many dots
    assert stm.plausible(OPAQUE)


def test_describe_reports_claim_names_only():
    d = stm.describe(SESSION)
    assert d["alg"] == "HS512" and d["segments"] == 3
    assert d["claims"] == ["exp", "isCN", "mode", "user_id"]
    assert d["exp"] == time_local(1804327002)
    assert "S" * 86 not in str(d) and "prod" not in str(d)  # values stay out of the report


def time_local(epoch: int) -> str:
    import time
    return time.strftime("%Y-%m-%d", time.localtime(epoch))


def test_scan_reads_this_process_and_finds_the_planted_token():
    """End-to-end: enumerate our own regions through the Mach API and find a token."""
    planted = bytearray(b"pad" * 4096 + SESSION.encode() + b"tail")
    libc = stm._libc()
    task = ctypes.c_uint32.in_dll(libc, "mach_task_self_").value
    hits, stats = stm.scan(task, libc, jwt_only=True)
    assert stats["rw_regions"] > 0 and stats["bytes"] > 0
    assert hits[SESSION]["jwt"] >= 1
    assert len(planted) > 0  # keep the buffer alive until the scan is done
