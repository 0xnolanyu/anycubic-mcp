"""Bed photo capture through the printer's own camera.

The camera stream is Agora RTC and encrypted, so the raw frames are pulled by a
small native helper (``native/kx_cam.cpp`` → ``kx_cam.exe``). The helper takes a
JSON config on its command line and writes one JPEG.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

MIN_FRAME_BYTES = 2048


class CameraError(RuntimeError):
    """No usable frame could be captured."""


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def capture_frame(cloud, kx_cam_exe: str, workdir, *, wait_secs: int = 40) -> str:
    """Open the camera, grab one frame and close it again. Returns the JPEG path.

    A frame written by an earlier capture is never returned: the old file is
    deleted first and the helper's output must be newer than this call.
    """
    exe = Path(kx_cam_exe)
    if not exe.is_file():
        raise CameraError(
            f"kx_cam.exe was not found at {exe}. Build it from native/kx_cam.cpp "
            "or point [camera] kx_cam_exe at it.")
    wd = Path(workdir)
    wd.mkdir(parents=True, exist_ok=True)
    if not str(wd).isascii() or not str(exe).isascii():
        raise CameraError(
            f"the camera helper cannot open non-ASCII paths; use an ASCII-only folder "
            f"for [camera] dir and kx_cam_exe (got {wd})")

    sw = cloud.camera_open()
    frame = wd / "bed.jpg"
    cfg_path = wd / "cfg.json"
    cfg = {
        "appid": sw["appid"], "token": sw["rtc_token"], "channel": sw["channel"],
        "uid": sw.get("client_uid", 0), "key": sw["encryption_key"],
        "salt_b64": sw["encryption_kdf_salt"], "out": str(frame), "wait_secs": int(wait_secs),
    }
    cfg_path.write_text(json.dumps(cfg), encoding="ascii")

    started = time.time()
    _remove(frame)
    try:
        proc = subprocess.run([str(exe), str(cfg_path)], capture_output=True, text=True,
                              cwd=str(wd), timeout=int(wait_secs) + 30)
    finally:
        cloud.camera_close()

    fresh = frame.is_file() and os.path.getmtime(frame) >= started - 2
    if not fresh or frame.stat().st_size < MIN_FRAME_BYTES:
        lines = (proc.stdout + proc.stderr).strip().splitlines()
        tail = " | ".join(lines[-3:]) if lines else "no output"
        raise CameraError(
            "the camera returned no fresh frame (the previous frame was deleted and is not "
            f"reused): {tail}")
    return str(frame)
