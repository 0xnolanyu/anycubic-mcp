"""Configuration for anycubic-mcp.

Everything lives in one TOML file (``~/.anycubic-mcp/config.toml`` by default,
override with ``ANYCUBIC_MCP_CONFIG``). Relative paths inside the file are
resolved against the file's own directory, so the folder can be moved or
synced between machines. Environment variables win over the file.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

DEFAULT_DIR = Path(os.environ.get("ANYCUBIC_MCP_HOME") or Path.home() / ".anycubic-mcp")
DEFAULT_CONFIG = DEFAULT_DIR / "config.toml"

EXAMPLE = """\
# anycubic-mcp configuration. Relative paths are resolved against this file's folder.
# Environment variables that override the file: ANYCUBIC_TOKEN, ANYCUBIC_PRINTER_ID,
# VISION_BASE_URL, VISION_MODELS (comma-separated), VISION_API_KEY.

[cloud]
# Session token of a logged-in Anycubic desktop app. Written by `anycubic-token`.
# Leave empty if you set the token with ANYCUBIC_TOKEN.
session_token = ""
# Or keep the token in its own file.
session_token_file = "session_token.txt"

[printer]
# Printer id from `anycubic-token --list-printers` [ANYCUBIC_PRINTER_ID].
id = 0

[camera]
# Capture bed photos through the printer camera.
enabled = true
# Agora capture helper built from native/kx_cam.cpp.
kx_cam_exe = "kx_cam.exe"
# Working folder for the helper. Keep it ASCII-only: the helper cannot open
# other paths.
dir = "camera"
# Seconds to wait for a frame.
timeout_s = 40

[vision]
# OpenAI-compatible chat endpoint used to decide whether the bed is empty.
# Leave empty to disable vision [VISION_BASE_URL].
base_url = ""
# Model(s) tried in order; the first one is primary, the rest are fallbacks.
# A fallback's "empty" verdict is never trusted on its own [VISION_MODELS].
models = []
# API key [VISION_API_KEY].
api_key = ""

[queue]
# Local print queue file.
file = "queue.json"
"""


def _rel(base: Path, value) -> str:
    """Resolve a path from the config file against the file's own folder."""
    if value is None or value == "":
        return ""
    p = Path(str(value)).expanduser()
    if not p.is_absolute():
        p = base / p
    return str(p)


def _as_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    return [str(v).strip() for v in value if str(v).strip()]


def load(config_path=None) -> dict:
    """Load the configuration as a flat dict of resolved values."""
    path = Path(config_path or os.environ.get("ANYCUBIC_MCP_CONFIG") or DEFAULT_CONFIG)
    data: dict = {}
    if path.exists():
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    base = path.parent if path.exists() else Path(DEFAULT_DIR)   # no file: everything lives in the home dir

    cloud = data.get("cloud", {})
    printer = data.get("printer", {})
    camera = data.get("camera", {})
    vision = data.get("vision", {})
    queue = data.get("queue", {})

    token_file = _rel(base, cloud.get("session_token_file") or "session_token.txt")
    token = os.environ.get("ANYCUBIC_TOKEN") or str(cloud.get("session_token") or "")
    if not token and token_file and Path(token_file).exists():
        token = Path(token_file).read_text(encoding="utf-8").strip()

    models = _as_list(vision.get("models"))
    single = str(vision.get("model") or "").strip()
    if single and single not in models:
        models.insert(0, single)
    models = _as_list(os.environ.get("VISION_MODELS")) or models

    return {
        "config_path": str(path),
        "home": str(base),
        "token": token,
        "token_file": token_file,
        "printer_id": int(os.environ.get("ANYCUBIC_PRINTER_ID") or printer.get("id") or 0),
        "camera_enabled": bool(camera.get("enabled", True)),
        "kx_cam_exe": _rel(base, camera.get("kx_cam_exe") or "kx_cam.exe"),
        "camera_dir": _rel(base, camera.get("dir") or "camera"),
        "camera_timeout_s": int(camera.get("timeout_s", 40)),
        "vision_base_url": os.environ.get("VISION_BASE_URL") or str(vision.get("base_url") or ""),
        "vision_models": models,
        "vision_api_key": os.environ.get("VISION_API_KEY") or str(vision.get("api_key") or ""),
        "queue_file": _rel(base, queue.get("file") or "queue.json"),
    }


def write_example(config_path=None) -> Path:
    """Write the example config unless the file already exists; return its path."""
    path = Path(config_path or os.environ.get("ANYCUBIC_MCP_CONFIG") or DEFAULT_CONFIG)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(EXAMPLE, encoding="utf-8")
    return path
