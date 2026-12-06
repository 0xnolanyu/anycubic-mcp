"""The only code path that starts a print: gates -> precheck -> upload -> start."""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "src"))

from anycubic_mcp import gates, server  # noqa: E402

RACK = [[226, 6, 0], [124, 77, 58], [239, 240, 241], [243, 229, 0]]   # red, brown, white, yellow
IDLE = {"is_printing": 1, "is_clean_plate": 1, "ready_status": 0, "reason": "idle",
        "nozzle_temp": 25, "bed_temp": 25, "print_count": 1, "firmware": "x"}


class FakeCloud:
    def __init__(self, status=None, history=None):
        self.status = status or dict(IDLE)
        self.history = history or []
        self.uploads = []
        self.starts = []
        self.fail_upload = False
        self.fail_start = False

    def rack(self):
        return RACK

    def print_history(self, page=1, limit=20):
        return self.history

    def projects(self, page=1, limit=20):
        return []

    def printer_status(self):
        return self.status

    def upload_gcode(self, path):
        if self.fail_upload:
            raise RuntimeError("storage locked")
        self.uploads.append(path)
        return 4242

    def start_print(self, file_id, slots0):
        if self.fail_start:
            raise RuntimeError("order rejected")
        self.starts.append((file_id, list(slots0)))
        return "order-1"


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    monkeypatch.setenv("ANYCUBIC_RACK_ACTUAL", str(tmp_path / "no_such_rack.json"))
    monkeypatch.setenv("ANYCUBIC_MCP_CONFIG", str(tmp_path / "no_such_config.toml"))
    c = FakeCloud()
    monkeypatch.setattr(server, "_cloud", lambda cfg=None: c)
    return c


def stub_gates(monkeypatch, result, calls=None):
    def fake(path, slots0, *, accept_any=(), sweep_lift=0.0, live_rack=None):
        if calls is not None:
            calls.append({"slots0": list(slots0), "accept_any": list(accept_any), "sweep_lift": sweep_lift,
                          "live_rack": dict(live_rack or {})})
        return result
    monkeypatch.setattr(gates, "check_file", fake)


def ok_gate(**extra):
    return {"ok": True, "warns": [], "info": {}, "requires_empty_bed": True, "sweep": {}, **extra}


SEND = dict(cfg={}, skip_vision=True, clean_confirmed="operator: bed is clear")


def test_happy_path_maps_slots_and_starts(cloud, monkeypatch):
    calls = []
    stub_gates(monkeypatch, ok_gate(), calls)
    r = server._send("box.gcode", [1], **SEND)
    assert r["ok"] is True and r["cloud_file_id"] == 4242 and r["order"] == "order-1"
    assert cloud.starts == [(4242, [1])] and len(cloud.uploads) == 1
    assert r["slot_map"] == ["T0 -> slot 2 (#7C4D3A)"]
    assert calls[0]["live_rack"][3] == "#F3E500"       # the live rack reaches the colour gate


def test_gate_refusal_is_returned_untouched_and_nothing_is_uploaded(cloud, monkeypatch):
    stub_gates(monkeypatch, {"ok": False, "stage": "gcode_checks", "msg": "crash order", "fails": ["x"]})
    r = server._send("box.gcode", [1], **SEND)
    assert r["stage"] == "gcode_checks" and r["fails"] == ["x"]
    assert cloud.uploads == [] and cloud.starts == []


def test_skipping_the_camera_needs_a_stated_empty_bed_confirmation(cloud, monkeypatch):
    stub_gates(monkeypatch, ok_gate())
    r = server._send("box.gcode", [1], cfg={}, skip_vision=True)
    assert r["ok"] is False and r["stage"] == "empty_bed_unconfirmed"
    assert cloud.uploads == []
    r = server._send("box.gcode", [1], **SEND)
    assert r["ok"] is True and any("[empty bed] operator" in w for w in r["warns"])


def test_no_confirmation_needed_when_the_file_does_not_sweep_the_bed(cloud, monkeypatch):
    stub_gates(monkeypatch, ok_gate(requires_empty_bed=False))
    assert server._send("box.gcode", [1], cfg={}, skip_vision=True)["ok"] is True


def test_busy_printer_blocks_before_upload(cloud, monkeypatch):
    stub_gates(monkeypatch, ok_gate())
    cloud.status = {**IDLE, "is_printing": 2, "reason": "printer has a task"}
    r = server._send("box.gcode", [1], **SEND)
    assert r["ok"] is False and r["stage"] == "precheck"
    assert cloud.uploads == []


def test_expect_colour_mismatch_blocks_before_upload(cloud, monkeypatch):
    stub_gates(monkeypatch, ok_gate())
    r = server._send("box.gcode", [1], expect={"1": "#FFFFFF"}, **SEND)
    assert r["ok"] is False and r["stage"] == "rack_colour" and cloud.uploads == []


def test_upload_and_start_failures_report_their_stage(cloud, monkeypatch):
    stub_gates(monkeypatch, ok_gate())
    cloud.fail_upload = True
    r = server._send("box.gcode", [1], **SEND)
    assert r["stage"] == "upload" and "storage locked" in r["msg"] and cloud.starts == []
    cloud.fail_upload, cloud.fail_start = False, True
    r = server._send("box.gcode", [1], **SEND)
    assert r["stage"] == "start" and r["cloud_file_id"] == 4242


def test_finished_history_blocks_until_force_repeat(cloud, monkeypatch):
    stub_gates(monkeypatch, ok_gate())
    cloud.history = [{"gcode_name": "box (1).gcode", "task_id": 7, "print_status": 2}]
    r = server._send("box.gcode", [1], **SEND)
    assert r["ok"] is False and r["stage"] == "duplicate" and cloud.uploads == []
    assert server._send("box.gcode", [1], force_repeat=True, **SEND)["ok"] is True


def test_force_clean_alone_does_not_waive_the_duplicate_guard(cloud, monkeypatch):
    stub_gates(monkeypatch, ok_gate())
    cloud.history = [{"gcode_name": "box (1).gcode", "task_id": 7, "print_status": 2}]
    r = server._send("box.gcode", [1], force_clean=True, **SEND)
    assert r["ok"] is False and r["stage"] == "duplicate" and cloud.uploads == []


def test_slots_are_1_based_for_callers_and_0_based_for_the_cloud(cloud, monkeypatch):
    calls = []
    stub_gates(monkeypatch, ok_gate(), calls)
    assert server._slots_to0(["2", 4]) == [1, 3]
    for bad in ([0], [5], [], ["slot 1"], [True]):
        with pytest.raises(ValueError):
            server._slots_to0(bad)
    r = server.send_print_job("box.gcode", [4], skip_vision=True, clean_confirmed="op")
    assert r["ok"] is True and calls[-1]["slots0"] == [3] and cloud.starts[-1] == (4242, [3])


def test_tool_parameters_reach_the_gates(cloud, monkeypatch):
    calls = []
    stub_gates(monkeypatch, ok_gate(), calls)
    server.send_print_job("box.gcode", [1], accept_any=[0], sweep_lift=2.5, skip_vision=True,
                          clean_confirmed="op")
    assert calls[-1]["accept_any"] == [0] and calls[-1]["sweep_lift"] == 2.5


def test_live_rack_maps_slot_index_to_hex():
    assert server._live_rack([[0, 150, 57], [124, 77, 58]]) == {0: "#009639", 1: "#7C4D3A"}
    assert server._live_rack([]) == {}
    assert server._live_rack([[1, 2], "x", [-1, 0, 0]]) == {}


def test_rack_colours_tool_returns_hex_strings(cloud):
    out = server.rack_colours()
    assert out["ok"]
    assert out["slots"] == {"1": "#E20600", "2": "#7C4D3A", "3": "#EFF0F1", "4": "#F3E500"}
    assert out["declared"] is None


def test_send_hands_hex_colours_to_the_gate(cloud, monkeypatch):
    calls = []
    stub_gates(monkeypatch, ok_gate(), calls)
    out = server._send("demo.gcode", [0], **SEND)
    assert out["ok"], out
    assert calls[0]["live_rack"] == {0: "#E20600", 1: "#7C4D3A", 2: "#EFF0F1", 3: "#F3E500"}
