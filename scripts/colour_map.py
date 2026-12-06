#!/usr/bin/env python
"""Command-line entry for the colour gate. The implementation lives in anycubic_mcp.colour_map."""
import sys

from anycubic_mcp.colour_map import main

if __name__ == "__main__":
    sys.exit(main())
