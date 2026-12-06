# Incidents

Chronological record of real failures on this Kobra X + ACE 2 Pro setup: what
happened, the root cause, and the rule or check that now prevents it. Every
refusal in `gates.py` traces back to one of these entries; none of them can be
forced. Background reference (firmware motion model, clearance numbers, layout
rules) lives in [switch-collision-and-tool-splitting.md](switch-collision-and-tool-splitting.md).

## 2026-11-13 — by-object collision at 62 mm (pumpkin lantern)

**What happened.** A diamond four-corner layout (140 mm centre distance) passed
Orca's own collision check, but the gantry clipped the top layers off the first
printed part. The print-head assembly sweeps a ~65 mm lateral radius
(`clearance_radius`); the tall body (48 mm) was printed first, the later
assembly printed with the X rod passing at Z+30 ≈ 30–56 mm, and the edge
distance between the two parts was only 62 mm < 65 mm.

**Root cause.** Judging safety by centre distance instead of the distance from
every nozzle path point of the later part to the bounding box of the earlier
tall part. A centre distance of 140 mm can still leave an edge distance below
the sweep radius.

**The rule now.** For every later-printed part, the minimum distance from all
of its G-code extruding points to the earlier tall part's bbox must exceed
65 mm plus margin (≥ 80 mm recommended). The tallest part prints last. A tiny
move can fix it (a 7 mm Y shift once took 62 mm to 111.9 mm) — compute the
distance before re-slicing.

## 2026-11-13 — duplicate start after a misremembered plate

**What happened.** After the overlap incident above, the operator misremembered
which plate had failed, did not check `print_history`, and re-sent a job that
was already printing.

**The rule now.** `send_print_job` always runs the duplicate guard first: the
file name is normalised (extension, re-upload counters, revision words
removed), compared against the cloud history, and a completed print of the
same name refuses the send. Stopped attempts pass with a warning. Refusing
this needs a deliberate `force_repeat`.

## 2026-11-13 — slot base confusion (two misprints)

**What happened.** Twice, colours came out wrong because "slot 1" (human
words, 1-based) was passed to an API that indexes slots from 0.

**The rule now.** The public interface of this package is 1-based everywhere;
the 0-based conversion happens inside `_slots_to0`. Every send result echoes
the `slot_map` so the actual mapping is visible.

## 2026-11-16 — first layer peeled onto the nozzle (thin arms, no brim)

**What happened.** A star-shaped leaf with a 9 % first-layer footprint and no
brim peeled off around layer 103 and stuck to the nozzle. A solid block (37 %
footprint) on the same plate printed fine — the contrast proved it was an
anchoring problem, not a printer problem.

**Root cause.** Thin, sparse first-layer outlines cannot be anchored by support
mesh; a brim is required.

**The rule now.** `verify_first_layer_anchoring` (gate `first_layer`): `brim=0`
and `body<100` extruding points → BLOCK (not forceable); support-anchored and
support-dominant shapes → WARN. Re-slice thin parts with
`brim_type=outer_only`, 8 mm. Regression-tested against this incident and
several good plates.

## 2026-11-17 — Bambu project silently falls back to by-layer

**What happened.** An imported Bambu project refused to slice by object through
any API setting. Object markers alternated 89 times per layer and T events
counted 47–48 (per-layer colour changes) instead of the colour-change count.
The old plate carried a locked plate-level `print_sequence` that overrode the
global setting.

**The rule now.** When a project will not slice by object: create a clean plate
with `add_plate`, move the objects onto it, and verify by counting T events in
the G-code (by-object ≈ one per colour change; by-layer = dozens). Object
markers must appear block-wise, not alternating. Moving an object to a
nonexistent plate fails silently — re-check with `list_objects`.

## 2026-11-19 — smiley printed in the wrong colour

**What happened.** Two objects were sliced with extruder numbers from an
*edited* project, then looked up in the *original* project's colour table. The
two numbering systems crossed; one 56-minute part came out in the wrong colour.

**Root cause.** Colour numbers were translated in a second place instead of
being read once from the authority.

**The rule now.** The only colour authority is the original 3mf project's
metadata (`Metadata/model_settings.config` extruder per object,
`Metadata/project_settings.config` `filament_colour` array). Edited projects
are geometry sources only. `colour_map` (CLI `anycubic-colour`) builds the
table, writes the `<gcode>.colourmap.json` sidecar, and the send gate runs
checks A/B/C: object name in the sidecar, the object's T colour matches the
sidecar hex, and the physical slot colour matches. Without the sidecar only
check C runs and part↔colour is blind (measured: both mis-coloured parts
passed without it). Gate stage `colour_align`, not forceable.

## 2026-11-21 — gantry scraped a finished part off the bed (33 mm line)

**What happened.** Two parts on one plate: `1.stl_1` (73.6 mm) printed first,
`1.stl_2` (37.5 mm) second. Starting the second part the nozzle dropped to
Z≈0.4, but the top of the hotend/fan shroud was still at about 33 mm; the
travel move swept the finished 73.6 mm part off the bed. The plane distance
between the parts was 67.8 mm — far above the 45 mm clearance radius, so this
was height penetration, not a spacing problem.

**Root cause.** Both safeties had been relaxed: Orca's
`extruder_clearance_height_to_rod` from 30 to 200, *and* the checking side's
`CLEAR_HEIGHT_TO_ROD` from 30 to 200. The reasoning ("bed-slinger, no gantry
above the bed") was wrong: the X gantry does sweep low over the bed on
tool-change moves. 12 hours earlier, a 50.8 mm part had been safe only because
it printed last — the rule was valid and was then manually disabled.
Re-running the same G-code with `PRINT_GATE_HEIGHT_ROD=33` fails immediately
(`[collision] part 1 … is 73.6mm tall > gantry clearance 33.0mm, and parts
follow it`).

**The rule now.** The 30 mm clearance (`extruder_clearance_height_to_rod`,
`PRINT_GATE_HEIGHT_ROD`) is a red line that is never relaxed to make a plate
pass. Any part taller than the clearance must not be followed by more parts
on a by-object plate; if that cannot be arranged, the job is split (one job
per colour / the tall part alone, printed last). Part order equals the object
definition order in the project metadata and cannot be changed through the
API. See the reference doc for the splitting rules.

## 2026-11-21 (same day) — vision false positive enabled the above

**What happened.** During the same session the vision check mistook yellow
warning tape on the floor beside the bed for an object on the bed. The operator
answered the false positive with `force_clean` — which removed the only
remaining empty-bed backstop.

**The rule now.** Skipping the camera requires a stated confirmation
(`clean_confirmed`) whenever the job needs an empty bed; the confirmation is
recorded in the job's warnings. `force_clean` is never a default.

## 2026-11-22 — start-of-print sweep scraped parts left on the bed

**What happened.** A new job was sent while the previous job's finished parts
(a 45.8 mm part among them) were still on the bed. The G-code contains no G28;
homing is done by the firmware/cloud before the first move, and the first move
is a straight bed-level travel to the first part's start. The nozzle dragged
across everything left on the bed.

**Root cause.** The homing sweep is not in the G-code, so no G-code-only check
saw it; and the bed was not empty.

**The rule now.** `parse_sweep` (part of the G-code checks) reconstructs the
start segment (moves before the first extrusion) and the tail parking segment.
A start segment below the clearance height sets `requires_empty_bed`; a tail
segment longer than 5 mm below part height fails the job. The send side then
requires the empty-bed rule above. Parts stay on the bed → next job is not
sent.

## 2026-11-24 — "finished" print with nothing on the bed (tool numbers)

**What happened.** Single-colour parts were sent; the cloud reported
progress=100 and the print counter ticked, but the bed stayed empty while the
nozzle heated normally.

**Root cause.** The G-code's tool numbers come from the 3mf objects' `extruder`
values, not from the slicing parameters. The files contained `T3` and `T6`
(the project had 7 filaments), the machine has T0–T3, and the `slots` mapping
only defines T0→a slot. The machine selected a channel by tool number that the
mapping never covered: the whole cycle ran with no filament extruded.

**The rule now.** Tool numbers in the G-code must be consecutive `T0..Tn` and
match the number of slots given; single-colour jobs must contain only `T0`.
Check mechanically before sending (`grep -n "^T[0-9]" <gcode>`). Fix the
project (rewrite the extruder values) and re-slice. Follow-up from the same
day: after fixing to T0 the part *still* did not extrude — the cause was then
physical feeding; run the printer's per-channel feed test before blaming the
G-code again.

## 2026-12-05 — firmware tool-change sweep hit a finished part (石榴A)

**What happened.** A by-object job (red 26.1 → brown 11.9 → white 6.6 →
red-small 2.8 mm, three tool changes) crashed on the third change into the
26.1 mm red part sitting on the bed. The G-code path never crosses that part
(inter-part moves travel at 26.52 mm) — the collision was the firmware's
tool-change move, which is not in the G-code. The operator had predicted the
crash before the print started; it was sent anyway.

**Root cause.** After finishing a part the firmware does not move the bed (Y
stays); the X carriage travels straight left to the wipe position at the
machine's far end, at nozzle height = finished part top + 0.4 mm (measured
across 32 historical files). Any earlier-printed part on that line that is
taller than the nozzle gets hit.

**The rule now.** `change_sweep` (part of the G-code checks) models that sweep
line for every tool change, expands a 20 mm band in Y, and fails the job when
an earlier part is taller than the nozzle height plus 1 mm margin. It then
enumerates order-only safe sequences (up to 8 parts) and suggests them. The
model was replayed against 32 finished multi-colour jobs from cloud history:
all three known crashes were predicted; 20 predicted-safe jobs finished; 6
stopped for non-collision reasons; 3 predicted-crash jobs finished unexplained
(either the firmware lifts more than modelled, or small parts were knocked
askew without being noticed) — `sweep_lift` stays 0 until that is resolved.
Layout rules that avoid the hit in the first place are in the reference doc.

## 2026-12-05 — declared colour ≠ actual colour (石榴B, printed blue)

**What happened.** A job used T0 → slot 4. The cloud declared slot 4 as orange
`#FF7F32`; the colour gate passed; the print came out blue. (Same camera, same
slot, a different job three days earlier read pale yellow-green — so not a
camera colour shift.) Found four hours later.

**Root cause.** The colour gate compares *declared* colours (cloud metadata or
the operator's declaration) — it cannot see the spools. Either the orange
spool was not actually connected to channel 4, or blue filament was in it, or
the machine fed from another channel; the three cases are indistinguishable
remotely.

**The rule now.** A colour-gate PASS means "declaration matches design", and
replies must say so. After a spool change, the first job should be a small
colour-test part. After a print starts, capture a frame early and check the
first-layer colour (the camera must actually see the part; when the head
blocks the view, ask the operator to look at the machine). When in doubt, the
operator must look at the rack.

## 2026-12-05 — stale camera frame read as the current bed

**What happened.** A capture at 21:13 returned the frame from 18:09:59: the
puller joined the stream but got no video (night), wrote no new file, and the
old file was still there. The vision check would have judged a three-hour-old
empty bed as the current bed.

**The rule now.** The old frame is deleted before the stream is opened, and a
capture only succeeds if the frame file was written by *this* run (fresh
mtime, minimum size). `frames: 0` means the stream connected but saw no video;
empty-bed and feeding state are then human-verified only.

## 2026-12-06 — vision primary route expired; fallback models disagree with themselves

**What happened.** Sends failed with `KeyError: 'choices'` — the real answer
was HTTP 400 from the primary vision route ("subscription expired"). Testing
the fallback models on six already-graded frames showed: one sees the parts
and brims but explains a small white flake near the nozzle as a reflection
(and answers "clear"), and gives different answers for the same frame twice;
the larger one invents objects on empty beds and misses real parts. Models
that must be told `max_tokens >= 1500` answer empty or always-false at lower
budgets.

**The rule now.** Vision is configured with a model list: the first is
primary, the rest are fallbacks. The verdict is voted: any "not clear" blocks,
all-clear releases, everything else is `unknown`. A fallback's "clear" alone
never releases a job; it waits for the operator or the clean-plate flag. The
primary's own verdict behaves as before. Keep a few graded frames around and
regression-test vision changes against them.
