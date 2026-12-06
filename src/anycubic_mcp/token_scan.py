"""Find, validate and store the Anycubic Cloud session token of a running app.

The anycubic-mcp client talks to the Anycubic Cloud workbench API with the
*session token* of a logged-in Anycubic desktop app (``AnycubicSlicerNext.exe``
on Windows, the Anycubic slicer app on macOS). That token is a 236-character
JWT (header ``eyJ0eXAiOiJKV1Qi...``, payload claims ``user_id``,
``create_time``, ``exp``) which the app keeps in process memory, both as ASCII
and sometimes as UTF-16LE wide text. Other JWT-shaped strings in the same
memory are noise: a ~1195-character RS256 token issued by ``ucl.makeronline.cn``
(a different login, always rejected by the cloud API with code 10001) plus
assorted 210/211/235/238-character strings. Candidates are therefore ranked
and, by default, *validated* against the cloud API before being reported:

    GET {base}/work/printer/getPrinters    code 1     -> valid
                                          code 10001 -> expired / invalid

The app must be running and signed in. On Windows, after a fresh app start the
cloud module only initialises once the workbench/cloud page has been opened;
scanning before that finds nothing. On macOS the stock app's memory is not
readable (hardened runtime + SIP); scan a temporarily re-signed *copy* of the
app instead (see docs/macos-token.md).

Output discipline: tokens are printed masked (first 8 characters) unless
``--show`` is passed; ``--write`` stores the token in the token file named by
the config with mode 0600. Never paste a full token into an issue.

This module merges the two former standalone scanners
``scripts/scan_token_wide.py`` (Windows) and ``scripts/scan_token_macos.py``
(macOS); those files are thin shims now. The memory-walking mechanics are kept
exactly as they were on each platform: on Windows the
MEMORY_BASIC_INFORMATION64 layout with both ``__alignment`` fields, full
argtypes/restype on kernel32 (without them VirtualQueryEx returns garbage),
OpenProcess rights ``0x10 | 0x043A`` (the ``0x10 | 0x0400`` variant fails with
error 87 on this app), the readable-region test on State/Protect, regions
capped at 256 MB read in 4 MB chunks; on macOS the Mach
vm_region/vm_read_overwrite walk over readable+writable regions. The scan
patterns from both scanners are covered by the merged set below (the Windows
scanner's two patterns are strict subsets of it).

CLI (console script ``anycubic-token``, or ``python -m anycubic_mcp.token_scan``):

    anycubic-token                    scan, validate, print the token masked
    anycubic-token --write            also store it in the config's token file
    anycubic-token --list-printers    show printers and the [printer] id line
    anycubic-token --pid PID          scan one process
    anycubic-token --all [--show]     print every candidate (masked by default)
    anycubic-token --no-validate      skip the cloud API check
    anycubic-token --json             machine-readable output

Exit codes: 0 success, 1 nothing found / validation failed, 2 usage or
environment error.
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import requests

from .cloud import AnycubicCloud, AuthExpired, CloudError, DEFAULT_BASE

__all__ = [
    "DEFAULT_PROCESS_NAMES",
    "DEFAULT_BASE",
    "NOT_FOUND_HINT",
    "collect",
    "describe",
    "find_processes",
    "find_token",
    "list_printers",
    "main",
    "mask",
    "plausible",
    "progress_printer",
    "rank",
    "scan_process",
    "scan_task",
    "validate",
    "write_secret",
]

DEFAULT_PROCESS_NAMES: tuple[str, ...] = ("anycubicslicernext", "anycubic")

MIN_LEN = 100                        # shortest candidate worth reporting
MAX_CANDIDATE_LEN = 4096             # sanity cap; the session token is 236
_CHUNK_WIN = 4 * 1024 * 1024         # Windows read chunk (4 MB)
_REGION_CAP_WIN = 256 * 1024 * 1024  # skip Windows regions larger than 256 MB
_CHUNK_MAC = 16 * 1024 * 1024        # macOS read chunk (16 MB)
OVERLAP = 4096                       # chunk overlap so tokens cannot straddle edges
VM_REGION_BASIC_INFO_64 = 9
_USER_MAX_ADDR = 0x7FFFFFFFFFFF      # Windows user-mode address space limit
_INVALID_HANDLE = 0xFFFFFFFFFFFFFFFF
_NOISE_ISSUERS = ("ucl.makeronline.cn",)
_MAX_PROCESSES = 4                   # processes find_token scans at most
_MAX_VALIDATION_TRIES = 12           # candidates sent to the API per process

NOT_FOUND_HINT = (
    "No usable session token found. Start the Anycubic desktop app "
    "(AnycubicSlicerNext.exe / Anycubic Slicer), sign in, and make sure the "
    "workbench/cloud page has been opened at least once in this session (on "
    "Windows the cloud module initialises lazily); then re-run. On macOS the "
    "stock app's memory is not readable - scan a re-signed copy of the app "
    "instead (docs/macos-token.md)."
)

# eyJ + at least two more segments: catches JWTs (3) and JWEs (5), ASCII and UTF-16LE.
ASCII_JWT = re.compile(rb"eyJ[A-Za-z0-9_\-]{20,}(?:\.[A-Za-z0-9_\-]{10,}){2,4}")
UTF16_JWT = re.compile(rb"e\x00y\x00J\x00(?:[A-Za-z0-9_\-]\x00){20,}(?:\.\x00(?:[A-Za-z0-9_\-]\x00){10,}){2,4}")
# A session token need not be a JWT; also collect any long token-charset run.
ASCII_RUN = re.compile(rb"[A-Za-z0-9_\-\.=]{100,600}")
UTF16_RUN = re.compile(rb"(?:[A-Za-z0-9_\-\.=]\x00){100,600}")


# -- pure helpers (no I/O) ------------------------------------------------


def plausible(tok: str) -> bool:
    """A long token-charset run that mixes letters and digits and is not a sentence."""
    if len(tok) < MIN_LEN or tok.count(".") > 6:
        return False
    seen = set(ch.isdigit() for ch in tok if ch.isalnum())
    return seen == {True, False}


def describe(tok: str) -> dict:
    """Non-secret facts about a candidate: length, segment count, claim names."""
    parts = tok.split(".")
    d: dict = {"len": len(tok), "segments": len(parts)}

    def dec(s: str):
        return json.loads(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)))

    try:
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


def collect(data: bytes, hits: dict[str, dict[str, int]], jwt_only: bool) -> None:
    """Add every token-shaped string found in one chunk of memory to ``hits``."""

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


def mask(token: str, keep: int = 8) -> str:
    """Mask a token for display: first ``keep`` characters, or all stars if short."""
    if len(token) <= keep + 4:
        return "*" * len(token)
    return token[:keep] + "..."


def _jwt_payload(token: str) -> dict | None:
    """Decoded payload segment of a JWT-shaped string, or None."""
    parts = token.split(".")
    if len(parts) < 2 or not parts[1]:
        return None
    try:
        obj = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


def _is_jwt(tok: str) -> bool:
    return tok.startswith("eyJ") and tok.count(".") >= 2


def _known_noise(tok: str) -> bool:
    """Candidates that are known to never validate (a different login).

    The ~1195-char RS256 token issued by ``ucl.makeronline.cn`` belongs to the
    embedded model-library login and is always rejected with code 10001;
    skipping it saves a wasted request.
    """
    payload = _jwt_payload(tok)
    if not payload:
        return False
    iss = str(payload.get("iss") or "")
    return any(iss == issuer or issuer in iss for issuer in _NOISE_ISSUERS)


def rank(candidates: list[dict]) -> list[dict]:
    """Rank candidates; the sort is stable within each group.

    Order: the 236-character JWT (the real cloud session token on Windows)
    first, then other JWT-shaped strings by length ascending, then everything
    else in input order. The 1195-char makeronline token and the 210/238-char
    strings rank below the real token but above opaque runs.
    """

    def sort_key(c: dict):
        tok = c.get("token", "")
        if _is_jwt(tok):
            return (0, 0) if len(tok) == 236 else (1, len(tok))
        return (2, 0)

    return sorted(candidates, key=sort_key)


# -- process discovery -----------------------------------------------------


def find_processes(name_substrings=DEFAULT_PROCESS_NAMES) -> list[tuple[int, str]]:
    """Return ``(pid, process_name)`` of processes whose name contains any of
    ``name_substrings`` (matched case-insensitively).

    Windows uses a Toolhelp32 snapshot through ctypes (no PowerShell, no
    extra dependencies); macOS uses ``ps``. Raises RuntimeError on unsupported
    platforms and when listing fails.
    """
    subs = [str(s).lower() for s in name_substrings if s]
    if not subs:
        return []
    if sys.platform == "win32":
        return _find_processes_windows(subs)
    if sys.platform == "darwin":
        return _find_processes_macos(subs)
    raise RuntimeError(
        f"process listing is not supported on {sys.platform!r} (Windows and macOS only)")


def _find_processes_windows(subs: list[str]) -> list[tuple[int, str]]:
    TH32CS_SNAPPROCESS = 2

    class PE32W(ctypes.Structure):
        _fields_ = [("dwSize", ctypes.c_uint32), ("cntUsage", ctypes.c_uint32),
                    ("th32ProcessID", ctypes.c_uint32), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", ctypes.c_uint32), ("cntThreads", ctypes.c_uint32),
                    ("th32ParentProcessID", ctypes.c_uint32), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", ctypes.c_uint32), ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    k32.Process32FirstW.restype = ctypes.c_int
    k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PE32W)]
    k32.Process32NextW.restype = ctypes.c_int
    k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PE32W)]
    k32.CloseHandle.restype = ctypes.c_int
    k32.CloseHandle.argtypes = [ctypes.c_void_p]

    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE:
        raise RuntimeError(
            f"CreateToolhelp32Snapshot failed with Windows error {ctypes.get_last_error()}")
    out: list[tuple[int, str]] = []
    pe = PE32W()
    pe.dwSize = ctypes.sizeof(PE32W)
    try:
        ok = bool(k32.Process32FirstW(snap, ctypes.byref(pe)))
        while ok:
            name = pe.szExeFile or ""
            if any(s in name.lower() for s in subs):
                out.append((pe.th32ProcessID, name))
            ok = bool(k32.Process32NextW(snap, ctypes.byref(pe)))
    finally:
        k32.CloseHandle(snap)
    return out


def _find_processes_macos(subs: list[str]) -> list[tuple[int, str]]:
    try:
        proc = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True,
                              text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"cannot list processes (ps failed): {e}") from e
    out: list[tuple[int, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            pid, comm = int(parts[0]), parts[1].strip()
            if any(s in comm.lower() for s in subs):
                out.append((pid, comm.rsplit("/", 1)[-1]))
    return out


# -- Windows memory walker ---------------------------------------------------

_WIN = None


def _win_kernel():
    """Bind kernel32 once with exact argtypes/restype (Windows only).

    MEMORY_BASIC_INFORMATION64 must carry both ``__alignment`` fields and
    VirtualQueryEx needs the full signature, otherwise it returns garbage
    region information.
    """
    global _WIN
    if _WIN is not None:
        return _WIN
    import ctypes.wintypes as wt

    class MBI64(ctypes.Structure):
        _fields_ = [("BaseAddress", ctypes.c_ulonglong), ("AllocationBase", ctypes.c_ulonglong),
                    ("AllocationProtect", wt.DWORD), ("__a1", wt.DWORD),
                    ("RegionSize", ctypes.c_ulonglong), ("State", wt.DWORD),
                    ("Protect", wt.DWORD), ("Type", wt.DWORD), ("__a2", wt.DWORD)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wt.HANDLE
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.VirtualQueryEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.POINTER(MBI64), ctypes.c_size_t]
    k32.ReadProcessMemory.restype = wt.BOOL
    k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                      ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k32.CloseHandle.restype = wt.BOOL
    k32.CloseHandle.argtypes = [wt.HANDLE]

    _WIN = (wt, k32, MBI64)
    return _WIN


def _scan_windows(pid: int, max_mb: int, progress, jwt_only: bool):
    """Read every readable region of ``pid`` and collect token-shaped strings.

    Mechanics kept from the original Windows scanner: OpenProcess rights
    ``0x10 | 0x043A`` (the ``0x10 | 0x0400`` variant fails with error 87 on
    this app), regions of at most 256 MB, 4 MB read chunks. ``max_mb`` limits
    how many bytes are planned in total (whole regions, in address order).
    """
    _wt, k32, MBI64 = _win_kernel()
    h = k32.OpenProcess(0x10 | 0x043A, False, pid)
    if not h:
        raise RuntimeError(
            f"OpenProcess(pid {pid}) failed with Windows error {ctypes.get_last_error()}: "
            "cannot open the process for memory reading (is it still running?)")
    try:
        budget = int(max_mb) * 1024 * 1024
        regions: list[tuple[int, int]] = []
        planned = 0
        mbi = MBI64()
        addr = 0
        while addr < _USER_MAX_ADDR:
            if not k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi),
                                      ctypes.sizeof(mbi)):
                break
            size = mbi.RegionSize
            if size == 0:
                break
            prot = mbi.Protect
            # committed + readable protection flags, and not PAGE_NOACCESS
            readable = (mbi.State == 0x1000) and (prot & (0x02 | 0x04 | 0x20 | 0x40)) \
                and not (prot & 0x01)
            if readable and size <= _REGION_CAP_WIN:
                if planned + size > budget:
                    break
                regions.append((mbi.BaseAddress, size))
                planned += size
            addr = mbi.BaseAddress + size

        hits: dict[str, dict[str, int]] = {}
        stats = {"regions": len(regions), "rw_regions": len(regions),
                 "bytes": 0, "unreadable_chunks": 0}
        done = 0
        for base, size in regions:
            off = 0
            while off < size:
                chunk = min(_CHUNK_WIN, size - off)
                buf = ctypes.create_string_buffer(chunk)
                rd = ctypes.c_size_t(0)
                if k32.ReadProcessMemory(h, ctypes.c_void_p(base + off), buf, chunk,
                                         ctypes.byref(rd)):
                    data = buf.raw[:rd.value]
                    stats["bytes"] += len(data)
                    done += len(data)
                    collect(data, hits, jwt_only)
                    if progress:
                        progress(done, planned)
                else:
                    stats["unreadable_chunks"] += 1
                off += chunk - OVERLAP if chunk > OVERLAP else chunk
        return hits, stats
    finally:
        k32.CloseHandle(h)


# -- macOS memory walker -----------------------------------------------------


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


def scan_task(task: int, libc, jwt_only: bool = False, max_bytes: int | None = None,
              progress=None) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    """Read every readable+writable region of a Mach ``task`` and collect
    token-shaped strings. ``max_bytes`` caps the planned read volume (whole
    regions, in address order; None = unlimited)."""
    hits: dict[str, dict[str, int]] = {}
    stats = {"regions": 0, "rw_regions": 0, "bytes": 0, "unreadable_chunks": 0}
    self_port = ctypes.c_uint32.in_dll(libc, "mach_task_self_").value
    budget = float("inf") if max_bytes is None else int(max_bytes)

    regions: list[tuple[int, int]] = []
    planned = 0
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
        if planned + length > budget:
            remaining = int(budget - planned)
            if remaining > 0:
                regions.append((start, remaining))
                planned += remaining
            break
        regions.append((start, length))
        planned += length

    done = 0
    for start, length in regions:
        buf = ctypes.create_string_buffer(min(_CHUNK_MAC, max(length, 1)))
        pos = 0
        while pos < length:
            n = min(_CHUNK_MAC, length - pos)
            got = ctypes.c_uint64(0)
            kr = libc.mach_vm_read_overwrite(task, start + pos, n,
                                             ctypes.c_void_p(ctypes.addressof(buf)),
                                             ctypes.byref(got))
            if kr != 0 or got.value == 0:
                stats["unreadable_chunks"] += 1
                pos += n
                continue
            data = buf.raw[:got.value]
            stats["bytes"] += len(data)
            done += len(data)
            collect(data, hits, jwt_only)
            if progress:
                progress(done, planned)
            pos += n - OVERLAP if n > OVERLAP else n  # keep tokens that straddle a chunk edge
    return hits, stats


def _scan_macos(pid: int, max_mb: int, progress, jwt_only: bool):
    """task_for_pid + Mach walk. macOS refuses to read the stock app's memory
    (hardened runtime, SIP); a re-signed copy is required."""
    libc = _libc()
    self_port = ctypes.c_uint32.in_dll(libc, "mach_task_self_").value
    task = ctypes.c_uint32(0)
    kr = libc.task_for_pid(self_port, pid, ctypes.byref(task))
    if kr != 0:
        raise RuntimeError(
            f"task_for_pid(pid {pid}) returned {kr}: memory is not readable. The stock app "
            "has the hardened runtime; scan a re-signed copy of the app (see docs/macos-token.md).")
    try:
        return scan_task(task.value, libc, jwt_only, int(max_mb) * 1024 * 1024, progress)
    finally:
        libc.mach_port_deallocate(self_port, task)


# -- platform dispatch -------------------------------------------------------


def scan_process(pid: int, *, max_mb: int = 4096, progress=None,
                 jwt_only: bool = False) -> list[dict]:
    """Scan one process' memory for token candidates.

    Returns ``[{"token": str, "kind": "jwt"|"run", "len": int}]`` — "jwt" for
    eyJ-shaped strings, "run" for other plausible long tokens. ASCII and
    UTF-16LE hits are merged (deduplicated by token text). ``progress(done_bytes,
    total_bytes)`` is an optional callback. Dispatches by platform; raises
    RuntimeError on unsupported platforms and when the process cannot be opened.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        raise ValueError(f"pid must be a positive integer, got {pid!r}")
    if sys.platform == "win32":
        hits, _stats = _scan_windows(pid, max_mb, progress, jwt_only)
    elif sys.platform == "darwin":
        hits, _stats = _scan_macos(pid, max_mb, progress, jwt_only)
    else:
        raise RuntimeError(f"process memory scanning is not supported on {sys.platform!r} "
                           "(Windows and macOS only)")
    candidates = []
    for tok, meta in hits.items():
        if len(tok) > MAX_CANDIDATE_LEN:
            continue
        candidates.append({"token": tok, "kind": "jwt" if meta["jwt"] else "run", "len": len(tok)})
    return candidates


# -- cloud validation --------------------------------------------------------


def validate(token: str, *, base: str = DEFAULT_BASE, timeout: float = 10.0) -> tuple[bool, str]:
    """Test a token against the cloud API: ``(ok, message)``.

    Never raises on auth or transport failures, only on programmer errors.
    ``ok`` is True when ``GET /work/printer/getPrinters`` answers code 1;
    code 10001 (``AuthExpired``) is reported as "login expired or invalid".
    """
    if not token:
        return False, "empty token"
    try:
        client = AnycubicCloud(token=token, base=base, timeout=timeout)
        resp = client.call("get", "/work/printer/getPrinters")
    except AuthExpired as e:
        return False, f"login expired or invalid (code 10001): {e}"
    except CloudError as e:
        return False, f"cloud API error: {e}"
    except requests.RequestException as e:
        return False, f"transport error: {type(e).__name__}: {str(e)[:80]}"
    code = resp.get("code") if isinstance(resp, dict) else None
    if code == 1:
        return True, "valid (getPrinters returned code 1)"
    msg = resp.get("msg") if isinstance(resp, dict) else resp
    return False, f"unexpected API reply: code={code} msg={str(msg)[:80]}"


def list_printers(token: str, *, base: str = DEFAULT_BASE) -> list[dict]:
    """List the account's printers as ``[{"id": ..., "name": ...}, ...]``.

    Uses ``GET /work/printer/getPrinters`` without ``printer_id``. Raises
    ``CloudError`` on API errors (call ``validate`` first).
    """
    client = AnycubicCloud(token=token, base=base, timeout=20.0)
    rows = client.get("/work/printer/getPrinters") or []
    out = []
    for row in rows:
        if isinstance(row, dict):
            out.append({"id": row.get("id"), "name": str(row.get("name") or "")})
    return out


# -- orchestration -----------------------------------------------------------


def _choose(ranked: list[dict], pid: int, name: str, do_validate: bool) -> dict | None:
    """Walk ranked candidates, skip known noise, return the first validated hit."""
    for cand in ranked[:_MAX_VALIDATION_TRIES]:
        tok = cand["token"]
        if _known_noise(tok):
            continue
        if not do_validate:
            return {**cand, "pid": pid, "process": name, "validated": False}
        ok, _msg = validate(tok)
        if ok:
            return {**cand, "pid": pid, "process": name, "validated": True}
    return None


def find_token(*, names=DEFAULT_PROCESS_NAMES, do_validate=True,
               progress=None) -> dict | None:
    """Find the cloud session token in any running Anycubic app process.

    Scans processes whose name matches ``names`` (case-insensitive substrings),
    ranks each process' candidates and validates the best ones. Returns
    ``{"token", "pid", "process", "len", "kind", "validated"}`` or None.
    Known-noise candidates (makeronline issuer) are never sent to the API.
    Processes whose memory cannot be opened (e.g. the stock macOS app next to
    a re-signed copy) are skipped.
    """
    procs = find_processes(names)
    if not procs:
        return None
    for pid, name in procs[:_MAX_PROCESSES]:
        try:
            cands = scan_process(pid, progress=progress)
        except (RuntimeError, OSError):
            continue
        found = _choose(rank(cands), pid, name, do_validate)
        if found:
            return found
    return None


# -- CLI ----------------------------------------------------------------------


def progress_printer():
    """Progress callback printing one stderr line every 64 MB (for long scans)."""
    state = {"last": -1}

    def report(done: int, total: int) -> None:
        mb = done >> 20
        if state["last"] < 0 or mb - state["last"] >= 64 or done >= total:
            state["last"] = mb
            print(f"scan: {mb}/{total >> 20} MB", file=sys.stderr, flush=True)

    return report


def write_secret(path, text: str) -> None:
    """Write a secret file with owner-only permissions (best effort on Windows)."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # Windows chmod support is limited; the folder's ACLs apply


def _force_utf8_stdout() -> None:
    """Best-effort UTF-8 stdout (printer names can be non-ASCII on Windows)."""
    try:
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    except Exception:
        pass


def _emit_error(as_json: bool, message: str) -> None:
    if as_json:
        print(json.dumps({"error": message}, indent=2))
    else:
        print(f"error: {message}", file=sys.stderr)


def _finish(as_json: bool, result: dict) -> None:
    if as_json:
        print(json.dumps(result, indent=2))


def main(argv: list[str] | None = None) -> int:
    """CLI entry point (``anycubic-token``); returns the exit code.

    0 success, 1 nothing found / validation failed, 2 usage or environment error.
    Tokens are printed masked (first 8 characters) unless ``--show`` is given.
    """
    ap = argparse.ArgumentParser(
        prog="anycubic-token",
        description="Find and validate the Anycubic Cloud session token of a running desktop app.")
    ap.add_argument("--pid", type=int, metavar="PID", help="scan only this process id")
    ap.add_argument("--all", action="store_true",
                    help="print every candidate found, not just the chosen one")
    ap.add_argument("--write", action="store_true",
                    help="write the token to the token file from the config")
    ap.add_argument("--config", metavar="PATH",
                    help="config file to use (default: $ANYCUBIC_MCP_CONFIG or "
                         "~/.anycubic-mcp/config.toml)")
    ap.add_argument("--list-printers", action="store_true",
                    help="list the account's printers and the [printer] id line to set")
    ap.add_argument("--no-validate", action="store_true",
                    help="skip validation against the cloud API")
    ap.add_argument("--show", action="store_true",
                    help="print the full token (masked by default)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    _force_utf8_stdout()
    as_json = args.json
    do_validate = not args.no_validate
    result: dict = {"found": False}

    if args.pid is not None and args.pid <= 0:
        _emit_error(as_json, "--pid must be a positive integer")
        return 2
    if args.pid is not None:
        processes = [(args.pid, "")]
    else:
        try:
            processes = find_processes()
        except (RuntimeError, OSError) as e:
            _emit_error(as_json, f"cannot list processes: {e}")
            return 2
        if not processes:
            result["hint"] = NOT_FOUND_HINT
            if not as_json:
                print(f"no Anycubic app process found.\n{NOT_FOUND_HINT}")
            _finish(as_json, result)
            return 1

    progress = None if as_json else progress_printer()
    candidates_all: list[dict] = []
    chosen: dict | None = None
    errors: list[str] = []
    scanned_any = False
    saw_candidates = False

    for pid, name in processes[:_MAX_PROCESSES]:
        if not as_json:
            where = f"pid {pid}" + (f" ({name})" if name else "")
            print(f"scanning {where} ...")
        try:
            cands = scan_process(pid, progress=progress)
        except (RuntimeError, OSError, ValueError) as e:
            if args.pid is not None:
                _emit_error(as_json, f"cannot scan pid {args.pid}: {e}")
                return 2
            errors.append(f"pid {pid} ({name or 'unknown'}): {e}")
            continue
        scanned_any = True
        if cands:
            saw_candidates = True
        ranked = rank(cands)
        if args.all:
            candidates_all.extend({"pid": pid, "process": name, **c} for c in ranked)
        if chosen is None:
            chosen = _choose(ranked, pid, name, do_validate)
        if chosen is not None and not args.all:
            break

    if chosen is None:
        if saw_candidates and do_validate:
            message = "candidates were found but none validated against the cloud API (code 10001)."
            hint = "sign in to the Anycubic app again, open the workbench/cloud page, and re-run."
        elif saw_candidates:
            message = "no usable candidate: every match was a known-noise token."
            hint = NOT_FOUND_HINT
        elif not scanned_any:
            message = "no process could be scanned."
            hint = "; ".join(errors) or NOT_FOUND_HINT
        else:
            message = "no token-shaped candidate found in process memory."
            hint = NOT_FOUND_HINT
        result.update({"found": False, "message": message, "hint": hint})
        if errors:
            result["errors"] = errors
        if not as_json:
            print(f"{message}\n{hint}")
        _finish(as_json, result)
        return 1

    shown = chosen["token"] if args.show else mask(chosen["token"])
    result.update({
        "found": True,
        "validated": bool(chosen.get("validated")),
        "token": shown,
        "token_len": chosen["len"],
        "kind": chosen["kind"],
        "pid": chosen["pid"],
        "process": chosen["process"],
    })
    if args.all:
        result["candidates"] = [
            {"token": c["token"] if args.show else mask(c["token"]),
             "kind": c["kind"], "len": c["len"],
             "pid": c["pid"], "process": c["process"]}
            for c in candidates_all
        ]

    if not as_json:
        if args.all:
            print(f"candidates ({len(candidates_all)}, ranked):")
            for i, c in enumerate(candidates_all, 1):
                tok = c["token"] if args.show else mask(c["token"])
                extra = describe(c["token"]) if c["kind"] == "jwt" else {"len": c["len"]}
                print(f"  #{i} kind={c['kind']} {extra} token={tok}")
        where = f"pid {chosen['pid']}" + (f" ({chosen['process']})" if chosen["process"] else "")
        status = "validated" if chosen.get("validated") else "NOT validated (--no-validate)"
        print(f"token found in {where}: {shown} (len={chosen['len']}, kind={chosen['kind']}, {status})")

    if args.write:
        try:
            from . import config  # lazy: keeps the scanner importable without tomli
            config.write_example(args.config)
            cfg = config.load(args.config)
            token_file = Path(cfg["token_file"])
            write_secret(token_file, chosen["token"])
        except OSError as e:
            _emit_error(as_json, f"cannot write the token file: {e}")
            return 2
        result["written_to"] = str(token_file)
        if not as_json:
            print(f"token written to {token_file} (mode 0600)")

    if args.list_printers:
        try:
            printers = list_printers(chosen["token"])
        except Exception as e:  # CloudError, transport errors
            _emit_error(as_json, f"cannot list printers: {e}")
            return 2
        result["printers"] = printers
        if printers:
            result["config_line"] = f"id = {printers[0]['id']}"
        if not as_json:
            if not printers:
                print("no printers found on this account")
            else:
                print("printers:")
                for p in printers:
                    print(f"  {p['id']}  {p['name']}")
                if len(printers) == 1:
                    print(f"set this line in the config (under [printer]): id = {printers[0]['id']}")
                else:
                    print("pick one and set it in the config (under [printer]): "
                          f"id = <id>  (first: id = {printers[0]['id']})")

    if not as_json:
        if not args.write:
            print("store it with: anycubic-token --write "
                  "(or set [cloud] session_token / ANYCUBIC_TOKEN)")
        if not chosen.get("validated"):
            print("note: the token was not validated; re-run without --no-validate to check it")
    _finish(as_json, result)
    return 0


if __name__ == "__main__":  # python -m anycubic_mcp.token_scan
    sys.exit(main())
