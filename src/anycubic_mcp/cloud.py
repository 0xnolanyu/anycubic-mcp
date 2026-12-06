"""Client for the Anycubic Cloud workbench API.

Every request carries the signed ``Xx-*`` public headers. The request shapes in
this module are the ones verified on a Kobra X: start orders go through
``sendOrder`` with ``order_id = 1`` and an explicit ``ams_box_mapping`` whose
``paint_index`` is the tool number, and the camera is opened with the web
client header.
"""
from __future__ import annotations

import hashlib
import time
import uuid
from pathlib import Path
from typing import Any

import requests

SALT1 = "f9b3528877c94d5c9c5af32245db46ef"
SALT2 = "0cf75926606049a3937f56b0373b99fb"
APP_VERSION = "2.0.0.6"
DEFAULT_BASE = "https://cloud-platform.anycubic.com/p/p/workbench/api"

ORDER_START_PRINT = 1
ORDER_STOP_PRINT = 4
ORDER_CAMERA_OPEN = "1001"
ORDER_CAMERA_CLOSE = "1002"

AUTH_EXPIRED_CODE = 10001
SLOT_COUNT = 4


def sign(ts: str, nonce: str, version: str = APP_VERSION) -> str:
    """Signature of the public request headers."""
    return hashlib.md5(f"{SALT1}{ts}{version}{SALT2}{nonce}{SALT1}".encode()).hexdigest().upper()


class CloudError(RuntimeError):
    """A cloud request failed."""


class AuthExpired(CloudError):
    """The session token is missing or expired."""


class AnycubicCloud:
    """Minimal synchronous client; one instance per token."""

    def __init__(self, token: str = "", *, printer_id: int = 0, base: str = DEFAULT_BASE,
                 version: str = APP_VERSION, timeout: float = 120.0, session=None):
        self.token = token or ""
        self.printer_id = int(printer_id or 0)
        self.base = (base or DEFAULT_BASE).rstrip("/")
        self.version = version
        self.timeout = timeout
        self.session = session or requests.Session()

    # -- plumbing ---------------------------------------------------------
    def _headers(self, device: str = "pcf") -> dict:
        ts = str(int(time.time() * 1000))
        nonce = str(uuid.uuid4())
        return {
            "Content-Type": "application/json",
            "Xx-Device-Type": device,
            "Xx-Is-Cn": "1",
            "XX-Version": self.version,
            "Xx-Nonce": nonce,
            "Xx-Signature": sign(ts, nonce, self.version),
            "Xx-Timestamp": ts,
            "XX-Token": self.token,
            "XX-LANGUAGE": "zh-CN",
        }

    headers = _headers

    def call(self, method: str, path: str, *, params=None, json_body=None,
             device: str = "pcf", timeout: float | None = None) -> dict:
        """Send a request and return the JSON body (raises on transport errors)."""
        if not self.token:
            raise AuthExpired("no session token: run `anycubic-token`, or set ANYCUBIC_TOKEN")
        resp = self.session.request(method.upper(), self.base + path, headers=self._headers(device),
                                    params=params, json=json_body, timeout=timeout or self.timeout)
        try:
            body = resp.json()
        except ValueError:
            raise CloudError(f"{method.upper()} {path}: HTTP {resp.status_code}, non-JSON reply "
                             f"{resp.text[:120]!r}") from None
        if resp.status_code >= 400:
            raise CloudError(f"{method.upper()} {path}: HTTP {resp.status_code} {str(body)[:200]}")
        if isinstance(body, dict) and body.get("code") == AUTH_EXPIRED_CODE:
            raise AuthExpired(f"{path}: session token expired or invalid ({body.get('msg')})")
        return body

    def data(self, resp: dict, path: str = "") -> Any:
        """Return ``data`` of a successful reply or raise ``CloudError``."""
        if not isinstance(resp, dict) or str(resp.get("code")) != "1":
            code = resp.get("code") if isinstance(resp, dict) else None
            msg = resp.get("msg") if isinstance(resp, dict) else resp
            raise CloudError(f"{path}: code {code} {str(msg)[:200]}")
        return resp.get("data")

    def get(self, path: str, **params) -> Any:
        params = {k: v for k, v in params.items() if v is not None}
        return self.data(self.call("get", path, params=params or None), path)

    def post(self, path: str, body: dict) -> Any:
        return self.data(self.call("post", path, json_body=body), path)

    # -- printer ----------------------------------------------------------
    def printer_status(self) -> dict:
        """Live status of the configured printer (empty dict when offline)."""
        rows = self.get("/work/printer/printersStatus", printer_ids=self.printer_id) or []
        if not rows:
            return {}
        d = rows[0]
        par = d.get("parameter") or {}
        return {
            "is_printing": d.get("is_printing"),
            "is_clean_plate": d.get("is_clean_plate"),
            "ready_status": d.get("ready_status"),
            "reason": d.get("reason"),
            "nozzle_temp": par.get("curr_nozzle_temp"),
            "bed_temp": par.get("curr_hotbed_temp"),
            "print_count": d.get("print_count"),
            "firmware": (d.get("version") or {}).get("firmware_version"),
        }

    def rack(self) -> list:
        """Colours of the material slots as ``[r, g, b]`` triples, slot 1 first."""
        rows = self.get("/work/printer/getPrinters", printer_id=self.printer_id) or []
        if not rows:
            return []
        return [list(c[:3]) for c in (rows[0].get("color") or []) if isinstance(c, (list, tuple))][:SLOT_COUNT]

    def rack_detail(self) -> dict:
        """Per-slot colour, remaining material and type from the multi-colour box."""
        return self.post("/v2/printer/getMultiColorBoxInfo", {"id": self.printer_id}) or {}

    # -- history ----------------------------------------------------------
    def print_history(self, page: int = 1, limit: int = 20) -> list:
        return self.get("/v2/project/printHistory", page=page, limit=limit) or []

    def projects(self, page: int = 1, limit: int = 20) -> list:
        return self.get("/work/project/getProjects", page=page, limit=limit) or []

    # -- upload -----------------------------------------------------------
    def upload_gcode(self, path: str) -> int:
        """Upload a file to cloud storage and return its cloud file id."""
        p = Path(path)
        size = p.stat().st_size
        lock = self.post("/v2/cloud_storage/lockStorageSpace", {"name": p.name, "size": size})
        lock_id = lock["id"]
        with open(p, "rb") as fh:
            resp = requests.put(lock["preSignUrl"], data=fh, timeout=900,
                                headers={"Content-Length": str(size)})
        if resp.status_code != 200:
            raise CloudError(f"storage upload failed: HTTP {resp.status_code} {resp.text[:120]!r}")
        claim = self.post("/v2/profile/newUploadFile", {"user_lock_space_id": lock_id})
        self.post("/v2/cloud_storage/unlockStorageSpace", {"id": lock_id})
        fid = claim.get("id") if isinstance(claim, dict) else claim
        if not fid:
            raise CloudError("storage upload was not claimed: no file id in the reply")
        return int(fid)

    def upload_status(self, file_id: int) -> dict:
        return self.post("/work/index/getUploadStatus", {"id": int(file_id)}) or {}

    def gcode_info(self, file_id: int) -> dict:
        try:
            return self.get("/work/gcode/infoFdm", id=file_id) or {}
        except CloudError:
            return {}

    # -- orders -----------------------------------------------------------
    def _send_order(self, order_id, body: dict, *, device: str = "pcf") -> str:
        resp = self.call("post", "/work/operation/sendOrder", json_body=body, device=device)
        msgid = (resp.get("data") or {}).get("msgid") if isinstance(resp, dict) else None
        if str(resp.get("code")) != "1" or not msgid:
            raise CloudError(f"sendOrder({order_id}) failed: code {resp.get('code')} {str(resp.get('msg'))[:150]}")
        return str(msgid)

    @staticmethod
    def slot_mapping(slots0: list[int], colours: list, mats: list | None = None) -> list[dict]:
        """Build ``ams_box_mapping``.

        ``slots0[i]`` is the 0-based material slot used by tool ``i``. The
        cloud aligns entries by ``paint_index == tool number`` and then reads
        ``ams_index``; getting that wrong silently swaps colours.
        """
        slots = [int(s) for s in slots0[:SLOT_COUNT]]
        for si in slots:
            if not 0 <= si < SLOT_COUNT:
                raise ValueError(f"slot index {si} out of range 0..{SLOT_COUNT - 1}")
        if not colours or len(colours) < SLOT_COUNT:
            raise CloudError("rack colours unavailable: cannot build ams_box_mapping")
        mapping = []
        if mats:
            for x, mat in enumerate(mats):
                if x >= len(slots):
                    break
                si = slots[x]
                c = colours[si]
                mapping.append({
                    "ams_color": c, "ams_index": si,
                    "filament_used": mat.get("filament_used", 1),
                    "material_type": mat.get("material_type", "PLA"),
                    "paint_color": c, "paint_index": mat.get("paint_index", x),
                })
        else:
            for i, si in enumerate(slots):
                mapping.append({
                    "ams_color": colours[si], "ams_index": si, "filament_used": 1,
                    "material_type": "PLA", "paint_color": colours[si], "paint_index": i,
                })
        return mapping

    def start_print(self, file_id: int, slots0: list[int]) -> str:
        """Start printing an uploaded cloud file; returns the cloud order id."""
        fid = int(file_id)
        for _ in range(10):
            if self.upload_status(fid).get("status") == 1:
                break
            time.sleep(2)
        mats = self.gcode_info(fid).get("slice_material_info_list") or []
        mapping = self.slot_mapping(slots0, self.rack(), mats)
        body = {
            "order_id": ORDER_START_PRINT, "printer_id": self.printer_id, "project_id": 0,
            "data": {
                "filetype": 0, "file_key": "", "file_name": "",
                "task_settings": {"ai_detect": 0, "camera_timelapse": 0},
                "file_id": fid, "hollow_param": None, "is_delete_file": 0,
                "matrix": "", "project_type": 1, "punching_param": None,
                "slice_param": None, "slice_size": None, "template_id": 0,
            },
            "ams_info": {"ams_box_mapping": mapping, "use_ams": True},
            "settings": None,
        }
        return self._send_order(ORDER_START_PRINT, body)

    def stop_print(self, project_id: int) -> str:
        """Send a stop order for a running cloud task.

        Shape taken from the ``anycubic-cloud-mcp`` project control request.
        Not exercised against a running print yet.
        """
        return self._send_order(ORDER_STOP_PRINT, {
            "order_id": ORDER_STOP_PRINT, "printer_id": self.printer_id,
            "project_id": int(project_id), "order_data": None, "ams_info": None, "settings": None,
        })

    # -- camera -----------------------------------------------------------
    def camera_open(self) -> dict:
        """Open the camera stream; returns the Agora connection details."""
        resp = self.call("post", "/work/operation/sendOrder", device="web",
                         json_body={"order_id": ORDER_CAMERA_OPEN, "printer_id": self.printer_id}, timeout=30)
        sw = (resp.get("data") or {}).get("shengwang") or {}
        if not sw:
            raise CloudError(f"camera open failed: code {resp.get('code')} {str(resp.get('msg'))[:120]}")
        return sw

    def camera_close(self) -> None:
        try:
            self.call("post", "/work/operation/sendOrder", device="web",
                      json_body={"order_id": ORDER_CAMERA_CLOSE, "printer_id": self.printer_id}, timeout=30)
        except Exception:
            pass
