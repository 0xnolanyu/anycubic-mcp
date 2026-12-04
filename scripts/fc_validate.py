# -*- coding: utf-8 -*-
"""用 print_gate.change_sweep（换料横扫模型）回放全部历史多色逐件档，对照云端结局。"""
import glob, json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
WS = os.environ.get("KX_WS") or os.getcwd()   # 工作区根（含 01_打印记录/ 00_待打印/ _tmp3d/）
import print_gate as pg
sys.path.insert(0, os.path.join(HERE, "_fc_lib")) if os.path.isdir(os.path.join(HERE, "_fc_lib")) else None
import fc_calib as fc

hist = json.load(open(os.path.join(WS, "_tmp3d", "hist_full.json"), encoding="utf-8"))
idx = fc.local_index()
rows = []
for h in hist:
    f = idx.get(fc.norm(h["name"]))
    if not f:
        continue
    p = pg.parse_gcode(f)
    objs = list(p["objs"].values())
    seq = (p["header"].get("print_sequence") or "").strip()
    if seq != "by object" or len(objs) < 2 or len({o["t"] for o in objs}) < 2:
        continue
    cs = pg.change_sweep(objs, p["t_pos"], lift=0.0)
    if cs["n_change"] == 0:
        continue
    done = h["status"] in (2, "2")
    # 只看「更早打好的件」的净空（自身件顶面+0.4 属正常）
    worst, who, kc = None, None, None
    for c in cs["changes"]:
        for o in c.get("onpath", []):
            if o["own"]:
                continue
            if worst is None or o["clear"] < worst:
                worst, who, kc = o["clear"], o["name"], c["k"]
    pred_hit = worst is not None and worst < pg.SWEEP_MARGIN
    rows.append((done, pred_hit, worst, h["name"], h["start"], h["end"], who, kc, cs["n_change"], f))

print("%-4s %-5s %-8s %-46s %-11s %-11s %s" % ("结局", "预测", "最小净空", "文件", "开始", "结束", "路径上最矮的已打件"))
for done, hit, worst, name, st, en, who, kc, nc, f in sorted(rows, key=lambda r: (-(r[2] if r[2] is not None else 9e9))):
    print("%-4s %-5s %-8s %-46s %-11s %-11s %s" % ("打完" if done else "停", "撞" if hit else "OK",
          ("%.2f" % worst) if worst is not None else "无", name.replace(".gcode", "")[:46], st, en,
          ("%s 第%d次换料" % (who[:16], kc)) if who else ""))
tp = sum(1 for r in rows if r[1] and not r[0]); fn = sum(1 for r in rows if r[1] and r[0])
tn = sum(1 for r in rows if not r[1] and r[0]); fp = sum(1 for r in rows if not r[1] and not r[0])
print("\n合计 %d 单: 预测撞且中途停 %d | 预测撞但打完 %d | 预测安全且打完 %d | 预测安全但中途停 %d" % (len(rows), tp, fn, tn, fp))
for r in rows:
    if not r[1] and not r[0]:
        print("  [预测安全却中途停] %s %s→%s" % (r[3].replace(".gcode", ""), r[4], r[5]))
