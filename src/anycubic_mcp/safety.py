"""Checks that protect the printer: has this file been printed, is the machine
free, and is the bed empty."""
from __future__ import annotations

import json
import re
import time

# The cloud reports busy state in a localized sentence; this word appears in it.
BUSY_REASON_MARK = "任务"
# A different suffix must not sneak a file past the duplicate check.
_MODIFIERS = re.compile(r"(已修版|修正版|已修|修正|_final|_fixed)", re.I)
_REUPLOAD = re.compile(r"\s*\(\d+\)$")


def normalise_name(name: str) -> str:
    """File name without extension, re-upload counter and revision words."""
    n = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    n = re.sub(r"\.gcode$", "", n, flags=re.I)
    n = _REUPLOAD.sub("", n)
    n = _MODIFIERS.sub("", n)
    return re.sub(r"_+", "_", n).strip("_").strip().lower()


def _fmt(epoch) -> str | None:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch)) if epoch else None


def history_rows(cloud, page: int = 1, limit: int = 20) -> list[dict]:
    """Cloud print history joined with the live state of each task.

    ``print_status`` (2 finished, 3 stopped) is authoritative for the outcome;
    ``state``/``progress`` come from the printer's last device message and are
    ``None`` for older tasks.
    """
    by_task: dict[str, dict] = {}
    for proj in cloud.projects(page, limit):
        try:
            msg = json.loads(proj.get("device_message") or "{}")
        except (TypeError, ValueError):
            continue
        if msg.get("taskid") is not None:
            by_task[str(msg["taskid"])] = msg
    rows = []
    for item in cloud.print_history(page, limit):
        msg = by_task.get(str(item.get("task_id"))) or {}
        rows.append({
            "name": msg.get("filename") or item.get("gcode_name"),
            "task_id": item.get("task_id"),
            "print_status": item.get("print_status"),
            "state": msg.get("state"),
            "progress": msg.get("progress"),
            "layers": msg.get("total_layers"),
            "start": _fmt(item.get("create_time")),
            "end": _fmt(item.get("end_time")),
            "print_time": item.get("print_time"),
        })
    return rows


def _finished(r: dict) -> bool:
    """``print_status`` 2 is the cloud's own record; ``state``/``progress`` only
    exist for tasks the printer still reports, so trust either."""
    if str(r.get("print_status")) == "2":
        return True
    return r.get("state") == "finished" and (r.get("progress") or 0) >= 95


def _stopped(r: dict) -> bool:
    return str(r.get("print_status")) == "3" or r.get("state") == "stoped"


def dup_check(cloud, path: str, *, force_repeat: bool = False) -> dict:
    """Refuse a file that already printed to completion."""
    if force_repeat:
        return {"ok": True, "msg": "duplicate check skipped (force_repeat)"}
    try:
        rows = history_rows(cloud, 1, 20)
    except Exception as e:  # an unreachable history must not block, nor pass silently
        return {"ok": True, "warned": True,
                "msg": f"history lookup failed ({str(e)[:120]}); not treated as a duplicate, "
                       "confirm by hand"}
    want = normalise_name(path)
    hits = [r for r in rows if normalise_name(r.get("name") or "") == want]
    done = [r for r in hits if _finished(r)]
    if done:
        it = done[0]
        return {"ok": False, "stage": "dup",
                "msg": f"{it.get('name')} was already printed to completion "
                                    f"({it.get('start')} - {it.get('end')}, {it.get('progress')}%). "
                                    "Pass force_repeat=true to print it again."}
    stopped = [r for r in hits if _stopped(r)]
    if stopped:
        top = max((r.get("progress") or 0) for r in stopped)
        return {"ok": True, "msg": f"earlier attempts stopped (highest {top}%) and never finished"}
    return {"ok": True, "msg": "no earlier run of this file found"}


def precheck(cloud, *, status: dict | None = None, vision=None, skip_vision: bool = False,
             force_clean: bool = False) -> dict:
    """Printer must be idle and the bed empty before anything is sent.

    ``vision`` is a callable returning the verdict dict of
    :class:`~anycubic_mcp.vision.VisionChecker.check`. An empty bed is accepted
    only on an explicit vision "empty" or on the cloud's clean-plate flag; "the
    camera could not tell" never passes on its own.
    """
    status = status if status is not None else cloud.printer_status()
    if not status:
        return {"ok": False, "stage": "offline",
                "msg": "status query returned no data (printer offline, or the printer id is wrong)"}
    if status.get("is_printing") == 2 or BUSY_REASON_MARK in (status.get("reason") or ""):
        return {"ok": False, "stage": "busy",
                "msg": f"printer is busy (is_printing={status.get('is_printing')}): "
                       f"{status.get('reason') or ''}"}
    if force_clean:
        # The operator vouches for the bed; the machine still has to be free.
        return {"ok": True, "msg": "precheck passed (operator confirmed the bed is clear)"}
    clean_flag = status.get("is_clean_plate") in (1, "1")
    if vision is not None and not skip_vision:
        try:
            v = vision()
            if v.get("bed_clear") is False:
                return {"ok": False, "stage": "bed_not_empty",
                        "msg": f"the bed is not empty: {v.get('desc')}", "vision": v}
            if v.get("bed_clear") is not True:
                errs = "; ".join(f"{m}: {e}" for m, e in (v.get("errors") or {}).items())
                raise RuntimeError(f"vision could not judge the bed ({v.get('verdict')}): "
                                   f"{v.get('desc')} {errs}"[:600])
            if v.get("fallback") and not clean_flag:
                raise RuntimeError("only fallback vision models judged the bed empty "
                                   "(primary unavailable); that is not accepted alone")
            return {"ok": True, "msg": "precheck passed (vision confirmed the bed is empty)",
                    "vision": v}
        except Exception as e:
            if clean_flag:
                return {"ok": True, "msg": f"vision check failed ({e}); passed on the cloud "
                                           "clean-plate flag"}
            return {"ok": False, "stage": "bed_unconfirmed",
                    "msg": f"vision check failed and the bed is not confirmed clean "
                           f"(is_clean_plate=0): {e}"}
    if not clean_flag:
        return {"ok": False, "stage": "bed_unconfirmed",
                "msg": "the bed is not confirmed clean (is_clean_plate=0) and no "
                       "vision check was made"}
    return {"ok": True, "msg": "precheck passed (cloud clean-plate flag)"}
