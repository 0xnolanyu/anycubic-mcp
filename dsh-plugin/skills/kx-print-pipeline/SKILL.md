---
name: kx-print-pipeline
user-invocable: true
description: Anycubic Kobra X + ACE 2 Pro multi-colour print pipeline — setting the printer up in a conversation (setup_status and setup_save, what to ask the user for, how the token is read and stored), slicing strategy (by-layer vs by-object vs one job per part), layout and ordering rules that prevent gantry crashes, slot/colour alignment before every send, the safety gates of anycubic-mcp (send_print_job, verify_gcode, queue tools), token acquisition and refresh, camera/vision limits, and diagnosing failed prints. Use when setting up or sending G-code to an Anycubic cloud printer, slicing multi-colour jobs by object with OrcaSlicer, or investigating a print accident.
---

# KX print pipeline (Anycubic Kobra X + ACE 2 Pro)

Every rule below was measured on this machine or replayed against its cloud history. Incident narratives: `docs/incidents.md`; reference numbers: `docs/switch-collision-and-tool-splitting.md` in the anycubic-mcp repo. **`slots` are 1-based in every MCP tool** (0-based conversion is internal). MCP tools: `setup_status`, `setup_save`, `list_printers`, `printer_status`, `rack_colours`, `declare_rack`, `rack_detail`, `print_history`, `bed_photo`, `verify_gcode`, `send_print_job`, `cancel_print`, `queue_add/list/remove/process/confirm`. CLIs: `anycubic-setup`, `anycubic-token`, `anycubic-gate`, `anycubic-colour`.

## Setup and token refresh — the user never edits a file

- New machine, or a tool answering `token_missing`, or the cloud answering `10001` (login expired): call `setup_status`. It returns `missing` and, for each missing item, an `ask` text — follow it instead of sending the user to a config file.
- Token: ask the user to open Anycubic Slicer Next and sign in (on Windows open its workbench/cloud page once), then `setup_save(scan_token=true)`. Only when the scan finds nothing: the user runs `anycubic-token --show` in a terminal and the pasted value goes into `setup_save(token=…)`. Never echo a token into the conversation and never write it into `config.toml`; the tool validates it and stores it in its own file.
- Printer id: `list_printers`, show the names, ask which one, `setup_save(printer_id=…)`.
- Camera and vision are optional: offer them once (`setup_save(kx_cam_exe=…, camera_dir=…, vision_base_url=…, vision_models=…, vision_api_key=…)`); never block a print on them.

## Toolchain

- OrcaSlicer REST at `http://<host>:13130/api/v1` (custom 2.5 build), header `X-Api-Token`; slice with the imported official KX preset.
- Sending and checking go through the anycubic-mcp tools. Workspace helpers (slicer driver, layout checker, replay scripts) live in the repo's `scripts/` — machine-specific, see `scripts/README.md`. Orca's `save_gcode` writes to its own directory: copy G-code into the workspace before sending.

## Decision tree: by layer vs by object vs one job per part

1. **Same colour, many parts → one plate, by layer.** No tool change, no sweep; all parts rise together, so "tall part last" does not apply (a 69 mm part printed fine beside small ones). Default for single-colour batches.
2. **Different colours, ≤ 4 parts that can be spaced → by object.** One part (or colour group) at a time; measured 267 → 2 tool changes, −53 min, −14.5 g versus by-layer on the same plate.
3. **Colours that cannot share a plate safely → one job per colour** (zero tool changes).

- Colour-mix residue: order same-family colours adjacent (cyan → yellow-green → yellow shows almost none). Tool changes = distinct `T` switches − 1 (the first T is the initial load) — compute before sending.
- Verify the mode from the G-code, never the slicer display: by-object has block-wise object markers and T events ≈ colour changes (~N−1 for N colours); by-layer has alternating markers and dozens of T events.

## Slicing parameters (KX preset)

- Preset "Anycubic Kobra X 0.4 nozzle" + 0.16/0.20 mm process: default speeds exceed the flow ceiling. Set gap_infill/sparse_infill/internal_solid_infill 170, inner_wall 180, outer_wall/top_surface 140, initial_layer 45 mm/s; 3 walls for important parts; supports `enable_support=1`, `threshold_angle=30`, tree (auto); `initial_layer_print_height` 0.2.
- Firmware start macro `G9111 bedTemp=60 extruderTemp=215/220`; slice with Orca 2.5 + the imported KX preset (`gcode_flavor=klipper`), never a generic Marlin profile.
- Thin arms/stars/spokes/rings: `brim_type=outer_only`, `brim_width=8` (the legal value is `outer_only`, not `outer_brim`). Pure-support first layers get no brim (it follows the model outline); they anchor via the support mesh and the first-layer gate WARNs them through.

## Slice-warnings gate (mandatory after every slice)

Pull `get_slice_warnings` and process every item: slice failures (objects too close / too tall) must be fixed, or overridden only with quantified evidence (a G-code point-distance check) **and an informed user** — never by silently relaxing `extruder_clearance_radius`/`height_to_rod`. Warnings on success: triage each; harmless ones (e.g. `bed_temperature_too_high` on an open frame) may pass but are listed in the delivery notes; level ≥ 3 or error must be fixed. `out_of_date: true` results are not citable — re-slice. Orca's warnings are field lessons: prefer false positives over misses.

## Layout rules for by-object plates

- Rule of thumb: 150 mm+ diagonal spacing. Orca's own collision check is stricter than its 65 mm `clearance_radius` (90 mm still triggers "too tall, will collide").
- Precise criterion: every nozzle path point of a later part must be > 65 mm (≥ 80 mm recommended) from the earlier tall part's bbox — measured from G-code extruding points, not centre distance. Small moves fix a lot (7 mm in Y once took 62 → 111.9 mm): compute before re-slicing.
- Short parts first, tallest last; two tall parts on the farthest diagonal; three-part reference layout: bottom-left (tallest) / top-right (second) / top-left (shortest). Shelf packing gap 80 mm (`PACK_GAP`); 60 mm is rejected as too close.
- **The 33 mm gantry line** (`extruder_clearance_height_to_rod` 30 mm in Orca, `PRINT_GATE_HEIGHT_ROD` 30 on the gate side): never relax either to make a plate pass — with the nozzle at Z≈0.4 the hotend/shroud top is still ~33 mm and the gantry sweeps the whole bed. Parts taller than the line must not be followed by more parts; tall parts in ≥ 2 colours cannot share a by-object plate → one job per colour. Part order = object definition order in the 3mf metadata; the API cannot change it — reorder by deleting all objects and re-importing via `POST /model`.
- **Firmware tool-change sweep** (after a part finishes the bed holds Y and X travels straight left to the wipe position at nozzle Z = part top + 0.4 mm): in each source part's Y band (± 20 mm) nothing already printed to its **left** may be taller than the source part — tall parts go rightmost in their Y band, in their own Y band, or last. Same colours adjacent (fewer changes), shortest part last. On refusal the gate enumerates order-only safe sequences (≤ 8 parts) — try them before re-layout. `sweep_lift` stays 0 unless the user measured a firmware lift; never fill it in yourself. The 30 mm line governs the gantry only — it is not a licence to print sub-30 mm parts before tall ones.
- Same filament may occupy two tool numbers to bypass the tool-bbox false positive (move the tall part to its own T via `--ext-size`); it costs one extra tool change, so only for that purpose.
- Parts starting right after a tool change get no purge (weak first layer): give first-layer-critical parts the first tool, or reslice them single-part single-colour.
- Wipe towers: the real extent is the `;TYPE:Prime` bbox (configured `wipe_tower_width` 30 mm, observed footprints up to 40×45 mm; height ≈ tallest colour-change part). The last-printed part (or any part as tall as the tower) needs ≥ 65 mm, ideally ≥ 80 mm, from the tower edge; move the short/last part, never the earlier tall part. Orca does not check tower-to-part distance itself.

## Tool numbers must be T0..T3

The G-code's tool number comes from the 3mf objects' `extruder` values, not from slicing parameters; `slots` maps T0, T1, … in order to physical slots. Single-colour job: only `T0` in the file; multi-colour: consecutive `T0..Tn` matching the slot count. Check mechanically: `grep -n "^T[0-9]" <gcode>`. Wrong numbers (e.g. `T6` from a 7-filament project) run the full cycle with zero extrusion while the cloud reports 100 % — fix the project (rewrite extruder values, reslice), not the G-code. If a corrected T0 file still extrudes nothing: run the printer's per-channel feed test and resend to a known-good slot instead of blaming the G-code.

## Slot and colour alignment (before every send)

- The only colour authority is the **original 3mf project's metadata**: `Metadata/model_settings.config` (extruder per object) and `Metadata/project_settings.config` (`filament_colour`, number → hex). Edited/repacked projects are geometry sources only. Build the table with `anycubic-colour --3mf <project.3mf>` and write the `<gcode>.colourmap.json` sidecar (`--gcode … --write-sidecar`); without the sidecar part↔colour is blind.
- The gate (stage `colour_align`) checks A object name in the sidecar, B the object's T → header `filament_colour[T]` == sidecar hex, C the physical slot colour (operator declaration first, else the cloud rack) == that hex.
- Cloud rack colour is metadata and often stale after a spool change. After every spool change declare the real colours: `declare_rack({"1": "#RRGGBB", …})` or `anycubic-colour --declare "1=#FF8000,2=#DCF478"` (both 1-based keys; the file is replaced as a whole). `send_print_job(…, expect={"1": "#RRGGBB"})` re-checks the rack at send time (stage `rack_colour`, distance > 150 refuses).
- `slots` semantics: the mapping is sorted by slot number, then paired T0..Tn — T(i) ↔ sorted(slots)[i]; unsorted input is equivalent. The send receipt carries the `slot_map` ("T0 -> slot 1 (orange)").
- After slicing, set Orca's `filament_colour` to the rack hexes so screenshots match the real rack; say that rendered colours are the software's, not the filament's.
- Note: the `anycubic-gate` CLI's `--slots`/`--accept-any` are **0-based** (tool numbers); the MCP tools and `--declare` are 1-based.

## Gate procedure before every send

Run `verify_gcode` (all file-only gates, printer untouched), fix what it reports, then `send_print_job`, which runs in order: duplicate guard → G-code gates (`file`, `slots`, `switch_collision`, `first_layer`, `colour_align`, `gcode_checks`) → empty-bed rule → precheck (`offline`, `busy`, `bed_not_empty`, `bed_unconfirmed`) → `rack_colour` → upload → start. Cross-check the `verify_gcode` result (`t_sequence`, `tool_changes`) against the expected colour→slot map.

- After any layout change or `move_object_to_plate` (moves plate membership, does **not** re-pack XY), re-run the layout check or `verify_gcode`.
- `check_placement` judges `fits` in world coordinates without the plate-origin offset — ignore small-bed false alarms; slicing success is the criterion.

**Never overridden:** `switch_collision`, `first_layer`, `colour_align`, `gcode_checks`, `duplicate` (without a deliberate `force_repeat`), and a non-empty bed. Each encodes a real crash or wasted print.

Legitimate overrides: `force_clean` — the operator vouches the bed is clear (e.g. after a vision false positive you verified yourself; never a default); `skip_vision` — no camera, and with `force_clean` it needs `clean_confirmed`; `clean_confirmed` — the operator's own words + time, recorded in the job's warnings; `force_repeat` — deliberately reprinting a completed file; `accept_any` — tool numbers intentionally allowed a differing slot colour; `sweep_lift` — only a user-measured firmware lift, else 0.

## Queue procedure

`queue_add(file, slots, note=…)` → `queue_process` repeatedly (checks gates and prechecks, parks the head as ready_confirm, watches a running job until it ended and the bed is confirmed clear; it **never** sends) → notify the user → only after the user explicitly confirms, `queue_confirm(qid, clean_confirmed=…)`. ready_confirm is always reported to the user, never self-confirmed. A failed status query never counts as "print ended"; a blocked task is parked with its refusal reason.

## Pre-send report (four mandatory items — all four or do not send)

1. **Mode + tower**: measured `print_sequence` (G-code object marker blocks, not the slicer display) and wipe-tower presence (`;TYPE:Prime` measured).
2. **Collision results**: pairwise tall-pair edge distances (> 65 mm), tower-to-last-part distance (> 65 mm), and the by-object fallback check (old locked plates silently fall back to by-layer).
3. **Colour mapping**: each part → T command → slot → physical spool colour (single-tool file always slot 1; multi-colour T = slot − 1; the cloud slot colour is a recorded value — the operator's word is authority).
4. **Plate strategy**: parts/colours per plate, tool-change count, estimated time and filament.

## Token acquisition and refresh

1. On Windows launch the desktop client via WMI (`Invoke-CimMethod Win32_Process Create` with the exe's absolute path only — extra args make it exit instantly; a sandboxed `Start-Process` gets reclaimed) → pid.
2. The cloud module initialises lazily: the workbench/cloud page must have been opened once after the app starts.
3. `anycubic-token` scans process memory (ASCII + UTF-16LE), ranks token-shaped candidates, validates against the cloud — the real session token is the 236-character JWT; the ~1195-char RS256 forum token never validates — and `--write`s it to `~/.anycubic-mcp/session_token.txt` (0600). `--list-printers` prints the `[printer] id` line. Any cloud `10001` (login expired) → refresh with this procedure; macOS: `docs/macos-token.md`.
4. The DSH MCP client drops environment variables whose name contains TOKEN — use the token file, not `ANYCUBIC_TOKEN`.

## Camera and vision limits

- The camera looks across the bed from the front-bottom, not from above; the angle varies (sometimes only the lid or rack is visible) and at night there is no usable video. Look at the frame yourself before concluding; if the bed is not visible, do not claim "vision confirmed".
- A capture only returns freshly written frames; `frames: 0` means the stream connected but saw no video — empty-bed and feeding state are then human-verified only.
- Vision tries the primary model then fallbacks (`VISION_MODELS` list); verdicts are voted (any false blocks, all-true releases, else unknown); reasoning models need `max_tokens ≥ 1500` or they answer empty/always false; a fallback's "clear" never releases a job alone; unknown falls back to the clean-plate flag or the operator.
- Vision unavailable: the user states in their own words that the bed is clear, then `send_print_job(..., force_clean=True, skip_vision=True, clean_confirmed="<user words + time>")` — after you looked at a frame.
- Keep graded frames (empty/finished/printing) and regression-test vision changes against them; check freshness by file mtime. Camera colour is distorted (red reads blue): judge presence, never colour. Descriptive small vision models hallucinate (one was dropped for it); prefer a model you have graded on known frames.

## Known blind spots — the operator must confirm by hand

- **The colour gate compares declared colours only** — a spool in the wrong physical slot prints the wrong colour and still passes. A PASS means "declaration == design"; say so. After a spool change, print a small colour-test part first; after a print starts, capture an early frame and check the first-layer colour; when in doubt the operator looks at the rack.
- The camera cannot see the bed at night or from some angles (above).
- Never send the next job while finished parts are still on the bed: the start-of-print travel sweeps the bed at low Z (no G28 in the G-code; the firmware homing move is not in the file).
- "Finished but nothing on the bed": tool numbers first, then physical feeding (per-channel feed test) — never a blind resend.

## Orca REST facts that matter

- `PUT /config` per-filament keys accept single values only (`"205"`, not `"205,205,205,205"` — the whole call is rejected); `GET /config` returns merged values — never copy them back.
- `filament_colour` must match the project's filament count (reopened projects may declare 7 or 10) — pad with the last colour.
- Extruder values > 4 are clamped to 1 on open: rewrite statically first (single-pass regex — sequential replacement re-edits values).
- Plate metadata overrides the API (`print_sequence` per plate; `PUT /config` reports applied while slicing stays by-layer). Bambu projects with a locked old plate: create a clean plate (`add_plate`) and move the objects in; verify by T-event count.
- Projects with machine script keys fail `POST /project/open` with 422 `blocked_by_remote_api_policy` — strip the keys first; colours can still be read from the original project on disk (unzip the metadata, no open).
- The first slice after opening often returns `started:true` but `slice_result_valid=false` (`GET /gcode` 409) — retry up to 3 rounds.
- Object ids increment per project — `list_objects` before addressing; `move_object_to_plate` to a nonexistent plate fails silently; moving objects never re-packs XY.
- `new_project` + `load_model` can deadlock at 5 % ("slicing mesh") on some STL batches — `open_project` + a clean plate is the reliable route.
- Keep objects by size, not extruder number (`--keep-size`, 0.6 mm tolerance).
- `EXCLUDE_OBJECT_START` appears per layer per part in by-object files — dedupe by first occurrence for the true order; `EXCLUDE_OBJECT_END` has no leading semicolon (`re.match(r";?EXCLUDE_OBJECT_END")`).
- Part heights come from extruding moves only (layer-change Z moves can sit outside object blocks; the parser tracks modal Z).

## Teardown (after the pipeline finishes)

Close OrcaSlicer immediately after slicing (it holds the API port and hundreds of MB; repeated WMI launches can double-bind the port; a resident instance makes incident review ambiguous), and close the Anycubic client once the token is on disk:

```sh
powershell -NoProfile -Command "Get-Process orca-slicer -ErrorAction SilentlyContinue | Stop-Process -Force"
powershell -NoProfile -Command "Get-Process AnycubicSlicerNext -ErrorAction SilentlyContinue | Stop-Process -Force"
```

Self-check: `tasklist /fi "imagename eq orca-slicer.exe"` → no tasks; `GET /api/v1/status` → not 200.

## Miscellaneous traps

- PowerShell 5.1 scripts must be pure ASCII; forward slashes in Python command-line paths.
- dsh-ops exec-tree corruption (concurrency bug): kill your jobs, then `node dsh-ops.mjs cache reclaim --kind exec-tree --all-hosts-stopped --yes`.
- During a print never switch the printer to LAN mode (drops cloud and task). USB sticks accept only `.gcode`, alphanumeric names, ≤ 2 directory levels.
- Image-to-mesh output (e.g. Hunyuan3D via ComfyUI on `<vlm-host>`): a single integral mesh, no watertight guarantee, no colour partitions — validate (3d-print profile) and split parts manually before slicing.
- The workspace token scanner's output JSON is a plain list (no `hits` key).
