#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Five automatic pre-print checks (collision / support / by-object / spacing / colour).

Design principle: every verdict comes from data measured in the gcode, never from
what the slicer "thinks" it configured.
Any failed check refuses the send (kx_send wires this in as the ninth check).

Usage:
  python print_gate.py <gcode> --slots 3,0,2 [--accept-any 0] [--declare "1=#8000FF,..."]
  python print_gate.py <gcode> --slots 3,0,2 --json     # JSON only (for programs)
"""
from __future__ import annotations
import os, sys, re, json, math, argparse, collections


HERE = os.path.dirname(os.path.abspath(__file__))
try:                      # normal case: imported as part of the anycubic_mcp package
    from . import colour_map as _cm
except ImportError:       # the file was run or loaded by path: import it through the package
    sys.path.insert(0, os.path.dirname(HERE))
    from anycubic_mcp import colour_map as _cm

# Orca/Anycubic machine clearance (extruder clearance for Kobra X)
CLEAR_RADIUS = 45.0        # extruder lateral radius: the plan-view distance between two parts must be >= this
CLEAR_HEIGHT_TO_ROD = float(os.environ.get("PRINT_GATE_HEIGHT_ROD", 30.0))  # gantry clearance. Do not relax: 11-21 relaxed it to 200 and the crossbar was hit
# 2026-12-05 Shiliu-A crash: a 26.1mm tall part printed first stayed on the bed and was hit
# at the 3rd tool change. Firmware tool-change logic (user account on 12-05, cross-checked by
# replaying 45 historical files): one part finishes -> bed does not move (Y unchanged) -> X moves
# straight to the machine's far left to purge and swap filament -> only afterwards does Y move to
# the next part. So the tool-change path = a straight line going left from that part's end
# position at constant Y; any earlier-printed part on that line that is taller than the nozzle's
# Z at that moment (Z = that part's top + 0.4) gets hit. This motion is not in the gcode, so it
# must be computed here from the model above (check 7). The two values below are conservative:
# R = the half-width of the print head in Y, MARGIN = the clearance that must remain.
SWEEP_BAND_R = float(os.environ.get("PRINT_GATE_SWEEP_R", 20.0))
SWEEP_MARGIN = float(os.environ.get("PRINT_GATE_SWEEP_MARGIN", 1.0))
ZHOP_AT_CHANGE = 0.4        # measured over 32 historical files: nozzle Z just before a T command = finished part top + 0.4
SOFT_GAP = 60.0            # our own layout safety line (measured in Orca: 60 reports "too close", 80 passes)


def _f(s, key):
    try:
        return float(s.split(key)[1].split()[0])
    except Exception:
        return None


def parse_gcode(path: str) -> dict:
    """Extract per object: XY range, highest Z, support segment count, owning T, appearance order."""
    objs = collections.OrderedDict()
    cur = None
    last_t = 0
    header = {}
    keep_keys = ("print_sequence", "filament_colour", "layer_height", "initial_layer_print_height",
                 "nozzle_temperature", "hot_plate_temp", "total layer number", "printable_area",
                 "enable_support", "brim_type", "brim_width")
    t_seq = []
    pos = {"x": None, "y": None, "z": None}   # current nozzle position (including travel outside blocks, tracked all the way)
    t_pos = []                                # nozzle position right before each T command = start point of the tool-change sweep
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if s.startswith(";") and "=" in s:
                k, _, v = s[1:].partition("=")
                k = k.strip(); v = v.strip()
                if k in keep_keys and k not in header:
                    header[k] = v
            if s.startswith("G1") or s.startswith("G0"):
                for ax, key in (("X", "x"), ("Y", "y"), ("Z", "z")):
                    v = _f(s, " " + ax)
                    if v is not None:
                        pos[key] = v
            m = re.match(r"^T(\d+)$", s)
            if m:
                last_t = int(m.group(1)); t_seq.append(last_t)
                t_pos.append({"t": last_t, "x": pos["x"], "y": pos["y"], "z": pos["z"]})
                continue
            if s.startswith("EXCLUDE_OBJECT_START"):
                name = s.split("NAME=")[-1].strip()
                if name not in objs:
                    objs[name] = {"name": name, "t": last_t, "zmax": 0.0, "z_last": 0.0, "support": 0,
                                  "xmin": 9e9, "xmax": -9e9, "ymin": 9e9, "ymax": -9e9,
                                  "t_ord": len(t_seq) - 1, "end": None}   # t_ord: 0-based index of the T command that selected this part's filament
                cur = objs[name]
                continue
            if s.startswith("EXCLUDE_OBJECT_END"):
                if cur is not None:
                    cur["end"] = (pos["x"], pos["y"], pos["z"])   # nozzle position when this part finishes (the last block wins)
                cur = None
                continue
            if cur is None:
                continue
            if s.startswith(";TYPE:Support"):
                cur["support"] += 1
                continue
            if s.startswith("G1") or s.startswith("G0"):
                z = _f(s, " Z") if " Z" in s else None
                if z is not None:
                    cur["z_last"] = z
                if " E" in s:
                    # Record Z only on extruding moves: Z lifts during travel would misreport short parts as tall.
                    # Extruding moves without an explicit Z use the modal Z tracked across the whole file
                    # (some files put the layer-change Z move outside the object blocks).
                    cur["zmax"] = max(cur["zmax"], z if z is not None else (pos["z"] if pos["z"] is not None
                                                                          else cur.get("z_last", 0.0)))
                if " E" in s:  # count only extruding moves, skip travel (under by layer, travel crosses the whole bed)
                    x = _f(s, " X"); y = _f(s, " Y")
                    if x is not None:
                        cur["xmin"] = min(cur["xmin"], x); cur["xmax"] = max(cur["xmax"], x)
                    if y is not None:
                        cur["ymin"] = min(cur["ymin"], y); cur["ymax"] = max(cur["ymax"], y)
    return {"objs": objs, "header": header, "t_seq": t_seq, "t_pos": t_pos}


def change_sweep(objs: list, t_pos: list, lift: float = 0.0) -> dict:
    """Tool-change sweep (check 7): in a multi-tool by-object job, every tool change makes the nozzle
    travel left at constant Y from the end position of the just-finished part to the purge position.

    For each tool change, find every already-printed part in the Y band of that line (widened by
    SWEEP_BAND_R) and compute clearance = nozzle Z at that moment + lift - part height.
    lift: the height (mm) the firmware lifts before the sweep, confirmed by a human; default 0 = assume no lift.
    """
    changes = []
    n = len(objs)
    for i in range(n - 1):
        a, b = objs[i], objs[i + 1]
        if a["t"] == b["t"]:
            continue
        k = len(changes) + 1
        tp = t_pos[b["t_ord"]] if 0 <= b.get("t_ord", -1) < len(t_pos) else None
        if tp is None or None in (tp["x"], tp["y"], tp["z"]) or tp["t"] != b["t"]:
            changes.append({"k": k, "after": a["name"], "t_from": a["t"], "t_to": b["t"], "error": "tool-change point cannot be located"})
            continue
        onpath = []
        for j in range(i + 1):
            o = objs[j]
            if o["ymin"] - SWEEP_BAND_R > tp["y"] or o["ymax"] + SWEEP_BAND_R < tp["y"]:
                continue                          # not in the Y band of this sweep line
            if o["xmin"] > tp["x"] + SWEEP_BAND_R:
                continue                          # entirely to the right of the start; travelling left cannot reach it
            clear = tp["z"] + lift - o["zmax"]
            dy = max(o["ymin"] - tp["y"], tp["y"] - o["ymax"], 0.0)    # how far the sweep line passes from this part's outline (0 = crosses it)
            onpath.append({"name": o["name"], "zmax": round(o["zmax"], 2), "clear": round(clear, 2), "own": j == i,
                           "dy": round(dy, 1)})
        # The just-finished part itself: the slicer's finish already lifts to "top + 0.4" before the
        # tool change; every historical finished job does this, so for it we only guard against a
        # true crossing (0.2mm); earlier-printed parts must meet the SWEEP_MARGIN clearance.
        hits = [o for o in onpath if o["clear"] < (0.2 if o["own"] else SWEEP_MARGIN)]
        changes.append({"k": k, "after": a["name"], "t_from": a["t"], "t_to": b["t"],
                        "x": round(tp["x"], 1), "y": round(tp["y"], 1), "z": round(tp["z"], 2),
                        "onpath": onpath, "hits": hits, "ok": not hits})
    return {"n_change": len(changes), "changes": changes, "ok": all(c.get("ok") for c in changes), "lift": lift}


def eval_order(objs: list, order: list) -> dict:
    """Evaluate the tool-change sweep for a given print order (a list of indices into objs),
    using each part's own finish position as the sweep start.

    Used to answer "would a different order/layout still crash": the toolpaths stay
    unchanged, only the sequence differs.
    """
    seq_objs = [objs[i] for i in order]
    out = []
    for i in range(len(seq_objs) - 1):
        a, b = seq_objs[i], seq_objs[i + 1]
        if a["t"] == b["t"] or a.get("end") is None or None in a["end"]:
            continue
        x, y, _ = a["end"]
        z = a["zmax"] + ZHOP_AT_CHANGE          # measured: before a tool change the nozzle lifts to "this part's top + 0.4"
        hits = []
        for j in range(i + 1):
            o = seq_objs[j]
            if o["ymin"] - SWEEP_BAND_R > y or o["ymax"] + SWEEP_BAND_R < y or o["xmin"] > x + SWEEP_BAND_R:
                continue
            clear = z - o["zmax"]
            if clear < (0.2 if j == i else SWEEP_MARGIN):
                hits.append("%s(h %.1f clear %.1f)" % (o["name"], o["zmax"], clear))
        out.append({"after": a["name"], "x": round(x, 1), "y": round(y, 1), "z": round(z, 2), "hits": hits})
    return {"order": [seq_objs[i]["name"] for i in range(len(seq_objs))], "changes": out, "ok": all(not c["hits"] for c in out)}


def safe_orders(objs: list, limit: int = 6) -> list:
    """With positions unchanged and only the print order changed, which orders keep the tool-change
    sweep crash-free (all permutations enumerated for up to 8 parts).

    Orders that keep same-colour parts adjacent come first (fewer tool changes).
    Returns [{"order": [indices...], "names": [...], "n_change": k}].
    """
    import itertools
    n = len(objs)
    if n < 2 or n > 8:
        return []
    out = []
    for od in itertools.permutations(range(n)):
        seq_objs = [objs[i] for i in od]
        if not eval_order(objs, list(od))["ok"]:
            continue
        nc = sum(1 for i in range(n - 1) if seq_objs[i]["t"] != seq_objs[i + 1]["t"])
        out.append({"order": list(od), "names": [o["name"] for o in seq_objs], "n_change": nc})
    out.sort(key=lambda r: r["n_change"])
    return out[:limit]


def _gap(a, b):
    dx = max(b["xmin"] - a["xmax"], a["xmin"] - b["xmax"], 0.0)
    dy = max(b["ymin"] - a["ymax"], a["ymin"] - b["ymax"], 0.0)
    return math.hypot(dx, dy), dx, dy


def parse_sweep(path: str) -> dict:
    """Measured start/finish sweep paths (the data source for check 6).

    Start segment = every move from EXECUTABLE_BLOCK_START to the first extrusion;
    finish segment = the moves after the last extrusion.
    That stretch is covered neither at tool-change points nor by the inter-part Z lift —
    it is exactly where "the previous job's parts are still on the bed and this job's start scrapes them off".
    """
    cur = {"x": None, "y": None, "z": None}
    start, tail, n_ext, homing = [], [], 0, False
    started = False
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s or s[0] == ";":
                continue
            g = s.split()[0].upper()
            if g == "G28":
                homing = True
                continue
            if g not in ("G0", "G1"):
                continue
            x, y, z, e = cur["x"], cur["y"], cur["z"], None
            for tok in s.split()[1:]:
                k, v = tok[0].upper(), tok[1:]
                try:
                    v = float(v)
                except Exception:
                    continue
                if k == "X":
                    x = v
                elif k == "Y":
                    y = v
                elif k == "Z":
                    z = v
                elif k == "E":
                    e = v
            pt = (x, y, z)
            extruding = e is not None and e > 0
            if not started:
                start.append(pt)
                if extruding:
                    started, n_ext = True, 1
            elif extruding:
                tail, n_ext = [], n_ext + 1
            else:
                tail.append(pt)
            cur["x"], cur["y"], cur["z"] = x, y, z

    def _stat(pts):
        xs = [p[0] for p in pts if p[0] is not None]
        ys = [p[1] for p in pts if p[1] is not None]
        zs = [p[2] for p in pts if p[2] is not None]
        L, prev = 0.0, None
        for p in pts:
            if prev and None not in (prev[0], prev[1], p[0], p[1]):
                L += math.hypot(p[0] - prev[0], p[1] - prev[1])
            prev = p
        return {"n": len(pts),
                "xmin": min(xs) if xs else None, "xmax": max(xs) if xs else None,
                "ymin": min(ys) if ys else None, "ymax": max(ys) if ys else None,
                "zmin": min(zs) if zs else None, "len_mm": round(L, 1)}

    st, en = _stat(start), _stat(tail)
    requires_empty = bool(st["n"]) and (st["zmin"] is None or st["zmin"] < CLEAR_HEIGHT_TO_ROD)
    return {"start": st, "end": en, "homing": homing, "extrusions": n_ext,
            "requires_empty_bed": requires_empty}


def check(gcode: str, slots: list[int], accept_any: list[int] | None = None,
          table: dict | None = None, sweep_lift: float = 0.0, allow_onbed: float | None = None,
          live_rack: dict | None = None) -> dict:
    accept_any = list(accept_any or [])
    # allow_onbed is the old parameter name from the 12-05 late-night "on-bed part height cap" version;
    # it is now equivalent to sweep_lift, the "tool-change lift allowance"
    if allow_onbed is not None:
        sweep_lift = float(allow_onbed)
    sweep_lift = float(sweep_lift or 0.0)
    p = parse_gcode(gcode)
    objs = list(p["objs"].values())
    h = p["header"]
    fails, warns, info = [], [], {}
    degenerate = bool(objs) and len(objs) > 1 and all(
        o["xmin"] == objs[0]["xmin"] and o["xmax"] == objs[0]["xmax"]
        and o["ymin"] == objs[0]["ymin"] and o["ymax"] == objs[0]["ymax"] for o in objs)
    if degenerate:
        warns.append("[collision] gcode has no per-object markers (common for by layer); inter-part distance and height-order cannot be checked mechanically, skipped (treated as a single part)")

    # ---- 1. by-object printing ----
    seq = (h.get("print_sequence") or "").strip()
    info["print_sequence"] = seq or "(not declared)"
    info["layer_single"] = False
    used_t_all = sorted({o["t"] for o in objs}) if objs else []
    layer_single = seq == "by layer" and len(used_t_all) <= 1
    info["layer_single"] = layer_single
    if seq != "by object":
        if layer_single:
            warns.append("[by-object] print_sequence=by layer (single-colour layered: all parts rise in step, there is no low-level sweep over printed parts, allowed)")
        else:
            fails.append(f"[by-object] print_sequence={seq or '(empty)'} is not by object (would become hundreds of layer-by-layer tool changes)")

    # ---- 2. support ----
    total_support = sum(o["support"] for o in objs)
    info["support_segments"] = total_support
    info["support_per_object"] = {o["name"]: o["support"] for o in objs}
    if total_support == 0:
        warns.append("[support] no support segments at all in the gcode; if the model has overhangs, confirm it really needs none")
    elif len(objs) > 1 and total_support < len(objs):
        warns.append(f"[support] only {total_support} support segment(s) covering {len(objs)} parts; confirm the overhanging parts are covered")

    # ---- 3/4. spacing + collision (one geometry check, reported separately) ----
    pairs, min_gap = [], None
    for i in range(len(objs)):
        for j in range(i + 1, len(objs)):
            g, dx, dy = _gap(objs[i], objs[j])
            pairs.append({"a": objs[i]["name"], "b": objs[j]["name"],
                          "gap": round(g, 2), "dx": round(dx, 2), "dy": round(dy, 2)})
            min_gap = g if min_gap is None else min(min_gap, g)
            if (not degenerate) and (not layer_single) and g < CLEAR_RADIUS:
                fails.append(f"[collision] {objs[i]['name']} <-> {objs[j]['name']} plan-view gap {g:.1f}mm < {CLEAR_RADIUS}mm")
    info["pairs"] = pairs
    info["min_gap"] = round(min_gap, 2) if min_gap is not None else None

    # Height-order coupling: any part that is not the last one and is taller than the gantry clearance fails
    order_desc = []
    for idx, o in enumerate(objs):
        order_desc.append({"i": idx + 1, "name": o["name"], "t": o["t"], "zmax": round(o["zmax"], 2),
                           "support": o["support"],
                           "xy": [round(o["xmin"], 1), round(o["ymin"], 1), round(o["xmax"], 1), round(o["ymax"], 1)]})
        if (not degenerate) and (not layer_single) and seq == "by object" and idx < len(objs) - 1 and o["zmax"] > CLEAR_HEIGHT_TO_ROD:
            fails.append(f"[collision] part {idx+1} {o['name']} is {o['zmax']:.1f}mm tall > gantry clearance {CLEAR_HEIGHT_TO_ROD}mm, and parts follow it")
    info["order"] = order_desc

    if min_gap is not None:
        if min_gap < SOFT_GAP and min_gap >= CLEAR_RADIUS:
            warns.append(f"[spacing] tightest gap {min_gap:.1f}mm is below the layout safety line {SOFT_GAP}mm (Orca may tighten/warn on its own)")

    # ---- 5. colour (runs the three colour_map checks) ----
    colour = {}
    try:
        g = _cm.gate(gcode, slots, table=table, live_rack=live_rack, accept_any=accept_any)
        colour = {"ok": g.get("ok"), "fails": g.get("fails", []), "warns": g.get("warns", []),
                  "colours": g.get("colours"), "rack_source": g.get("rack_source")}
        fails += ["[colour] " + f_ for f_ in colour["fails"]]
        warns += colour["warns"]
    except Exception as e:
        fails.append(f"[colour] colour check failed: {type(e).__name__}: {e}")

    # ---- 6. bed sweep path (start diagonal / finish parking) ----
    sweep, requires_empty = None, False
    try:
        sweep = parse_sweep(gcode)
        st, en = sweep["start"], sweep["end"]
        maxz = max([o["zmax"] for o in objs] or [0.0])
        info["sweep"] = sweep
        if st["n"] > 1 and st["xmin"] is not None:
            warns.append(
                "[bed-sweep] start segment: %d moves concentrated in X%.1f-%.1f / Y%.1f-%.1f, lowest Z=%s; "
                "there is no visible homing segment in the gcode (the firmware and the cloud G9111 handle it), "
                "i.e. after homing the nozzle skims the bed surface straight to (%.1f, %.1f) — any residue on "
                "the bed gets scraped off; this job must start on an empty bed"
                % (st["n"], st["xmin"], st["xmax"], st["ymin"], st["ymax"], st["zmin"],
                   st["xmax"], st["ymax"]))
        if en["len_mm"] > 5.0 and en["zmin"] is not None and en["zmin"] < maxz:
            fails.append("[bed-sweep] finish at Z=%s (below part height %.1f) still travels %.1fmm, may scrape this job's own parts"
                         % (en["zmin"], maxz, en["len_mm"]))
        requires_empty = bool(sweep["requires_empty_bed"])
    except Exception as e:
        fails.append("[bed-sweep] sweep check failed: %s: %s" % (type(e).__name__, e))

    # ---- 7. tool-change sweep (locked in after the 2026-12-05 Shiliu-A crash; model in the comment at SWEEP_BAND_R in the header) ----
    # by-object + multi-tool: firmware tool change = the bed does not move and X travels left to the purge
    # position. Compute each tool change's sweep line from the user-described logic; parts already printed
    # on that line and taller than the nozzle's height at that moment are the ones that get hit.
    # sweep_lift > 0 means a human confirmed the firmware lifts before the sweep; only parts that would
    # pass once that lift is added are released, and the release is recorded.
    info["multi_tool"] = False
    info["change_sweep"] = None
    if (not degenerate) and (not layer_single) and seq == "by object" and len(objs) > 1:
        cs0 = change_sweep(objs, p["t_pos"], lift=0.0)
        if cs0["n_change"] > 0:
            cs = change_sweep(objs, p["t_pos"], lift=sweep_lift) if sweep_lift > 0 else cs0
            info["multi_tool"] = True
            info["n_change"] = cs0["n_change"]
            info["change_sweep"] = cs0
            for c0, c in zip(cs0["changes"], cs["changes"]):
                if c0.get("error"):
                    fails.append("[tool-change-sweep] tool change %d (after finishing %s): %s; the firmware tool-change path cannot be verified. "
                                 "A multi-colour by-object job is not sent unverified: make it single-colour, or change the order/layout and re-slice"
                                 % (c0["k"], c0["after"], c0["error"]))
                    continue
                where = "the nozzle at (X%.1f, Y%.1f, Z%.2f) travels left to the purge position" % (c0["x"], c0["y"], c0["z"])
                head = "tool change %d (after finishing %s, T%d->T%d)" % (c0["k"], c0["after"], c0["t_from"], c0["t_to"])
                hit_names = {h_["name"] for h_ in c["hits"]}
                if c0["hits"] and any(h_["name"] in hit_names for h_ in c0["hits"]):
                    # offer an actionable way out: can changing only the order, not the positions, avoid it
                    alts = safe_orders(objs)
                    info["safe_orders"] = alts
                    if alts:
                        parts = []
                        for m, al in enumerate(alts[:2]):
                            parts.append("%d) %s (%d tool changes)" % (m + 1, " -> ".join(["#%d" % (k + 1) for k in al["order"]]), al["n_change"]))
                        fails.append("[tool-change-sweep] keeping the positions and changing only the print order avoids it; workable orders (fewest tool changes first, # is the current part index, more under check 7):" + "  |  ".join(parts))
                    else:
                        fails.append("[tool-change-sweep] no order avoids it (%d parts all enumerated): the positions must change — put the tall part at the far right of its Y band, "
                                     "or on its own Y line, or split it into its own single-colour job printed last" % len(objs))
                for h_ in c0["hits"]:
                    if h_["name"] in hit_names:
                        fails.append("[tool-change-sweep] %s: %s would hit the already-printed %s (height %.1fmm, clearance %.1fmm). "
                                     "Move this part to the right of that line / onto another Y line, or schedule it last with its same-colour parts adjacent, then re-slice%s"
                                     % (head, where, h_["name"], h_["zmax"], h_["clear"],
                                        "" if h_["dy"] == 0 else " (the sweep line passes %.1fmm beside it, counted with the %.0fmm head overhang)"
                                        % (h_["dy"], SWEEP_BAND_R)))
                    else:
                        warns.append("[tool-change-sweep] manual release: %s: %s passes the already-printed %s (height %.1fmm, clearance %.1fmm); "
                                     "re-checked with your confirmed lift allowance of %.1fmm the clearance is %.1fmm"
                                     % (head, where, h_["name"], h_["zmax"], h_["clear"], sweep_lift,
                                        h_["clear"] + sweep_lift))
            info["change_sweep"] = cs

    ok = not fails
    return {"ok": ok, "gcode": os.path.basename(gcode), "slots": slots,
            "accept_any": accept_any, "sweep_lift": sweep_lift, "fails": fails, "warns": warns, "info": info,
            "colour": colour, "sweep": sweep, "requires_empty_bed": requires_empty}


def main():
    try:  # Windows consoles default to cp1252
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("gcode")
    ap.add_argument("--slots", required=True, help="physical slot for T i (0-based), e.g. 3,0,2")
    ap.add_argument("--accept-any", default="", help="T numbers whose colour mismatch is allowed (comma-separated), e.g. 0")
    ap.add_argument("--declare", default="", help='ad-hoc slot colour declaration, 1-based: "1=#FFFFFF,2=#DCF478"')
    ap.add_argument("--sweep-lift", type=float, default=0.0,
                    help="height in mm the firmware lifts before the tool-change sweep, confirmed by a human (default 0 = assume no lift). Only parts whose clearance is enough once this lift is added are released, and it is recorded")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.declare:
        _cm.main(["--declare", a.declare])
    slots = [int(x) for x in a.slots.split(",") if x.strip()]
    anyt = [int(x) for x in a.accept_any.split(",") if x.strip()]
    r = check(a.gcode, slots, anyt, sweep_lift=a.sweep_lift)
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r["ok"] else 2
    print(f"\n=== Pre-print checks: {r['gcode']} ===")
    print(f"1) by-object   : {'OK' if (r['info']['print_sequence'] == 'by object' or r['info'].get('layer_single')) else 'FAIL'}  ({r['info']['print_sequence']}{' single-colour by-layer' if r['info'].get('layer_single') else ''})")
    print(f"2) support     : {r['info']['support_segments']} segments  {r['info']['support_per_object']}")
    print(f"3) spacing     : tightest {r['info']['min_gap']}mm (safety line {SOFT_GAP} / hard line {CLEAR_RADIUS})")
    for p in r["info"]["pairs"]:
        print(f"              {p['a']} <-> {p['b']}: {p['gap']}mm (dx {p['dx']}, dy {p['dy']})")
    print("4) collision/order:")
    for o in r["info"]["order"]:
        print(f"              {o['i']}. {o['name']} T{o['t']} height {o['zmax']}mm support {o['support']}seg XY{o['xy']}")
    print(f"5) colour      : {r['colour'].get('ok')}  {r['colour'].get('colours')}  slot source={r['colour'].get('rack_source')}")
    sw = r.get("sweep") or {}
    st, en = sw.get("start") or {}, sw.get("end") or {}
    print(f"6) bed sweep   : start {st.get('n')} moves lowest Z={st.get('zmin')} "
          f"X{st.get('xmin')}~{st.get('xmax')} Y{st.get('ymin')}~{st.get('ymax')} | "
          f"finish {en.get('len_mm')}mm Z={en.get('zmin')}")
    print(f"               -> empty bed required: {'yes' if r.get('requires_empty_bed') else 'no'}"
          f" (if yes, skipping the vision check requires a clean_confirmed attestation)")

    if r["info"].get("multi_tool"):
        cs = r["info"].get("change_sweep") or {}
        print("7) tool-change sweep: multi-colour by-object, %d tool changes in total (bed does not move, X travels left to the purge position)%s"
              % (cs.get("n_change", 0), (", lift allowance %smm confirmed by a human" % a.sweep_lift) if a.sweep_lift else ""))
        for c in cs.get("changes", []):
            if c.get("error"):
                print("              tool change %d, after finishing %s: tool-change point cannot be located" % (c["k"], c["after"]))
                continue
            worst = min(c["onpath"], key=lambda o: o["clear"]) if c["onpath"] else None
            if worst is None:
                print("              tool change %d, after finishing %s: nozzle (X%.0f, Y%.0f, Z%.2f), no printed parts to its left  OK"
                      % (c["k"], c["after"], c["x"], c["y"], c["z"]))
            else:
                print("              tool change %d, after finishing %s: nozzle (X%.0f, Y%.0f, Z%.2f), tightest clearance on the line = %s (height %smm) clearance %.1fmm  %s"
                      % (c["k"], c["after"], c["x"], c["y"], c["z"], worst["name"], worst["zmax"], worst["clear"],
                         "<- will hit" if c["hits"] else "OK"))
        alts = r["info"].get("safe_orders") or []
        for m, al in enumerate(alts[:6]):
            print("              workable order %d: %s (%d tool changes)  # = the part index from line 4"
                  % (m + 1, " -> ".join(["#%d" % (k + 1) for k in al["order"]]), al["n_change"]))
    else:
        print("7) tool-change sweep: not applicable (single-colour by-object or single-colour by-layer, no tool changes)")
    for w in r["warns"]:
        print("  WARN " + w)
    for f_ in r["fails"]:
        print("  FAIL " + f_)
    print("=== Verdict:", "PASS safe to send" if r["ok"] else "REFUSE do not send", "===\n")
    return 0 if r["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
