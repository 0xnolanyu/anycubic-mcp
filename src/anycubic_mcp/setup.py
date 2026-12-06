"""`anycubic-setup` — one-shot first-run wizard for anycubic-mcp.

Stages (auto-detecting, asking only when unavoidable):

 1. write the example config if no config exists yet
 2. find the Anycubic Cloud session token of a running desktop app
    (memory scan; see :mod:`anycubic_mcp.token_scan`) and validate it
    against the cloud API; a token already stored in the token file is
    used as a fallback when the app is not running
 3. store the token in the token file named by the config (mode 0600)
 4. list the account's printers and, when there is exactly one, offer to
    write ``[printer] id`` into the config (``--printer-id``/``--yes``
    make this non-interactive)

Exit codes: 0 success, 1 no usable token, 2 environment/usage error.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from . import token_scan as ts
from .config import load, write_example

__all__ = ["main", "set_printer_id"]


def set_printer_id(path, printer_id: int) -> bool:
    """Write ``id`` under ``[printer]`` in the TOML config at ``path``.

    A line-level edit: only the ``id = ...`` line inside the ``[printer]``
    section changes, every other line is preserved byte-for-byte. The key is
    inserted right after the section header when missing. Returns True on
    success, False when the file cannot be read or written.
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    section = ""
    replaced = False
    for line in lines:
        header = re.match(r"\s*\[([^\]]+)\]\s*$", line)
        if header:
            if section == "printer" and not replaced:  # section ended without an id key
                out.append(f"id = {printer_id}\n")
                replaced = True
            section = header.group(1).strip().lower()
            out.append(line)
            continue
        if section == "printer" and re.match(r"\s*id\s*=", line):
            out.append(f"id = {printer_id}\n")
            replaced = True
            continue
        out.append(line)
    if section == "printer" and not replaced:
        out.append(f"id = {printer_id}\n")
        replaced = True
    if not replaced:  # no [printer] section at all: append one
        out.append(f"\n[printer]\nid = {printer_id}\n")
    try:
        path.write_text("".join(out), encoding="utf-8")
    except OSError:
        return False
    return True


def _confirm(prompt: str, default: bool = True) -> bool:
    """Ask a yes/no question on stdin; empty input takes the default."""
    hint = "Y/n" if default else "y/N"
    try:
        answer = input(f"{prompt} [{hint}] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    if not answer:
        return default
    return answer in ("y", "yes")


def _fail(message: str, code: int = 1) -> int:
    print(f"error: {message}", file=sys.stderr)
    return code


def main(argv: list[str] | None = None) -> int:
    """Entry point of the ``anycubic-setup`` console script."""
    ap = argparse.ArgumentParser(
        prog="anycubic-setup",
        description="Collect everything anycubic-mcp needs: config, session token, printer id.")
    ap.add_argument("--config", metavar="PATH",
                    help="config file to use (default: $ANYCUBIC_MCP_CONFIG or "
                         "~/.anycubic-mcp/config.toml)")
    ap.add_argument("--printer-id", type=int, metavar="ID",
                    help="write this printer id into the config without asking")
    ap.add_argument("--yes", "-y", action="store_true",
                    help="accept the single detected printer without asking")
    args = ap.parse_args(argv)

    print("== anycubic-mcp setup ==")

    # -- 1. config ---------------------------------------------------------
    try:
        cfg_path = write_example(args.config)
    except OSError as e:
        return _fail(f"cannot write the example config: {e}", code=2)
    print(f"[1] config: {cfg_path}")

    try:
        cfg = load(args.config)
    except Exception as e:  # unreadable TOML etc.
        return _fail(f"cannot load the config: {e}", code=2)
    token_file = Path(cfg["token_file"])

    # -- 2. session token --------------------------------------------------
    print("[2] scanning a running Anycubic app for the session token ...")
    found = ts.find_token(progress=ts.progress_printer())
    if found:
        state = "validated" if found.get("validated") else "found"
        print(f"    {state} in pid {found['pid']} ({found['process'] or 'unknown'}), "
              f"len={found['len']}")
        token = found["token"]
    else:
        existing = (cfg.get("token") or "").strip()
        if not existing:
            print(f"    nothing found.\n{ts.NOT_FOUND_HINT}")
            return _fail("no session token available", code=1)
        ok, message = ts.validate(existing)
        if not ok:
            print(f"    nothing found in memory; the stored token is not valid: {message}")
            print(f"    start the app and re-run, or refresh the token file {token_file}")
            return _fail("no valid session token available", code=1)
        print(f"    app not running, but the stored token still validates: {message}")
        token = existing

    # -- 3. token file ------------------------------------------------------
    try:
        ts.write_secret(token_file, token)
    except OSError as e:
        return _fail(f"cannot write the token file {token_file}: {e}", code=2)
    print(f"[3] session token: saved to {token_file} (masked: {ts.mask(token)})")

    # -- 4. printers --------------------------------------------------------
    print("[4] listing printers ...")
    try:
        printers = ts.list_printers(token)
    except Exception as e:
        print(f"    cannot list printers: {e}")
        printers = []
    if not printers:
        print("    no printers visible on this account; set [printer] id manually later")
        print("done (token ready; printer id still unset)")
        return 0
    for p in printers:
        print(f"    {p['id']}  {p['name']}")

    chosen: int | None = None
    if args.printer_id is not None:
        chosen = args.printer_id
        print(f"    using --printer-id {chosen}")
    elif len(printers) == 1:
        p = printers[0]
        if args.yes or _confirm(f"    use printer {p['name']!r} (id {p['id']}) as the default?"):
            chosen = p["id"]
        else:
            print("    skipped; set [printer] id manually in the config")
    else:
        print(f"    {len(printers)} printers found; re-run with --printer-id <id> "
              "to pick one, or edit the config")
    if chosen is None:
        print("done (token ready; printer id still unset)")
        return 0

    if not set_printer_id(cfg_path, chosen):
        return _fail(f"cannot update [printer] id in {cfg_path}", code=2)
    print(f"done -> config {cfg_path} (printer id = {chosen})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
