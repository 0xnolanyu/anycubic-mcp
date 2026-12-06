"""Every gate, on real (synthetic) G-code files, then one send through the real gates."""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "src"))

from anycubic_mcp import gates, server  # noqa: E402

RED, GREEN = "#FF0000", "#00FF00"
LIVE = {0: "#E10600", 1: "#7C4D3A", 2: "#EFF0F1", 3: "#F3E500"}       # red is 30 away from #FF0000
HEADER = """; test fixture
; filament_colour = {colours}
; print_sequence = {sequence}
; layer_height = 0.2
; initial_layer_print_height = 0.2
; total layer number = {layers}
; nozzle_temperature = 205,205,205,205
; hot_plate_temp = 60,60,60,60
; enable_support = 0
; brim_type = outer_only
; brim_width = 5
; printable_area = 0x0,250x0,250x250,0x250
; EXECUTABLE_BLOCK_START
M83
"""
TAIL = "; estimated printing time = 0m 2s\nM104 S0\nM140 S0\nM107\nM84\n"


def _ring(name, x0, y0, size, z):
    return [f";LAYER_CHANGE", f"G1 Z{z:.2f} F600", f"EXCLUDE_OBJECT_START NAME={name}", ";TYPE:Outer wall",
            f"G1 X{x0} Y{y0} F3000", f"G1 X{x0} Y{y0} E0.5",
            f"G1 X{x0 + size} Y{y0} E1.5", f"G1 X{x0 + size} Y{y0 + size} E2.5",
            f"G1 X{x0} Y{y0 + size} E3.5", f"G1 X{x0} Y{y0} E4.5", "G92 E0", f"EXCLUDE_OBJECT_END NAME={name}"]


def _object(name, x0, y0, size, zmax):
    poly = f"POLYGON=[{x0},{y0};{x0 + size},{y0};{x0 + size},{y0 + size};{x0},{y0 + size}]"
    lines = [f"EXCLUDE_OBJECT_DEFINE NAME={name} CENTER={x0 + size / 2},{y0 + size / 2} {poly}"]
    z = 0.2
    while z <= zmax + 1e-6:
        lines += _ring(name, x0, y0, size, round(z, 2))
        z += 0.2
    # the slicer leaves a finished part by lifting to its top + the z-hop
    lines.append(f"G1 X{x0} Y{y0} Z{zmax + 0.4:.2f} F600")
    return lines


def _write(tmp_path, parts, sequence, colours):
    """parts: [(name, x0, y0, size, zmax, tool, hex)]"""
    lines = [HEADER.format(colours=";".join(colours), sequence=sequence, layers=10)]
    last_t = None
    for name, x0, y0, size, zmax, t, _ in parts:
        if t != last_t:
            lines.append(f"T{t}")
            last_t = t
        lines += _object(name, x0, y0, size, zmax)
    p = tmp_path / "box.gcode"
    p.write_text("\n".join(lines) + "\n" + TAIL, encoding="utf-8", newline="\n")
    table = {name: {"hex": hex_, "T": t} for name, *_rest, t, hex_ in
             [(n, x, y, s, z, t, h) for (n, x, y, s, z, t, h) in parts]}
    (tmp_path / "box.gcode.colourmap.json").write_text(json.dumps({"objects": table, "source": "test"}),
                                                       encoding="utf-8")
    return str(p)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("ANYCUBIC_RACK_ACTUAL", str(tmp_path / "no_such_rack.json"))
    monkeypatch.setenv("ANYCUBIC_MCP_CONFIG", str(tmp_path / "no_such_config.toml"))


SINGLE = [("box", 55, 55, 10, 0.4, 0, RED)]


def test_single_tool_file_passes_every_gate(tmp_path):
    p = _write(tmp_path, SINGLE, "by layer", [RED] * 4)
    r = gates.check_file(p, [0], live_rack=LIVE)
    assert r["ok"] is True and r["requires_empty_bed"] is True
    assert all("ImportError" not in w for w in r["warns"])


def test_wrong_slot_is_a_colour_refusal(tmp_path):
    p = _write(tmp_path, SINGLE, "by layer", [RED] * 4)
    r = gates.check_file(p, [1], live_rack=LIVE)
    assert r["ok"] is False and r["stage"] == "colour_align"
    assert gates.check_file(p, [1], accept_any=[0], live_rack=LIVE)["ok"] is True


def test_sidecar_disagreeing_with_the_file_is_refused(tmp_path):
    p = _write(tmp_path, SINGLE, "by layer", [RED] * 4)
    side = json.loads((tmp_path / "box.gcode.colourmap.json").read_text(encoding="utf-8"))
    side["objects"]["box"]["hex"] = GREEN
    (tmp_path / "box.gcode.colourmap.json").write_text(json.dumps(side), encoding="utf-8")
    r = gates.check_file(p, [0], live_rack=LIVE)
    assert r["ok"] is False and r["stage"] == "colour_align"


def test_slot_count_and_missing_file(tmp_path):
    p = _write(tmp_path, SINGLE, "by layer", [RED] * 4)
    assert gates.check_file(p, [], live_rack=LIVE)["stage"] == "slots"
    assert gates.check_file(str(tmp_path / "nope.gcode"), [0])["stage"] == "file"


SAFE = [("small", 150, 150, 10, 5.0, 0, RED), ("small2", 210, 150, 10, 5.0, 1, GREEN)]
TALL_FIRST = [("tall", 150, 150, 10, 40.0, 0, RED), ("small2", 210, 150, 10, 5.0, 1, GREEN)]
LIVE2 = {0: "#E10600", 1: "#00F020", 2: "#EFF0F1", 3: "#F3E500"}        # slot 1 red, slot 2 green


def test_two_short_parts_in_by_object_mode_pass(tmp_path):
    p = _write(tmp_path, SAFE, "by object", [RED, GREEN, RED, RED])
    r = gates.check_file(p, [0, 1], live_rack=LIVE2)
    assert r["ok"] is True, r.get("msg")


def test_tall_part_followed_by_another_part_is_refused(tmp_path):
    p = _write(tmp_path, TALL_FIRST, "by object", [RED, GREEN, RED, RED])
    r = gates.check_file(p, [0, 1], live_rack=LIVE2)
    assert r["ok"] is False and r["stage"] in ("switch_collision", "gcode_checks")


class FakeCloud:
    def __init__(self):
        self.starts = []
        self.uploads = []

    def rack(self):
        return [[226, 6, 0], [124, 77, 58], [239, 240, 241], [243, 229, 0]]

    def print_history(self, page=1, limit=20):
        return []

    def projects(self, page=1, limit=20):
        return []

    def printer_status(self):
        return {"is_printing": 1, "is_clean_plate": 1, "reason": "idle"}

    def upload_gcode(self, path):
        self.uploads.append(path)
        return 11

    def start_print(self, file_id, slots0):
        self.starts.append(list(slots0))
        return "o"


def test_send_through_the_real_gates(tmp_path, monkeypatch):
    p = _write(tmp_path, SINGLE, "by layer", [RED] * 4)
    cloud = FakeCloud()
    monkeypatch.setattr(server, "_cloud", lambda cfg=None: cloud)
    assert server._send(p, [0], cfg={}, skip_vision=True)["stage"] == "empty_bed_unconfirmed"
    r = server._send(p, [0], cfg={}, skip_vision=True, clean_confirmed="operator: empty")
    assert r["ok"] is True and cloud.starts == [[0]]
    (tmp_path / "sub").mkdir()
    bad = _write(tmp_path / "sub", TALL_FIRST, "by object", [RED, GREEN, RED, RED])
    assert server._send(bad, [0, 1], cfg={}, skip_vision=True, clean_confirmed="x")["ok"] is False
    assert cloud.starts == [[0]]
