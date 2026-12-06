# Security policy

## Supported versions

Only the latest release on the `main` branch receives fixes. This project is
**unofficial and unsupported**: it reverse-engineers the Anycubic cloud
platform, is not affiliated with Anycubic, and the protocol may change or
break at any time.

## The session token is a credential

The session token in `~/.anycubic-mcp/session_token.txt` grants full access
to your Anycubic cloud account — starting prints, reading history, opening
the printer camera.

- It is written with file mode `0600` (the folder `0700`); keep it that way.
  On Windows, `chmod` support is limited and the folder's ACLs apply.
- Never commit it, paste it into issues, or log it. The tooling masks tokens
  (first 8 characters) in its output; keep masked output in reports.
- It expires (weeks to months, per its `exp` claim) and can be revoked by
  signing in elsewhere; refresh it with `anycubic-token` when the cloud
  answers `10001`.
- Prefer the token file over the `ANYCUBIC_TOKEN` environment variable:
  some MCP clients strip or leak environment variables (the DSH MCP client
  drops any variable whose name contains `TOKEN` before starting a server).

## Memory scanning

`anycubic-token` (and `anycubic-setup`) read the memory of another process —
the logged-in Anycubic desktop client — via `ReadProcessMemory` (Windows) or
`mach_vm_read_overwrite` (macOS, on a re-signed copy of the app you made
yourself). Scan only processes on your own machine, under your own account.
The scanner prints token lengths and claim names, never token values.

## Reporting a vulnerability

Open an issue at https://github.com/0xnolanyu/anycubic-mcp/issues. There is
no private contact address; do not send credentials in any channel. Expect
best-effort response — this is a hobby project maintained by one person.
