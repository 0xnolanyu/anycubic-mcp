"""Setup from a conversation: what is missing, and how to save it.

The user never edits ``config.toml`` by hand. An agent calls
``setup_status`` (or the MCP tool of the same name), is told which fields
are missing and what to ask for, then saves the answers with ``save``.
Tokens are the exception: they go into the token file (mode 0600), never
into the TOML file and never into a tool result.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib  # type: ignore[no-redef]

# setting name -> (section, key) in config.toml
FIELD: dict[str, tuple[str, str]] = {
    "printer_id": ("printer", "id"),
    "camera_enabled": ("camera", "enabled"),
    "kx_cam_exe": ("camera", "kx_cam_exe"),
    "camera_dir": ("camera", "dir"),
    "camera_timeout_s": ("camera", "timeout_s"),
    "vision_base_url": ("vision", "base_url"),
    "vision_models": ("vision", "models"),
    "vision_api_key": ("vision", "api_key"),
}
SECTION_ORDER = ("cloud", "printer", "camera", "vision", "queue")

# What an agent should do about each missing required item.
ASK: dict[str, str] = {
    "token": (
        "The cloud session token of a signed-in Anycubic desktop app (Anycubic Slicer Next). "
        "Ask the user to open that app and sign in, then call setup_save with scan_token=true. "
        "If no app is running or the scan finds nothing, ask the user to run "
        "`anycubic-token --show` in a terminal and paste the token, and pass it as `token`. "
        "Never ask the user to type the token into the config file."
    ),
    "printer_id": (
        "The numeric id of the printer to control. Call list_printers, show the user the names, "
        "ask which one to use, and pass its id as printer_id."
    ),
}
OPTIONAL_HINT = (
    "Camera and vision are optional. Without them the empty-bed check relies on the printer's "
    "clean-plate flag or on an operator confirmation; ask the user whether they want them."
)


# ---------------------------------------------------------------- reading
def status(cfg: dict, token_state: str = "unchecked", token_detail: str = "",
           printers: list | None = None) -> dict:
    """Describe the configuration without revealing secrets.

    ``token_state`` is one of ``missing`` / ``unchecked`` / ``valid`` / ``invalid``.
    ``printers`` (from the cloud) is used to tell whether ``printer_id`` exists.
    """
    token = str(cfg.get("token") or "")
    pid = int(cfg.get("printer_id") or 0)
    models = [str(m) for m in (cfg.get("vision_models") or [])]
    exe = str(cfg.get("kx_cam_exe") or "")
    known = None
    if printers is not None:
        known = any(int(p.get("id") or 0) == pid for p in printers if isinstance(p, dict))

    required = {
        "token": {
            "set": bool(token),
            "masked": (token[:8] + "…") if token else None,
            "file": cfg.get("token_file"),
            "overridden_by_env": bool(os.environ.get("ANYCUBIC_TOKEN")),
            "state": token_state if token else "missing",
            "detail": token_detail,
        },
        "printer_id": {"set": pid > 0, "value": pid or None, "known_to_cloud": known},
    }
    optional = {
        "camera": {
            "enabled": bool(cfg.get("camera_enabled", True)),
            "kx_cam_exe": exe,
            "exe_exists": bool(exe) and os.path.isfile(exe),
            "dir": cfg.get("camera_dir"),
        },
        "vision": {
            "set": bool(cfg.get("vision_base_url")) and bool(models),
            "base_url": str(cfg.get("vision_base_url") or ""),
            "models": models,
            "api_key_set": bool(cfg.get("vision_api_key")),
        },
    }
    missing = []
    if not token or token_state == "invalid":
        missing.append("token")
    if pid <= 0 or known is False:
        missing.append("printer_id")
    path = str(cfg.get("config_path") or "")
    return {
        "ok": not missing,
        "config_path": path,
        "config_exists": bool(path) and os.path.exists(path),
        "required": required,
        "optional": optional,
        "missing": missing,
        "ask": {name: ASK[name] for name in missing},
        "optional_hint": OPTIONAL_HINT,
    }


# ---------------------------------------------------------------- writing
def _models(v) -> list[str]:
    if isinstance(v, str):
        v = [x.strip() for x in v.replace(";", ",").split(",")]
    if not isinstance(v, (list, tuple)):
        raise ValueError("vision_models must be a list of model names or a comma-separated string")
    out = [str(x).strip() for x in v if str(x).strip()]
    if not out:
        raise ValueError("vision_models is empty")
    return out


def _path(v) -> str:
    return str(Path(str(v)).expanduser())


def coerce(name: str, v) -> object:
    """Validate one setting; raise ValueError with a message for the agent."""
    if name == "printer_id":
        if isinstance(v, bool) or not str(v).strip().lstrip("-").isdigit() or int(v) <= 0:
            raise ValueError("printer_id must be a positive integer (the numeric cloud printer id)")
        return int(v)
    if name == "camera_enabled":
        if isinstance(v, str):
            low = v.strip().lower()
            if low not in ("true", "false", "1", "0", "yes", "no"):
                raise ValueError("camera_enabled must be true or false")
            return low in ("true", "1", "yes")
        return bool(v)
    if name == "camera_timeout_s":
        if isinstance(v, bool) or not str(v).strip().isdigit() or int(v) <= 0:
            raise ValueError("camera_timeout_s must be a positive number of seconds")
        return int(v)
    if name == "vision_models":
        return _models(v)
    if name == "vision_base_url":
        s = str(v).strip().rstrip("/")
        if s and not s.lower().startswith(("http://", "https://")):
            raise ValueError("vision_base_url must be an http(s) URL such as http://127.0.0.1:4000/v1 "
                             "(an OpenAI-compatible endpoint), or an empty string to disable vision")
        return s
    if name == "vision_api_key":
        return str(v)
    if name in ("kx_cam_exe", "camera_dir"):
        if not str(v).strip():
            raise ValueError(f"{name} must be a path")
        return _path(v)
    raise ValueError(f"unknown setting {name!r}; known: {', '.join(sorted(FIELD))}")


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, str):
        # literal string: Windows paths keep their backslashes as they are
        if "'" not in v and "\n" not in v and all(ord(c) >= 32 or c == "\t" for c in v):
            return "'" + v + "'"
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    raise TypeError(f"cannot store a value of type {type(v).__name__} in the config")


def dump(data: dict) -> str:
    """Render a {section: {key: scalar | [scalars]}} dict as TOML."""
    out = ["# anycubic-mcp configuration. Relative paths resolve against this file's folder.",
           "# Written by setup_save; the token lives in its own file, never here.", ""]
    sections = list(SECTION_ORDER) + sorted(k for k in data if k not in SECTION_ORDER)
    for sec in sections:
        body = data.get(sec)
        if not isinstance(body, dict) or not body:
            continue
        out.append(f"[{sec}]")
        for key, val in body.items():
            if isinstance(val, dict):
                raise TypeError("nested tables are not supported in this config file")
            out.append(f"{key} = {_value(val)}")
        out.append("")
    return "\n".join(out)


def save(config_path, updates: dict) -> dict:
    """Merge ``updates`` (setting name -> value, None = leave unchanged) into the TOML file.

    Existing keys the caller does not mention are kept. The file is replaced
    atomically and gets owner-only permissions where the OS supports it.
    Returns ``{"path", "saved"}``.
    """
    clean: dict[str, object] = {}
    for name, val in (updates or {}).items():
        if val is None:
            continue
        clean[name] = coerce(name, val)
    path = Path(config_path)
    data: dict = {}
    if path.exists():
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    for name, val in clean.items():
        sec, key = FIELD[name]
        data.setdefault(sec, {})[key] = val
    text = dump(data)              # render first: a bad value must not touch the file
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return {"path": str(path), "saved": sorted(clean)}
