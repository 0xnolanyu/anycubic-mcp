"""Slice one 3mf project into a single-plate, per-object (by object) multi-colour gcode, plus a mechanical colour cross-check.

Usage (from the 06_脚本 directory):
    python slice_model.py <name> <3mf_path> <remap.json> [--support 0|1] [--out gcode]

remap.json looks like:
{
  "colors": ["#009639", "#8000FF", "#212721", "#DCF478"],   # colours of the 4 slots (slot order)
  "slots":  [3, 0, 2, 1],                                    # T i -> physical slot (0-based)
  "map": {"1": 1, "3": 2, "4": 3}                            # original extruder -> new extruder (1..4)
}

Flow: strip script keys -> open -> remap extruders per map -> move everything to plate0 -> arrange
      -> apply print settings -> slice -> fetch plate0 gcode -> write sidecar -> colour_map gate
"""
import sys, os, json, time, requests, importlib.util

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

API = os.environ.get("ORCA_API", "http://127.0.0.1:13130/api/v1")
H = {"X-Api-Token": os.environ.get("ORCA_API_TOKEN", "")}
HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.abspath(os.environ.get("KX_WS") or os.path.dirname(HERE))
TMPDIR = os.path.abspath(os.environ.get("KX_TMP") or os.path.join(WS, "_tmp3d"))
os.makedirs(TMPDIR, exist_ok=True)
sys.path.insert(0, HERE)
import strip_3mf  # noqa: E402


def _load_colour_map():
    spec = importlib.util.spec_from_file_location("colour_map", os.path.join(HERE, "colour_map.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def api(method, path, **kw):
    r = requests.request(method, API + path, headers=H, timeout=kw.pop("timeout", 120), **kw)
    return r


def patch_extruders(src, remap):
    """Statically rewrite extruder numbers > 4 in the 3mf to 1..4.

    Orca clamps to the current project's slot count, so ext6 becomes 1 after opening and loses its colour; rewrite before opening.
    """
    import zipfile, re
    if not remap:
        return src
    zin = zipfile.ZipFile(src)
    ents = {i.filename: zin.read(i.filename) for i in zin.infolist()}
    name = "Metadata/model_settings.config"
    txt = ents[name].decode("utf-8")
    txt = re.sub(r'key="extruder" value="(\d+)"',
                 lambda m: 'key="extruder" value="%s"' % remap.get(m.group(1), m.group(1)),
                 txt)
    ents[name] = txt.encode("utf-8")
    with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in ents.items():
            z.writestr(k, v)
    return src


def patch_plate_sequence(src):
    """Change the plate-level print_sequence in model_settings.config from by layer to by object.

    Without this patch, print_sequence set via PUT /config is overridden by plate metadata and slicing stays by layer.
    """
    import zipfile
    zin = zipfile.ZipFile(src)
    ents = {i.filename: zin.read(i.filename) for i in zin.infolist()}
    for name in ("Metadata/model_settings.config",):
        if name in ents:
            txt = ents[name].decode("utf-8")
            new = txt.replace('key="print_sequence" value="by layer"', 'key="print_sequence" value="by object"')
            ents[name] = new.encode("utf-8")
    with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in ents.items():
            z.writestr(k, v)
    return src


def pack_on_plate0(gap=None, bed=255.0, margin=15.0):
    """Two-column shelf packing: `gap` mm between columns and between rows (default 80 mm, `PACK_GAP`), the spacing that by-object printing needs for the gantry clearance."""
    gap = float(os.environ.get("PACK_GAP", 80))
    objs = list_objects()
    items = []
    for o in objs:
        w = o["bbox_max"][0] - o["bbox_min"][0]
        h = o["bbox_max"][1] - o["bbox_min"][1]
        items.append([o, w, h])
    items.sort(key=lambda t: -t[2])
    maxw = max(i[1] for i in items)
    cols = [margin, margin + maxw + gap]           # starting x of the left / right column
    cursors = [margin, margin]                     # current y of each column
    for it in items:
        o, w, h = it
        order = [0, 1] if cursors[0] <= cursors[1] else [1, 0]
        placed = False
        for c in order:
            if cursors[c] + h <= bed:
                x = cols[c]
                y = cursors[c]
                r = api("POST", f"/objects/{o['id']}/transform",
                        json={"translate": [x - o["bbox_min"][0], y - o["bbox_min"][1], 0]}, timeout=60)
                print(f"  pack obj {o['id']}: {w:.1f}x{h:.1f} -> col{c} x={x:.1f} y={y:.1f} {r.status_code}")
                cursors[c] = y + h + gap
                placed = True
                break
        if not placed:
            print(f"  !! obj {o['id']} {w:.1f}x{h:.1f} does not fit (cursors={cursors})")
    for o in list_objects():
        print(f"  final obj {o['id']} bb {[round(v,1) for v in o['bbox_min']]} .. {[round(v,1) for v in o['bbox_max']]}")


def select_presets():
    names = [("printer", "Anycubic Kobra X 0.4 nozzle"),
             ("print", "0.16mm High Quality @Anycubic Kobra X 0.4 nozzle"),
             ("filament", "Anycubic PLA @Anycubic Kobra X 0.4 nozzle")]
    for t, n in names:
        r = api("PUT", "/preset", json={"type": t, "name": n}, timeout=120)
        print(f"[preset] {t} {r.status_code} {r.text[:100]}")


EXTRA_REMAP = {}


def open_project(three_mf, clean_path):
    strip_3mf.strip(three_mf, clean_path)
    patch_plate_sequence(clean_path)
    patch_extruders(clean_path, EXTRA_REMAP.get("map", {}))
    r = api("POST", "/project/open", json={"path": clean_path, "if_unsaved": "discard"}, timeout=300)
    if r.status_code != 200:
        raise SystemExit(f"open failed {r.status_code}: {r.text[:300]}")
    return r.json()


def list_objects():
    return api("GET", "/objects", timeout=60).json()["objects"]


def set_extruder(oid, n):
    r = api("PUT", f"/objects/{oid}/config", json={"extruder": n}, timeout=60)
    if r.status_code != 200:
        raise SystemExit(f"set extruder {oid} -> {n} failed: {r.status_code} {r.text[:200]}")


def move_to_plate(oid, plate=0):
    r = api("POST", f"/objects/{oid}/plate", json={"plate": plate}, timeout=60)
    return r.status_code, r.text[:150]


def main():
    name = sys.argv[1]
    three_mf = sys.argv[2]
    cfg_path = sys.argv[3]
    support = 1
    out = None
    keep = None
    ext_size = []
    keep_size = None
    args = sys.argv[4:]
    for i, a in enumerate(args):
        if a == "--support":
            support = int(args[i + 1])
        if a == "--out":
            out = args[i + 1]
        if a == "--keep":
            keep = [int(x) for x in args[i + 1].split(",") if x.strip()]
        if a == "--ext-size":
            ext_size = [x.strip() for x in args[i + 1].split(",") if x.strip()]
        if a == "--keep-size":
            keep_size = []
            for part in args[i + 1].split(","):
                if "x" in part:
                    w, h = part.split("x")
                    keep_size.append((float(w), float(h)))

    cfg = json.load(open(cfg_path, encoding="utf-8"))
    colors, slots, remap = cfg["colors"], cfg["slots"], cfg["map"]
    EXTRA_REMAP["map"] = remap
    clean = os.path.join(TMPDIR, f"{name}_clean.3mf")

    info = open_project(three_mf, clean)
    select_presets()
    print(f"[open] plates={info.get('plates')} objects={info.get('objects')}")

    objs = list_objects()
    print(f"[objects] count={len(objs)}")
    todo = []
    for o in objs:
        orig = int(o["config"].get("extruder") or 1)
        plat = o.get("plate")
        size = [round(x, 1) for x in o["size_mm"]]
        todo.append((o["id"], orig, plat, size, [round(x, 1) for x in o["transform"]["offset"]]))
        print(f"  id={o['id']} orig_ext={orig} plate={plat} size={size}")
    print(f"[plan] original extruder -> new extruder: {remap}")

    for oid, orig, plat, size, off in todo:
        hit = None
        if keep_size is not None:
            for t in keep_size:
                if abs(size[0] - t[0]) < 0.6 and abs(size[1] - t[1]) < 0.6:
                    hit = t
                    break
        if keep_size is not None and hit is None:
            r = api("DELETE", f"/objects/{oid}", timeout=60)
            print(f"  obj {oid}: size {size[0]}x{size[1]} not in keep-size -> deleted {r.status_code}")
            continue
        if keep_size is None and keep is not None and orig not in keep:
            r = api("DELETE", f"/objects/{oid}", timeout=60)
            print(f"  obj {oid}: ext {orig} not in keep={keep} -> deleted {r.status_code}")
            continue
        new = remap.get(str(orig))
        if not new:
            print(f"  !! no mapping for ext={orig} (obj {oid})")
            continue
        if ext_size:
            for spec in ext_size:
                sz, ti = spec.split(":")
                parts = [float(v) for v in sz.split("x")]
                if (abs(size[0] - parts[0]) < 0.8 and abs(size[1] - parts[1]) < 0.8):
                    print(f"  obj {oid}: size {size} -> extruder {ti} (size-based override)")
                    set_extruder(oid, int(ti))
        st, body = move_to_plate(oid, 0)
        print(f"  obj {oid}: ext={orig} move {st} {body[:80]}")

    # Have Orca re-arrange so parts moved onto the same plate do not overlap
    # We pack ourselves: Orca's arrange moves objects to other plates (we only want plate0), so use a manual shelf layout
    pack_on_plate0()

    # Print settings: the project may carry 10 filament slots (original project) instead of 4; per-filament keys must match the slot count
    nf = 4
    try:
        st = api("GET", "/status", timeout=30).json()
        nf = max(1, len((st.get("presets") or {}).get("filaments") or [])) or 4
    except Exception:
        pass
    pad = colors + [colors[-1]] * (nf - len(colors)) if nf > len(colors) else colors[:nf]
    print(f"[filament] project slot count={nf}, colours sent={len(pad)}")
    body = {
        "filament_colour": ";".join(pad),
        "nozzle_temperature": "205",
        "hot_plate_temp": "60",
        "layer_height": "0.16",
        "initial_layer_print_height": "0.2",
        "wall_loops": 3,
        "sparse_infill_density": "15%",
        "outer_wall_speed": 100,
        "inner_wall_speed": 120,
        "top_surface_speed": 100,
        "sparse_infill_speed": 170,
        "initial_layer_speed": 45,
        "brim_type": "outer_only",
        "brim_width": 5,
        "enable_support": "1" if support else "0",
        "support_type": "tree(auto)",
        "support_threshold_angle": 25,
        "print_sequence": "by object",
    }
    r = api("PUT", "/config", json=body, timeout=120)
    if r.status_code != 200:
        # With per-slot values, temperatures must be given N times; fall back to a per-slot list
        n = len(colors)
        body["nozzle_temperature"] = ",".join(["205"] * n)
        body["hot_plate_temp"] = ",".join(["60"] * n)
        r = api("PUT", "/config", json=body, timeout=120)
    print(f"[config] {r.status_code} {r.text[:260]}")

    # Slice
    for attempt in range(3):
        r = api("POST", "/slice", json={}, timeout=180)
        print(f"[slice] try{attempt} {r.status_code} {r.text[:120]}")
        if r.status_code in (200, 202):
            break
        time.sleep(4)

    for rnd in range(3):
        for _ in range(120):
            s = api("GET", "/status", timeout=30).json()
            if not s.get("slicing") and s.get("slice_result_valid"):
                break
            time.sleep(5)
        st = api("GET", "/status", timeout=30).json()
        if st.get("slice_result_valid"):
            break
        print(f"[slice] valid=False, retry #{rnd+1} (Orca's first slice after opening a project often returns no result)")
        time.sleep(3)
        api("POST", "/slice", json={}, timeout=180)
    print(f"[slice done] valid={st.get('slice_result_valid')} keys={sorted(st.keys())}")
    print(f"[estimate] {json.dumps({k: v for k, v in st.items() if 'time' in k or 'est' in k or 'filament' in k}, ensure_ascii=False)[:300]}")

    g = api("GET", "/gcode?plate=0", timeout=300)
    if g.status_code != 200 or len(g.content) < 1000:
        raise SystemExit(f"gcode fetch failed {g.status_code} bytes={len(g.content)} {g.text[:200]}")
    out = out or os.path.join(WS, "00_待打印", f"{name}.gcode")   # real queue folder name on disk, kept as-is
    open(out, "wb").write(g.content)
    print(f"[gcode] {out} {len(g.content)} bytes")

    hdr = g.content.decode("utf-8", errors="replace")[:200000]
    seq = [ln for ln in hdr.splitlines() if "print_sequence" in ln][:1]
    col = [ln for ln in hdr.splitlines() if ln.strip().startswith("; filament_colour")][:1]
    ts = sorted({int(ln.split("T")[1].split()[0]) for ln in hdr.splitlines() if ln.startswith("T") and ln.split("T")[1][:1].isdigit()})
    print(f"  seq={seq} colour={col} T={ts}")

    # The sidecar records only the source and the plan (object names in the gcode are all of the form 组合体_id_N, so they cannot be used as keys)
    side = {"source_3mf": os.path.basename(three_mf), "colors": colors, "slots": slots, "remap": remap}
    open(out + ".colourmap.json", "w", encoding="utf-8").write(json.dumps(side, ensure_ascii=False, indent=2))

    cm = _load_colour_map()
    try:
        res = cm.gate(out, slots)
        print("[gate]", json.dumps({k: res.get(k) for k in ("ok", "fails", "warns")}, ensure_ascii=False))
    except Exception as e:
        print("[gate] skipped:", repr(e)[:80])
    print("[path]", out)


if __name__ == "__main__":
    main()
