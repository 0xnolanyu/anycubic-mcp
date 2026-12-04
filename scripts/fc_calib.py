# -*- coding: utf-8 -*-
"""换料横扫模型标定：拉全量云端打印历史 + 逐个多色逐件档回放「换料瞬间喷嘴位置」，
算每次换料「向左横扫路径上最高的已打件」相对喷嘴高度的差 req = h_j - z_at_T。
  打完(finished 100%) 且 req>0.4  → 说明固件换料前有抬升 LIFT ≥ req
  中途停掉(stopped)   且 req>0.4  → 若是撞停，则 LIFT < req
用法: python _fc_calib.py            (拉历史 + 标定, 结果写 _tmp3d/fc_calib.json)
"""
import glob, io, json, os, re, sys, time
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
WS = os.environ.get("KX_WS") or os.getcwd()   # 工作区根（含 01_打印记录/ 00_待打印/ _tmp3d/）
import print_gate as pg

TMP = os.path.join(WS, "_tmp3d")
R_BAND = 20.0      # 喷嘴两侧各 20mm 内的件视为在这条 Y 带上（打印头宽度余量）


def pull_history():
    import kx_mcp_server as k
    rows = []
    for page in (1, 2, 3, 4):
        try:
            h = k._api("get", "/v2/project/printHistory", params={"page": page, "limit": "50"}).get("data") or []
        except Exception as e:
            print("history page %d err: %s" % (page, str(e)[:120])); break
        if not h:
            break
        rows.extend(h)
        if len(h) < 50:
            break
    out = []
    for x in rows:
        f = lambda t: time.strftime("%m-%d %H:%M", time.localtime(int(t))) if t else None
        out.append({"name": x.get("gcode_name") or x.get("name") or "", "status": x.get("print_status"),
                    "progress": x.get("progress"), "start": f(x.get("create_time")), "end": f(x.get("end_time")),
                    "time": x.get("print_time") or x.get("print_total_time"), "task": x.get("task_id") or x.get("id")})
    io.open(os.path.join(TMP, "hist_full.json"), "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False, indent=1))
    return out


def local_index():
    idx = {}
    for f in glob.glob(os.path.join(WS, "01_打印记录", "**", "*.gcode"), recursive=True) + \
            glob.glob(os.path.join(WS, "00_待打印", "*.gcode")):
        idx[os.path.basename(f)] = f
    return idx


def norm(name):
    """去掉云端加的后缀：(3) / .gcode.gcode / _单件 之类不动。"""
    n = (name or "").strip()
    if not n.endswith(".gcode"):
        n += ".gcode"                      # 云端历史名不带后缀
    n = re.sub(r"\(\d+\)(?=\.gcode$)", "", n)   # 去掉重传后缀 (3)
    if n.endswith(".gcode.gcode"):
        n = n[:-6]
    return n


def replay(path):
    """返回 objs(打印顺序) 与每次换料瞬间的喷嘴坐标。"""
    p = pg.parse_gcode(path)
    objs = list(p["objs"].values())
    seq = p["header"].get("print_sequence", "")
    used = sorted({o["t"] for o in objs})
    multi = seq == "by object" and len(used) > 1 and len(objs) > 1
    if not multi:
        return None
    tstates = []
    x = y = z = None
    num = r"(-?(?:\d+\.?\d*|\.\d+))"
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s or s[0] == ";":
                continue
            if s[0] == "T" and s[1:].isdigit():
                tstates.append({"t": int(s[1:]), "x": x, "y": y, "z": z})
                continue
            if s[:2] in ("G0", "G1"):
                for ax, cur in (("X", "x"), ("Y", "y"), ("Z", "z")):
                    m = re.search(r"[%s]%s" % (ax, num), s)
                    if m:
                        v = float(m.group(1))
                        if ax == "X": x = v
                        elif ax == "Y": y = v
                        else: z = v
    changes = [i for i in range(len(objs) - 1) if objs[i]["t"] != objs[i + 1]["t"]]
    res = []
    for n, i in enumerate(changes):
        st = tstates[n + 1] if len(tstates) > n + 1 else {"t": None, "x": None, "y": None, "z": None}
        if st["t"] != objs[i + 1]["t"] or st["y"] is None or st["z"] is None:
            res.append({"after": objs[i]["name"], "error": "T/坐标对不上 t=%s" % st["t"]})
            continue
        req, who = -9e9, None
        for j in range(i + 1):
            oj = objs[j]
            if oj["ymax"] + R_BAND < st["y"] or oj["ymin"] - R_BAND > st["y"]:
                continue                       # 不在这条扫描线上
            if oj["xmin"] > st["x"]:
                continue                       # 在起点右边
            d = oj["zmax"] - st["z"]
            if d > req:
                req, who = d, oj["name"]
        res.append({"after": objs[i]["name"], "t_next": objs[i + 1]["t"], "x": round(st["x"], 1), "y": round(st["y"], 1),
                    "z": round(st["z"], 2), "req": (round(req, 2) if who else None), "who": who})
    return {"objs": objs, "changes": res}


if __name__ == "__main__":
    hist = pull_history()
    print("云端历史 %d 条" % len(hist))
    idx = local_index()
    stat = {"finished_ok": 0, "finished_req": [], "stopped_req": [], "nomatch": 0}
    rows = []
    for h in hist:
        nm = norm(h["name"])
        f = idx.get(nm)
        if not f:
            stat["nomatch"] += 1
            continue
        try:
            r = replay(f)
        except Exception as e:
            print("ERR", nm, e); continue
        if not r:
            continue
        reqs = [c["req"] for c in r["changes"] if c.get("req") is not None and c["req"] > 0.4]
        worst = max(reqs) if reqs else None
        done = (h["status"] in (2, "2"))          # print_status 2=打完 3=中途停（本接口不回 progress）
        key = "finished_req" if done else "stopped_req"
        if worst is None:
            if done:
                stat["finished_ok"] += 1
        else:
            stat[key].append(worst)
        rows.append({"name": nm, "status": h["status"], "progress": h["progress"], "start": h["start"], "end": h["end"],
                     "done": done, "worst_req": worst, "changes": r["changes"]})
    io.open(os.path.join(TMP, "fc_calib.json"), "w", encoding="utf-8").write(json.dumps(rows, ensure_ascii=False, indent=1))
    for r in rows:
        flag = "打完" if r["done"] else "停/%s%%" % r["progress"]
        det = "; ".join("%s后 z=%.2f y=%.0f 需抬升=%s(%s)" % (c["after"][:12], c["z"], c["y"], c["req"], (c["who"] or "")[:10])
                        for c in r["changes"] if "error" not in c)
        print("%-3s %-50s %s → %s | %s" % (flag, r["name"][:50], r["start"], r["end"], det))
    print("\n打完且无需抬升的单数:", stat["finished_ok"])
    print("打完但模型要求抬升(→ LIFT 下界):", sorted(stat["finished_req"]))
    print("中途停且模型要求抬升(→ 若是撞停则 LIFT 上界):", sorted(stat["stopped_req"]))
    print("历史里找不到本地 gcode 的条数:", stat["nomatch"])
