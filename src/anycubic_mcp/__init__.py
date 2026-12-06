"""anycubic-mcp: unofficial Anycubic cloud printer MCP server."""
try:  # keep the single source of truth in pyproject.toml
    from importlib.metadata import version as _v

    __version__ = _v("anycubic-mcp")
except Exception:  # pragma: no cover - source tree without metadata
    __version__ = "0.2.0"
