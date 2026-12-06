"""Send gates: 1-based slots, duplicate-history gate, precheck contract."""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "src"))

from anycubic_mcp.safety import dup_check, normalise_name, precheck  # noqa: E402
from anycubic_mcp.server import _slots_to0  # noqa: E402


def test_slots_human_1based_to_api_0based():
    assert _slots_to0([1, 2]) == [0, 1]
    assert _slots_to0([4]) == [3]


def test_slots_reject_zero_and_out_of_range():
    with pytest.raises(ValueError):
        _slots_to0([0])          # 0-based leftovers: human slots start at 1
    with pytest.raises(ValueError):
        _slots_to0([9])
    with pytest.raises(ValueError):
        _slots_to0([])


class FakeCloud:
    """Rows as the real API returns them: print_status is an int (2 done, 3 stopped)."""

    def __init__(self, rows, projects=None):
        self.rows = rows
        self.projects_page = projects

    def print_history(self, page=1, limit=20):
        return self.rows

    def projects(self, page=1, limit=20):
        return self.projects_page or []


def test_normalise_name_strips_resend_suffixes():
    assert normalise_name("Cube (1).GCODE") == "cube"
    assert normalise_name("cube_已修版.gcode") == "cube"
    assert normalise_name("cube_final.gcode") == "cube"


def test_dup_finished_blocks():
    c = FakeCloud([{"gcode_name": "cube.gcode", "task_id": 1, "print_status": 2}])
    r = dup_check(c, "cube.gcode")
    assert r["ok"] is False and r["stage"] == "dup" and "force_repeat" in r["msg"]
    live = FakeCloud([{"gcode_name": "cube.gcode", "task_id": 1, "print_status": None}],
                     [{"device_message": json.dumps({"taskid": 1, "state": "finished", "progress": 100})}])
    assert dup_check(live, "cube.gcode")["ok"] is False


def test_dup_suffix_and_case_insensitive():
    c = FakeCloud([{"gcode_name": "Cube (1).GCODE", "task_id": 1, "print_status": 2}])
    assert dup_check(c, "cube.gcode")["ok"] is False


def test_dup_stopped_allows_resend():
    c = FakeCloud([{"gcode_name": "cube.gcode", "task_id": 1, "print_status": 3}])
    r = dup_check(c, "cube.gcode")
    assert r["ok"] is True and "stopped" in r["msg"]


def test_dup_no_history_passes():
    assert dup_check(FakeCloud([]), "cube.gcode")["ok"] is True


def test_dup_force_repeat_and_lookup_failure_pass():
    c = FakeCloud([{"gcode_name": "cube.gcode", "task_id": 1, "print_status": 2}])
    assert dup_check(c, "cube.gcode", force_repeat=True)["ok"] is True

    class Broken:
        def print_history(self, *a, **k):
            raise RuntimeError("timeout")

    r = dup_check(Broken(), "cube.gcode")
    assert r["ok"] is True and r.get("warned")


IDLE = {"is_printing": 1, "is_clean_plate": 1, "reason": "idle"}


def test_precheck_blocks_while_busy():
    r = precheck(None, status={"is_printing": 2, "is_clean_plate": 1, "reason": "printing"})
    assert r["ok"] is False and r["stage"] == "busy"


def test_precheck_force_clean_still_refuses_a_busy_or_offline_printer():
    assert precheck(None, status={"is_printing": 2}, force_clean=True)["ok"] is False
    class Offline:
        def printer_status(self):
            return {}

    assert precheck(Offline(), status=None, force_clean=True)["stage"] == "offline"
    assert precheck(None, status={**IDLE, "is_clean_plate": 0}, force_clean=True)["ok"] is True


def test_precheck_vision_false_blocks_even_with_clean_flag():
    r = precheck(None, status=IDLE, vision=lambda: {"bed_clear": False, "desc": "a part"})
    assert r["ok"] is False and "bed" in r["stage"]


def test_precheck_fallback_true_needs_server_clean_flag():
    v = {"bed_clear": True, "verdict": "TRUE", "desc": "", "votes": {"backup": True}, "errors": {}, "fallback": True}
    assert precheck(None, status={**IDLE, "is_clean_plate": 0}, vision=lambda: v)["ok"] is False
    assert precheck(None, status=IDLE, vision=lambda: v)["ok"] is True


def test_precheck_unknown_vision_falls_back_to_clean_flag():
    v = {"bed_clear": None, "verdict": "UNKNOWN", "desc": "bed not visible", "votes": {}, "errors": {}, "fallback": False}
    assert precheck(None, status=IDLE, vision=lambda: v)["ok"] is True
    assert precheck(None, status={**IDLE, "is_clean_plate": 0}, vision=lambda: v)["ok"] is False


def test_precheck_without_vision_needs_clean_flag():
    assert precheck(None, status=IDLE, skip_vision=True)["ok"] is True
    assert precheck(None, status={**IDLE, "is_clean_plate": 0}, skip_vision=True)["ok"] is False
