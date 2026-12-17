"""Native Desktop agent bridge."""

from pathlib import Path

_root = Path(__file__).resolve().parents[1]
# Only the installed and portable builds have a package launcher beside the scripts.
_installed = (_root / '__main__.py').is_file()
STATE_DIR = (Path.home() if _installed else _root) / '.mindskiff'
DEFAULT_HOME = STATE_DIR if _installed else _root
LIVE_TARGETS = {'codex-desktop': 'codex', 'claude-desktop': 'claude'}
