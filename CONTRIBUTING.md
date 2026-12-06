# Contributing

Thanks for considering a contribution. This is a small, safety-focused
project: most of the code exists to refuse a print that would crash a
machine, so changes to the gates get extra scrutiny.

## Development setup

```bash
git clone https://github.com/0xnolanyu/anycubic-mcp.git
cd anycubic-mcp
python -m venv .venv
.venv\Scripts\activate        # Windows
source .venv/bin/activate     # macOS / Linux
pip install -e .
pip install pytest
python -m pytest -q tests
```

Run the tests on **Windows and macOS** before merging anything that touches
platform code (`token_scan.py`, `camera.py`, `setup.py`): the two platforms
use entirely different memory-reading and process-launching paths, and CI
cannot cover a real printer either way.

## Ground rules

- **English only** — documentation, docstrings, log and refusal messages, and
  commit messages. The project switched away from mixed-language docs; keep
  it that way.
- **Every rule in the skill must trace back to an incident or a
  measurement.** Do not add a rule because it sounds prudent; add it because
  something broke, or because a number was measured, and say so (link the
  incident in `docs/incidents.md` or the measurement in
  `docs/switch-collision-and-tool-splitting.md`).
- No real local paths, hostnames, IPs, account names, tokens, or other
  secrets in the repository — use placeholders (`<workspace>`, `<host>`).

## Adding a regression test

1. Reproduce the failure in the smallest possible fixture (a short G-code
   snippet, a config file, a fake cloud response). Existing fixtures in
   `tests/` are good templates.
2. Assert the exact gate verdict — the refusal `stage` and, where it
   matters, the message.
3. Run `python -m pytest -q tests` and confirm both the new test and the
   full suite pass.

## Changing a safety gate

Gates encode crashes that already happened; weakening one needs evidence,
not opinion:

- Replay the change against **real G-code files** — the workspace replay
  scripts (`scripts/fc_validate.py`, `scripts/fc_calib.py`) exist for this.
  A gate change that cannot be replayed against historical files will not be
  accepted.
- Keep the refusal stages and their meaning stable; downstream docs and the
  skill quote them.
- If a gate must gain an escape hatch, make it explicit and logged (like
  `sweep_lift` or `clean_confirmed`), never a silent pass.

## Reporting problems

Open a GitHub issue at
https://github.com/0xnolanyu/anycubic-mcp/issues with the refusal `stage`
and message text, the log excerpt, and (for gate questions) the G-code file
involved. Security topics: see [SECURITY.md](SECURITY.md).
