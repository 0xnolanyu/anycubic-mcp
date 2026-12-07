# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); the project tries to
adhere to semantic versioning.

Early development (0.1.x) happened in a private workspace; that section is
summarised from the commit log of the imported history.

## [0.2.0] - 2026-12-07

First release of the installable package: a single consolidated MCP server
(`src/anycubic_mcp`) with every crash-prevention gate built in.

### Added

- Consolidated MCP server in the installable package, carrying all
  crash-prevention gates: tool-change sweep (firmware motion model),
  first-layer anchoring, part↔colour↔slot alignment, bed-sweep path check,
  duplicate guard, and the empty-bed confirmation rule.
- New tools: `rack_colours`, `declare_rack`, `verify_gcode`, `queue_confirm`.
- Conversational setup: `setup_status` says what is missing and what to ask
  the user for, `setup_save` stores the answers and the session token without
  the user editing a file, `list_printers` lists the printers a token
  reaches. The config lives under the running user's home directory
  (`ANYCUBIC_MCP_HOME` or `ANYCUBIC_MCP_CONFIG` overrides it).
- `cancel_print` (implemented; not yet exercised against a running print —
  stopping from the printer's screen remains the reliable path).
- Vision with several OpenAI-compatible models: primary plus fallbacks,
  verdict voting, and an `unknown` verdict; a fallback model's "empty" is
  never accepted alone.
- Camera captures must return fresh frames — stale frames are never reused
  as the current bed.
- Unified token acquisition: `anycubic-token` (Windows `ReadProcessMemory`
  and macOS `mach_vm` scanning of a re-signed app copy), with `--write`,
  `--list-printers`, `--json` output.
- `colour_map` and `print_gate` moved into the package, exposed as the
  `anycubic-colour` and `anycubic-gate` command-line checks.
- DSH plugin bundle `dsh-plugin/` (`dsh-anycubic-mcp`): ships the
  `kx-print-pipeline` skill and a disabled MCP bridge row.
- CI workflow.
- English-only documentation and a rewritten `kx-print-pipeline` skill;
  incident narratives collected in `docs/incidents.md`.

### Changed

- Public `slots` are 1-based everywhere in the interface (matching the
  numbers printed on the rack); the 0-based wire format is internal.
- Tool names dropped the `kx_` prefix (`kx_status` → `printer_status`,
  `kx_send` → `send_print_job`, `kx_queue_*` → `queue_*`, …).
- Camera frames: the old frame is deleted before opening the stream and a
  capture only succeeds on a frame written by that run.
- Metadata fixes: real homepage URL, version bumped to 0.2.0.

### Fixed

- `print_gate.parse_gcode`: object height could be reported as 0 when
  layer-change Z moves sat outside the object blocks — modal Z is now
  tracked across the whole file.

### Removed

- `scripts/kx_mcp_server.py`, the workspace copy of the server that carried the
  gates; it is merged into the package (`anycubic-mcp`). Its tool for starting
  an already-uploaded cloud file without the gates (`kx_print_cloud`) has no
  replacement on purpose: every start goes through `send_print_job`.
- The `dry_run` parameter of the send path — `verify_gcode` now provides the
  look-before-send check (all file-only gates, printer untouched).

## [0.1.x] - 2026-11-12 to 2026-12-06

Development series, summarised from the commit log:

- Initial skeleton: cloud client, vision, safety checks, queue, MCP server,
  native camera puller, reverse-engineering notes.
- Farm `createBulkTask` live probing: unresolved (`51000`); the local queue
  became the fallback.
- Setup wizard: memory scan bounded to 25 s with a manual token-paste
  fallback; cloud request headers aligned with the working client
  (pcf + XX-Version); live smoke test of status/history/queue.
- Pre-send G-code verifier, 1-based slot handling, and the duplicate guard.
- Queue human-confirm gate (`ready_confirm`) before anything is sent.
- First-layer adhesion gate after a thin-part peel-off crash; later
  reworked into support-anchored WARN tiers.
- By-object collision lesson: nozzle-path-to-bbox distance gate, and the
  `add_plate` breakthrough for projects whose old plates lock the print
  sequence.
- Slice-and-send toolchain: object↔colour alignment, five automated
  pre-print checks, a generic slicer driver.
- Bed-sweep path check and the empty-bed voucher after the gantry crash.
- Tool-number (T0..T3) incident fix; `slice_job` / `_patch_single` helpers.
- Exact firmware tool-change sweep model (measured across 32 historical
  files) replacing the blanket part-height rule, after the tool-change
  crash; replayed against cloud history.
- Colour-gate blind spot documented (declared vs. actual spool colours).
- Camera: stale frames no longer treated as the current bed.
- Vision: fallback model support, `unknown` verdict, fallback-only "empty"
  not accepted.
- Config: token and queue file paths resolved from the config file's own
  directory.
- `mcp` pinned `<2` (mcp 2.x removed `FastMCP`).
- macOS token acquisition via a re-signed app copy, with documentation.
