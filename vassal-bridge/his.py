#!/usr/bin/env python3
"""
Unified Here I Stand multi-agent CLI (`./his`).

Single agent-facing interface for both Power AIs and the Game Master, backed
by modular command handlers under `his_cli/commands/`:
  - Queries:       sitrep [--turn-start], forces, hand, status, log, space/spaces,
                   refo, interceptors, path, reach, spring-targets, card,
                   discards, table [leaders], debaters, pool, piece, dialogs,
                   meta, screenshot, vp-audit, winter-check, audit-cards
  - Military:      march, sail, deploy, build, intercept, avoid, retreat, battle,
                   assault, piracy, adjust/recruit
  - Actions:       play, draw, capture-key, flip, diplo-mark, activate-minor,
                   track, sort-stacks/tidy/sort, debate, debater, chateau,
                   pregnancy, command, move, spawn, delete, prop, roll, chat,
                   button
  - GM tools:      deal, deal-turn, transfer-random, purge-diplomacy, deck,
                   winter-cleanup, new-world [--launch|--riches], turn,
                   turn-advance, undo, save, load
  - Orchestration: session, init, tag, bootstrap, send, diplomacy, poll, react,
                   watch, next, flush-gm, memory, strategy, reset

Auto-detects caller identity from `HIS_ROLE` or `$TMUX_PANE` + `.his-session.json`,
enforces fog-of-war & GM-only guardrails, and namespaces log cursors per role.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any, List, Optional

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from his_cli.commands import (  # noqa: E402
    CliContext,
    build_destination_payload,
    register_action_subcommands,
    register_gm_subcommands,
    register_military_subcommands,
    register_orchestration_subcommands,
    register_query_subcommands,
    resolve_base_url,
    resolve_default_actor,
    resolve_viewer,
)
from his_cli.infra import (  # noqa: E402
    DEFAULT_URL,
    detect_caller_role,
    enforce_role_guardrails,
    load_session_optional,
    parse_dice_results,
)

__all__ = ["build_destination_payload", "build_parser", "main", "parse_dice_results"]


def build_parser() -> argparse.ArgumentParser:
    """Build the unified `./his` CLI parser across all command modules."""
    def make_common_parser(suppress_defaults: bool) -> argparse.ArgumentParser:
        cp = argparse.ArgumentParser(add_help=False)
        d_none = argparse.SUPPRESS if suppress_defaults else None
        d_false = argparse.SUPPRESS if suppress_defaults else False
        cp.add_argument(
            "--url",
            default=d_none,
            help="VASSAL bridge URL (default: from .his-session.json or 127.0.0.1:18421)",
        )
        cp.add_argument(
            "--viewer",
            default=d_none,
            help="Visibility viewer (auto-detected via HIS_ROLE / TMUX_PANE; default: gm)",
        )
        cp.add_argument("--config", default=d_none, help="Path to .his-session.json")
        cp.add_argument("--json", action="store_true", default=d_false, help="Output raw JSON")
        return cp

    common = make_common_parser(suppress_defaults=False)
    common_sub = make_common_parser(suppress_defaults=True)

    parser = argparse.ArgumentParser(
        prog="./his",
        description="Unified Here I Stand multi-agent CLI (sole interface for Power AIs & GM).",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_sub(name: str, **kwargs: Any) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[common_sub], **kwargs)

    register_query_subcommands(add_sub)
    register_military_subcommands(add_sub)
    register_action_subcommands(add_sub)
    register_gm_subcommands(add_sub)
    register_orchestration_subcommands(add_sub)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Parse arguments, enforce role guardrails, and dispatch through `CliContext`."""
    parser = build_parser()
    args = parser.parse_args(argv)
    session, session_path = load_session_optional(args.config)
    base_url = resolve_base_url(args, session, DEFAULT_URL)
    caller_role, caller_source = detect_caller_role(session)

    try:
        explicit_viewer = getattr(args, "viewer", None)
        explicit_actor = getattr(args, "actor", None)
        explicit_sender = getattr(args, "sender", None)
        enforce_role_guardrails(
            args.command,
            caller_role,
            viewer=explicit_viewer,
            sender=explicit_sender,
            actor=explicit_actor,
            strict_actor=(args.command in {"play", "chat"}),
        )
        viewer = resolve_viewer(args, caller_role)
        ctx = CliContext(
            base_url=base_url,
            viewer=viewer,
            caller_role=caller_role,
            actor=resolve_default_actor(caller_role, viewer),
            session=session,
            session_path=session_path,
            as_json=bool(args.json),
            config_path=args.config,
            caller_source=caller_source,
        )
        return int(args.func(args, ctx))
    except PermissionError as exc:
        print(f"FORBIDDEN: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
