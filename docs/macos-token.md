# Getting the session token on macOS

`anycubic-setup` finds the access token by scanning the memory of a running
Anycubic Slicer Next with `ReadProcessMemory`. That is Windows-only. On macOS
the wizard skips the scan and asks you to paste an access token, which you
cannot get from the desktop client: it does not store it anywhere readable.
This page describes what does work.

Verified on 2026-12-06 with Anycubic Slicer Next 2.0.0.7 (macOS, China
region), macOS with SIP enabled, anycubic-mcp at `f8772ea`.

## What the token is

**Not the JWT in the slicer's debug log.**
`~/Library/Application Support/AnycubicSlicerNext/log/debug_*.log` holds two
RS256 JWTs (issuer `https://uc.makeronline.cn`, `tokenType: access-token`) in
the `id_token=` parameter of the model-library URLs. They are user-center
tokens for the embedded web pages:

- `POST /v3/public/loginWithAccessToken` answers `code 0, "request error"` for
  both, with and without the signed `Xx-*` headers and the `pc_id` field that
  the slicer's SDK sends. Without the headers it answers
  `Request public parameter exception, missing mandatory public parameter`.
- Sent as `XX-Token`, every endpoint answers `10001` (`登录信息失效`).

**The token that works is the session the slicer itself uses**: a
236-character HS512 JWT with the claims `create_time`, `exp`, `isCN`, `mode`
and `user_id`. Its `exp` was three months out. The cloud API accepts it as
`XX-Token` together with the headers `AnycubicCloud` already sends, so no
exchange is needed. It exists only in the slicer's memory. The
`anycubic-token` command finds it by shape (a 236-char `eyJ…` JWT) and
validates it against the cloud, skipping the known-noise candidates (the
~1195-char forum RS256 token above, and several other lengths that never
validate).

## Why the memory is not readable

The app is signed with a Developer ID and the hardened runtime and has no
`get-task-allow`. With SIP enabled that means:

| Attempt | Result |
| --- | --- |
| `task_for_pid()` | `KERN_FAILURE` (5) |
| `lldb -p <pid>` | `attach failed (Not allowed to attach to process)` |
| `heap --addresses=all <pid>` | lists the blocks, but "Process is not debuggable": writable contents are hidden |

Leave SIP on. Run a re-signed **copy** of the app instead; the copy is
debuggable by your own user.

## Procedure

### 1. Make a debuggable copy

```sh
ditto /Applications/AnycubicSlicerNext.app ~/Applications/AnycubicSlicerNext-debug.app

cat > /tmp/get-task-allow.plist <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>com.apple.security.get-task-allow</key><true/>
</dict></plist>
EOF

xattr -dr com.apple.quarantine ~/Applications/AnycubicSlicerNext-debug.app
codesign --force --deep --sign - --entitlements /tmp/get-task-allow.plist \
  ~/Applications/AnycubicSlicerNext-debug.app
codesign -dvv ~/Applications/AnycubicSlicerNext-debug.app 2>&1 | grep flags
```

The last line should show `flags=0x2(adhoc)` and no `runtime`. The copy is
about 275 MB and has the same bundle id and settings directory as the real
app, so it behaves like it. `/Applications/AnycubicSlicerNext.app` is not
modified.

### 2. Sign in to the copy

Quit the real slicer first; both have the same bundle id.

```sh
osascript -e 'tell application "AnycubicSlicerNext" to quit'
open -n ~/Applications/AnycubicSlicerNext-debug.app
pgrep -f AnycubicSlicerNext-debug.app
```

Sign in as usual. macOS may ask once for keychain or privacy permissions;
allow them.

### 3. Scan and validate

The scanner is part of the package: run `anycubic-token` from the environment
the package is installed in (it needs `anycubic_mcp` for validation):

```sh
anycubic-token <pid> --write
# or, from a checkout:
python -m anycubic_mcp.token_scan <pid> --write
```

It reads the writable memory regions, ranks the token-shaped strings it finds
(ASCII and UTF-16LE) and tries up to 12 candidates against the cloud API. The
accepted one is written to `~/.anycubic-mcp/session_token.txt` (mode 0600). It
prints lengths and claim names only, never a token. Useful flags:
`--pid` to scan one process, `--list-printers` to print the printer ids and
the `id = …` line for the config, `--no-validate` to skip cloud validation,
`--show` to print the full token, `--json` for machine-readable output.

### 4. Configure and restart the server

```toml
# ~/.anycubic-mcp/config.toml
[cloud]
session_token_file = "session_token.txt"

[printer]
id = 0               # replace: anycubic-token --list-printers lists yours

[camera]
enabled = false       # kx_cam.exe is Windows-only
kx_cam_exe = ""
```

The server reads its config once at startup, so restart it afterwards (with
the DSH MCP client: switch the `anycubic` entry off and on).

`session_token_file` is honoured since the `config.py` fix that ships with
this guide. Before it, `token_file` came back empty for every config and only
the `ANYCUBIC_TOKEN` environment variable worked.

### 5. Clean up

```sh
osascript -e 'tell application "AnycubicSlicerNext" to quit'
rm -rf ~/Applications/AnycubicSlicerNext-debug.app /tmp/get-task-allow.plist
open -a /Applications/AnycubicSlicerNext.app
```

The token stayed valid after the stock app was relaunched (observed once).
Whether signing in again elsewhere revokes it was not tested. When it expires,
three months out according to its `exp` claim, run the procedure again.

## Installing anycubic-mcp on macOS

- At the time of writing the package is not on PyPI: `pipx install
  anycubic-mcp` answers 404. Install from GitHub instead:
  `pipx install git+https://github.com/0xnolanyu/anycubic-mcp.git`.
- `mcp` must be older than 2. The server imports `mcp.server.fastmcp.FastMCP`,
  which mcp 2.x removed (renamed `MCPServer`), so the server dies at startup
  with `No module named 'mcp.server.fastmcp'`. `pyproject.toml` pins
  `mcp<2` since this change; on an older install run
  `pipx inject --force anycubic-mcp "mcp<2"`.
- The camera puller `kx_cam.exe` is Windows-only (MSVC and the Agora Windows
  SDK), so there is no camera or vision bed-check on macOS. `send_print_job`
  then relies on the printer's clean-plate flag: tap `已清床` (bed cleaned) on
  the printer before sending, or the precheck blocks the job.

## Troubleshooting

| Symptom | Cause |
| --- | --- |
| `task_for_pid(...) -> 5` | You pointed at the stock app, or the copy kept the hardened runtime. Check the `flags` line. |
| `no Anycubic app process found` | The copy is not running. Open the debug copy and re-run. |
| `nothing found` | The copy is not signed in, or you scanned too early. Sign in, wait a few seconds, retry. |
| `candidates were found but none validated (10001)` | Signed-out noise, or the session was revoked. Sign in again and re-run. |
| `no token` although the file exists | The server started before you wrote the file (restart it). |
| `10001` after it used to work | The token expired or was revoked. Run the procedure again. |

The DSH MCP client drops environment variables whose name contains `TOKEN`
before it starts the server, so `ANYCUBIC_TOKEN` never arrives there. Use the
token file.
