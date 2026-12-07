# dsh-anycubic-mcp — DSH plugin bundle

Configuration-only DSH (DeepSeek Harness) plugin bundle, version 0.2.0, MIT
licence. It does not contain any code of its own: it wires the
`anycubic-mcp` Python package and this repository's `kx-print-pipeline`
skill into DSH.

The bundle's `cordis.patch.yml` inserts two rows:

1. **`dsh-anycubic-mcp-skill`** — a filesystem skill provider that ships the
   `kx-print-pipeline` skill from this repository
   (`../skills/kx-print-pipeline`). Enabled on install.
2. **`dsh-anycubic-mcp-bridge`** — an MCP bridge using DSH's built-in
   `@deepseek-ai/dsh-mcp-client` with `serverName: anycubic`,
   `transport: stdio`, `command: anycubic-mcp`. Shipped **disabled**: on a
   machine without the Python package, an enabled row would try to start a
   server that does not exist on every launch.

## Setup

1. Install the Python package (see the repository [README](../README.md)):

   ```bash
   pipx install git+https://github.com/0xnolanyu/anycubic-mcp.git
   ```

   This installs the `anycubic-mcp` command the bridge will run. The
   configuration lives in `~/.anycubic-mcp/` — the home directory of the
   user running DSH, on any operating system.

2. Install the bundle in DSH: **Plugins > Add plugin** — point it at this
   local directory, or at `dsh-anycubic-mcp` on npm once the bundle is
   published there.

3. Still in **Plugins**, turn on the `dsh-anycubic-mcp-bridge` row.

4. Start a new session. The tools appear as `mcp__anycubic__<tool>`, for
   example `mcp__anycubic__printer_status`.

5. Ask the agent to set the printer up ("set up my Anycubic printer"). It
   calls `setup_status`, asks you for whatever is missing — to sign in to the
   Anycubic desktop app, and which printer to use — and saves it with
   `setup_save`. You do not edit any file, and the session token never appears
   in the conversation. `anycubic-setup` does the same in a terminal.

Turning the plugin off removes the skill and the tools again. Nothing on the
printer or in `~/.anycubic-mcp/` changes either way.

### If the bridge row cannot be turned on, or `anycubic-mcp` is not on PATH

Two things get in the way on a typical Windows machine:

- DSH asks for a confirmation in the plugin page before it enables a row;
  when that toggle is not reachable, the shipped row cannot be switched on.
- `pip install --user` and `pipx` put `anycubic-mcp` into a `Scripts` folder
  that is usually not on `PATH`, so the bridge's `command: anycubic-mcp`
  resolves to nothing.

In both cases install a second, private bundle that re-declares the **same
row id** (`dsh-anycubic-mcp-bridge`) as enabled, with the absolute path of
the executable. Verified on one machine (Windows, DSH 0.2.2-rc.5).

`package.json`:

```json
{
  "name": "dsh-anycubic-mcp-enable-local",
  "version": "0.0.1",
  "private": true,
  "dsh": { "bundle": { "patch": "./cordis.patch.yml" } }
}
```

`cordis.patch.yml`:

```yaml
# Machine-local override: the base bundle ships this row disabled.
- insert:
    - id: dsh-anycubic-mcp-bridge
      name: "@deepseek-ai/dsh-mcp-client"
      disabled: false
      config:
        serverName: anycubic
        transport: stdio
        command: "C:\\path\\to\\Python312\\Scripts\\anycubic-mcp.exe" # absolute path on Windows
        # macOS / Linux, e.g. a pipx install: "/Users/<you>/.local/bin/anycubic-mcp"
        args: []
        env:
          PYTHONIOENCODING: utf-8
        toolCallTimeoutMs: 120000
        failOnStartupError: false
        reconnect:
          enabled: true
          initialDelayMs: 500
          maxDelayMs: 30000
          maxAttempts: 10
```

Install it like the main bundle (**Plugins > Add plugin**, or
`plugin_manager install_bundle` with the folder path). Removing it restores
the shipped disabled row. The bridge restarts the server by itself after the
executable is stopped, so upgrading the Python package needs no plugin
change.

> Note: the in-app rendering of this plugin page has not been verified by
> the author yet.
