# Tool-change sweep and job splitting — reference

Reference for planning multi-colour jobs on Anycubic Kobra X + ACE 2 Pro
(OrcaSlicer by-object plates). The incident narratives behind these rules are
in [incidents.md](incidents.md); every number below was measured on this
machine or replayed against its cloud history.

## The firmware tool-change motion model

When one part finishes and the next needs a different tool, the firmware does
this (described by the operator, cross-checked against 32 historical G-code
files):

1. The part ends; the nozzle sits at the part's last position at
   **Z = part top + 0.4 mm** (`ZHOP_AT_CHANGE` — measured, 0.4 across all 32
   files).
2. **The bed does not move** (Y stays constant). The X carriage travels
   **straight left** to the wipe position at the machine's far left.
3. Only after the wipe does the bed move to the next part.

So every tool change sweeps a line: **straight left, at constant Y, at the
height of the finished part's top + 0.4 mm.** Any part printed *earlier* that
sits on that line (within a ±20 mm band in Y, `SWEEP_BAND_R`) and is taller
than the nozzle height gets hit. This motion is not in the G-code; the gate
(`print_gate.change_sweep`) reconstructs it from the part end positions.

Conservative values: `SWEEP_BAND_R = 20` mm, `SWEEP_MARGIN = 1` mm minimum
clearance, both overridable via `PRINT_GATE_SWEEP_R` /
`PRINT_GATE_SWEEP_MARGIN`. `sweep_lift` (the height the firmware might lift
before the sweep) stays 0 unless someone measured it; 3 replayed jobs that
finished despite a predicted hit suggest there may be a 2.5–17 mm lift, but
that is unconfirmed and never assumed.

## The 33 mm gantry clearance line

`extruder_clearance_height_to_rod = 30 mm` (Orca preset) and
`PRINT_GATE_HEIGHT_ROD = 30` (gate side, `print_gate.CLEAR_HEIGHT_TO_ROD`)
define the height band the X gantry sweeps over the bed. Measured hardware
behaviour: when the nozzle is at Z≈0.4 the hotend/fan-shroud top is still at
about **33 mm**.

**Never relax either value to make a plate pass.** The 2026-11-21 crash
happened exactly because both were raised to 200 at once (see
[incidents.md](incidents.md)). A plane distance of 67.8 mm between parts is
irrelevant here: the failure mode is height penetration, not spacing.
`PRINT_GATE_HEIGHT_ROD=33` is for post-mortem forensics only.

Also true because of this line: on a by-object plate, a nozzle-path-point to
earlier-tall-part-bbox distance under ~65 mm (`clearance_radius`) is unsafe;
recommend ≥ 80 mm. Orca's own collision check is *stricter* than the 65 mm
radius (a 90 mm clearance still triggered "too tall, will collide") — its
warning is protection, not noise.

## Layout and ordering rules

Decision tree for splitting a multi-part, multi-colour job:

1. **Same colour, many parts → one plate, by layer.** No tool change means no
   sweep; all parts rise together with the nozzle, so the "tall part last"
   restriction does not apply (a 69 mm part has printed fine next to small
   ones). This is the default for single-colour batches.
2. **Different colours → by object** (`print_sequence="by object"`), one part
   (or one colour group) at a time, tool change between groups. Best for ≤ 4
   parts that can be spaced; once measured 267 tool changes drop to 2, saving
   ~53 min and 14.5 g versus by-layer on the same plate.
3. **One job per colour** when the colours cannot share a plate safely —
   zero tool changes per job.

By-object layout rules:

- **Same colours adjacent, shortest part last** (the last part produces no
  follow-up sweep; fewer tool changes also means fewer sweeps).
- **Any part taller than the 30 mm clearance must not be followed by more
  parts.** If it is the only tall part, print it last. Parts ≤ 30 mm can mix
  colours freely.
- **Tall parts in ≥ 2 colours cannot share a by-object plate** — physically
  impossible; split into one job per colour (or the tall part alone, last).
- **The sweep-line rule**: in the source part's Y band (±20 mm), nothing
  already printed to its *left* may be taller than the source part. Put tall
  parts rightmost in their Y band, or give them their own Y band, or print
  them last.
- **Part order equals object definition order** in
  `Metadata/model_settings.config` — the REST API cannot change it. Editing
  `3D/3dmodel.model` build order is ignored by Orca; reordering the
  metadata blocks corrupts the file (`POST /project/open` → 404). To reorder:
  delete all objects and re-import via `POST /model` in the desired order.
- **Reference layout for three parts**: bottom-left (tallest) / top-right
  (second) / top-left (shortest), one corner each; two tall parts go on the
  farthest diagonal.
- **Spacing**: shelf/rack packing gap 80 mm (`PACK_GAP`) — 60 mm makes Orca
  reject the plate as too close.
- When the gate refuses a by-object job, it enumerates order-only safe
  sequences (≤ 8 parts, fewest tool changes first). Use them before
  re-layout; otherwise move parts or split the job.

Same filament on two tool numbers (false-positive bypass): `gcode_verify`
aggregates bounding boxes by tool number, so two parts both on T0 make the
"origin part" bbox include the not-yet-printed tall part and trigger a false
hit. The fix is putting the tall part on its own tool
(`slice_model.py --ext-size "43.1x35.1:3"`) — it costs one extra tool change
(a same-colour change still runs the wipe sequence), so use it only to bypass
the false positive.

Parts that start right after a tool change get no purge — their first layer
tends to under-extrude. Give first-layer-critical parts the first tool, or
reslice critical parts single-part single-colour.

## Tool numbers must be T0..T3

The G-code's tool numbers come from the 3mf objects' `extruder` values, **not**
from slicing parameters. The machine has four tools (T0–T3); `slots` maps
T0, T1, … in order to physical slots. A single-colour file containing `T3` or
`T6` (from a 7-filament project) runs the whole cycle, the cloud records
100 %, and nothing extrudes.

- Single-colour jobs: only `T0` in the file.
- Multi-colour jobs: consecutive `T0..Tn`, and the count matches the `slots`
  given.
- Mechanical pre-send check: `grep -n "^T[0-9]" <gcode>` (or
  `print_gate`/`verify_gcode`, which report the tools used).
- Fix the project, not the G-code: rewrite the extruder values and re-slice
  (`scripts/_patch_single.py` in the workspace toolchain).
- If a corrected T0 file *still* extrudes nothing, stop blaming the G-code:
  run the printer's per-channel feed test and try a known-good slot.

## First-layer anchoring criteria

`verify_first_layer_anchoring` checks each part's own first layer
(brim/skirt/support extruding points):

| verdict | condition | meaning |
| --- | --- | --- |
| PASS | brim > 0, or enough body points | anchored |
| WARN | body ≤ 2 and support ≥ 50 | small arc-bottom part anchored by support (e.g. an eyeball) |
| WARN | body > 20, support ≥ 3× body, support ≥ 200 | wide arc shell edge plus support mesh |
| WARN | support > 2× body | adhesion relies mainly on support |
| BLOCK | brim = 0 and body < 100 | thin bare arms — not forceable |

Thin arms, stars, spokes, rings: slice with `brim_type=outer_only`,
`brim_width=8` (the legal value is `outer_only`, not `outer_brim`). A brim is
not generated for pure-support first layers (it follows the model outline);
those parts anchor through the support mesh. `initial_layer_print_height`
0.2 mm; 0.45 compresses the first layer too much.

## Bed-sweep path facts

The G-code contains no `G28` — homing is done by the firmware/cloud (the
`G9111` macro) before the first move, which is a bed-level travel straight to
the first part's start. Anything left on the bed is dragged.

- The start segment (all moves before the first extrusion) below the
  clearance height → the job `requires_empty_bed`.
- A tail/parking segment after the last extrusion that travels > 5 mm below
  part height → FAIL.
- Wipe towers: the real tower extent is *not* the configured
  `wipe_tower_x` — take the actual X/Y bbox and max Z from the `;TYPE:Prime`
  blocks (configured 30 mm width, observed footprints up to 40×45 mm). The
  last-printed part (or any part as tall as the tower) needs ≥ 65 mm, ideally
  ≥ 80 mm, from the tower edge. Orca's automatic tower placement does not
  check part distance — move the *short/last* part, never the earlier tall
  part.

## Orca REST API facts

Observed against OrcaSlicer's local REST API (`http://<host>:13130/api/v1`,
auth `X-Api-Token`):

- `PUT /config` per-filament keys (`nozzle_temperature`, `hot_plate_temp`, …)
  accept a **single value** (`"205"`); `"205,205,205,205"` fails the whole
  call with `per_filament_length_mismatch`. `GET /config` returns
  cross-slot merged values — do not copy them back.
- `filament_colour` must be an array matching the project's filament count
  (reopened projects may declare 7 or 10); pad with the last colour, or the
  first `PUT` is rejected and nothing applies.
- Extruder values > 4 are clamped to 1 on open — rewrite them statically
  before opening (single-pass regex; sequential string replacement re-edits
  already-changed values).
- Plate metadata overrides the API: each plate's `model_settings.config` may
  carry `<metadata key="print_sequence" .../>`; `PUT /config
  print_sequence=by object` reports `applied` while slicing stays by-layer.
  Rewrite it statically before open, or use a new clean plate.
- Projects with machine script keys fail `POST /project/open` with 422
  `{"error":"blocked_by_remote_api_policy","keys":["machine_start_gcode",…]}`
  — strip those keys first (`strip_3mf.py` in the workspace toolchain).
- First-slice idle: right after opening a project the first `POST /slice`
  often returns `started:true` with `slice_result_valid=false` and
  `GET /gcode` 409 `not_sliced` — retry (the toolchain retries 3 rounds).
- `out_of_date: true` slice results must not be used; re-slice.
- Object ids increment with every new project; guessing ids yields
  `unknown_object` — `list_objects` first. `move_object_to_plate` changes
  plate membership only (no re-packing); moving to a nonexistent plate fails
  silently — re-check afterwards.
- `new_project` + `load_model` deadlocked at 5 % on one STL batch
  ("slicing mesh"); `open_project` + `add_plate` (clean plate) is the
  reliable by-object route.
- Launching Orca from a service/sandbox on Windows: WMI
  `Win32_Process.Create` with the **exe absolute path only** — extra
  arguments (`--start /b`) make it exit instantly with no log.
- G-code object markers: `EXCLUDE_OBJECT_START` appears per layer per part in
  by-object files — dedupe by first occurrence for the true order;
  `EXCLUDE_OBJECT_END` lines have no leading semicolon
  (`re.match(r";?EXCLUDE_OBJECT_END")`).
- Counting T events distinguishes modes: by-object ≈ one per colour change
  (~N−1 for N colours); by-layer = accumulated per-layer changes (dozens).
- `check_placement` judges `fits` in world coordinates (no plate-origin
  offset) — small-bed false alarms can be ignored; slicing success is the
  criterion.
- Orca's slicing warnings are field lessons — treat level ≥ 3 / errors as
  must-fix, list accepted warnings in the delivery notes, and never silently
  relax `extruder_clearance_radius`/`height_to_rod` to silence one.
- Close OrcaSlicer after slicing: it holds the API port and hundreds of MB;
  repeated WMI launches can double-bind the port (two instances on 13130
  happened), and a resident instance makes incident forensics ambiguous.

## Slicing preset notes (Kobra X)

- Preset "Anycubic Kobra X 0.4 nozzle" + 0.16/0.20 mm process: the default
  speeds exceed the flow ceiling (`check_profile_physics` reports
  `flow_ceiling` fail). Reduced speeds: gap_infill/sparse_infill/
  internal_solid_infill 170, inner_wall 180, outer_wall/top_surface 140,
  initial_layer 45 mm/s.
- Walls 2 → 3 for important parts; supports `enable_support=1`,
  `threshold_angle=30`, tree (auto).
- KX firmware macro: start `G9111 bedTemp=60 extruderTemp=215/220`; slice
  with Orca 2.5 + the imported official KX preset (`gcode_flavor=klipper`),
  not a generic Marlin profile.
- Object Z extents come from **extruding moves only** (files whose layer
  change Z moves sit outside object blocks need modal-Z tracking); counting
  every seen Z reports travel lifts as part height.

## Gate thresholds at a glance

| constant | value | env override |
| --- | --- | --- |
| `CLEAR_RADIUS` (plane distance, hard fail) | 45 mm | — |
| `CLEAR_HEIGHT_TO_ROD` (gantry line) | 30 mm | `PRINT_GATE_HEIGHT_ROD` |
| `SOFT_GAP` (layout warning) | 60 mm | — |
| `SWEEP_BAND_R` (tool-change Y band) | 20 mm | `PRINT_GATE_SWEEP_R` |
| `SWEEP_MARGIN` (sweep clearance) | 1 mm | `PRINT_GATE_SWEEP_MARGIN` |
| `ZHOP_AT_CHANGE` (measured) | 0.4 mm | — |
| `sweep_lift` (unconfirmed firmware lift) | 0 mm | parameter, human-set only |
