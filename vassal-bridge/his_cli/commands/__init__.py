"""Unified CLI command modules (`context`, `queries`, `military`, `actions`, `gm`, `orchestration`)."""

from __future__ import annotations

from .actions import register_action_subcommands
from .context import (
    CliContext,
    build_destination_payload,
    resolve_base_url,
    resolve_default_actor,
    resolve_viewer,
)
from .gm import register_gm_subcommands
from .military import register_military_subcommands
from .orchestration import register_orchestration_subcommands
from .queries import register_query_subcommands

__all__ = [
    "CliContext",
    "build_destination_payload",
    "register_action_subcommands",
    "register_gm_subcommands",
    "register_military_subcommands",
    "register_orchestration_subcommands",
    "register_query_subcommands",
    "resolve_base_url",
    "resolve_default_actor",
    "resolve_viewer",
]
