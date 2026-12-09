#!/usr/bin/env python3
"""Standalone wrapper for Claude Code Stop Hook (auto-bootstraps sys.path without PYTHONPATH)."""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from truth_gate.claude_hook import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
