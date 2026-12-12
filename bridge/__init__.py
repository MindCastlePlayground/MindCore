"""Native Desktop agent bridge."""

from pathlib import Path

DEFAULT_HOME = Path(__file__).resolve().parents[1]
LIVE_TARGETS = {'codex-desktop': 'codex', 'claude-desktop': 'claude'}
