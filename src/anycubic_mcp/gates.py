"""Mechanical checks every print job must pass before it is sent.

The checks read the G-code only. None of them can be forced: each one encodes
a crash or a wasted print that already happened on this kind of printer.
"""
from __future__ import annotations

import os

from . import colour_map, print_gate
from .gcode_verify import verify_first_layer_anchoring, verify_switch_safety


def refuse(stage: str, msg: str, **extra) -> dict:
    return {"ok": False, "stage": stage, "msg": msg, **extra}


def check_file(path: str, slots0: list[int], *, accept_any=(), sweep_lift: float = 0.0,
               live_rack: dict[int, str] | None = None) -> dict:
    """Run every file-only gate. ``slots0[i]`` is the 0-based slot for tool ``i``.

    Returns ``{"ok": False, "stage", "msg", ...}`` from the first gate that
    blocks, otherwise ``{"ok": True, "warns", "info", "requires_empty_bed"}``.
    """
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        return refuse("file", f"G-code file not found: {path}")
    try:
        parsed = colour_map.parse_gcode(path)
    except OSError as e:
        return refuse("file", f"cannot read {path}: {e}")
    used: list[int] = []
    for ts in parsed["objects"].values():
        for t in ts:
            if t not in used:
                used.append(t)
    if used and max(used) >= len(slots0):
        return refuse("slots", f"the file uses T{max(used)} but only {len(slots0)} slot(s) were "
                               "given; every tool needs a slot")
    missing = [f"T{t}" for t in used if t >= len(parsed["filament_colour"])]
    if missing:
        return refuse("file", f"tools {missing} have no colour in the filament_colour header")

    # Tool changes sweep the gantry across the bed; tall parts in its way get hit.
    sw = verify_switch_safety(path)
    if not sw.get("ok"):
        hits = [f"{s['tool']}:{'/'.join(s['origin_hits'] + s['path_hits'])}"
                for s in sw.get("switches", []) if s.get("status") == "BLOCK"]
        return refuse("switch_collision",
                      "tool change would hit a printed part (beam sweeps the 33 mm band): "
                      + "; ".join(hits)
                      + ". Lay the part down, print it last or split the plate, then re-slice.")

    # Thin parts without a brim get knocked off and drag the nozzle around.
    fl = verify_first_layer_anchoring(path)
    if not fl.get("ok"):
        details = "; ".join(f"{o['name']} (brim={o['brim']}, body={o['body']})"
                            for o in fl.get("objects", []) if o.get("verdict") == "BLOCK")
        return refuse("first_layer", "part with a thin footprint prints without a brim: " + details
                      + ". Re-slice with brim_type=outer_only, 8 mm.")

    # Part <-> colour <-> slot alignment against the original project.
    cg = colour_map.gate(path, list(slots0), live_rack=live_rack, accept_any=list(accept_any or ()))
    if not cg.get("ok"):
        return refuse("colour_align", "colour alignment failed: " + "; ".join(cg["fails"])
                      + ". Re-slice with the extruder order of the original project.",
                      table=cg.get("table"), colours=cg.get("colours"),
                      rack_source=cg.get("rack_source"))

    # Print sequence, supports, spacing, crash order, bed sweep, tool-change sweep.
    try:
        pg = print_gate.check(path, list(slots0), list(accept_any or ()), sweep_lift=float(sweep_lift),
                              live_rack=live_rack)
    except FileNotFoundError as e:
        return refuse("gcode_checks", f"the G-code gate could not read a file "
                                       f"({getattr(e, 'filename', '') or e}); refusing to send")
    if not pg.get("ok"):
        return refuse("gcode_checks", "G-code checks failed: " + "; ".join(pg["fails"])
                      + ". Fix the slice or the layout; this cannot be forced.",
                      fails=pg["fails"], warns=pg["warns"], info=pg.get("info"))

    warns = list(pg.get("warns") or [])
    if sw.get("verdict") and str(sw.get("verdict")).upper() not in ("PASS", "OK", "SAFE"):
        warns.append(f"tool-change sweep verdict: {sw.get('verdict')}")
    return {"ok": True, "warns": warns, "info": pg.get("info") or {},
            "requires_empty_bed": bool(pg.get("requires_empty_bed")),
            "sweep": pg.get("sweep")}
