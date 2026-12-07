# anycubic-mcp

Unofficial MCP server for Anycubic cloud 3D printers. It can start and watch
print jobs, query status, history and the material rack, photograph the bed
through the printer camera, and — its main purpose — **refuse to send
G-code that would crash the printer or print the wrong colour**, based on
gates that each trace back to a real failure.

> ⚠️ **Unofficial, reverse-engineered, MIT-licensed.** Not affiliated with
> Anycubic. The cloud platform may change its protocol at any time and break
> this server. Use at your own risk.

## Support status (honest)

- Verified on **one machine**: a Kobra X with an ACE 2 Pro multi-colour box,
  on Windows. Other cloud models use the same API family but are untested —
  reports welcome.
- Camera capture needs `kx_cam.exe` built from `native/kx_cam.cpp`
  (Windows/MSVC + the Agora SDK) — see [native/README.md](native/README.md).
- AI vision needs an **OpenAI-compatible endpoint you configure yourself**
  (for example a local Ollama or a LiteLLM proxy); without it there is no
  vision, and the empty-bed check falls back to the printer's clean-plate
  flag or an operator confirmation.
- `cancel_print` is implemented but has **not been exercised against a
  running print**; stopping on the printer's screen is the reliable way.
- macOS support is limited to **token acquisition**
  ([docs/macos-token.md](docs/macos-token.md)): no camera (the puller is
  Windows-only), and the setup wizard's memory scan does not run.

## Requirements and install

Python 3.11+. The package is **not on PyPI** — install from GitHub:

```bash
pipx install git+https://github.com/0xnolanyu/anycubic-mcp.git
# or: uv tool install git+https://github.com/0xnolanyu/anycubic-mcp.git
```

Deps are `mcp>=1.2,<2` (mcp 2.x removed `FastMCP`) and `requests`.

## Setup

Two things are needed before the server can talk to a printer: the **session
token** and the **printer id**. Camera and vision are optional. Nobody edits a
config file: an agent asks for what is missing and saves it, or a terminal
wizard does the same.

### In a conversation (recommended)

Once the server is registered with an MCP client (DSH, Claude Desktop, …), ask
the agent to set the printer up. It calls `setup_status`, which returns what is
missing and, for each missing item, an `ask` text saying what to request from
you. It asks you, then saves the answers with `setup_save`:

| Item | How it gets saved | What you do |
| --- | --- | --- |
| Session token | `setup_save(scan_token=true)` reads it from a running, signed-in Anycubic desktop app | open Anycubic Slicer Next and sign in (on Windows open its workbench/cloud page once) |
| Printer id | `list_printers` shows the printers on your account | say which one |
| Camera, vision (optional) | `setup_save(kx_cam_exe=…, camera_dir=…, vision_base_url=…, vision_models=…, vision_api_key=…)` | give the paths and the endpoint if you want them |

A token is validated against the cloud before it is stored and goes to its own
file; it is never written into the config file and never appears in a tool
result. When the memory scan finds nothing, the agent asks you to run
`anycubic-token --show` and passes the pasted value as `setup_save(token=…)`.

### In a terminal

```bash
anycubic-setup
```

The wizard does the same without an agent: it writes the example config if
missing, scans the memory of a running **logged-in Anycubic desktop app**
(Anycubic Slicer Next) for your session token (bounded to 25 s; falls back to
pasting a token), writes it to `~/.anycubic-mcp/session_token.txt` (mode
0600), lists your printers, and sets the `[printer] id` (flags: `--config`,
`--printer-id`, `--yes`).

### The session token

The token is the session the desktop slicer itself uses — a 236-character
JWT that exists only in the app's memory while it is signed in. The scanners
find it by shape and validate it against the cloud; the RS256 JWTs in the
slicer's debug logs do **not** work. The token **expires** (its `exp` claim,
observed ~3 months) and can be revoked by signing in elsewhere — refresh
with `anycubic-token` whenever the cloud answers `10001`.

On Windows the token scan needs the app's cloud module awake: open the
workbench/cloud page in the app once after launching it. On macOS the stock
app is unreadable (hardened runtime); follow the re-signed-copy procedure in
[docs/macos-token.md](docs/macos-token.md).

### Config file

`~/.anycubic-mcp/config.toml` by default — the home directory of the user
running the server (`%USERPROFILE%\.anycubic-mcp` on Windows,
`~/.anycubic-mcp` on macOS and Linux); nothing in this project assumes a
drive letter or a particular user folder. It is storage, not something to
maintain by hand: `setup_save` and `anycubic-setup` write it. The setting
names they take (`printer_id`, `kx_cam_exe`, `camera_dir`, `camera_timeout_s`,
`vision_base_url`, `vision_models`, `vision_api_key`) map onto the keys below.
`ANYCUBIC_MCP_HOME` moves the home directory; `ANYCUBIC_MCP_CONFIG` points at
a specific file. Relative paths inside the file resolve against **the file's
own directory**, so the folder can be moved between machines. Environment
variables win over the file. `anycubic-setup` writes the current example; a
copy also lives at [examples/config.example.toml](examples/config.example.toml).

| Key | Default | Purpose |
| --- | --- | --- |
| `[cloud] session_token` | `""` | token inline (else the token file is read) |
| `[cloud] session_token_file` | `session_token.txt` | where `anycubic-token --write` stores the token |
| `[printer] id` | `0` | numeric cloud printer id (`anycubic-token --list-printers`) |
| `[camera] enabled` | `true` | capture bed photos through the printer camera |
| `[camera] kx_cam_exe` | `kx_cam.exe` | path to the built capture helper (native/) |
| `[camera] dir` | `camera` | working folder for the helper; **ASCII-only path** (the helper cannot open others) |
| `[camera] timeout_s` | `40` | seconds to wait for a frame |
| `[vision] base_url` | `""` | OpenAI-compatible endpoint; empty disables vision |
| `[vision] models` | `[]` | models tried in order: first is primary, rest fallbacks (a legacy single `model` key is also accepted) |
| `[vision] api_key` | `""` | endpoint key |
| `[queue] file` | `queue.json` | local queue file |

Environment variables actually read: `ANYCUBIC_TOKEN`, `ANYCUBIC_PRINTER_ID`,
`VISION_BASE_URL`, `VISION_MODELS`, `VISION_API_KEY`, plus
`ANYCUBIC_MCP_HOME`, `ANYCUBIC_MCP_CONFIG`, `ANYCUBIC_BASE_URL` (cloud API
base override) and `ANYCUBIC_RACK_ACTUAL` (operator rack-declaration file).
The gate thresholds `PRINT_GATE_HEIGHT_ROD`, `PRINT_GATE_SWEEP_R` and
`PRINT_GATE_SWEEP_MARGIN` can be overridden the same way; they exist for
other printer geometries — relaxing `PRINT_GATE_HEIGHT_ROD` on a Kobra X is
how one of the crashes in [docs/incidents.md](docs/incidents.md) happened.
Some MCP clients strip environment variables whose name contains `TOKEN` —
prefer the token file.

## Registering the server

Any stdio MCP client:

```json
{
  "mcpServers": {
    "anycubic": { "command": "anycubic-mcp" }
  }
}
```

For DSH, the [DSH plugin](#dsh-plugin) below is the easiest route; a
generic relay shim for older DSH MCP registry versions is in
[examples/dsh/](examples/dsh/).

## DSH plugin

The repository ships a configuration-only DSH bundle in
[dsh-plugin/](dsh-plugin/) (npm package `dsh-anycubic-mcp`): a skill
provider row that installs the `kx-print-pipeline` skill, and an MCP bridge
row (`command: anycubic-mcp`) that ships **disabled** so machines without
the Python package get no failing server. Install the Python package first,
then add the bundle in **Plugins > Add plugin**, enable the bridge row, and
start a new session — tools appear as `mcp__anycubic__printer_status` etc.
Details: [dsh-plugin/README.md](dsh-plugin/README.md).

## Tools

**`slots` are 1-based everywhere in the public interface** (matching the
numbers printed on the rack); conversion to the cloud's 0-based index is
internal. Every send/queue result echoes the actual `slot_map`.

| Tool | Parameters | Purpose |
| --- | --- | --- |
| `setup_status` | — | what is still missing (`missing`, with an `ask` text per item); token validity and printer id checked live, secrets masked |
| `setup_save` | `printer_id`, `token`, `scan_token`, `vision_base_url`, `vision_models`, `vision_api_key`, `camera_enabled`, `kx_cam_exe`, `camera_dir`, `camera_timeout_s` | save what the user provided; `scan_token=true` reads the token of a running signed-in desktop app; returns the updated setup status |
| `list_printers` | — | the printers on the account, so the user can pick the printer id |
| `printer_status` | — | busy/idle, clean-plate flag, nozzle and bed temperature, finished-print counter, cloud reason text |
| `rack_colours` | — | colours the rack reports for slots 1..4, plus the operator's declared colours when present |
| `declare_rack` | `colours: {"1": "#RRGGBB", …}` | record the colours an operator just loaded (1-based keys; `{}` deletes the declaration) |
| `rack_detail` | `raw: bool = false` | ACE box self-report: per-slot colour/material/brand/remaining, humidity, drying state |
| `print_history` | `page`, `limit` | cloud history, newest first: name, print_status (2 finished, 3 stopped), progress, times |
| `bed_photo` | `vision: bool = true` | one camera frame; with vision, the model verdict (`bed_clear`, `verdict`, `votes`) |
| `verify_gcode` | `file`, `slots`, `accept_any`, `sweep_lift` | run every file-only gate without touching the printer |
| `upload_gcode` | `file` | upload to cloud storage, returns `cloud_file_id` |
| `send_print_job` | `file`, `slots`, `force_clean`, `skip_vision`, `force_repeat`, `accept_any`, `clean_confirmed`, `sweep_lift`, `expect` | the safe default: gates → prechecks → upload → start |
| `cancel_print` | `project_id`, `confirm` | stop order for a running task (untested on hardware) |
| `queue_add` | `file`, `slots`, `note`, `accept_any`, `sweep_lift` | add a G-code to the local queue |
| `queue_list` | — | every queued task and its status |
| `queue_remove` | `qid` | remove a task |
| `queue_process` | `skip_vision` | advance the queue one step; **never sends** (parks the head as ready_confirm, watches a running print) |
| `queue_confirm` | `qid`, `clean_confirmed` | send the head task after the operator confirmed it |

## The safety pipeline in `send_print_job`

In order, all in one call; a refusal returns `{"ok": false, "stage": …}` and
nothing is uploaded:

1. **Duplicate guard** — the file name (normalised: extension, re-upload
   counters, revision words stripped) is compared against cloud history.
2. **G-code gates** (`gates.py`): `file` (missing/unreadable, tools without
   a colour in the header), `slots` (the file uses `T{n}` but fewer slots
   were given), `switch_collision` (a tool change would hit a printed part —
   the beam sweeps a 33 mm band), `first_layer` (thin-footprint part without
   a brim), `colour_align` (part↔colour↔slot mismatch against the original
   project), `gcode_checks` (print sequence, supports, spacing, crash order,
   bed sweep, tool-change sweep).
3. **Empty-bed rule** — if the job's start segment sweeps the bed below the
   clearance height and the camera is skipped, an operator confirmation is
   required.
4. **Precheck** (`safety.py`) — printer free and bed empty: `offline`,
   `busy`, `bed_not_empty`, `bed_unconfirmed`.
5. **`rack_colour`** — the `expect` colours must match the rack.
6. **Upload → start.**

None of the G-code gates can be forced: each one encodes a crash or a
wasted print that already happened (see [docs/incidents.md](docs/incidents.md)).
What each stage means for the operator:

| stage | meaning | what to do |
| --- | --- | --- |
| `duplicate` | this file already printed to completion | reprint deliberately with `force_repeat=true`, or send a different file |
| `file` | G-code missing, unreadable, or a tool has no colour in the header | fix the file/project |
| `slots` | the file uses a tool with no slot given, or a slot number outside 1..4 | give every tool a slot |
| `switch_collision` | a tool change would hit a printed part (beam sweeps the 33 mm band) | lay the part down, print it last, or split the plate, then re-slice |
| `first_layer` | a thin-footprint part prints without a brim | re-slice with `brim_type=outer_only`, 8 mm |
| `colour_align` | part↔colour↔slot mismatch | re-slice with the extruder order of the original project |
| `gcode_checks` | print sequence / supports / spacing / crash order / bed sweep / tool-change sweep failed | fix the slice or the layout; cannot be forced |
| `empty_bed_unconfirmed` | the job needs an empty bed but the camera is skipped with no confirmation | pass `clean_confirmed` with what the operator said, or drop `force_clean`/`skip_vision` |
| `precheck` + `offline` | status query returned no data | check the printer / `[printer] id` |
| `precheck` + `busy` | the printer is printing | wait |
| `precheck` + `bed_not_empty` | vision sees something on the bed | clear the bed |
| `precheck` + `bed_unconfirmed` | vision could not tell and the clean-plate flag is unset | tap bed-cleaned on the printer, fix vision, or confirm by hand |
| `rack_colour` | a slot holds a colour other than the expected one | check the spool or fix `expect` |
| `upload` / `start` | cloud API failure | retry; see [docs/reverse-engineering.md](docs/reverse-engineering.md) notes |

The override parameters and when they are legitimate:

- `force_clean` — the operator takes the bed for granted (the duplicate
  check still runs). Legitimate after a human checked the bed, e.g. a vision
  false positive you verified by looking at the frame. Never a default.
- `skip_vision` — do not use the camera. Requires `clean_confirmed` whenever
  the job needs an empty bed.
- `clean_confirmed` — what the operator said about the bed (quote + time);
  recorded in the job's warnings.
- `force_repeat` — allow printing a file that already completed once.
- `accept_any` — tool numbers whose slot colour may intentionally differ
  from the design colour.
- `sweep_lift` — a **measured** firmware lift before the tool-change sweep,
  in mm; keep 0 unless someone measured it.
- `expect` — `{"1": "#RRGGBB"}` slot colours that must match the rack at
  send time.

### Known blind spots

- **The colour gate compares declared colours only.** The cloud's rack
  colours (and the operator's declaration) are metadata: a spool sitting in
  the wrong physical slot prints the wrong colour and still passes. After a
  spool change, print a small test part first and have the operator glance
  at the rack.
- **The camera cannot see the bed at night or from some angles.** Frames
  come back fresh or the capture fails; an inconclusive verdict ("unknown")
  never releases a job on its own.

## Command-line tools

| Command | Purpose |
| --- | --- |
| `anycubic-mcp` | run the MCP server over stdio |
| `anycubic-setup` | interactive wizard: config → token → printer id (flags: `--config`, `--printer-id`, `--yes`) |
| `anycubic-token` | find and validate the session token of a running app: `--pid`, `--all`, `--write`, `--config`, `--list-printers`, `--no-validate`, `--show` (masked by default), `--json` |
| `anycubic-gate` | the pre-print G-code checks as a CLI: `anycubic-gate <gcode> --slots <0-based slots> [--accept-any T] [--sweep-lift mm] [--json]`; note its `--slots` is 0-based (tool → physical slot) |
| `anycubic-colour` | part↔colour↔slot alignment: `--3mf`, `--gcode`, `--objects`, `--slots` (0-based), `--write-sidecar`, `--gate <gcode>`, `--declare "1=#RRGGBB"` (1-based) |

## Slicing helpers

[`scripts/`](scripts/) holds workspace-specific helpers that drive
OrcaSlicer's local REST API (slicing driver, colour-map and gate entry
points, token scanners, replay validators). They are **not part of the pip
package** and carry their own configuration (`ORCA_API`, `KX_WS`, …) — see
[scripts/README.md](scripts/README.md) (currently Chinese).

## Documentation

- [docs/incidents.md](docs/incidents.md) — chronological incident record:
  what happened, root cause, the rule that now prevents it
- [docs/switch-collision-and-tool-splitting.md](docs/switch-collision-and-tool-splitting.md) —
  reference: firmware tool-change motion model, the 33 mm gantry line,
  layout and ordering rules, tool numbers T0..T3, Orca REST facts
- [docs/macos-token.md](docs/macos-token.md) — session token on macOS
- [docs/reverse-engineering.md](docs/reverse-engineering.md) — API map,
  request signature, camera (Agora) notes, farm-queue probing
- [native/README.md](native/README.md) — building `kx_cam.exe`
- [skills/kx-print-pipeline/SKILL.md](skills/kx-print-pipeline/SKILL.md) —
  the agent skill for the whole print pipeline
- [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) ·
  [SECURITY.md](SECURITY.md) · [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)

## Licence

MIT — see [LICENSE](LICENSE). The signature salts are extractable from any
official client binary; nothing here contains credentials. Keep your tokens
in `~/.anycubic-mcp/`.
