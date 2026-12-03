"""Unified CLI command modules (`context`, `queries`, `military`, `actions`, `gm`, `orchestration`)."""

from __future__ import annotations

from .actions import register_action_subcommands
from .context import (
    CliContext,
    build_destination_payload,
    deploy_electorate_if_needed,
    resolve_actor,
    resolve_base_url,
    resolve_checkpoint_path,
    resolve_default_actor,
    resolve_viewer,
    run_debater_turn_setup,
)
from .gm import execute_turn_deal, prepare_turn_deal_plan, register_gm_subcommands
from .military import register_military_subcommands
from .orchestration import (
    check_reactions,
    deliver_briefs,
    init_session,
    refresh_session_pane_meta,
    register_orchestration_subcommands,
    reset_panes,
    wait_for_tuis,
)
from .queries import register_query_subcommands

__all__ = [
    "CliContext",
    "build_destination_payload",
    "check_reactions",
    "deliver_briefs",
    "deploy_electorate_if_needed",
    "execute_turn_deal",
    "init_session",
    "prepare_turn_deal_plan",
    "refresh_session_pane_meta",
    "register_action_subcommands",
    "register_gm_subcommands",
    "register_military_subcommands",
    "register_orchestration_subcommands",
    "register_query_subcommands",
    "reset_panes",
    "resolve_actor",
    "resolve_base_url",
    "resolve_checkpoint_path",
    "resolve_default_actor",
    "resolve_viewer",
    "run_debater_turn_setup",
    "wait_for_tuis",
]
