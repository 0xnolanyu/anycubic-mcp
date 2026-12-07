"""MCP server for Anycubic Cloud printers (verified on a Kobra X).

Slots are 1-based in every tool of this server, matching the numbers printed
on the rack; the conversion to the cloud's 0-based index happens here.
"""
from __future__ import annotations

import os
import re
import time

from mcp.server.fastmcp import FastMCP

from . import config, gates, safety, settings, token_scan
from .camera import capture_frame
from .cloud import SLOT_COUNT, AnycubicCloud, CloudError
from .colour_map import hex_dist, load_rack_actual, norm_hex, rack_actual_path, save_rack_actual
from .queue import BLOCKED, DONE, FAILED, FINAL, PENDING, READY, RUNNING, Queue
from .vision import VisionChecker

mcp = FastMCP("anycubic-mcp")


# ---------------------------------------------------------------- helpers
def _err(e: BaseException) -> str:
    return f"{type(e).__name__}: {str(e)[:300]}"


def _cloud(cfg: dict | None = None) -> AnycubicCloud:
    cfg = cfg or config.load()
    return AnycubicCloud(cfg["token"], printer_id=cfg["printer_id"],
                         base=os.environ.get("ANYCUBIC_BASE_URL") or None)


def _slots_to0(slots) -> list[int]:
    """1-based slot numbers (1..4) -> 0-based, rejecting anything else."""
    out = []
    for s in slots or []:
        if isinstance(s, str) and s.strip().isdigit():      # models often send "2" instead of 2
            s = int(s.strip())
        if isinstance(s, bool) or not isinstance(s, int) or not 1 <= s <= SLOT_COUNT:
            raise ValueError(f"slots must be integers 1..{SLOT_COUNT} (1-based); got {slots!r}")
        out.append(s - 1)
    if not out:
        raise ValueError("slots is empty: give the slot for tool T0 (e.g. [1])")
    return out


def _hex(rgb) -> str | None:
    if isinstance(rgb, (list, tuple)) and len(rgb) >= 3 and all(isinstance(x, int) and x >= 0 for x in rgb[:3]):
        return "#{:02X}{:02X}{:02X}".format(*rgb[:3])
    return None


def _rack_rgb(cloud) -> list:
    try:
        return cloud.rack()
    except Exception:
        return []


def _slot_map(slots0: list[int], rgb: list) -> list[str]:
    out = []
    for i, s in enumerate(slots0):
        out.append(f"T{i} -> slot {s + 1} ({_hex(rgb[s]) if s < len(rgb) else 'colour unknown'})")
    return out


def _live_rack(rgb: list) -> dict[int, str]:
    """0-based slot -> "#RRGGBB" for every slot the cloud reports a colour for."""
    return {i: h for i, r in enumerate(rgb) if (h := _hex(r)) is not None}


def _vision(cfg: dict):
    checker = VisionChecker.from_config(cfg)
    return checker if checker.enabled else None


def _photo(cloud, cfg: dict) -> str:
    if not cfg["camera_enabled"]:
        raise RuntimeError("camera is disabled in the config ([camera] enabled = false)")
    return capture_frame(cloud, cfg["kx_cam_exe"], cfg["camera_dir"],
                         wait_secs=cfg["camera_timeout_s"])


def _expect_ok(expect: dict | None, rgb: list) -> dict | None:
    for k, want in (expect or {}).items():
        s = int(k) - 1
        got = _hex(rgb[s]) if 0 <= s < len(rgb) else None
        if got and hex_dist(got, norm_hex(str(want))) > 150:
            return {"ok": False, "stage": "rack_colour",
                    "msg": f"slot {k} holds {got}, expected {want}; check the spool or fix expect"}
    return None


def _send(file: str, slots0: list[int], *, cfg: dict, force_clean=False, skip_vision=False,
          force_repeat=False, accept_any=None, clean_confirmed="", sweep_lift=0.0,
          expect=None, prechecked=None) -> dict:
    """Gates -> precheck -> upload -> start. The only code path that starts a print.

    Nothing is uploaded before the bed check passes, so a refusal never leaves
    an orphan file in cloud storage.
    """
    path = os.path.abspath(file)
    cloud = _cloud(cfg)
    dup = safety.dup_check(cloud, path, force_repeat=force_repeat)   # only force_repeat waives it
    if not dup["ok"]:
        return {"ok": False, "stage": "duplicate", "msg": dup["msg"]}
    gate = gates.check_file(path, slots0, accept_any=accept_any or (), sweep_lift=sweep_lift,
                            live_rack=_live_rack(_rack_rgb(cloud)))
    if not gate["ok"]:
        return gate
    warns = list(gate["warns"])
    if gate["requires_empty_bed"]:
        # The file starts by moving to its first point just above the bed; the
        # homing sweep before it is not in the G-code. Anything left on the bed
        # gets dragged, so skipping the camera needs a stated confirmation.
        if (force_clean or skip_vision) and not str(clean_confirmed or "").strip():
            return {"ok": False, "stage": "empty_bed_unconfirmed",
                    "msg": "this job needs an empty bed but the camera check is skipped and no "
                           "confirmation was given. Pass clean_confirmed with what the operator "
                           "said, or drop force_clean/skip_vision.", "sweep": gate.get("sweep")}
        if str(clean_confirmed or "").strip():
            warns.append(f"[empty bed] {str(clean_confirmed).strip()}")
    cloud = _cloud(cfg)  # re-read the token file: it may have been refreshed meanwhile
    checker = None if skip_vision else _vision(cfg)
    pre = safety.precheck(cloud, status=prechecked,
                          vision=(lambda: checker.check(_photo(cloud, cfg))) if checker else None,
                          skip_vision=skip_vision, force_clean=force_clean)
    if not pre["ok"]:
        return {"ok": False, "stage": "precheck", "reason": pre.get("stage"),
                "msg": pre["msg"], "vision": pre.get("vision")}
    rgb = _rack_rgb(cloud)
    bad = _expect_ok(expect, rgb)
    if bad:
        return bad
    try:
        file_id = cloud.upload_gcode(path)
    except Exception as e:
        return {"ok": False, "stage": "upload", "msg": _err(e)}
    try:
        order = cloud.start_print(file_id, slots0)
    except Exception as e:
        return {"ok": False, "stage": "start", "msg": _err(e), "cloud_file_id": file_id}
    return {"ok": True, "file": os.path.basename(path), "cloud_file_id": file_id, "order": order,
            "slot_map": _slot_map(slots0, _rack_rgb(cloud)), "precheck": pre["msg"], "warns": warns}


# ---------------------------------------------------------------- status
@mcp.tool()
def printer_status() -> dict:
    """Live status of the printer: busy/idle, clean-plate flag, nozzle and bed
    temperature, finished-print counter, and the cloud's reason text (Chinese)."""
    cfg = config.load()
    try:
        st = _cloud(cfg).printer_status()
    except Exception as e:
        return {"ok": False, "error": _err(e)}
    if not st:
        return {"ok": False, "error": "no data: printer offline or wrong [printer] id"}
    return {"ok": True, "printer_id": cfg["printer_id"], "busy": st.get("is_printing") == 2, **st}


@mcp.tool()
def rack_colours() -> dict:
    """Colours the rack reports for slots 1..4, plus the operator's declared
    colours when present (a declaration overrides the cloud in the colour gate;
    the cloud does not always update after a spool change)."""
    try:
        rgb = _rack_rgb(_cloud())
    except Exception as e:
        return {"ok": False, "error": _err(e)}
    return {"ok": True, "slots": {str(i + 1): h for i, h in _live_rack(rgb).items()},
            "declared": {str(k + 1): v for k, v in load_rack_actual().items()} or None,
            "declared_in": rack_actual_path() if load_rack_actual() else None}


@mcp.tool()
def declare_rack(colours: dict) -> dict:
    """Record the colours an operator just loaded, e.g. {"1": "#FF0000", "4": "#009639"}.
    Pass {} to delete the declaration and trust the cloud again. Keys are 1-based
    slots; give all four when you can, the file is replaced as a whole."""
    try:
        pairs = {}
        for k, v in (colours or {}).items():
            if not re.fullmatch(r"#?[0-9A-Fa-f]{6}", str(v).strip()):
                raise ValueError(f"slot {k}: {v!r} is not a #RRGGBB colour")
            pairs[int(k) - 1] = norm_hex(str(v))
        if any(s < 0 or s >= SLOT_COUNT for s in pairs):
            raise ValueError(f"slot keys must be 1..{SLOT_COUNT}")
        path = save_rack_actual(pairs) if pairs else _clear_rack()
    except Exception as e:
        return {"ok": False, "error": _err(e)}
    return {"ok": True, "declared": {str(k + 1): v for k, v in pairs.items()}, "path": path}


def _clear_rack() -> str:
    path = rack_actual_path()
    if os.path.exists(path):
        os.remove(path)
    return path


# ---------------------------------------------------------------- setup
def _base() -> str:
    return os.environ.get("ANYCUBIC_BASE_URL") or token_scan.DEFAULT_BASE


def _live_status(cfg: dict) -> dict:
    """settings.status plus live checks: is the token valid, does the printer id exist?"""
    state, detail, printers = "unchecked", "", None
    if cfg["token"]:
        try:
            ok, msg = token_scan.validate(cfg["token"], base=_base())
            state, detail = ("valid" if ok else "invalid"), msg
            if ok:
                printers = token_scan.list_printers(cfg["token"], base=_base())
        except Exception as e:  # transport problems: report, do not fail the status call
            detail += f" ({_err(e)})"
    st = settings.status(cfg, token_state=state, token_detail=detail, printers=printers)
    st["printers"] = printers
    return st


class _ScanTimeout(Exception):
    """Raised from the scan's progress callback; not an OSError, so find_token cannot swallow it."""


def _scan_token(seconds: float = 60.0) -> dict:
    """Read the token of a running signed-in desktop app; bound the scan so the MCP call returns."""
    deadline = time.monotonic() + seconds

    def _watch(done, total):
        if time.monotonic() > deadline:
            raise _ScanTimeout

    try:
        found = token_scan.find_token(progress=_watch)
    except _ScanTimeout:
        return {"ok": False, "stage": "token_scan_timeout",
                "msg": f"the memory scan did not finish within {seconds:.0f}s. Ask the user to run "
                       "`anycubic-token --show` in a terminal and paste the token."}
    if not found:
        return {"ok": False, "stage": "token_not_found",
                "msg": "no session token found in a running Anycubic desktop app. Ask the user to open "
                       "Anycubic Slicer Next and sign in (and open its workbench/cloud page once), or to "
                       "run `anycubic-token --show` in a terminal and paste the token."}
    return {"ok": True, "token": found["token"], "process": found.get("process"), "pid": found.get("pid")}


@mcp.tool()
def setup_status() -> dict:
    """See what this server still needs before it can talk to a printer.

    Returns the two required items (session token, printer id) with their state,
    the optional ones (camera, vision), the list of `missing` items and, for each
    missing item, an `ask` text saying what to request from the user. Secrets are
    masked. Start every new setup here: call it, ask the user for the `missing`
    items as described in `ask`, and save the answers with setup_save. The user
    never edits the config file.
    """
    return _live_status(config.load())


@mcp.tool()
def list_printers() -> dict:
    """List the printers on the account, e.g. to let the user pick the printer id.

    Needs a valid session token (see setup_status)."""
    cfg = config.load()
    if not cfg["token"]:
        return {"ok": False, "stage": "token_missing",
                "msg": "no session token configured yet; call setup_status and follow its `ask` texts"}
    try:
        rows = token_scan.list_printers(cfg["token"], base=_base())
    except Exception as e:
        return {"ok": False, "stage": "printers", "msg": _err(e)}
    return {"ok": True, "printers": rows, "configured_printer_id": cfg["printer_id"]}


@mcp.tool()
def setup_save(printer_id=None, vision_base_url=None, vision_models=None, vision_api_key=None,
               camera_enabled=None, kx_cam_exe=None, camera_dir=None, camera_timeout_s=None,
               token=None, scan_token: bool = False) -> dict:
    """Save what the user provided, so that the user never edits a config file.

    Pass only what the user gave (None leaves a field unchanged): printer_id,
    vision_base_url, vision_models, vision_api_key, camera_enabled, kx_cam_exe,
    camera_dir, camera_timeout_s. The session token is not typed into a file:
    pass scan_token=true to read it from a running signed-in Anycubic desktop
    app, or pass `token` when the user pasted it. A token is validated against
    the cloud before it is stored and goes to its own token file, never into the
    config file. Returns the updated setup status (`missing` should be empty).
    """
    cfg = config.load()
    path = cfg["config_path"]
    saved: list[str] = []
    try:
        saved = settings.save(path, {
            "printer_id": printer_id, "vision_base_url": vision_base_url,
            "vision_models": vision_models, "vision_api_key": vision_api_key,
            "camera_enabled": camera_enabled, "kx_cam_exe": kx_cam_exe, "camera_dir": camera_dir,
            "camera_timeout_s": camera_timeout_s})["saved"]
    except Exception as e:
        return {"ok": False, "stage": "settings", "msg": _err(e), "config": path}
    warnings: list[str] = []
    tok_info = None
    tok = str(token or "").strip()
    if scan_token and not tok:
        scan = _scan_token()
        if scan["ok"]:
            tok = scan["token"]
        else:
            warnings.append(scan["msg"])
    if tok:
        ok, msg = token_scan.validate(tok, base=_base())
        if not ok:
            return {"ok": False, "stage": "token_invalid", "msg": msg, "config": path, "saved": saved}
        tok_file = cfg["token_file"] or os.path.join(cfg["home"], "session_token.txt")
        token_scan.write_secret(tok_file, tok)
        tok_info = {"saved": True, "file": tok_file, "masked": tok[:8] + "…", "valid": msg}
    if not saved and not tok_info and not warnings:
        return {"ok": False, "stage": "nothing_to_save",
                "msg": "no field was given. Pass the values the user provided, or scan_token=true."}
    st = _live_status(config.load())
    st.update({"saved": saved, "token": tok_info, "warnings": warnings})
    if os.environ.get("ANYCUBIC_TOKEN"):
        st["warnings"].append("the ANYCUBIC_TOKEN environment variable is set and overrides the token file")
    return st


@mcp.tool()
def rack_detail(raw: bool = False) -> dict:
    """Physical multi-colour box (ACE) detail reported by the box itself: per-slot
    colour, material, brand and remaining material, plus box humidity and drying
    state. Shows what the box really reports, not only what the cloud declares
    (see rack_colours). raw=true adds the untouched cloud reply under "raw"."""
    try:
        data = _cloud().rack_detail()
    except Exception as e:
        return {"ok": False, "error": _err(e)}
    boxes = []
    for b in data if isinstance(data, list) else []:
        slots = []
        for sl in b.get("slots") or []:
            i = sl.get("index")
            slots.append({
                "slot": int(i) + 1 if isinstance(i, int) else None,
                "colour": _hex(sl.get("color")),
                "material": sl.get("type") or sl.get("material_name") or "",
                "brand": sl.get("brand_name") or "",
                "remaining_percent": sl.get("consumables_percent"),
                "status": sl.get("status"),
                "sku": sl.get("sku") or "",
            })
        slots.sort(key=lambda x: (x["slot"] is None, x["slot"] or 0))
        d = b.get("drying_status") or {}
        ls = b.get("loaded_slot")
        boxes.append({
            "name": b.get("box_name") or "",
            "humidity": b.get("humidity"),
            "temp": b.get("temp"),
            "nozzle_temp": b.get("curr_nozzle_temp"),
            "loaded_slot": int(ls) + 1 if isinstance(ls, int) and ls >= 0 else None,
            "drying": {"status": d.get("status"), "target_temp": d.get("target_temp"),
                       "remain_time": d.get("remain_time")},
            "slots": slots,
        })
    out = {"ok": True, "boxes": boxes}
    if raw:
        out["raw"] = data
    return out


@mcp.tool()
def print_history(page: int = 1, limit: int = 20) -> dict:
    """Cloud print history, newest first: file name, print_status (2 finished,
    3 stopped), last reported progress, start/end time."""
    try:
        rows = safety.history_rows(_cloud(), page, max(1, min(int(limit), 50)))
    except Exception as e:
        return {"ok": False, "error": _err(e)}
    return {"ok": True, "count": len(rows), "history": rows}


@mcp.tool()
def bed_photo(vision: bool = True) -> dict:
    """Take one photo through the printer camera. With vision=true, also ask the
    configured vision models whether the bed is empty (bed_clear, verdict, votes)."""
    cfg = config.load()
    try:
        frame = _photo(_cloud(cfg), cfg)
    except Exception as e:
        return {"ok": False, "error": _err(e)}
    out = {"ok": True, "frame": frame}
    if vision:
        checker = _vision(cfg)
        out.update(checker.check(frame) if checker else
                   {"bed_clear": None, "verdict": "UNVERIFIED", "desc": "vision is not configured"})
    return out


# ---------------------------------------------------------------- files
@mcp.tool()
def verify_gcode(file: str, slots=None, accept_any=None, sweep_lift: float = 0.0) -> dict:
    """Run every file-only gate on a G-code without touching the printer:
    tool-change sweep, first-layer anchoring, part<->colour<->slot alignment,
    print sequence, supports, spacing, crash order, bed sweep.
    slots: 1-based slot per tool, default [1, 2, 3, 4].
    accept_any: tool numbers whose slot colour may differ from the design colour.
    sweep_lift: height the firmware lifts before a tool-change sweep (mm); keep 0
    unless measured."""
    try:
        slots0 = _slots_to0(slots if slots is not None else list(range(1, SLOT_COUNT + 1)))
        return gates.check_file(file, slots0, accept_any=accept_any or (), sweep_lift=sweep_lift,
                                live_rack=_live_rack(_rack_rgb(_cloud())))
    except ValueError as e:                       # bad slot numbers
        return {"ok": False, "stage": "slots", "msg": _err(e)}
    except Exception as e:
        return {"ok": False, "stage": "verify", "msg": _err(e)}


@mcp.tool()
def upload_gcode(file: str) -> dict:
    """Upload a G-code to Anycubic Cloud storage and return its cloud file id."""
    try:
        return {"ok": True, "cloud_file_id": _cloud().upload_gcode(os.path.abspath(file))}
    except Exception as e:
        return {"ok": False, "stage": "upload", "msg": _err(e)}


@mcp.tool()
def send_print_job(file: str, slots, force_clean: bool = False, skip_vision: bool = False,
                   force_repeat: bool = False, accept_any=None, clean_confirmed: str = "",
                   sweep_lift: float = 0.0, expect=None) -> dict:
    """Upload a G-code and start printing it after every gate passes.

    slots: 1-based slot number for each tool, e.g. [1, 3] = T0 from slot 1, T1 from slot 3.
    The job is refused (ok=false, with "stage") when a file was already printed,
    a tool change would hit a printed part, a thin part has no brim, colours do
    not line up with the original project, the G-code checks fail, or the bed is
    not known to be empty.

    force_clean: operator takes the bed for granted (the duplicate check still runs).
    skip_vision: do not use the camera.
    clean_confirmed: what the operator said about the bed; required to skip the camera.
    force_repeat: allow printing a file that already completed once.
    accept_any: tool numbers whose slot colour may differ from the design colour.
    sweep_lift: measured firmware lift before a tool-change sweep (mm); keep 0.
    expect: optional {"1": "#RRGGBB"} slot colours that must match the rack."""
    try:
        slots0 = _slots_to0(slots)
        return _send(file, slots0, cfg=config.load(), force_clean=force_clean, skip_vision=skip_vision,
                     force_repeat=force_repeat, accept_any=accept_any, clean_confirmed=clean_confirmed,
                     sweep_lift=sweep_lift, expect=expect)
    except ValueError as e:                       # bad slot numbers
        return {"ok": False, "stage": "slots", "msg": _err(e)}
    except Exception as e:
        return {"ok": False, "stage": "send", "msg": _err(e)}


@mcp.tool()
def cancel_print(project_id: int, confirm: bool = False) -> dict:
    """Send a stop order for a running cloud task (its task_id from print_history).
    Needs confirm=true. The request shape follows the anycubic-cloud-mcp
    project-control call and has not been exercised on a running print yet;
    stopping on the printer's screen is the reliable way."""
    if not confirm:
        return {"ok": False, "error": "pass confirm=true to stop the print"}
    cloud = _cloud()
    try:
        task = next((r for r in safety.history_rows(cloud, 1, 20) if r.get("task_id") == project_id), None)
        if task and task.get("state") in ("finished", "stoped", "stopped"):
            return {"ok": False, "msg": f"task {project_id} already ended ({task.get('state')})"}
        return {"ok": True, "order": cloud.stop_print(project_id)}
    except Exception as e:
        return {"ok": False, "error": _err(e)}


# ---------------------------------------------------------------- queue
def _queue(cfg=None) -> Queue:
    return Queue((cfg or config.load())["queue_file"])


@mcp.tool()
def queue_add(file: str, slots, note: str = "", accept_any=None, sweep_lift: float = 0.0) -> dict:
    """Add a G-code to the local queue. slots are 1-based, as in send_print_job."""
    if not os.path.isfile(file):
        return {"ok": False, "error": f"file not found: {file}"}
    try:
        slots1 = [x + 1 for x in _slots_to0(slots)]      # validate; store as 1-based ints
        item = _queue().add(file, slots1, note,
                            accept_any=list(accept_any or ()), sweep_lift=float(sweep_lift))
    except ValueError as e:
        return {"ok": False, "stage": "slots", "msg": _err(e)}
    except Exception as e:
        return {"ok": False, "error": _err(e)}
    return {"ok": True, "queued": item}


@mcp.tool()
def queue_list() -> dict:
    """Show every queued task and its status."""
    items = _queue().items()
    return {"ok": True, "queue": items, "count": len(items)}


@mcp.tool()
def queue_remove(qid: int) -> dict:
    """Remove a task from the queue."""
    return {"ok": True, "removed": _queue().remove(qid)}


@mcp.tool()
def queue_process(skip_vision: bool = False) -> dict:
    """Advance the queue by one step. Call it repeatedly:
    a pending head task is checked and parked as ready_confirm; a running task
    is watched until the print ended and the bed was confirmed clear; nothing is
    ever sent here. Sending needs queue_confirm."""
    cfg = config.load()
    q = _queue(cfg)
    head = q.head()
    if not head:
        return {"ok": True, "action": "empty"}
    try:
        status = _cloud(cfg).printer_status()
    except Exception as e:
        status, err = {}, _err(e)
    if not status:
        # A failed status query must never look like "the print ended".
        return {"ok": False, "action": "status_error", "head": head["id"],
                "msg": "status query failed; queue unchanged: " + err}
    if head["status"] == RUNNING:
        if status.get("is_printing") == 2:
            return {"ok": True, "action": "waiting_print", "head": head["id"], "note": head.get("note", "")}
        if status.get("is_clean_plate") in (1, "1"):
            q.mark(head["id"], DONE, finished_at=time.strftime("%Y-%m-%d %H:%M"))
            return queue_process(skip_vision)
        return {"ok": True, "action": "waiting_pickup", "head": head["id"],
                "msg": "the print ended; take the part off and confirm the bed is clear"}
    if head["status"] == PENDING:
        slots0 = _slots_to0(head["slots"])
        if status.get("is_printing") == 2:
            return {"ok": True, "action": "waiting", "head": head["id"],
                    "msg": "printer is busy with another print"}
        gate = gates.check_file(os.path.abspath(head["file"]), slots0,
                                accept_any=head.get("accept_any") or (),
                                sweep_lift=float(head.get("sweep_lift") or 0.0),
                                live_rack=_live_rack(_rack_rgb(_cloud(cfg))))
        if not gate["ok"]:
            q.mark(head["id"], BLOCKED, reason=f"{gate['stage']}: {gate['msg']}"[:600])
            return {"ok": True, "action": "blocked", "head": head["id"], "stage": gate["stage"],
                    "msg": gate["msg"]}
        checker = None if skip_vision else _vision(cfg)
        pre = safety.precheck(_cloud(cfg), status=status,
                              vision=(lambda: checker.check(_photo(_cloud(cfg), cfg))) if checker else None,
                              skip_vision=skip_vision)
        if not pre["ok"]:
            return {"ok": True, "action": "waiting", "head": head["id"], "msg": pre["msg"]}
        item = q.mark(head["id"], READY, slot_map=_slot_map(slots0, _rack_rgb(_cloud(cfg))))
        return {"ok": True, "action": "ready_confirm", "head": item,
                "msg": "all file gates passed and the bed is clear; call queue_confirm"}
    if head["status"] == READY:
        return {"ok": True, "action": "ready_confirm", "head": head["id"],
                "msg": "waiting for queue_confirm"}
    if head["status"] in FINAL or head["status"] == BLOCKED:
        q.drop(head["id"])
        return {"ok": True, "action": "skipped", "head": head["id"], "status": head["status"],
                "msg": f"head task is {head['status']}; removed from the queue"}
    return {"ok": True, "action": "unknown_status", "head": head["id"],
            "msg": f"unexpected status {head['status']}; nothing done"}


@mcp.tool()
def queue_confirm(qid: int, clean_confirmed: str = "") -> dict:
    """Send the head task after the operator confirmed it. The camera is not used
    here, so clean_confirmed must carry what the operator said about the bed."""
    cfg = config.load()
    q = _queue(cfg)
    head = q.head()
    if not head or head["id"] != int(qid):
        return {"ok": False, "error": f"task {qid} is not at the head of the queue"}
    if head["status"] != READY:
        return {"ok": False, "error": f"task {qid} is {head['status']}, not {READY}"}
    res = _send(head["file"], _slots_to0(head["slots"]), cfg=cfg, skip_vision=True,
                force_repeat=bool(head.get("force_repeat")), accept_any=head.get("accept_any"),
                clean_confirmed=clean_confirmed, sweep_lift=float(head.get("sweep_lift") or 0.0))
    if res.get("ok"):
        q.mark(head["id"], RUNNING, cloud_file_id=res["cloud_file_id"], order=res["order"],
               started_at=time.strftime("%Y-%m-%d %H:%M"))
    else:
        q.mark(head["id"], BLOCKED, reason=f"{res.get('stage')}: {res.get('msg')}"[:600])
    return res


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
