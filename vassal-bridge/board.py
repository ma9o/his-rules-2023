#!/usr/bin/env python3
"""
Backwards-compatible facade re-exporting all Here I Stand domain symbols from `his_cli.domain`.

Existing callers (`his.py`, `gameplay.py`, `orchestrator.py`, `test_harness.py`) can
continue importing `board` while callers migrate directly to `his_cli.domain`.
"""

from __future__ import annotations

import os
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from his_cli import domain as _domain  # noqa: E402
from his_cli.domain import *  # noqa: E402, F401, F403

__all__ = list(dict.fromkeys(_domain.__all__))
