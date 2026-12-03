#!/usr/bin/env python3
"""
Backwards-compatible facade re-exporting all infrastructure helpers from `his_cli.infra`
for `his.py`, `gameplay.py`, `orchestrator.py`, `board.py`, and `chat_watcher.py`.
"""

from __future__ import annotations

import os
import sys
from typing import Tuple

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from his_cli import infra as _infra  # noqa: E402
from his_cli.infra import *  # noqa: E402, F401, F403

ALL_POWERS: Tuple[str, ...] = MAJOR_POWERS

__all__ = list(dict.fromkeys([*_infra.__all__, "ALL_POWERS"]))
