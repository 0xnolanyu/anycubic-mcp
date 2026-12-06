# scripts/

Workspace helpers that are **not part of the `anycubic-mcp` Python package**.
They drive OrcaSlicer through its local REST API (OrcaSlicer-MCP,
`http://127.0.0.1:13130/api/v1`) and assume a particular folder layout:
`<workspace>/00_待打印/` (queue), `<workspace>/01_打印记录/` (archive),
`<workspace>/_tmp3d/` (scratch). Treat them as worked examples, not as a
supported tool.

| File | Purpose |
| --- | --- |
| `strip_3mf.py` | Copy a 3MF project and drop the keys that Orca's remote API refuses to open (`machine_start_gcode`, `printer_model`, …). |
| `slice_model.py` | Slice one job from a stripped 3MF: select Kobra X presets, keep the wanted parts, pack them, apply print settings, fetch the G-code, write the colour sidecar. |
| `slice_job.py` | Same, driven by a small JSON job file (per-part tool numbers and placement). |
| `_patch_single.py` | Rewrite every part of a 3MF to extruder 1 (single-tool job). |
| `scan_token_wide.py`, `scan_token_macos.py` | Thin wrappers; the implementation is `anycubic_mcp.token_scan` (command `anycubic-token`). |
| `colour_map.py`, `print_gate.py` | Thin wrappers for `anycubic-colour` and `anycubic-gate`. |
| `fc_calib.py` | Pull the cloud print history and replay each archived multi-colour by-object file to calibrate the tool-change sweep model. |
| `fc_validate.py` | Replay the tool-change sweep model against archived files and compare with how each print ended. |

Environment variables: `ORCA_API` (API base URL), `ORCA_API_TOKEN` (Orca API
token), `KX_WS` (workspace root), `KX_TMP` (scratch directory), `PACK_GAP`
(distance between parts on the plate, default 80 mm — OrcaSlicer refuses
60 mm as too close) and `PACK_MARGIN` (distance from the plate edge used by
`slice_job.py`, default 25 mm; raise it when a brim would overhang the edge).

The former `kx_mcp_server.py` (the stdio MCP server with all send gates) now
lives in the package: `pip install` this repository and run `anycubic-mcp`.
