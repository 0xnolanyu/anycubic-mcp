#!/usr/bin/env python
"""Command-line entry for the G-code gate. The implementation lives in anycubic_mcp.print_gate."""
import sys

from anycubic_mcp.print_gate import main

if __name__ == "__main__":
    sys.exit(main())
