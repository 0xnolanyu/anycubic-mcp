# -*- coding: utf-8 -*-
"""Tool-change sweep model calibration: pull the full cloud print history and, for every archived multi-colour by-object job,
replay the nozzle position at the moment of each tool change and compute req = h_j - z_at_T: how far the tallest already-printed
part on the leftward sweep path rises above the nozzle.  finished(100%) & req>0.4  -> the firmware lifts before a tool change (LIFT >= req);
stopped midway   & req>0.4  -> if it stopped by crashing, then LIFT < req.
Usage: python fc_calib.py            (pull history + calibrate; results are written to _tmp3d/fc_calib.json)
"""
import glob, io, json, os, re, sys, time
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
WS = os.environ.get("KX_WS") or os.getcwd()   # workspace root (holds 01_打印记录/ 00_待打印/ _tmp3d/)
import print_gate as pg

TMP = os.path.join(WS, "_tmp3d")
R_BAND = 20.0      # parts within 20mm on either side of the nozzle count as being on this Y band (print-head width margin)


def _cloud():
    """Cloud client from the installed anycubic-mcp package (config: ~/.anycubic-mcp/config.toml)."""
    src = os.path.join(os.path.dirname(HERE), "src")
    if os.path.isdir(src):
        sys.path.insert(0, src)
    from anycubic_mcp import cloud as _cloud, config as _config
    cfg = _config.load()
    return _cloud.AnycubicCloud(cfg["token"], printer_id=int(cfg["printer_id"]))


def pull_history():
    cl = _cloud()
    rows = []
    for page in (1, 2, 3, 4):
        try:
            h = cl.call("get", "/v2/project/printHistory", params={"page": page, "limit": "50"}).get("data") or []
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
    """Strip suffixes the cloud adds: (3) / .gcode.gcode. Suffixes like _单件 are left untouched."""
    n = (name or "").strip()
    if not n.endswith(".gcode"):
        n += ".gcode"                      # cloud history names come without the extension
    n = re.sub(r"\(\d+\)(?=\.gcode$)", "", n)   # strip the re-upload suffix (3)
    if n.endswith(".gcode.gcode"):
        n = n[:-6]
    return n


def replay(path):
    """Return objs (print order) and the nozzle coordinates at the moment of each tool change."""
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
            res.append({"after": objs[i]["name"], "error": "T/coordinates mismatch t=%s" % st["t"]})
            continue
        req, who = -9e9, None
        for j in range(i + 1):
            oj = objs[j]
            if oj["ymax"] + R_BAND < st["y"] or oj["ymin"] - R_BAND > st["y"]:
                continue                       # not on this scan line
            if oj["xmin"] > st["x"]:
                continue                       # to the right of the start point
            d = oj["zmax"] - st["z"]
            if d > req:
                req, who = d, oj["name"]
        res.append({"after": objs[i]["name"], "t_next": objs[i + 1]["t"], "x": round(st["x"], 1), "y": round(st["y"], 1),
                    "z": round(st["z"], 2), "req": (round(req, 2) if who else None), "who": who})
    return {"objs": objs, "changes": res}


if __name__ == "__main__":
    hist = pull_history()
    print("cloud history: %d entries" % len(hist))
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
        done = (h["status"] in (2, "2"))          # print_status 2=finished, 3=stopped midway (this endpoint returns no progress)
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
        flag = "done" if r["done"] else "stop/%s%%" % r["progress"]
        det = "; ".join("after %s z=%.2f y=%.0f need-lift=%s(%s)" % (c["after"][:12], c["z"], c["y"], c["req"], (c["who"] or "")[:10])
                        for c in r["changes"] if "error" not in c)
        print("%-3s %-50s %s -> %s | %s" % (flag, r["name"][:50], r["start"], r["end"], det))
    print("\nfinished with no lift required, job count:", stat["finished_ok"])
    print("finished but the model required a lift (-> lower bound on LIFT):", sorted(stat["finished_req"]))
    print("stopped midway and the model required a lift (-> upper bound on LIFT if it was a crash stop):", sorted(stat["stopped_req"]))
    print("history entries with no local gcode found:", stat["nomatch"])
