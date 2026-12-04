#!/usr/bin/env python3
"""
Unified Here I Stand multi-agent CLI (`./his`).

Single agent-facing interface for both Power AIs and the Game Master, backed
by modular command handlers under `his_cli/commands/`:
  - Queries:       sitrep [--turn-start], forces, hand, status, log, space/spaces,
                   refo, interceptors, path, reach, spring-targets, card,
                   discards, table [leaders], debaters, pool, piece, dialogs,
                   meta, screenshot, vp-audit, winter-check, audit-cards
  - Military:      march, transport, sail, deploy, build, intercept, avoid,
                   retreat, battle, assault, piracy, adjust, foreign-war/fw
  - Actions:       play, draw, retrieve, capture-key, flip, leader, diplo-mark,
                   activate-minor, track, sort-stacks/tidy/sort, debate,
                   debater, jesuit, chateau, pregnancy, command, move, spawn,
                   delete, prop, roll, chat, button
  - GM tools:      deal, deal-turn, transfer-random, purge-diplomacy, deck,
                   winter-cleanup, new-world [--launch|--riches], turn,
                   turn-advance, undo, save, load
  - Orchestration: session, init, tag, bootstrap, send, diplomacy, poll, parallel,
                   react, respond, watch, next, flush-gm, memory, strategy, reset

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
    GM_ONLY_COMMANDS,
    MAJOR_POWERS,
    detect_caller_role,
    enforce_role_guardrails,
    load_session_optional,
    parse_dice_results,
)

__all__ = ["build_destination_payload", "build_parser", "main", "parse_dice_results"]

POWER_AI_HIDDEN_HELP_COMMANDS = GM_ONLY_COMMANDS | {
    "move",
    "command",
    "spawn",
    "delete",
    "prop",
    "roll",
    "button",
    "capture-key",
}


def build_parser(
    *,
    caller_role: Optional[str] = None,
    show_all_commands: bool = False,
) -> argparse.ArgumentParser:
    """Build the unified `./his` CLI parser across all command modules (role-scoped `--help`)."""
    is_power_ai = bool(caller_role and caller_role in MAJOR_POWERS and not show_all_commands)

    def make_common_parser(suppress_defaults: bool) -> argparse.ArgumentParser:
        cp = argparse.ArgumentParser(add_help=False)
        d_none = argparse.SUPPRESS if suppress_defaults else None
        d_false = argparse.SUPPRESS if suppress_defaults else False
        cp.add_argument(
            "--url",
            default=d_none,
            help=argparse.SUPPRESS if is_power_ai else "VASSAL bridge URL (default: from .his-session.json or 127.0.0.1:18421)",
        )
        cp.add_argument(
            "--viewer",
            default=d_none,
            help=argparse.SUPPRESS if is_power_ai else "Visibility viewer (auto-detected via HIS_ROLE / TMUX_PANE; default: gm)",
        )
        cp.add_argument(
            "--config",
            default=d_none,
            help=argparse.SUPPRESS if is_power_ai else "Path to .his-session.json",
        )
        cp.add_argument("--json", action="store_true", default=d_false, help="Output raw JSON")
        cp.add_argument(
            "--all-commands",
            action="store_true",
            default=d_false,
            help="Show all commands (including GM/raw primitives) in `--help`" if is_power_ai else argparse.SUPPRESS,
        )
        return cp

    common = make_common_parser(suppress_defaults=False)
    common_sub = make_common_parser(suppress_defaults=True)

    desc = (
        f"Here I Stand CLI ({caller_role} view — pass `--all-commands --help` to see all commands)."
        if is_power_ai
        else "Unified Here I Stand multi-agent CLI (sole interface for Power AIs & GM)."
    )
    parser = argparse.ArgumentParser(
        prog="./his",
        description=desc,
        parents=[common],
    )
    sub_kwargs: dict[str, Any] = {"dest": "command", "required": True}
    if is_power_ai:
        sub_kwargs["metavar"] = "<command>"
    sub = parser.add_subparsers(**sub_kwargs)

    def add_sub(name: str, **kwargs: Any) -> argparse.ArgumentParser:
        if is_power_ai and name in POWER_AI_HIDDEN_HELP_COMMANDS:
            kwargs = {k: v for k, v in kwargs.items() if k != "help"}
        return sub.add_parser(name, parents=[common_sub], **kwargs)

    register_query_subcommands(add_sub)
    register_military_subcommands(add_sub)
    register_action_subcommands(add_sub)
    register_gm_subcommands(add_sub)
    register_orchestration_subcommands(add_sub)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Parse arguments, enforce role guardrails, and dispatch through `CliContext`."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    pre_cfg: Optional[str] = None
    for i, tok in enumerate(raw_argv):
        if tok == "--config" and i + 1 < len(raw_argv):
            pre_cfg = raw_argv[i + 1]
            break
        if tok.startswith("--config="):
            pre_cfg = tok.split("=", 1)[1]
            break
    show_all = "--all-commands" in raw_argv
    pre_session, pre_session_path = load_session_optional(pre_cfg)
    pre_role, pre_source = detect_caller_role(pre_session)

    parser = build_parser(caller_role=pre_role, show_all_commands=show_all)
    args = parser.parse_args(raw_argv)
    if args.config != pre_cfg:
        session, session_path = load_session_optional(args.config)
        caller_role, caller_source = detect_caller_role(session)
    else:
        session, session_path = pre_session, pre_session_path
        caller_role, caller_source = pre_role, pre_source
    base_url = resolve_base_url(args, session, DEFAULT_URL)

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
            strict_actor=False,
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
