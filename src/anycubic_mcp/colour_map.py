#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""colour_map.py —— mechanical alignment of parts <-> colours <-> material slots, and the pre-send gate.

Design principles (finalized after the 2026-11-19 incident review):
  There is exactly one authoritative source for colour requirements: **the metadata of the
  original 3mf project**
      Metadata/model_settings.config    the extruder number of every object/part
      Metadata/project_settings.config  the filament_colour array (number -> hex)
  Interpret those once, write the sidecar `<gcode>.colourmap.json`, then look everything
  up in the table from there on — no stage re-translates numbers.

Three pre-send checks (any mismatch is a REFUSE):
  A part name: every EXCLUDE_OBJECT_START part name in the gcode must exist in the sidecar
  B part colour: the T number that part uses in the gcode -> header filament_colour[T] == the sidecar's expected hex
  C slot colour: T i maps to physical slot slots[i] (0-based) -> that slot's actual material colour == the sidecar's expected hex
      (slot colour prefers the manual declaration in rack_actual.json, then the cloud kx_rack; any mismatch is a REFUSE)

Usage:
  # 1) build the table (paste it into the send report)
  python colour_map.py --3mf "原始向日葵01+-+副本.3mf" --objects stl_5,stl_8

  # 2) after slicing, write the sidecar (the expectation: which part must be which colour)
  python colour_map.py --3mf X.3mf --gcode X.gcode --write-sidecar

  # 3) pre-send check (kx_send calls the same function internally)
  python colour_map.py --gate X.gcode --slots 1,3

  # 4) manually declare the real rack slots (the cloud colour is metadata and often lags behind a spool change)
  python colour_map.py --declare "1=#FF8000,2=#DCF478"
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

# Slots whose real colour an operator declared by hand, overriding what the
# cloud reports for the rack. Lives in the config folder; override with
# ANYCUBIC_RACK_ACTUAL.


def rack_actual_path() -> str:
    from .config import load
    return os.environ.get("ANYCUBIC_RACK_ACTUAL") or os.path.join(load()["home"], "rack_actual.json")


# ---------------------------------------------------------------- colour helpers
def norm_hex(h: str) -> str:
    h = (h or "").strip().upper()
    if not h.startswith("#"):
        h = "#" + h
    return h[:7]


def hex_dist(a: str, b: str) -> float:
    """Euclidean RGB distance between two colours (0-441)."""
    a, b = norm_hex(a), norm_hex(b)
    try:
        ar, ag, ab = int(a[1:3], 16), int(a[3:5], 16), int(a[5:7], 16)
        br, bg, bb = int(b[1:3], 16), int(b[3:5], 16), int(b[5:7], 16)
    except Exception:
        return 999.0
    return ((ar - br) ** 2 + (ag - bg) ** 2 + (ab - bb) ** 2) ** 0.5


def same_colour(a: str, b: str, tol: float = 40.0) -> bool:
    return hex_dist(a, b) <= tol


# ---------------------------------------------------------------- 3mf -> table
def read_3mf_palette(path: str) -> list[str]:
    z = zipfile.ZipFile(path)
    cfg = json.loads(z.read("Metadata/project_settings.config").decode("utf-8", "ignore"))
    return [norm_hex(c) for c in cfg.get("filament_colour", [])]


def build_table(path: str) -> dict[str, dict]:
    """Return {part name: {"extruder": n, "hex": "#RRGGBB", "source": path}}"""
    z = zipfile.ZipFile(path)
    palette = read_3mf_palette(path)
    root = ET.fromstring(z.read("Metadata/model_settings.config").decode("utf-8", "ignore"))
    table: dict[str, dict] = {}

    def put(name: str, ext: str | None):
        if not name or not ext:
            return
        try:
            idx = int(ext) - 1
        except ValueError:
            return
        if not (0 <= idx < len(palette)):
            return
        # keep the first entry for duplicate names (same colour)
        table.setdefault(name, {"extruder": int(ext), "hex": palette[idx], "source": os.path.basename(path)})

    for obj in root.findall("object"):
        metas = {m.get("key"): m.get("value") for m in obj.findall("metadata")}
        put(metas.get("name"), metas.get("extruder"))
        for p in obj.findall("part"):
            pm = {m.get("key"): m.get("value") for m in p.findall("metadata")}
            put(pm.get("name"), pm.get("extruder") or metas.get("extruder"))
    return table


# ---------------------------------------------------------------- gcode parsing
_OBJ_RE = re.compile(r"EXCLUDE_OBJECT_START NAME=(\S+)")
_T_RE = re.compile(r"^T(\d+)\b")
_COL_RE = re.compile(r"^;\s*filament_colour\s*=\s*(.+)$")


def normalise_object(name: str) -> str:
    """Strip the `_id_N_copy_N` suffix the slicer appends, e.g. `name.stl_5_id_0_copy_0` -> `name.stl_5`."""
    return re.sub(r"_id_\d+_copy_\d+$", "", name.strip())


def parse_gcode(path: str) -> dict:
    """Return {objects: {part name: set of T numbers}}, filament_colour: [hex]"""
    objects: dict[str, set] = {}
    colours: list[str] = []
    cur_t = 0
    cur_obj: str | None = None
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if not colours:
                m = _COL_RE.match(line)
                if m:
                    colours = [norm_hex(c) for c in m.group(1).split(";") if c.strip()]
                    continue
            m = _OBJ_RE.search(line)
            if m:
                cur_obj = m.group(1)
                objects.setdefault(cur_obj, set()).add(cur_t)
                continue
            if re.match(r";?EXCLUDE_OBJECT_END", line):
                cur_obj = None
                continue
            m = _T_RE.match(line)
            if m:
                cur_t = int(m.group(1))
                if cur_obj:
                    objects[cur_obj].add(cur_t)
                continue
            if cur_obj is not None and ("G1 " in line or "G0 " in line) and " E" in line:
                objects[cur_obj].add(cur_t)
    return {"objects": {k: sorted(v) for k, v in objects.items()}, "filament_colour": colours}


# ---------------------------------------------------------------- slot-colour ground truth
def load_rack_actual() -> dict[int, str]:
    path = rack_actual_path()
    if not os.path.exists(path):
        return {}
    try:
        d = json.load(open(path, encoding="utf-8"))
        return {int(k): norm_hex(v) for k, v in d.items()}
    except Exception:
        return {}


def save_rack_actual(pairs: dict[int, str]) -> str:
    path = rack_actual_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({str(k): norm_hex(v) for k, v in pairs.items()}, fh, ensure_ascii=False, indent=1)
    return path


def rack_colours(live: dict[int, str] | None = None) -> tuple[dict[int, str], str]:
    """0-based slot -> hex. Manual declaration first, else the cloud, else empty. Returns (mapping, source description)."""
    actual = load_rack_actual()
    if actual:
        return actual, "manual declaration rack_actual.json"
    if live:
        return {int(k): norm_hex(v) for k, v in live.items()}, "cloud kx_rack (may lag after a spool change)"
    return {}, "none"


# ---------------------------------------------------------------- the gate
def gate(gcode: str, slots: list[int], table: dict[str, dict] | None = None,
         live_rack: dict[int, str] | None = None, tol: float = 40.0,
         accept_any: list[int] | None = None) -> dict:
    """The three checks. With no table, fall back to the sidecar `<gcode>.colourmap.json`."""
    side = gcode + ".colourmap.json"
    if table is None and os.path.exists(side):
        table = json.load(open(side, encoding="utf-8")).get("objects", {})
        if isinstance(table, list):          # the sidecar written by slice_model.py is an id/ext list without part names
            table = {}
    table = table or {}
    parsed = parse_gcode(gcode)
    objs, colours = parsed["objects"], parsed["filament_colour"]
    fails, warns = [], []

    if not table:
        warns.append("no sidecar/table: only slot colours can be checked, not 'part <-> colour'")
    if not colours:
        fails.append("no filament_colour in the gcode header")

    # A part names + B part colours
    for name, ts in objs.items():
        if not ts:
            continue
        exp = table.get(name) or table.get(normalise_object(name))
        if table and not exp:
            fails.append(f"A part name not in table: {name} (appears in the gcode but not in the original project / name differs)")
            continue
        if exp:
            for t in ts:
                if t >= len(colours):
                    fails.append(f"B T{t} is beyond the filament_colour length({len(colours)}) [{name}]")
                elif not same_colour(colours[t], exp["hex"], tol):
                    fails.append(f"B part colour mismatch: {name} uses T{t}={colours[t]}, the original project requires {exp['hex']}")

    # C slot colours (check only the T numbers actually used in the gcode; unused T numbers are skipped to avoid false alarms)
    rack, rack_src = rack_colours(live_rack)
    if rack:
        used_t = sorted({t for ts in objs.values() for t in ts})
        if not used_t:
            used_t = list(range(min(len(slots), len(colours))))
        for t in used_t:
            if t >= len(slots) or t >= len(colours):
                continue
            s = slots[t]
            want = colours[t]
            got = rack.get(s)
            if got is None:
                warns.append(f"C slot {s}(T{t}) has no actual colour record ({rack_src}), skipped")
            elif not same_colour(got, want, tol):
                if t in (accept_any or []):
                    warns.append(f"C slot-colour exception released: T{t} uses slot {s}={got}, design colour {want} (listed in accept_any)")
                else:
                    fails.append(f"C slot colour mismatch: T{t} uses slot {s}={got}, but that T is {want} in the gcode")
    else:
        warns.append("C no ground-truth slot colours (run --declare or read the cloud first); the slot-colour step was not checked")

    return {"ok": not fails, "fails": fails, "warns": warns,
            "rack_source": rack_src, "objects": sorted(objs), "slots": slots,
            "colours": colours, "table": table}


# ---------------------------------------------------------------- CLI
def main(argv=None):
    try:  # Windows consoles default to cp1252
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="3mf -> part/colour/slot mechanical alignment + pre-send gate")
    ap.add_argument("--3mf", dest="mf", help="the original 3mf project (the authoritative colour source)")
    ap.add_argument("--gcode", help="the gcode to check")
    ap.add_argument("--objects", help="list only these parts (comma-separated, short names like stl_5 accepted)")
    ap.add_argument("--slots", help="0-based slot list, comma-separated, slots[i] <-> T i")
    ap.add_argument("--write-sidecar", action="store_true", help="write the table to <gcode>.colourmap.json")
    ap.add_argument("--gate", metavar="GCODE", help="run only the pre-send check")
    ap.add_argument("--declare", help='manually declare the real rack slots, e.g. "1=#FF8000,2=#DCF478" (1-based slot numbers)')
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.declare:
        pairs = {}
        for item in a.declare.split(","):
            k, v = item.split("=")
            pairs[int(k.strip()) - 1] = norm_hex(v.strip())  # 1-based input -> 0-based storage
        p = save_rack_actual(pairs)
        print(json.dumps({"declared": {k + 1: v for k, v in pairs.items()}, "file": p}, ensure_ascii=False))
        return 0

    if a.gate:
        slots = [int(x) for x in a.slots.split(",")] if a.slots else [0]
        res = gate(a.gate, slots)
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        else:
            for f in res["fails"]:
                print("REFUSE " + f)
            for w in res["warns"]:
                print("WARN   " + w)
            print(("PASS   colour alignment OK" if res["ok"] else "REFUSE colour alignment failed") +
                  f"  [slot colour source: {res['rack_source']}]")
        return 0 if res["ok"] else 2

    if not a.mf:
        ap.error("missing --3mf")
    table = build_table(a.mf)
    if a.objects:
        want = [x.strip() for x in a.objects.split(",")]
        table = {k: v for k, v in table.items() if any(k.endswith(w) or k == w for w in want)}
    if a.gcode and a.write_sidecar:
        side = a.gcode + ".colourmap.json"
        json.dump({"objects": table, "source_3mf": os.path.abspath(a.mf)}, open(side, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        if not a.json:
            print("sidecar → " + side)
    if a.json:
        print(json.dumps(table, ensure_ascii=False, indent=1))
    else:
        for name, v in sorted(table.items()):
            print(f"{name:<32} ext {v['extruder']:<3} {v['hex']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
