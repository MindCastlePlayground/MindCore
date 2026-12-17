"""Entry points for the installed CLI and MCP server."""

import sys
from pathlib import Path


def _bootstrap():
    # Workers and generated client bundles also invoke the sibling scripts directly.
    # Use the same module search path as those scripts without installing global modules.
    sys.path.insert(0, str(Path(__file__).resolve().parent))


def main():
    _bootstrap()
    from mindskiff import Cli
    return Cli.main()


def mcp():
    _bootstrap()
    from mindskiff_mcp import Cli
    return Cli.main()
