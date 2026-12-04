#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""开打前五项自动检查（碰撞 / 支撑 / 逐件 / 间距 / 颜色）。

设计原则：全部由 gcode 实测数据判定，不看切片器"以为"的参数。
判定失败即拒绝发送（kx_send 已把它挂成第九查）。

用法：
  python print_gate.py <gcode> --slots 3,0,2 [--accept-any 0] [--declare "1=#8000FF,..."]
  python print_gate.py <gcode> --slots 3,0,2 --json     # 只输出 JSON（给程序用）
"""
from __future__ import annotations
import os, sys, os, re, json, math, argparse, collections

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# Orca/Anycubic 机器净空（extruder clearance for Kobra X）
CLEAR_RADIUS = 45.0        # 挤出机横向半径：两件平面最短距离须 >= 该值
CLEAR_HEIGHT_TO_ROD = float(os.environ.get("PRINT_GATE_HEIGHT_ROD", 30.0))  # 龙门净空。不要放宽：11-21 放宽到 200 后撞了横梁
# 2026-12-05 石榴A 撞机：26.1mm 高件先打、留在床上，第 3 次换料时被固件换料动作撞到。
# 换料动作的路线/高度不在 gcode 里，无法机械核对 → 多色逐件单里，换料时还留在床上的件
# 高过此值一律拒发，除非显式 allow_onbed（人工放行，留痕）。10mm 是保守取值，不是实测值。
MULTI_TOOL_ONBED_MAX = float(os.environ.get("PRINT_GATE_MULTI_ONBED", 10.0))
SOFT_GAP = 60.0            # 我们自己的排版安全线（Orca 实测 60 会报"太近"，80 通过）


def _f(s, key):
    try:
        return float(s.split(key)[1].split()[0])
    except Exception:
        return None


def parse_gcode(path: str) -> dict:
    """逐对象抽取：XY 范围、最高 Z、支撑段数、所属 T、出现顺序。"""
    objs = collections.OrderedDict()
    cur = None
    last_t = 0
    header = {}
    keep_keys = ("print_sequence", "filament_colour", "layer_height", "initial_layer_print_height",
                 "nozzle_temperature", "hot_plate_temp", "total layer number", "printable_area",
                 "enable_support", "brim_type", "brim_width")
    t_seq = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if s.startswith(";") and "=" in s:
                k, _, v = s[1:].partition("=")
                k = k.strip(); v = v.strip()
                if k in keep_keys and k not in header:
                    header[k] = v
            m = re.match(r"^T(\d+)$", s)
            if m:
                last_t = int(m.group(1)); t_seq.append(last_t)
                continue
            if s.startswith("EXCLUDE_OBJECT_START"):
                name = s.split("NAME=")[-1].strip()
                if name not in objs:
                    objs[name] = {"name": name, "t": last_t, "zmax": 0.0, "z_last": 0.0, "support": 0,
                                  "xmin": 9e9, "xmax": -9e9, "ymin": 9e9, "ymax": -9e9}
                cur = objs[name]
                continue
            if s.startswith("EXCLUDE_OBJECT_END"):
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
                    # 只在「挤出移动」时记 Z：空驶的抬升 Z 会把矮件误报成高件
                    cur["zmax"] = max(cur["zmax"], z if z is not None else cur.get("z_last", 0.0))
                if " E" in s:  # 只统计挤出移动，跳过空驶（by layer 下空驶会横跨整床）
                    x = _f(s, " X"); y = _f(s, " Y")
                    if x is not None:
                        cur["xmin"] = min(cur["xmin"], x); cur["xmax"] = max(cur["xmax"], x)
                    if y is not None:
                        cur["ymin"] = min(cur["ymin"], y); cur["ymax"] = max(cur["ymax"], y)
    return {"objs": objs, "header": header, "t_seq": t_seq}


def _gap(a, b):
    dx = max(b["xmin"] - a["xmax"], a["xmin"] - b["xmax"], 0.0)
    dy = max(b["ymin"] - a["ymax"], a["ymin"] - b["ymax"], 0.0)
    return math.hypot(dx, dy), dx, dy


def parse_sweep(path: str) -> dict:
    """起点/收尾横扫路径实测（第六项检查的数据源）。

    起点段 = EXECUTABLE_BLOCK_START 到第一次挤出之间的全部移动；收尾段 = 最后一次挤出之后的移动。
    这一段既不在换料点、也不在件间抬 Z 的覆盖里，正是"上一单的件留在床上，这一单开工把它剐了"的地方。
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
          table: dict | None = None, allow_onbed: float | None = None) -> dict:
    accept_any = list(accept_any or [])
    p = parse_gcode(gcode)
    objs = list(p["objs"].values())
    h = p["header"]
    fails, warns, info = [], [], {}
    degenerate = bool(objs) and len(objs) > 1 and all(
        o["xmin"] == objs[0]["xmin"] and o["xmax"] == objs[0]["xmax"]
        and o["ymin"] == objs[0]["ymin"] and o["ymax"] == objs[0]["ymax"] for o in objs)
    if degenerate:
        warns.append("[碰撞] gcode 无逐对象标记（by layer 常见），件间距离与高度-顺序无法机械核对，已跳过（视为单件）")

    # ---- 1. 逐件打印 ----
    seq = (h.get("print_sequence") or "").strip()
    info["print_sequence"] = seq or "(未声明)"
    info["layer_single"] = False
    used_t_all = sorted({o["t"] for o in objs}) if objs else []
    layer_single = seq == "by layer" and len(used_t_all) <= 1
    info["layer_single"] = layer_single
    if seq != "by object":
        if layer_single:
            warns.append("[逐件] print_sequence=by layer（单色逐层：三件同步升高，不存在低空横扫已打件的问题，放行）")
        else:
            fails.append(f"[逐件] print_sequence={seq or '(空)'}，不是 by object（会变成逐层换料上百次）")

    # ---- 2. 支撑 ----
    total_support = sum(o["support"] for o in objs)
    info["support_segments"] = total_support
    info["support_per_object"] = {o["name"]: o["support"] for o in objs}
    if total_support == 0:
        warns.append("[支撑] gcode 里没有任何支撑段；若模型有悬垂需确认是否真的不需要")
    elif len(objs) > 1 and total_support < len(objs):
        warns.append(f"[支撑] 只有 {total_support} 段支撑覆盖 {len(objs)} 件，确认悬垂件是否被覆盖")

    # ---- 3/4. 间距 + 碰撞（合并成几何检查，分开报）----
    pairs, min_gap = [], None
    for i in range(len(objs)):
        for j in range(i + 1, len(objs)):
            g, dx, dy = _gap(objs[i], objs[j])
            pairs.append({"a": objs[i]["name"], "b": objs[j]["name"],
                          "gap": round(g, 2), "dx": round(dx, 2), "dy": round(dy, 2)})
            min_gap = g if min_gap is None else min(min_gap, g)
            if (not degenerate) and (not layer_single) and g < CLEAR_RADIUS:
                fails.append(f"[碰撞] {objs[i]['name']} <-> {objs[j]['name']} 平面最短 {g:.1f}mm < {CLEAR_RADIUS}mm")
    info["pairs"] = pairs
    info["min_gap"] = round(min_gap, 2) if min_gap is not None else None

    # 高度-顺序耦合：任一"非最后一件"高过龙门净空即失败
    order_desc = []
    for idx, o in enumerate(objs):
        order_desc.append({"i": idx + 1, "name": o["name"], "t": o["t"], "zmax": round(o["zmax"], 2),
                           "support": o["support"],
                           "xy": [round(o["xmin"], 1), round(o["ymin"], 1), round(o["xmax"], 1), round(o["ymax"], 1)]})
        if (not degenerate) and (not layer_single) and seq == "by object" and idx < len(objs) - 1 and o["zmax"] > CLEAR_HEIGHT_TO_ROD:
            fails.append(f"[碰撞] 第 {idx+1} 件 {o['name']} 高 {o['zmax']:.1f}mm > 龙门净空 {CLEAR_HEIGHT_TO_ROD}mm，后面还有件")
    info["order"] = order_desc

    if min_gap is not None:
        if min_gap < SOFT_GAP and min_gap >= CLEAR_RADIUS:
            warns.append(f"[间距] 最紧 {min_gap:.1f}mm 低于排版安全线 {SOFT_GAP}mm（Orca 可能自行收紧/告警）")

    # ---- 5. 颜色（走 colour_map 三查）----
    colour = {}
    try:
        import colour_map as cm
        g = cm.gate(gcode, slots, table=table)
        colour = {"ok": g.get("ok"), "fails": g.get("fails", []), "warns": g.get("warns", []),
                  "colours": g.get("colours"), "rack_source": g.get("rack_source")}
        for f_ in colour["fails"]:
            tk = re.search(r"T(\d+)", f_)
            if tk and int(tk.group(1)) in accept_any:
                warns.append(f"[颜色] 已按例外放行 {f_}")
                continue
            fails.append("[颜色] " + f_)
        warns += colour["warns"]
    except Exception as e:
        fails.append(f"[颜色] 颜色核对执行失败: {type(e).__name__}: {e}")

    # ---- 6. 扫床路径（起点斜穿 / 收尾停放）----
    sweep, requires_empty = None, False
    try:
        sweep = parse_sweep(gcode)
        st, en = sweep["start"], sweep["end"]
        maxz = max([o["zmax"] for o in objs] or [0.0])
        info["sweep"] = sweep
        if st["n"] > 1 and st["xmin"] is not None:
            warns.append(
                "[扫床] 起点段 %d 次移动集中在 X%.1f-%.1f / Y%.1f-%.1f、最低 Z=%s；gcode 里没有可见的归零/归位段"
                "（由固件与云端 G9111 负责），即归位后喷嘴贴着床面直奔 (%.1f, %.1f) —— 床上任何残留都会被剐，"
                "本次开打要求空盘"
                % (st["n"], st["xmin"], st["xmax"], st["ymin"], st["ymax"], st["zmin"],
                   st["xmax"], st["ymax"]))
        if en["len_mm"] > 5.0 and en["zmin"] is not None and en["zmin"] < maxz:
            fails.append("[扫床] 收尾在 Z=%s（低于件高 %.1f）还走了 %.1fmm，可能剐到本单自己的件"
                         % (en["zmin"], maxz, en["len_mm"]))
        requires_empty = bool(sweep["requires_empty_bed"])
    except Exception as e:
        fails.append("[扫床] 扫描失败: %s: %s" % (type(e).__name__, e))

    # ---- 7. 换料时床上留件（2026-12-05 石榴A 撞机固化）----
    # 逐件 + 多工具：换料动作由固件执行，路线/高度不在 gcode 里。最后一次换料之前的件都还留在床上。
    info["multi_tool"] = False
    info["onbed_at_change"] = []
    if (not degenerate) and (not layer_single) and seq == "by object" and len(objs) > 1:
        n_change = sum(1 for i in range(len(objs) - 1) if objs[i]["t"] != objs[i + 1]["t"])
        last_change = max([i for i in range(len(objs) - 1) if objs[i]["t"] != objs[i + 1]["t"]], default=-1)
        if last_change >= 0:
            info["multi_tool"] = True
            info["n_change"] = n_change
            limit = MULTI_TOOL_ONBED_MAX if allow_onbed is None else float(allow_onbed)
            for i in range(last_change + 1):
                o = objs[i]
                info["onbed_at_change"].append({"i": i + 1, "name": o["name"], "zmax": round(o["zmax"], 2),
                                                "xy": [round(o["xmin"], 1), round(o["ymin"], 1),
                                                       round(o["xmax"], 1), round(o["ymax"], 1)]})
                if o["zmax"] > limit:
                    fails.append(
                        "[换料] 多色逐件单共 %d 次换料，第 %d 件 %s 高 %.1fmm 在换料时还留在床上，高过允许值 %.1fmm。"
                        "换料动作路线不在 gcode 里、查不了（12-05 石榴A 26.1mm 件被撞）；"
                        "高件请单独切成单色单最后打，或由人工显式放行(--allow-onbed)"
                        % (n_change, i + 1, o["name"], o["zmax"], limit))
                elif o["zmax"] > MULTI_TOOL_ONBED_MAX:
                    warns.append("[换料] 人工放行：第 %d 件 %s 高 %.1fmm 在换料时留在床上（allow_onbed=%.1f）"
                                 % (i + 1, o["name"], o["zmax"], limit))

    ok = not fails
    return {"ok": ok, "gcode": os.path.basename(gcode), "slots": slots,
            "accept_any": accept_any, "allow_onbed": allow_onbed, "fails": fails, "warns": warns, "info": info,
            "colour": colour, "sweep": sweep, "requires_empty_bed": requires_empty}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("gcode")
    ap.add_argument("--slots", required=True, help="T i 对应物理槽（0 基），如 3,0,2")
    ap.add_argument("--accept-any", default="", help="允许颜色不符的 T 号（逗号分隔），如 0")
    ap.add_argument("--declare", default="", help='临时声明槽色 1 基: "1=#FFFFFF,2=#DCF478"')
    ap.add_argument("--allow-onbed", type=float, default=None,
                    help="多色逐件单：人工放行『换料时床上留件』的高度上限 mm（默认 %.1f，超过即拒发）" % MULTI_TOOL_ONBED_MAX)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.declare:
        import subprocess
        subprocess.run([sys.executable, os.path.join(HERE, "colour_map.py"), "--declare", a.declare], check=False)
    slots = [int(x) for x in a.slots.split(",") if x.strip()]
    anyt = [int(x) for x in a.accept_any.split(",") if x.strip()]
    r = check(a.gcode, slots, anyt, allow_onbed=a.allow_onbed)
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r["ok"] else 2
    print(f"\n=== 开打前五项检查: {r['gcode']} ===")
    print(f"1) 逐件打印   : {'OK' if (r['info']['print_sequence'] == 'by object' or r['info'].get('layer_single')) else 'FAIL'}  ({r['info']['print_sequence']}{'，单色逐层' if r['info'].get('layer_single') else ''})")
    print(f"2) 支撑       : {r['info']['support_segments']} 段  {r['info']['support_per_object']}")
    print(f"3) 间距       : 最紧 {r['info']['min_gap']}mm（安全线 {SOFT_GAP} / 硬线 {CLEAR_RADIUS}）")
    for p in r["info"]["pairs"]:
        print(f"              {p['a']} <-> {p['b']}: {p['gap']}mm (dx {p['dx']}, dy {p['dy']})")
    print("4) 碰撞/顺序  :")
    for o in r["info"]["order"]:
        print(f"              {o['i']}. {o['name']} T{o['t']} 高 {o['zmax']}mm 支撑 {o['support']}段 XY{o['xy']}")
    print(f"5) 颜色       : {r['colour'].get('ok')}  {r['colour'].get('colours')}  槽源={r['colour'].get('rack_source')}")
    sw = r.get("sweep") or {}
    st, en = sw.get("start") or {}, sw.get("end") or {}
    print(f"6) 扫床路径   : 起点 {st.get('n')}次移动 最低Z={st.get('zmin')} "
          f"X{st.get('xmin')}~{st.get('xmax')} Y{st.get('ymin')}~{st.get('ymax')} | "
          f"收尾 {en.get('len_mm')}mm Z={en.get('zmin')}")
    print(f"               → 需要空盘开打: {'是' if r.get('requires_empty_bed') else '否'}"
          f"（是则跳过视觉必须给 clean_confirmed 凭证）")

    if r["info"].get("multi_tool"):
        ob = r["info"].get("onbed_at_change") or []
        lim = MULTI_TOOL_ONBED_MAX if a.allow_onbed is None else a.allow_onbed
        over = [x for x in ob if x["zmax"] > lim]
        print("7) 换料留件   : 多色逐件共 " + str(r["info"].get("n_change")) + " 次换料，换料时床上留有 "
              + ", ".join("%s(高%smm)" % (x["name"], x["zmax"]) for x in ob)
              + "  允许上限 %smm" % lim + ("  ← 超限" if over else ""))
    else:
        print("7) 换料留件   : 不适用（单色逐件或逐层单色，无换料）")
    for w in r["warns"]:
        print("  WARN " + w)
    for f_ in r["fails"]:
        print("  FAIL " + f_)
    print("=== 结论:", "PASS 可发送" if r["ok"] else "REFUSE 不可发送", "===\n")
    return 0 if r["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
