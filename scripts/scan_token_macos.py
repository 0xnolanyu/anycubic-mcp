#!/usr/bin/env python3
"""Read the cloud session token out of a running Anycubic Slicer Next on macOS.

    python scan_token_macos.py <pid> --validate --write

The slicer holds its cloud session as a ~236-character HS512 JWT (claims
create_time, exp, isCN, mode, user_id) and sends it as XX-Token. The cloud API
accepts that value as-is; no loginWithAccessToken exchange is involved.

macOS refuses to read the memory of the stock app (Developer ID + hardened
runtime, SIP enabled), so point this at a temporarily re-signed *copy* of the
app. docs/macos-token.md walks through the whole procedure.

Output discipline: only lengths, occurrence counts and JWT claim *names* are
printed. Tokens go to --out (mode 0600) and, with --write, the accepted one to
<config dir>/session_token.txt (mode 0600). Never paste a token into an issue.

--validate needs the anycubic_mcp package, so use the interpreter of the venv
it is installed in, e.g.
    ~/.local/pipx/venvs/anycubic-mcp/bin/python scripts/scan_token_macos.py ...
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import glob
import json
import os
import re
import stat
import sys
import time
from pathlib import Path

VM_REGION_BASIC_INFO_64 = 9
CHUNK = 16 << 20
OVERLAP = 4096
MIN_LEN = 100

# eyJ + at least two more segments: catches JWTs (3) and JWEs (5), ASCII and UTF-16LE.
ASCII_JWT = re.compile(rb"eyJ[A-Za-z0-9_\-]{20,}(?:\.[A-Za-z0-9_\-]{10,}){2,4}")
UTF16_JWT = re.compile(rb"e\x00y\x00J\x00(?:[A-Za-z0-9_\-]\x00){20,}(?:\.\x00(?:[A-Za-z0-9_\-]\x00){10,}){2,4}")
# A session token need not be a JWT; also collect any long token-charset run.
ASCII_RUN = re.compile(rb"[A-Za-z0-9_\-\.=]{100,600}")
UTF16_RUN = re.compile(rb"(?:[A-Za-z0-9_\-\.=]\x00){100,600}")

SLICER_DEBUG_LOGS = "~/Library/Application Support/AnycubicSlicerNext/log/debug_*.log"


class _Info(ctypes.Structure):
    """vm_region_basic_info_data_64_t"""
    _fields_ = [("protection", ctypes.c_int), ("max_protection", ctypes.c_int),
                ("inheritance", ctypes.c_uint), ("shared", ctypes.c_uint),
                ("reserved", ctypes.c_uint), ("offset", ctypes.c_uint64),
                ("behavior", ctypes.c_int), ("user_wired_count", ctypes.c_ushort)]


def _libc():
    libc = ctypes.CDLL(None, use_errno=True)
    u32, u64, i32 = ctypes.c_uint32, ctypes.c_uint64, ctypes.c_int
    libc.task_for_pid.restype = i32
    libc.task_for_pid.argtypes = [u32, i32, ctypes.POINTER(u32)]
    libc.mach_vm_region.restype = i32
    libc.mach_vm_region.argtypes = [u32, ctypes.POINTER(u64), ctypes.POINTER(u64), i32,
                                    ctypes.POINTER(_Info), ctypes.POINTER(u32), ctypes.POINTER(u32)]
    libc.mach_vm_read_overwrite.restype = i32
    libc.mach_vm_read_overwrite.argtypes = [u32, u64, u64, ctypes.c_void_p, ctypes.POINTER(u64)]
    libc.mach_port_deallocate.restype = i32
    libc.mach_port_deallocate.argtypes = [u32, u32]
    return libc


def config_dir(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    return Path(os.environ.get("ANYCUBIC_MCP_HOME", Path.home() / ".anycubic-mcp"))


def plausible(tok: str) -> bool:
    """A long token-charset run that mixes letters and digits and is not a sentence."""
    if len(tok) < MIN_LEN or tok.count(".") > 6:
        return False
    seen = set(ch.isdigit() for ch in tok if ch.isalnum())
    return seen == {True, False}


def known_log_tokens() -> set[str]:
    """Tokens the slicer itself wrote to its debug log (makeronline access tokens).

    They are logged for the embedded model-library pages and are NOT the cloud
    session: they never validate. Skipping them saves two wasted requests.
    """
    out: set[str] = set()
    for f in glob.glob(os.path.expanduser(SLICER_DEBUG_LOGS)):
        try:
            out.update(m.group(0).decode("ascii", "replace")
                       for m in ASCII_JWT.finditer(Path(f).read_bytes()))
        except OSError:
            pass
    return out


def collect(data: bytes, hits: dict[str, dict[str, int]], jwt_only: bool) -> None:
    """Add every token-shaped string found in one chunk of memory to `hits`."""
    def add(tok: str, kind: str) -> None:
        hits.setdefault(tok, {"jwt": 0, "run": 0})[kind] += 1

    for m in ASCII_JWT.finditer(data):
        add(m.group(0).decode("ascii", "replace"), "jwt")
    for m in UTF16_JWT.finditer(data):
        add(m.group(0).decode("utf-16-le", "replace"), "jwt")
    if not jwt_only:
        for rx, enc in ((ASCII_RUN, "ascii"), (UTF16_RUN, "utf-16-le")):
            for m in rx.finditer(data):
                tok = m.group(0).decode(enc, "replace")
                if plausible(tok):
                    add(tok, "run")


def scan(task: int, libc, jwt_only: bool) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    """Read every readable+writable region of `task` and collect token-shaped strings."""
    hits: dict[str, dict[str, int]] = {}
    stats = {"regions": 0, "rw_regions": 0, "bytes": 0, "unreadable_chunks": 0}
    self_port = ctypes.c_uint32.in_dll(libc, "mach_task_self_").value

    address, size = ctypes.c_uint64(0), ctypes.c_uint64(0)
    while True:
        info = _Info()
        count, obj = ctypes.c_uint32(ctypes.sizeof(_Info) // 4), ctypes.c_uint32(0)
        kr = libc.mach_vm_region(task, ctypes.byref(address), ctypes.byref(size),
                                 VM_REGION_BASIC_INFO_64, ctypes.byref(info),
                                 ctypes.byref(count), ctypes.byref(obj))
        if kr != 0:
            break
        start, length = address.value, size.value
        if obj.value:
            libc.mach_port_deallocate(self_port, obj)
        address.value = start + length
        stats["regions"] += 1
        if not (info.protection & 1) or not (info.protection & 2):  # not readable+writable
            continue
        stats["rw_regions"] += 1
        buf = ctypes.create_string_buffer(min(CHUNK, max(length, 1)))
        pos = 0
        while pos < length:
            n = min(CHUNK, length - pos)
            got = ctypes.c_uint64(0)
            kr = libc.mach_vm_read_overwrite(task, start + pos, n,
                                             ctypes.c_void_p(ctypes.addressof(buf)), ctypes.byref(got))
            if kr != 0 or got.value == 0:
                stats["unreadable_chunks"] += 1
                pos += n
                continue
            data = buf.raw[:got.value]
            stats["bytes"] += len(data)
            collect(data, hits, jwt_only)
            pos += n - OVERLAP if n > OVERLAP else n  # keep tokens that straddle a chunk edge
    return hits, stats


def describe(tok: str) -> dict:
    """Non-secret facts about a candidate: length, segment count, claim names."""
    parts = tok.split(".")
    d: dict = {"len": len(tok), "segments": len(parts)}
    try:
        dec = lambda s: json.loads(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)))
        head = dec(parts[0])
        if not isinstance(head, dict):
            raise ValueError("not JSON")
        d["alg"] = head.get("alg")
        body = dec(parts[1]) if len(parts) >= 2 else {}
        if isinstance(body, dict):
            d["claims"] = sorted(body.keys())
            for k in ("exp", "iat"):
                if isinstance(body.get(k), (int, float)):
                    d[k] = time.strftime("%Y-%m-%d", time.localtime(body[k]))
    except Exception:
        d["decode"] = "opaque"
    return d


def validate(cands: list[tuple[str, dict[str, int]]], skip: set[str], max_tries: int) -> str | None:
    """Try candidates as XX-Token with the anycubic-mcp client's own headers."""
    try:
        from anycubic_mcp.cloud import AnycubicCloud
    except ImportError:
        sys.exit("--validate needs the anycubic_mcp package; run this script with the interpreter "
                 "of the venv it is installed in (e.g. ~/.local/pipx/venvs/anycubic-mcp/bin/python)")
    probes = ("/v2/message/getMessageCount", "/work/printer/printersStatus?printer_ids=0")
    tried = 0
    for tok, meta in cands:
        if tok in skip or tried >= max_tries:
            continue
        tried += 1
        ok, code, msg = False, None, ""
        try:
            client = AnycubicCloud(tok)
            for path in probes:
                resp = client.call("GET", path)
                code, msg = resp.get("code"), str(resp.get("msg"))[:60]
                if code == 1:
                    ok = True
                    break
        except Exception as e:  # network error, HTTP error, ...
            code, msg = None, f"{type(e).__name__}: {str(e)[:60]}"
        print(f"  try#{tried} len={len(tok)} jwt={meta['jwt']} run={meta['run']}: "
              f"code={code} msg={msg!r} -> {'ACCEPTED' if ok else 'rejected'}")
        if ok:
            return tok
        time.sleep(0.4)
    return None


def write_secret(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text + "\n")
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    print(f"wrote {path} (mode 0600)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("pid", type=int, help="PID of the re-signed slicer copy (not the stock app)")
    ap.add_argument("--validate", action="store_true", help="test candidates against the cloud API")
    ap.add_argument("--write", action="store_true", help="write the accepted token to "
                    "<config dir>/session_token.txt (implies --validate)")
    ap.add_argument("--out", type=Path, help="also save all candidates here (mode 0600)")
    ap.add_argument("--exclude", type=Path, help="candidates file from an earlier --out taken "
                    "while logged out; those strings are skipped by --validate")
    ap.add_argument("--jwt-only", action="store_true", help="fast probe: only eyJ-shaped strings")
    ap.add_argument("--max-tries", type=int, default=15, help="max candidates sent to the API")
    ap.add_argument("--config-dir", default=None, help="default: $ANYCUBIC_MCP_HOME or ~/.anycubic-mcp")
    args = ap.parse_args()

    skip = known_log_tokens()
    if args.exclude:
        skip |= {c["token"] if isinstance(c, dict) else c for c in json.loads(args.exclude.read_text())}
    print(f"known non-working tokens skipped: {len(skip)}")

    libc = _libc()
    task = ctypes.c_uint32(0)
    kr = libc.task_for_pid(ctypes.c_uint32.in_dll(libc, "mach_task_self_").value, args.pid, ctypes.byref(task))
    if kr != 0:
        print(f"task_for_pid({args.pid}) -> {kr}: memory is not readable. Is this the stock app "
              f"(hardened runtime) or SIP-protected? See docs/macos-token.md.")
        return 2
    try:
        t0 = time.time()
        hits, stats = scan(task, libc, args.jwt_only)
    finally:
        libc.mach_port_deallocate(ctypes.c_uint32.in_dll(libc, "mach_task_self_").value, task)

    cands = [(t, m) for t, m in hits.items() if (m["jwt"] or plausible(t)) and t not in skip]
    cands.sort(key=lambda x: (0 if x[1]["jwt"] else 1, -(x[1]["jwt"] + x[1]["run"]), -len(x[0])))
    n_jwt = sum(1 for _, m in cands if m["jwt"])
    print(f"scan: {stats['rw_regions']}/{stats['regions']} writable regions, "
          f"{stats['bytes'] / 1e6:.0f} MB read, {stats['unreadable_chunks']} unreadable chunks, "
          f"{time.time() - t0:.1f}s")
    print(f"candidates: {len(cands)} (eyJ-shaped: {n_jwt}, other: {len(cands) - n_jwt})")
    for i, (tok, m) in enumerate(cands[:12], 1):
        print(f"  #{i}: jwt={m['jwt']} run={m['run']} {describe(tok) if m['jwt'] else {'len': len(tok), 'dots': tok.count('.')}}")
    if not cands:
        print("nothing found: the slicer is probably not signed in (or this is the wrong PID)")
        return 3
    if args.out:
        write_secret(args.out, json.dumps([{"token": t, **m} for t, m in cands]))

    if not (args.validate or args.write):
        print("re-run with --validate (add --write to store the token)")
        return 0
    print("validating candidates against the cloud API ...")
    winner = validate(cands, skip, args.max_tries)
    if not winner:
        print("no candidate accepted; if the account is signed in, re-run with a larger --max-tries")
        return 3
    print(f"RESULT: accepted token, len={len(winner)} {describe(winner)}")
    if args.write:
        write_secret(config_dir(args.config_dir) / "session_token.txt", winner)
    return 0


if __name__ == "__main__":
    sys.exit(main())
