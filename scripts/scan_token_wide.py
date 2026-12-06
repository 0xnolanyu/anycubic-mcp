#!/usr/bin/env python3
"""Windows memory scanner — thin shim.

The implementation moved to ``anycubic_mcp.token_scan`` (console script
``anycubic-token``). Old invocation ``scan_token_wide.py PID`` is translated
to ``anycubic-token --pid PID``; all other flags pass through unchanged.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from anycubic_mcp.token_scan import main  # noqa: E402

argv = sys.argv[1:]
if argv and argv[0].isdigit():  # old style: scan_token_wide.py PID
    argv = ["--pid", argv[0]] + argv[1:]

if __name__ == "__main__":
    sys.exit(main(argv))
