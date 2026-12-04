"""Unified CLI command modules (`context`, `queries`, `military`, `actions`, `gm`, `orchestration`)."""

from __future__ import annotations

from .actions import advance_st_peters_cp, execute_play_card, plan_st_peters_cp_advance, register_action_subcommands
from .context import (
    CliContext,
    build_destination_payload,
    deploy_electorate_if_needed,
    emit_override_audit,
    emit_rule_warnings,
    extract_meta_slots,
    post_batch,
    resolve_actor,
    resolve_base_url,
    resolve_checkpoint_path,
    resolve_default_actor,
    resolve_override,
    resolve_palette_slot,
    resolve_viewer,
    run_debater_turn_setup,
)
from .gm import execute_turn_deal, prepare_turn_deal_plan, register_gm_subcommands
from .military import execute_intercept_or_avoid, register_military_subcommands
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
    "advance_st_peters_cp",
    "build_destination_payload",
    "check_reactions",
    "deliver_briefs",
    "deploy_electorate_if_needed",
    "emit_override_audit",
    "emit_rule_warnings",
    "extract_meta_slots",
    "execute_intercept_or_avoid",
    "execute_play_card",
    "execute_turn_deal",
    "init_session",
    "plan_st_peters_cp_advance",
    "post_batch",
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
    "resolve_override",
    "resolve_palette_slot",
    "resolve_viewer",
    "run_debater_turn_setup",
    "wait_for_tuis",
]
