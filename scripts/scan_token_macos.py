#!/usr/bin/env python3
"""macOS memory scanner — thin shim.

The implementation moved to ``anycubic_mcp.token_scan`` (console script
``anycubic-token``). Old flags are translated: the positional ``pid`` becomes
``--pid``, ``--config-dir DIR`` becomes ``--config DIR/config.toml``,
``--validate`` is dropped (validation is on by default, use ``--no-validate``
to skip). ``--out``/``--exclude``/``--jwt-only``/``--max-tries`` are no longer
supported and are ignored with a notice.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from anycubic_mcp.token_scan import main  # noqa: E402


def _translate(argv: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if i == 0 and a.isdigit():
            out += ["--pid", a]
        elif a == "--validate":
            pass  # validation is the default now
        elif a == "--config-dir":
            i += 1
            out += ["--config", str(Path(argv[i]) / "config.toml")] if i < len(argv) else []
        elif a in ("--out", "--exclude", "--jwt-only", "--max-tries"):
            print(f"note: {a} is no longer supported and is ignored", file=sys.stderr)
            if a in ("--out", "--exclude", "--max-tries") and i + 1 < len(argv) \
                    and not argv[i + 1].startswith("-"):
                i += 1
        else:
            out.append(a)
        i += 1
    return out


if __name__ == "__main__":
    sys.exit(main(_translate(sys.argv[1:])))
