#!/usr/bin/env python3
"""
Multi-agent orchestration commands for the unified `./his` CLI:
  session, init, tag, bootstrap, flush-gm, send, diplomacy, poll, react, watch,
  next, memory, strategy, reset.

All shared runtime state, barrier logic, and tmux delivery helpers live in `bridge_common.py`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from bridge_common import (
    ALL_POWERS,
    DEFAULT_MEMORY_DIR,
    DEFAULT_URL,
    SHELL_COMMANDS,
    atomic_write_json,
    auto_checkpoint_save,
    deliver_tmux,
    detect_caller_role,
    diplomacy_remaining_seconds,
    effective_memory_dir,
    enforce_role_guardrails,
    find_live_barrier_by_kind,
    flush_all_pane_queues,
    format_barrier_summary,
    format_duration,
    get_pane_command,
    get_pane_id,
    get_pane_option,
    gm_queue_has_items,
    gm_queue_path_for,
    http_request_status,
    infer_harness_name,
    is_tui_ready,
    load_runtime,
    load_session,
    norm_key,
    normalize_panes,
    normalize_role,
    open_barrier,
    parse_pane_spec,
    peek_gm_queue,
    prune_expired_barriers,
    record_barrier_reply,
    redact_barrier_for_json,
    repo_root,
    reset_impulse_ledger,
    resolve_session_path,
    runtime_lock,
    runtime_path_for,
    sanitize_single_line,
    save_runtime_atomic,
    set_active_power,
    split_csv_args,
    transition_runtime_phase,
    verify_tmux_pane,
    _is_barrier_expired,
)


STRATEGY_GUIDES: Dict[str, str] = {
    "Ottoman": "player-aids/strategy/ottoman.md",
    "Hapsburgs": "player-aids/strategy/hapsburg.md",
    "England": "player-aids/strategy/england.md",
    "France": "player-aids/strategy/france.md",
    "Papacy": "player-aids/strategy/papacy.md",
    "Protestant": "player-aids/strategy/protestant.md",
}
ROLE_COLORS: Dict[str, Tuple[str, str]] = {
    "GM": ("colour255", "colour37"),          # teal
    "Ottoman": ("colour255", "colour28"),     # Ottoman green
    "Hapsburgs": ("colour16", "colour220"),   # Hapsburg gold
    "England": ("colour255", "colour160"),    # Tudor crimson
    "France": ("colour255", "colour27"),      # French royal blue
    "Papacy": ("colour255", "colour91"),      # Papal purple
    "Protestant": ("colour16", "colour208"),  # Protestant orange
}
PANE_BORDER_FORMAT = (
    " #{?@his_label,#[bold fg=#{@his_fg} bg=#{@his_bg}] #{@his_label} #[default],#{pane_title}}"
    " #[dim](#{pane_index})#[default] "
)

TURN_MEMORY_GUIDE = "vassal-bridge/guides/turn-memory.md"
STRATEGY_GUIDE = "vassal-bridge/guides/strategy.md"
DEFAULT_DIPLOMACY_MINUTES = 5.0
DEFAULT_POLL_TIMEOUT_SEC = 600.0
ENTER_DELAY_HELP = "Seconds between literal text input and Enter in tmux (default: auto per harness — codex 0.80s, claude 0.20s, agy 0.15s)."

REACT_TRIGGERS: Tuple[str, ...] = (
    "move",
    "charles_transfer",
    "piracy",
    "naval_move",
    "naval_transport",
    "naval_intercept",
    "naval_avoid",
    "naval_combat",
    "naval_combat_post",
    "assault",
    "assault_post",
    "field_battle_step1",
    "field_battle_combat",
    "field_battle_post",
    "event",
    "papal_bull_cranmer",
    "debate_german",
    "halleys_comet",
)

# Routine non-combat triggers eligible for `[PASS IMPULSE]` opt-out
IMPULSE_OPT_OUT_TRIGGERS = {
    "move",
    "charles_transfer",
    "piracy",
    "naval_move",
    "naval_transport",
}


def resolve_sender_role(explicit_sender: Optional[str], session: dict, *, allow_gm: bool = True) -> Optional[str]:
    caller_role, _ = detect_caller_role(session)
    if explicit_sender:
        s = normalize_role(explicit_sender)
        if not s:
            return None
        if not allow_gm and s == "GM":
            return None
        return s
    if caller_role and (allow_gm or caller_role != "GM"):
        return caller_role
    return None


def manage_barrier(
    action: str,
    path: str,
    kind: str,
    enter_delay: Optional[float],
    dry_run: bool,
) -> int:
    deliver_payload: Optional[Tuple[str, str, str]] = None
    with runtime_lock(path):
        session = load_session(path)
        panes = normalize_panes(session)
        runtime = load_runtime(path, session)
        found = find_live_barrier_by_kind(runtime, kind)
        if not found:
            if prune_expired_barriers(runtime, kind=kind) and not dry_run:
                save_runtime_atomic(path, runtime)
            print("No active poll." if kind == "poll" else "No active reaction window.")
            return 0

        owner, barrier = found
        label = barrier.get("label") or "(unlabeled)"
        if action == "status":
            if barrier.get("maskSecretPasses"):
                print(f"Active react: {label} (owner={owner}, trigger={barrier.get('trigger')})")
                print(f"  Board targets: {', '.join(barrier.get('explicitTargets') or []) or '(none)'}")
            else:
                print(f"Active poll: {label}")
                print(f"  Order:   {', '.join(barrier.get('order') or [])}")
                print(f"  Pending: {', '.join(barrier.get('pending') or []) or '(none)'}")
                replies = barrier.get("replies") or {}
                if replies:
                    print("  Replies:")
                    for r, txt in replies.items():
                        print(f"    {r}: {txt}")
            rem = float(barrier.get("expiresAt") or 0) - time.time()
            if rem > 0:
                print(f"  Expires:       in {format_duration(rem)}")
            return 0

        if action == "cancel":
            runtime["barriers"].pop(owner, None)
            if not dry_run:
                save_runtime_atomic(path, runtime)
            noun = "poll" if kind == "poll" else "reaction window"
            print(f"Cancelled active {noun} ({label}).")
            return 0

        # flush
        runtime["barriers"].pop(owner, None)
        if not dry_run:
            save_runtime_atomic(path, runtime)
        prefix = "REACT FLUSHED" if kind == "react" else "POLL FLUSHED"
        summary = format_barrier_summary(barrier, prefix=prefix)
        if owner in panes:
            deliver_payload = (owner, panes[owner], summary)
        else:
            print(summary)
            return 0

    if deliver_payload:
        errs = deliver_tmux(
            [deliver_payload],
            enter_delay_sec=enter_delay,
            dry_run=dry_run,
            session_path=path,
        )
        if errs:
            for e in errs:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1
    return 0


def detect_human_power(url: str) -> Optional[str]:
    try:
        code, data = http_request_status("GET", url, "/api/health", timeout=3.0)
        if code != 200:
            return None
        seated = data.get("seatedSide")
        return normalize_role(seated) or seated
    except Exception:
        return None


def collect_pane_ids(panes: Dict[str, str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for role, target in panes.items():
        pid = get_pane_id(target)
        if pid:
            out[role] = pid
    return out


def tag_tmux_panes(panes: Dict[str, str]) -> List[str]:
    errors: List[str] = []
    windows: List[str] = []
    for role, target in panes.items():
        info = subprocess.run(
            ["tmux", "display-message", "-p", "-t", target, "#{session_name}:#{window_index}\t#{pane_current_command}"],
            capture_output=True,
            text=True,
        )
        if info.returncode != 0:
            errors.append(f"Could not inspect {role} ({target}): {info.stderr.strip()}")
            continue
        parts = info.stdout.rstrip("\r\n").split("\t", 1)
        window_id = parts[0].strip() if parts else ""
        pane_cmd = parts[1].strip() if len(parts) > 1 else ""
        harness = infer_harness_name(pane_cmd)
        label = f"{role} ({harness})" if harness else role
        fg, bg = ROLE_COLORS.get(role, ("colour255", "colour240"))

        cmds = [
            ["tmux", "set-option", "-p", "-t", target, "@his_label", label],
            ["tmux", "set-option", "-p", "-t", target, "@his_fg", fg],
            ["tmux", "set-option", "-p", "-t", target, "@his_bg", bg],
            ["tmux", "select-pane", "-t", target, "-T", label],
        ]
        for c in cmds:
            proc = subprocess.run(c, capture_output=True, text=True)
            if proc.returncode != 0:
                errors.append(f"Failed tagging {role} ({target}): {proc.stderr.strip()}")
                break

        if window_id and window_id not in windows:
            windows.append(window_id)

    for win in windows:
        for opt, val in (
            ("pane-border-status", "top"),
            ("pane-border-format", PANE_BORDER_FORMAT),
        ):
            proc = subprocess.run(
                ["tmux", "set-window-option", "-t", win, opt, val],
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                errors.append(f"Failed setting {opt} on window {win}: {proc.stderr.strip()}")

    return errors


def detect_panes_harnesses(panes: Dict[str, str], existing: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    harnesses: Dict[str, str] = {}
    if isinstance(existing, dict):
        for k, v in existing.items():
            r = normalize_role(str(k))
            if r and isinstance(v, str) and v.strip().lower() in ("claude", "codex", "agy"):
                harnesses[r] = v.strip().lower()
    for role, target in panes.items():
        if role == "GM":
            continue
        detected = infer_harness_name(get_pane_command(target))
        if detected:
            harnesses[role] = detected
    return harnesses


def resolve_saved_harness(
    role: str,
    target: str,
    session: dict,
    override: Optional[str] = None,
) -> Optional[str]:
    if override:
        ov = override.strip().lower()
        if ov in ("claude", "codex", "agy"):
            return ov
    raw_map = session.get("harnesses")
    if isinstance(raw_map, dict):
        for k, v in raw_map.items():
            if normalize_role(str(k)) == role and isinstance(v, str):
                cand = v.strip().lower()
                if cand in ("claude", "codex", "agy"):
                    return cand
    label = get_pane_option(target, "@his_label")
    m = re.search(r"\((claude|codex|agy)\)\s*$", label, re.IGNORECASE)
    if m:
        return m.group(1).lower()
    return None


def _relaunch_cmd_for_harness(harness: str, role: str, root_dir: str, args: argparse.Namespace) -> Optional[str]:
    quoted_root = shlex.quote(root_dir)
    role_env = f"HIS_ROLE={shlex.quote(role)}"
    if harness == "codex":
        return f"cd {quoted_root} && {role_env} {args.codex_cmd}"
    if harness == "agy":
        return f"cd {quoted_root} && {role_env} {args.agy_cmd}"
    if harness == "claude":
        return f"cd {quoted_root} && {role_env} {args.claude_cmd}"
    return None


def _exit_codex_pane_safely(target: str) -> None:
    if get_pane_command(target).lower() in SHELL_COMMANDS:
        return
    subprocess.run(["tmux", "send-keys", "-t", target, "C-u"], capture_output=True, text=True)
    time.sleep(0.15)
    if get_pane_command(target).lower() in SHELL_COMMANDS:
        return
    subprocess.run(["tmux", "send-keys", "-t", target, "C-c"], capture_output=True, text=True)
    time.sleep(0.40)
    if get_pane_command(target).lower() in SHELL_COMMANDS:
        return
    subprocess.run(["tmux", "send-keys", "-t", target, "C-c"], capture_output=True, text=True)
    time.sleep(0.50)


def expand_recipients(
    to_args: List[str],
    panes: Dict[str, str],
    from_role: str,
    human_power: Optional[str],
    include_human_in_all: bool = True,
) -> Tuple[List[str], Optional[str]]:
    raw_targets = split_csv_args(to_args)
    if not raw_targets:
        return [], "Provide at least one recipient via --to."

    recipient_roles: List[str] = []
    for token in raw_targets:
        if token.lower() in ("all", "everyone", "powers"):
            for r in panes:
                if r != "GM" and r != from_role and r not in recipient_roles:
                    recipient_roles.append(r)
            if (
                include_human_in_all
                and from_role != "GM"
                and human_power
                and human_power != from_role
                and human_power not in panes
                and human_power not in recipient_roles
            ):
                recipient_roles.append(human_power)
        else:
            role = normalize_role(token)
            if not role:
                return (
                    [],
                    f"Unknown --to role '{token}'. "
                    "Valid roles: GM, Ottoman, Hapsburgs, England, France, Papacy, Protestant, all.",
                )
            if role == from_role:
                return [], f"Cannot send a message to yourself ({from_role})."
            if role not in recipient_roles:
                recipient_roles.append(role)

    if not recipient_roles:
        return [], "No valid recipients resolved."
    return recipient_roles, None


def _build_power_brief(
    role: str,
    *,
    turn: Optional[int],
    human_clause: str,
    mem_dir: str,
    with_strategy: bool,
    extra_note: str = "",
) -> str:
    guide = STRATEGY_GUIDES.get(role, "player-aids/strategy/")
    extra = f" {sanitize_single_line(extra_note)}" if extra_note else ""
    is_turn1 = turn is None or turn <= 1

    if is_turn1:
        read_part = (
            f"Read AGENTS.md, player-aids/README.md, and player-aids/strategy/ (starting with {guide}, "
            f"plus rivals' guides), then run `./his sitrep` (and `./his --help` for all commands; "
            f"interact ONLY via `./his`, never raw curl). Consult rules/ on demand."
        )
    else:
        prev_turn = turn - 1
        mem_prefix = (
            f"Read {mem_dir}/{role}/strategy.md, {mem_dir}/{role}/turn-{prev_turn}.md, and player-aids/README.md "
            f"(consult older {mem_dir}/{role}/turn-*.md, rules/, and player-aids/strategy/ only on demand), "
            if mem_dir
            else "Read player-aids/README.md (consult rules/ on demand), "
        )
        read_part = f"{mem_prefix}then run `./his sitrep` (interact ONLY via `./his`, never raw curl)."

    turn_label = f"Turn {turn}" if turn is not None else "Fresh context"
    if with_strategy and turn is not None:
        strat_path = f"{mem_dir}/{role}/strategy.md" if mem_dir else f"{DEFAULT_MEMORY_DIR}/{role}/strategy.md"
        tail = (
            f"Carefully write/update {strat_path} for Turn {turn} (free-form — see {STRATEGY_GUIDE}), "
            f"then reply via `./his send --to GM \"[STRATEGY UPDATED] {role} ready\"` and wait for your cue."
        )
    else:
        tail = f"Reply via `./his send --to GM \"[READY] {role} ready\"` and wait for your cue."

    return f"{turn_label} brief: You play {role} ({human_clause}). {read_part}{extra} {tail}"


def _evaluate_watch_exclusions(runtime: dict, actor: str) -> Dict[str, List[str]]:
    """
    Build `excludeCardsBySide` for `/api/reactions/eligible` from private `watchRules`.
    Never leaks rules or card names to the caller.
    """
    watch_rules = runtime.get("watchRules") or {}
    if not isinstance(watch_rules, dict):
        return {}
    actor_norm = normalize_role(actor) or actor
    out: Dict[str, List[str]] = {}
    for side, rules in watch_rules.items():
        if not isinstance(rules, dict):
            continue
        muted: List[str] = []
        for card_key, cfg in rules.items():
            if not isinstance(cfg, dict):
                continue
            if cfg.get("off"):
                muted.append(str(card_key))
                continue
            allowed = cfg.get("actors")
            if isinstance(allowed, list) and allowed:
                norm_allowed = {normalize_role(str(a)) or str(a) for a in allowed}
                if actor_norm not in norm_allowed:
                    muted.append(str(card_key))
        if muted:
            out[side] = muted
    return out


# ==================== Subcommand Handlers ====================

def cmd_init(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config, for_write=True)
    url = (args.url or DEFAULT_URL).rstrip("/")

    panes: Dict[str, str] = {}
    for spec in args.pane:
        role, target = parse_pane_spec(spec)
        panes[role] = target

    if not panes:
        print("ERROR: Provide at least one --pane ROLE=TARGET.", file=sys.stderr)
        return 2

    if not args.no_verify:
        missing = []
        for role, target in panes.items():
            err = verify_tmux_pane(role, target)
            if err:
                missing.append(err)
        if missing:
            print("ERROR: Some tmux panes could not be verified (pass --no-verify to skip):", file=sys.stderr)
            for m in missing:
                print(f"  - {m}", file=sys.stderr)
            return 1

    human_power: Optional[str] = None
    if args.human:
        human_power = normalize_role(args.human) or args.human
    else:
        human_power = detect_human_power(url)
        if not human_power:
            unassigned = [p for p in ALL_POWERS if p not in panes]
            if len(unassigned) == 1:
                human_power = unassigned[0]

    saves_dir = args.saves_dir or "saves"
    memory_dir = (args.memory_dir or DEFAULT_MEMORY_DIR).strip().rstrip("/")
    session: dict = {
        "url": url,
        "humanPower": human_power,
        "savesDir": saves_dir,
        "memoryDir": memory_dir,
        "panes": panes,
        "paneIds": {} if args.no_verify else collect_pane_ids(panes),
        "harnesses": {} if args.no_verify else detect_panes_harnesses(panes),
    }
    if args.human_name:
        session["humanName"] = args.human_name.strip()

    atomic_write_json(path, session, prefix=".his-session.")
    with runtime_lock(path):
        save_runtime_atomic(
            path,
            {
                "diplomacyOpen": False,
                "diplomacyDone": [],
                "diplomacyWarned60": False,
                "consecutivePasses": 0,
                "phase": "action",
                "impulsePassers": [],
                "watchRules": {},
                "barriers": {},
            },
        )

    base_dir = os.path.dirname(path)
    os.makedirs(os.path.join(base_dir, saves_dir), exist_ok=True)
    if memory_dir:
        mem_abs = memory_dir if os.path.isabs(memory_dir) else os.path.join(base_dir, memory_dir)
        os.makedirs(mem_abs, exist_ok=True)
    if not args.no_tag and not args.no_verify:
        tag_errors = tag_tmux_panes(panes)
        for err in tag_errors:
            print(f"WARN: {err}", file=sys.stderr)
    print(f"Wrote session manifest to {path}")
    print(json.dumps(session, indent=2))
    return 0


def cmd_tag(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    panes = normalize_panes(session)
    if not panes:
        print(f"ERROR: No panes registered in {path}.", file=sys.stderr)
        return 2
    errors = tag_tmux_panes(panes)
    updated_harnesses = detect_panes_harnesses(panes, session.get("harnesses"))
    updated_pane_ids = collect_pane_ids(panes)
    changed = False
    if updated_harnesses != (session.get("harnesses") or {}):
        session["harnesses"] = updated_harnesses
        changed = True
    if updated_pane_ids and updated_pane_ids != (session.get("paneIds") or {}):
        session["paneIds"] = updated_pane_ids
        changed = True
    if changed:
        atomic_write_json(path, session, prefix=".his-session.")
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Applied color-coded tmux pane banners for {len(panes)} role(s): {', '.join(panes.keys())}")
    return 0


def cmd_session_status(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    runtime = load_runtime(path, session)
    caller_role, caller_src = detect_caller_role(session)

    if args.json:
        safe_barriers = {
            owner: redact_barrier_for_json(b)
            for owner, b in (runtime.get("barriers") or {}).items()
            if not _is_barrier_expired(b, time.time())
        }
        payload = {
            "url": session.get("url", DEFAULT_URL),
            "humanPower": session.get("humanPower"),
            "detectedRole": caller_role,
            "detectedRoleSource": caller_src,
            "savesDir": session.get("savesDir", "saves"),
            "memoryDir": effective_memory_dir(session, runtime),
            "panes": session.get("panes") or {},
            "harnesses": session.get("harnesses") or {},
            "phase": runtime.get("phase", "action"),
            "activePower": runtime.get("activePower"),
            "activeSince": runtime.get("activeSince"),
            "impulse": runtime.get("impulse") or {},
            "diplomacyOpen": bool(runtime.get("diplomacyOpen", False)),
            "diplomacyDone": list(runtime.get("diplomacyDone") or []),
            "consecutivePasses": int(runtime.get("consecutivePasses", 0) or 0),
            "barriers": safe_barriers,
        }
        if session.get("humanName"):
            payload["humanName"] = session["humanName"]
        if runtime.get("diplomacyDeadline") is not None:
            payload["diplomacyDeadline"] = runtime["diplomacyDeadline"]
        if runtime.get("diplomacyDurationSec") is not None:
            payload["diplomacyDurationSec"] = runtime["diplomacyDurationSec"]
        print(json.dumps(payload, indent=2))
        return 0

    print(f"Session file:   {path}")
    print(f"Runtime file:   {runtime_path_for(path)}")
    print(f"Bridge URL:     {session.get('url', DEFAULT_URL)}")
    print(f"Human power:    {session.get('humanPower') or 'unknown'}")
    if caller_role:
        print(f"Caller role:    {caller_role} (via {caller_src})")
    if session.get("humanName"):
        print(f"Human nickname: {session['humanName']}")
    print(f"Phase:          {runtime.get('phase', 'action')} | Consecutive passes: {runtime.get('consecutivePasses', 0)}")
    if runtime.get("activePower"):
        el_s = ""
        if runtime.get("activeSince"):
            el_s = f" ({format_duration(time.time() - float(runtime['activeSince']))} elapsed)"
        print(f"Active power:   {runtime['activePower']}{el_s}")
    imp = runtime.get("impulse") or {}
    if imp.get("card") or imp.get("cpSpent"):
        bud = imp.get("cpBudget")
        print(f"Impulse ledger: {imp.get('power') or '?'} | card={imp.get('card') or '?'} | CP={imp.get('cpSpent', 0)}/{bud if bud is not None else '?'}")
    diplo_open = bool(runtime.get("diplomacyOpen", False))
    rem = diplomacy_remaining_seconds(runtime) if diplo_open else None
    if diplo_open and rem is not None:
        if rem <= 0:
            print("Diplomacy open: False (timer EXPIRED — run `./his diplomacy close`)")
        else:
            ddone = runtime.get("diplomacyDone") or []
            done_s = f" | done={','.join(ddone)}" if ddone else ""
            print(f"Diplomacy open: True ({format_duration(rem)} remaining{done_s})")
    else:
        print(f"Diplomacy open: {diplo_open}")
    print(f"Saves dir:      {session.get('savesDir', 'saves')}")
    mem_dir = effective_memory_dir(session, runtime)
    if mem_dir:
        print(f"Memory dir:     {mem_dir}")

    poll_found = find_live_barrier_by_kind(runtime, "poll")
    if poll_found:
        _, poll = poll_found
        pending = poll.get("pending") or []
        replies = poll.get("replies") or {}
        label = poll.get("label") or "(unlabeled)"
        print(f"Active poll:    {label} | received={list(replies.keys())} | pending={pending}")

    react_found = find_live_barrier_by_kind(runtime, "react")
    if react_found:
        owner, react = react_found
        label = react.get("label") or "(unlabeled)"
        board_targets = ", ".join(react.get("explicitTargets") or []) or "none"
        rem_r = float(react.get("expiresAt") or 0) - time.time()
        exp_str = f" | expires in {format_duration(rem_r)}" if rem_r > 0 else ""
        print(f"Active react:   {label} (owner={owner}) | board_targets={board_targets}{exp_str}")

    qitems = peek_gm_queue(gm_queue_path_for(path))
    if qitems:
        print(f"GM inbox queue: {len(qitems)} deferred message(s)")
    print("Panes:")
    harnesses = session.get("harnesses") or {}
    for role, target in (session.get("panes") or {}).items():
        h_s = f" [{harnesses[role]}]" if role in harnesses else ""
        print(f"  {role:<12} -> {target}{h_s}")
    return 0


def _parse_harness_spec(spec: str, powers: List[str]) -> Dict[str, str]:
    raw = spec.strip()
    if "=" not in raw:
        h = raw.lower()
        if h not in ("claude", "codex", "agy"):
            raise ValueError(f"Unknown harness '{raw}'. Choose claude, codex, or agy (or Power=harness,...).")
        return {p: h for p in powers}
    mapping: Dict[str, str] = {}
    default_h: Optional[str] = None
    for part in split_csv_args([raw]):
        if "=" in part:
            rk, rv = part.split("=", 1)
            h = rv.strip().lower()
            if h not in ("claude", "codex", "agy"):
                raise ValueError(f"Unknown harness '{rv}' in '{part}'.")
            if rk.strip().lower() in ("default", "*", "all"):
                default_h = h
            else:
                role = normalize_role(rk)
                if not role or role == "GM":
                    raise ValueError(f"Unknown power '{rk}' in '{part}'.")
                mapping[role] = h
        else:
            h = part.lower()
            if h not in ("claude", "codex", "agy"):
                raise ValueError(f"Unknown harness '{part}'.")
            default_h = h
    for p in powers:
        if p not in mapping:
            if default_h:
                mapping[p] = default_h
            else:
                raise ValueError(f"No harness specified for {p} (provide all powers or include default=<harness>).")
    return mapping


def cmd_bootstrap(args: argparse.Namespace) -> int:
    """
    One-command Turn 1 bootstrap:
      1. Detect human power from `/api/health` (or `--human`).
      2. Split `--window` into 5 tiled panes in repo root.
      3. Launch chosen harness(es) with `HIS_ROLE=<Power>` exported.
      4. Wait for TUI readiness, write `.his-session.json`, tag panes, and optionally brief AIs.
    """
    url = (args.url or DEFAULT_URL).rstrip("/")
    human_power = normalize_role(args.human) if args.human else detect_human_power(url)
    ai_powers = [p for p in ALL_POWERS if p != human_power]
    if len(ai_powers) != 5:
        print(
            f"ERROR: Expected 5 AI powers (human={human_power or 'none'}). "
            "Pass --human <Power> or seat the human in VASSAL first.",
            file=sys.stderr,
        )
        return 2

    try:
        harness_map = _parse_harness_spec(args.harness, ai_powers)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    gm_pane = args.gm_pane
    if not gm_pane and not args.dry_run:
        proc = subprocess.run(
            ["tmux", "display-message", "-p", "#{session_name}:#{window_index}.#{pane_index}"],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            gm_pane = proc.stdout.strip()
    if not gm_pane:
        gm_pane = "<current-gm-pane>"

    root_dir = repo_root()
    if args.dry_run:
        print(f"[DRY-RUN] Bootstrap window={args.window} | human={human_power} | GM={gm_pane}")
        for idx, p in enumerate(ai_powers, start=1):
            cmd_s = _relaunch_cmd_for_harness(harness_map[p], p, root_dir, args)
            print(f"  Pane {idx} -> {p:<11} ({harness_map[p]}): {cmd_s}")
        print(f"[DRY-RUN] Would run `./his init`, `./his tag`, and brief={not args.no_brief} (with_strategy={args.with_strategy}).")
        return 0

    # Ensure window has exactly 5 panes (split existing panes up to 5)
    lp = subprocess.run(
        ["tmux", "list-panes", "-t", args.window, "-F", "#{session_name}:#{window_index}.#{pane_index}"],
        capture_output=True,
        text=True,
    )
    if lp.returncode != 0:
        print(f"ERROR: Could not inspect tmux window '{args.window}': {lp.stderr.strip()}", file=sys.stderr)
        return 1
    existing_panes = [ln.strip() for ln in lp.stdout.splitlines() if ln.strip()]
    while len(existing_panes) < 5:
        sp = subprocess.run(["tmux", "split-window", "-t", args.window, "-c", root_dir], capture_output=True, text=True)
        if sp.returncode != 0:
            print(f"ERROR: tmux split-window failed: {sp.stderr.strip()}", file=sys.stderr)
            return 1
        subprocess.run(["tmux", "select-layout", "-t", args.window, "tiled"], capture_output=True, text=True)
        lp = subprocess.run(
            ["tmux", "list-panes", "-t", args.window, "-F", "#{session_name}:#{window_index}.#{pane_index}"],
            capture_output=True,
            text=True,
        )
        existing_panes = [ln.strip() for ln in lp.stdout.splitlines() if ln.strip()]

    subprocess.run(["tmux", "select-layout", "-t", args.window, "tiled"], capture_output=True, text=True)
    assigned_panes: Dict[str, str] = {"GM": gm_pane}
    launch_deliveries: List[Tuple[str, str, str]] = []
    for p, target in zip(ai_powers, existing_panes[:5]):
        assigned_panes[p] = target
        cmd_now = get_pane_command(target).lower()
        if cmd_now in SHELL_COMMANDS:
            launch_cmd = _relaunch_cmd_for_harness(harness_map[p], p, root_dir, args)
            if launch_cmd:
                launch_deliveries.append((p, target, launch_cmd))

    if launch_deliveries:
        errs = deliver_tmux(launch_deliveries, enter_delay_sec=0.15, dry_run=False)
        for e in errs:
            print(f"WARN: {e}", file=sys.stderr)

        boot_wait = max(12.0, float(args.boot_wait))
        deadline = time.time() + boot_wait
        pending = {p: (assigned_panes[p], harness_map[p]) for p, _, _ in launch_deliveries}
        while pending and time.time() < deadline:
            for p in list(pending.keys()):
                target, h = pending[p]
                if is_tui_ready(target, h):
                    del pending[p]
            if pending:
                time.sleep(0.6)
        if pending:
            print(f"WARN: Timed out waiting for TUI readiness on: {', '.join(pending.keys())}", file=sys.stderr)
        else:
            time.sleep(1.5)

    # Record session manifest + tag panes
    init_ns = argparse.Namespace(
        config=args.config,
        url=url,
        pane=[f"{r}={t}" for r, t in assigned_panes.items()],
        human=human_power,
        human_name=args.human_name,
        saves_dir=args.saves_dir,
        memory_dir=args.memory_dir,
        no_verify=False,
        no_tag=False,
    )
    rc = cmd_init(init_ns)
    if rc != 0:
        return rc

    if not args.no_brief:
        path = resolve_session_path(args.config)
        session = load_session(path)
        runtime = load_runtime(path, session)
        mem_dir = effective_memory_dir(session, runtime, args.memory_dir)
        human_clause = f"Human plays {human_power}" if human_power else "6-AI game — no human player"
        brief_deliveries = [
            (
                p,
                assigned_panes[p],
                "[GM] "
                + _build_power_brief(
                    p,
                    turn=1,
                    human_clause=human_clause,
                    mem_dir=mem_dir,
                    with_strategy=bool(args.with_strategy),
                    extra_note=args.note or "",
                ),
            )
            for p in ai_powers
        ]
        if args.poll_ready or args.with_strategy:
            with runtime_lock(path):
                fresh_rt = load_runtime(path, session)
                open_barrier(
                    fresh_rt,
                    kind="poll",
                    owner="GM",
                    label="Turn 1 strategy" if args.with_strategy else "Turn 1 ready",
                    order=ai_powers,
                    timeout_sec=DEFAULT_POLL_TIMEOUT_SEC,
                    mask_secret_passes=False,
                    interrupt_on_action=False,
                )
                save_runtime_atomic(path, fresh_rt)
        errs = deliver_tmux(brief_deliveries, enter_delay_sec=args.enter_delay, dry_run=False, session_path=path)
        for e in errs:
            print(f"WARN: {e}", file=sys.stderr)
        print(f"Bootstrapped and briefed 5 Power AIs: {', '.join(ai_powers)}.")
    print("Next: ensure `python3 vassal-bridge/chat_watcher.py` is running in the background.")
    return 0


def cmd_diplomacy(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    caller_role, _ = detect_caller_role(session)

    if args.state in ("open", "close"):
        enforce_role_guardrails("diplomacy", caller_role)
        if caller_role and caller_role != "GM":
            print(f"ERROR: Only GM can run `./his diplomacy {args.state}`.", file=sys.stderr)
            return 2
        with runtime_lock(path):
            session = load_session(path)
            runtime = load_runtime(path, session)
            is_open = args.state == "open"
            runtime["diplomacyOpen"] = is_open
            runtime["diplomacyDone"] = []
            runtime["diplomacyWarned60"] = False
            if is_open:
                runtime["phase"] = "diplomacy"
                set_active_power(runtime, None)
                if args.seconds is not None:
                    duration = max(0.0, float(args.seconds))
                else:
                    duration = max(0.0, float(args.minutes) * 60.0)
                if duration > 0:
                    deadline = time.time() + duration
                    runtime["diplomacyDeadline"] = deadline
                    runtime["diplomacyDurationSec"] = duration
                    close_clock = time.strftime("%H:%M:%S", time.localtime(deadline))
                    status = (
                        f"OPEN (hard cap: {format_duration(duration)}, closes at {close_clock}; "
                        "secret Power-to-Power messages allowed; chat_watcher auto-warns at 1:00 and auto-closes at 0:00)"
                    )
                else:
                    runtime.pop("diplomacyDeadline", None)
                    runtime.pop("diplomacyDurationSec", None)
                    status = "OPEN (untimed; secret Power-to-Power messages allowed)"
            else:
                runtime.pop("diplomacyDeadline", None)
                runtime.pop("diplomacyDurationSec", None)
                status = "CLOSED (public VASSAL chat only)"
            save_runtime_atomic(path, runtime)
        if not is_open and not getattr(args, "no_checkpoint", False):
            base_url = str(session.get("url") or DEFAULT_URL).rstrip("/")
            auto_checkpoint_save(base_url, "post-diplomacy", path)
        print(f"Diplomacy Negotiation Segment is now {status} [{runtime_path_for(path)}]")
        return 0

    # `done`: Power AI reports negotiations complete (early-exit check)
    from_role = resolve_sender_role(args.sender, session, allow_gm=False)
    if not from_role:
        print("ERROR: Provide --from <MajorPower> (or run inside a power pane with HIS_ROLE).", file=sys.stderr)
        return 2
    enforce_role_guardrails("diplomacy", caller_role, sender=from_role)

    notify_gm: Optional[Tuple[str, str]] = None
    with runtime_lock(path):
        session = load_session(path)
        runtime = load_runtime(path, session)
        panes = normalize_panes(session)
        if not runtime.get("diplomacyOpen"):
            print("Diplomacy Negotiation Segment is already closed.")
            return 0
        ai_powers = [p for p in ALL_POWERS if p in panes]
        done_list = list(runtime.get("diplomacyDone") or [])
        if from_role not in done_list:
            done_list.append(from_role)
        runtime["diplomacyDone"] = done_list
        remaining = [p for p in ai_powers if p not in done_list]
        save_runtime_atomic(path, runtime)

        if not remaining and "GM" in panes:
            rem_sec = diplomacy_remaining_seconds(runtime)
            rem_s = f" with {format_duration(rem_sec)} to spare" if (rem_sec is not None and rem_sec > 0) else ""
            notify_gm = (
                panes["GM"],
                f"[DIPLOMACY READY] All AI powers ({', '.join(ai_powers)}) finished negotiating{rem_s}. "
                "Run `./his diplomacy close` when the Human is done.",
            )

    if notify_gm:
        deliver_tmux([("GM", notify_gm[0], notify_gm[1])], session_path=path)
        print(f"Recorded {from_role} done — all AI powers finished; GM notified.")
    else:
        print(f"Recorded {from_role} diplomacy done (waiting on: {', '.join(remaining)}).")
    return 0


def cmd_poll(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    sub_tokens = [m.strip() for m in args.message if m.strip()]

    if not args.to and len(sub_tokens) == 1 and sub_tokens[0].lower() in ("status", "cancel", "flush"):
        return manage_barrier(sub_tokens[0].lower(), path, "poll", args.enter_delay, args.dry_run)

    if args.stdin or (args.message == ["-"]):
        message = sys.stdin.read()
    else:
        message = " ".join(args.message)
    message = sanitize_single_line(message)
    if not message:
        print("ERROR: Poll message cannot be empty (or use `./his poll status|cancel|flush`).", file=sys.stderr)
        return 2

    replaced_label: Optional[str] = None
    with runtime_lock(path):
        session = load_session(path)
        runtime = load_runtime(path, session)
        panes = normalize_panes(session)
        human_power = normalize_role(session.get("humanPower"))
        recipients, err = expand_recipients(
            args.to, panes, from_role="GM", human_power=human_power, include_human_in_all=False
        )
        if err:
            print(f"ERROR: {err}", file=sys.stderr)
            return 2

        deliveries: List[Tuple[str, str, str]] = []
        missing: List[str] = []
        for role in recipients:
            if role in panes:
                deliveries.append((role, panes[role], f"[GM] {message}"))
            else:
                missing.append(role)
        if missing:
            print(
                f"ERROR: No AI tmux pane registered for: {', '.join(missing)} "
                f"(note: omit the human power '{human_power or 'unknown'}' from `./his poll`).",
                file=sys.stderr,
            )
            return 2

        label = sanitize_single_line(args.label) if args.label else ""
        lbl_low = f"{label} {message}".lower()
        inferred_phase: Optional[str] = None
        if "winter" in lbl_low:
            inferred_phase = "winter"
        elif "new world" in lbl_low or "newworld" in lbl_low:
            inferred_phase = "newworld"
        elif "diet of worms" in lbl_low:
            inferred_phase = "diet_of_worms"
        elif "diplomacy" in lbl_low or "sue for peace" in lbl_low or "ransom" in lbl_low or "alliance" in lbl_low:
            inferred_phase = "diplomacy"
        elif "memory" in lbl_low:
            inferred_phase = "end_of_turn"
        transition_runtime_phase(
            runtime,
            inferred_phase,
            clear_passes=bool(inferred_phase),
            clear_impulse=bool(inferred_phase),
            clear_active=True,
        )
        barrier, old_barrier = open_barrier(
            runtime,
            kind="poll",
            owner="GM",
            label=label,
            order=recipients,
            timeout_sec=max(10.0, float(args.timeout)),
            mask_secret_passes=False,
            interrupt_on_action=bool(args.interrupt_on_action),
        )
        if old_barrier:
            replaced_label = str(old_barrier.get("label") or "unlabeled")
        if not args.dry_run:
            save_runtime_atomic(path, runtime)

    if replaced_label is not None:
        print(f"NOTE: Replaced previous active poll ({replaced_label}).")

    errors = deliver_tmux(deliveries, enter_delay_sec=args.enter_delay, dry_run=args.dry_run, session_path=path)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    lbl = f" '{barrier['label']}'" if barrier["label"] else ""
    mode = "interrupt-on-action" if barrier["interruptOnAction"] else "wait-all"
    print(f"Poll{lbl} opened ({mode}) for {', '.join(recipients)} — GM will wake once replies complete.")
    return 0


def _cue_turn_file_update(args: argparse.Namespace, *, mode: str) -> int:
    if args.turn < 1:
        print("ERROR: --turn must be >= 1.", file=sys.stderr)
        return 2
    path = resolve_session_path(args.config)
    with runtime_lock(path):
        session = load_session(path)
        runtime = load_runtime(path, session)
        panes = normalize_panes(session)
        human_power = normalize_role(session.get("humanPower"))
        mem_dir = effective_memory_dir(session, runtime, args.memory_dir)
        to_list = args.powers if args.powers else ["all"]
        recipients, err = expand_recipients(
            to_list, panes, from_role="GM", human_power=human_power, include_human_in_all=False
        )
        if err:
            print(f"ERROR: {err}", file=sys.stderr)
            return 2

        summary_part = f" ({sanitize_single_line(args.summary)})" if args.summary else ""
        deliveries: List[Tuple[str, str, str]] = []
        for role in recipients:
            if mode == "memory":
                mem_path = f"{mem_dir}/{role}/turn-{args.turn}.md"
                msg = (
                    f"End of Turn {args.turn}{summary_part}: write a new Turn {args.turn} memory at {mem_path} "
                    f"(do NOT overwrite earlier turn-*.md files; format freely — see {TURN_MEMORY_GUIDE}), "
                    "then reply via `./his send --to GM \"[MEMORY SAVED]\"`."
                )
            else:
                strat_path = f"{mem_dir}/{role}/strategy.md"
                if args.turn == 1:
                    review_clause = (
                        f"run `./his sitrep` and review player-aids/README.md & player-aids/strategy/ "
                        f"(your guide plus rivals'), then carefully write {strat_path}"
                    )
                else:
                    review_clause = (
                        f"run `./his sitrep`, review {strat_path} and {mem_dir}/{role}/turn-{args.turn - 1}.md "
                        f"(and player-aids/README.md / earlier turns as needed), then carefully update {strat_path}"
                    )
                msg = (
                    f"Start of Turn {args.turn}{summary_part}: {review_clause} "
                    f"to set your rolling grand strategy for Turn {args.turn} "
                    f"(format freely — see {STRATEGY_GUIDE}; you may revise {strat_path} anytime during play). "
                    "Reply via `./his send --to GM \"[STRATEGY UPDATED]\"` when done."
                )
            deliveries.append((role, panes[role], f"[GM] {msg}"))

        if not args.dry_run:
            if args.memory_dir:
                runtime["memoryDir"] = mem_dir
            transition_runtime_phase(runtime, "end_of_turn" if mode == "memory" else "card_draw")
            open_barrier(
                runtime,
                kind="poll",
                owner="GM",
                label=f"Turn {args.turn} {mode}",
                order=recipients,
                timeout_sec=max(60.0, float(args.timeout)),
                mask_secret_passes=False,
                interrupt_on_action=False,
            )
            save_runtime_atomic(path, runtime)

    errors = deliver_tmux(deliveries, enter_delay_sec=args.enter_delay, dry_run=args.dry_run, session_path=path)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    if mode == "memory":
        print(f"Cued {', '.join(recipients)} to save turn-{args.turn}.md under {mem_dir} (poll active; GM wakes once all confirm).")
    else:
        print(f"Cued {', '.join(recipients)} to update strategy.md for Turn {args.turn} under {mem_dir} (poll active; GM wakes once all confirm).")
    return 0


def cmd_memory(args: argparse.Namespace) -> int:
    return _cue_turn_file_update(args, mode="memory")


def cmd_strategy(args: argparse.Namespace) -> int:
    return _cue_turn_file_update(args, mode="strategy")


def cmd_reset(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    runtime = load_runtime(path, session)
    panes = normalize_panes(session)
    raw_human = normalize_role(session.get("humanPower"))
    human_clause = f"Human plays {raw_human}" if raw_human else "6-AI game — no human player"
    mem_dir = effective_memory_dir(session, runtime, args.memory_dir)
    enter_delay = args.enter_delay
    root_dir = repo_root()

    to_list = args.powers if args.powers else ["all"]
    recipients, err = expand_recipients(
        to_list, panes, from_role="GM", human_power=raw_human, include_human_in_all=False
    )
    if err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 2

    if not args.dry_run:
        with runtime_lock(path):
            fresh_rt = load_runtime(path, session)
            if args.memory_dir:
                fresh_rt["memoryDir"] = mem_dir
            # Clear stale turn-scoped filters/passers/baton on reset
            transition_runtime_phase(fresh_rt, "card_draw")
            watch = dict(fresh_rt.get("watchRules") or {})
            for r in recipients:
                watch.pop(r, None)
            fresh_rt["watchRules"] = watch
            save_runtime_atomic(path, fresh_rt)

    plan: List[Tuple[str, str, str, str, Optional[str]]] = []
    for role in recipients:
        target = panes[role]
        raw_cmd = get_pane_command(target)
        live_harness = infer_harness_name(raw_cmd)
        if live_harness:
            state = live_harness
            target_harness: Optional[str] = args.harness.strip().lower() if args.harness else live_harness
        elif raw_cmd.lower() in SHELL_COMMANDS:
            state = "shell"
            target_harness = resolve_saved_harness(role, target, session, args.harness)
        else:
            state = "unknown"
            target_harness = resolve_saved_harness(role, target, session, args.harness)
        plan.append((role, target, raw_cmd, state, target_harness))

    print("Reset plan:")
    for role, target, raw_cmd, state, target_harness in plan:
        print(f"  {role:<11} ({target}) cmd={raw_cmd or '?'} -> state={state}, target={target_harness or '?'}")

    clear_deliveries: List[Tuple[str, str, str]] = []
    relaunch_panes: List[Tuple[str, str, str, str, bool]] = []
    codex_exit_panes: List[Tuple[str, str]] = []
    failed_roles: set[str] = set()

    for role, target, raw_cmd, state, target_harness in plan:
        if state == "claude" and target_harness == "claude":
            clear_deliveries.append((role, target, "/clear"))
        elif state == "codex":
            launch_h = target_harness or "codex"
            cmd_str = _relaunch_cmd_for_harness(launch_h, role, root_dir, args)
            if not cmd_str:
                print(f"ERROR: Unsupported harness '{launch_h}' for {role} ({target}).", file=sys.stderr)
                failed_roles.add(role)
                continue
            codex_exit_panes.append((role, target))
            relaunch_panes.append((role, target, launch_h, cmd_str, True))
        elif state == "agy":
            launch_h = target_harness or "agy"
            cmd_str = _relaunch_cmd_for_harness(launch_h, role, root_dir, args)
            if not cmd_str:
                print(f"ERROR: Unsupported harness '{launch_h}' for {role} ({target}).", file=sys.stderr)
                failed_roles.add(role)
                continue
            clear_deliveries.append((role, target, "/exit"))
            relaunch_panes.append((role, target, launch_h, cmd_str, True))
        elif state == "shell":
            if not target_harness:
                print(
                    f"ERROR: {role} ({target}) is at shell '{raw_cmd}' with unknown harness. "
                    f"Pass --harness <claude|codex|agy> or record harnesses in {path}.",
                    file=sys.stderr,
                )
                failed_roles.add(role)
                continue
            cmd_str = _relaunch_cmd_for_harness(target_harness, role, root_dir, args)
            if not cmd_str:
                print(f"ERROR: Unsupported harness '{target_harness}' for {role} ({target}).", file=sys.stderr)
                failed_roles.add(role)
                continue
            relaunch_panes.append((role, target, target_harness, cmd_str, False))
        else:
            print(f"ERROR: Unrecognized pane command '{raw_cmd}' on {role} ({target}); skipping reset.", file=sys.stderr)
            failed_roles.add(role)

    if clear_deliveries:
        errs = deliver_tmux(clear_deliveries, enter_delay_sec=enter_delay, dry_run=args.dry_run)
        for e in errs:
            print(f"WARN: {e}", file=sys.stderr)

    if codex_exit_panes:
        if args.dry_run:
            for role, target in codex_exit_panes:
                print(f"[DRY-RUN] exit codex safely (C-u, guarded C-c x2; never C-d) -> {role} ({target})")
        else:
            for _role, target in codex_exit_panes:
                _exit_codex_pane_safely(target)

    if relaunch_panes:
        if args.dry_run:
            for role, target, launch_h, cmd_str, needs_wait in relaunch_panes:
                prefix = "wait-for-shell & " if needs_wait else ""
                print(f"[DRY-RUN] {prefix}relaunch ({launch_h}) -> {role} ({target}): {cmd_str}")
        else:
            codex_targets = {role: target for role, target in codex_exit_panes}
            pending_shell = {
                role: target
                for role, target, _h, _c, needs_wait in relaunch_panes
                if needs_wait and get_pane_command(target).lower() not in SHELL_COMMANDS
            }
            start_wait = time.time()
            deadline = start_wait + 15.0
            retried_at: Dict[str, int] = {}
            while pending_shell and time.time() < deadline:
                elapsed = time.time() - start_wait
                for role in list(pending_shell.keys()):
                    target = pending_shell[role]
                    cmd_now = get_pane_command(target).lower()
                    if cmd_now in SHELL_COMMANDS:
                        del pending_shell[role]
                        continue
                    if role in codex_targets and elapsed >= 4.0 and retried_at.get(role, 0) < 1:
                        retried_at[role] = 1
                        subprocess.run(["tmux", "send-keys", "-t", target, "Escape"], capture_output=True, text=True)
                        time.sleep(0.15)
                        _exit_codex_pane_safely(target)
                    elif role in codex_targets and elapsed >= 9.0 and retried_at.get(role, 0) < 2:
                        retried_at[role] = 2
                        _exit_codex_pane_safely(target)
                if pending_shell:
                    time.sleep(0.4)

            ready_to_launch: List[Tuple[str, str, str, str]] = []
            for role, target, launch_h, cmd_str, _needs_wait in relaunch_panes:
                cmd_now = get_pane_command(target).lower()
                if cmd_now not in SHELL_COMMANDS:
                    print(
                        f"ERROR: {role} ({target}) did not return to shell (still '{cmd_now}'); "
                        "refusing to send shell command into running TUI.",
                        file=sys.stderr,
                    )
                    failed_roles.add(role)
                    continue
                ready_to_launch.append((role, target, launch_h, cmd_str))

            if ready_to_launch:
                relaunch_deliveries = [(role, target, cmd_str) for role, target, _h, cmd_str in ready_to_launch]
                errs = deliver_tmux(relaunch_deliveries, enter_delay_sec=0.15, dry_run=False)
                for e in errs:
                    print(f"WARN: {e}", file=sys.stderr)

                boot_wait = max(12.0, float(args.boot_wait))
                boot_deadline = time.time() + boot_wait
                pending_boot = {role: (target, launch_h) for role, target, launch_h, _c in ready_to_launch}
                while pending_boot and time.time() < boot_deadline:
                    for role in list(pending_boot.keys()):
                        target, launch_h = pending_boot[role]
                        if is_tui_ready(target, launch_h):
                            del pending_boot[role]
                    if pending_boot:
                        time.sleep(0.6)

                for role, (target, launch_h) in pending_boot.items():
                    cmd_now = get_pane_command(target)
                    print(
                        f"ERROR: {role} ({target}) did not finish booting {launch_h} TUI within "
                        f"{boot_wait:.0f}s (cmd='{cmd_now}'); skipping brief.",
                        file=sys.stderr,
                    )
                    failed_roles.add(role)

                if len(pending_boot) < len(ready_to_launch):
                    time.sleep(1.5)

    if not args.dry_run:
        if clear_deliveries and args.wait > 0:
            time.sleep(args.wait)
        tag_errs = tag_tmux_panes(panes)
        for e in tag_errs:
            print(f"WARN: {e}", file=sys.stderr)
        updated_harnesses = detect_panes_harnesses(panes, session.get("harnesses"))
        updated_pane_ids = collect_pane_ids(panes)
        changed = False
        if updated_harnesses != (session.get("harnesses") or {}):
            session["harnesses"] = updated_harnesses
            changed = True
        if updated_pane_ids and updated_pane_ids != (session.get("paneIds") or {}):
            session["paneIds"] = updated_pane_ids
            changed = True
        if changed:
            atomic_write_json(path, session, prefix=".his-session.")

    if args.no_brief:
        if failed_roles:
            print(f"Reset finished with failures: {', '.join(sorted(failed_roles))}.", file=sys.stderr)
            return 1
        print("Reset complete (--no-brief set; skipped re-briefing).")
        return 0

    brief_deliveries: List[Tuple[str, str, str]] = []
    briefed_roles: List[str] = []
    for role, target, _raw_cmd, _state, _target_h in plan:
        if role in failed_roles:
            continue
        brief = _build_power_brief(
            role,
            turn=args.turn,
            human_clause=human_clause,
            mem_dir=mem_dir,
            with_strategy=bool(args.with_strategy),
            extra_note=args.note or "",
        )
        brief_deliveries.append((role, target, f"[GM] {brief}"))
        briefed_roles.append(role)

    if not brief_deliveries:
        print("ERROR: No panes were ready to receive a brief.", file=sys.stderr)
        return 1

    if (args.poll_ready or args.with_strategy) and not args.dry_run:
        with runtime_lock(path):
            fresh_rt = load_runtime(path, session)
            if args.with_strategy:
                lbl = f"Turn {args.turn} strategy" if args.turn is not None else "Strategy update"
            else:
                lbl = f"Turn {args.turn} ready" if args.turn is not None else "Context reset ready"
            open_barrier(
                fresh_rt,
                kind="poll",
                owner="GM",
                label=lbl,
                order=briefed_roles,
                timeout_sec=DEFAULT_POLL_TIMEOUT_SEC,
                mask_secret_passes=False,
                interrupt_on_action=False,
            )
            save_runtime_atomic(path, fresh_rt)

    errs = deliver_tmux(brief_deliveries, enter_delay_sec=enter_delay, dry_run=args.dry_run, session_path=path)
    if errs:
        for e in errs:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    if failed_roles:
        print(
            f"Reset and re-briefed {len(briefed_roles)} power(s): {', '.join(briefed_roles)} "
            f"(FAILED: {', '.join(sorted(failed_roles))}).",
            file=sys.stderr,
        )
        return 1
    mode_s = " (with strategy update poll)" if args.with_strategy else (" (with ready poll)" if args.poll_ready else "")
    print(f"Reset and re-briefed {len(briefed_roles)} power(s): {', '.join(briefed_roles)}{mode_s}.")
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    """
    Manage private per-power standing Response card watch filters (zero fog-of-war leak).
    """
    path = resolve_session_path(args.config)
    session = load_session(path)
    caller_role, _ = detect_caller_role(session)
    power = resolve_sender_role(args.sender, session, allow_gm=False)
    if not power:
        print("ERROR: Provide --from <MajorPower> (or run inside a power pane with HIS_ROLE).", file=sys.stderr)
        return 2
    enforce_role_guardrails("watch", caller_role, sender=power)

    with runtime_lock(path):
        session = load_session(path)
        runtime = load_runtime(path, session)
        all_watch = dict(runtime.get("watchRules") or {})
        my_rules = dict(all_watch.get(power) or {})

        if args.clear:
            if args.card:
                ck = norm_key(args.card)
                my_rules.pop(ck, None)
                print(f"Cleared watch rule for '{args.card}' ({power}).")
            else:
                my_rules = {}
                print(f"Cleared all watch rules for {power}.")
            if my_rules:
                all_watch[power] = my_rules
            else:
                all_watch.pop(power, None)
            runtime["watchRules"] = all_watch
            save_runtime_atomic(path, runtime)
            return 0

        if args.off_all:
            my_rules["*"] = {"off": True}
            all_watch[power] = my_rules
            runtime["watchRules"] = all_watch
            save_runtime_atomic(path, runtime)
            print(f"Muted ALL secret Response card wakeups for {power} (direct board targets still wake you). Use `./his watch --clear` to restore.")
            return 0

        if args.card:
            ck = norm_key(args.card)
            if args.off:
                my_rules[ck] = {"off": True}
                msg = f"Muted '{args.card}' wakeups for {power}."
            elif args.actors:
                actors = []
                for tok in split_csv_args(args.actors):
                    r = normalize_role(tok)
                    if not r or r == "GM":
                        print(f"ERROR: Unknown actor power '{tok}'.", file=sys.stderr)
                        return 2
                    if r not in actors:
                        actors.append(r)
                my_rules[ck] = {"actors": actors}
                msg = f"Set '{args.card}' watch for {power}: only wake on actions by {', '.join(actors)}."
            else:
                print("ERROR: With --card, pass either --off or --actors <Power1,Power2>.", file=sys.stderr)
                return 2
            all_watch[power] = my_rules
            runtime["watchRules"] = all_watch
            save_runtime_atomic(path, runtime)
            print(msg)
            return 0

        # Default: list own watch rules
        if not my_rules:
            print(f"Watch rules for {power}: (none — all legal Response cards wake you normally)")
            return 0
        print(f"Watch rules for {power}:")
        for ck, cfg in sorted(my_rules.items()):
            if cfg.get("off"):
                print(f"  {ck:<24} -> OFF (muted)")
            elif cfg.get("actors"):
                print(f"  {ck:<24} -> only wake for actors: {', '.join(cfg['actors'])}")
    return 0


_EXPLICIT_REACT_TAILS: Dict[str, str] = {
    "debate_german": 'or `"[HERE I STAND]"`.',
    "event": 'or `"[RESPONSE] ..."`.',
    "papal_bull_cranmer": 'or `"[RESPONSE] ..."`.',
    "halleys_comet": 'or `"[RESPONSE] ..."`.',
    "piracy": 'or `"[RESPONSE] ..."`.',
    "field_battle_step1": 'or `"[RESPONSE] ..."`.',
    "assault_post": 'or `"[RESPONSE] ..."`.',
    "field_battle_combat": 'or `"[COMBAT CARD] ..."`.',
    "field_battle_post": 'or `"[COMBAT CARD] ..."`.',
    "naval_combat": 'or `"[COMBAT CARD] ..."`.',
    "naval_combat_post": 'or `"[COMBAT CARD] ..."`.',
    "naval_intercept": 'or `"[RESPONSE] Professional Rowers ..."`.',
    "naval_avoid": 'or `"[RESPONSE] Professional Rowers ..."`.',
    "naval_move": "or declare `[INTERCEPT]` / `[AVOID]` / `[RESPONSE]`.",
    "naval_transport": "or declare `[INTERCEPT]` / `[AVOID]` / `[RESPONSE]`.",
    "assault": 'or `"[RESPONSE] ..."` / `"[COMBAT CARD] ..."`.',
}
_DEFAULT_EXPLICIT_REACT_TAIL = "or declare `[INTERCEPT]` / `[AVOID]` / `[WITHDRAW]` / `[RESPONSE]`."


def _react_reply_hint(trigger: str, is_explicit: bool, reply_cmd: str) -> str:
    """Return a trigger-tailored reply hint for explicit or secret react targets."""
    if is_explicit:
        tail = _EXPLICIT_REACT_TAILS.get(trigger, _DEFAULT_EXPLICIT_REACT_TAIL)
        return f'Reply via `{reply_cmd} "[PASS]"` {tail}'
    pass_hint = (
        '`"[PASS]"` (or `"[PASS IMPULSE]"` to skip further routine checks this impulse)'
        if trigger in IMPULSE_OPT_OUT_TRIGGERS
        else '`"[PASS]"`'
    )
    return (
        f"Do you play an applicable Response/Combat card? "
        f'Reply via `{reply_cmd}` with {pass_hint} or `"[RESPONSE] ..."`.'
    )


def run_react_check(args: argparse.Namespace) -> Tuple[int, str]:
    """
    Direct AI-to-AI baton reaction coordinator with fog-of-war-safe server-side Response/Combat card gating,
    tightened board-fact filters, `[PASS IMPULSE]` opt-out, and private `watch` filters.

    Returns `(exit_code, outcome)` where outcome is one of:
      "all_clear", "waiting", "escalated", "dry_run", "status", "error".
    """
    path = resolve_session_path(args.config)
    sub_tokens = [m.strip() for m in args.message if m.strip()]

    if not args.sender and not args.trigger and len(sub_tokens) == 1 and sub_tokens[0].lower() in ("status", "cancel", "flush"):
        return manage_barrier(sub_tokens[0].lower(), path, "react", args.enter_delay, args.dry_run), "status"

    session = load_session(path)
    caller_role, _ = detect_caller_role(session)
    from_role = resolve_sender_role(args.sender, session, allow_gm=True)
    if not from_role:
        print("ERROR: Provide --from <Power|GM> (or use `./his react status|cancel|flush`).", file=sys.stderr)
        return 2, "error"
    enforce_role_guardrails("react", caller_role, sender=from_role)

    trigger = (args.trigger or "").strip().lower()
    if not trigger:
        print(f"ERROR: Provide --trigger <{'|'.join(REACT_TRIGGERS)}>.", file=sys.stderr)
        return 2, "error"

    panes = normalize_panes(session)
    human_power = normalize_role(session.get("humanPower"))
    base_url = str(session.get("url") or DEFAULT_URL).rstrip("/")

    prompt_note = sanitize_single_line(" ".join(args.message)) if args.message else ""
    announce = sanitize_single_line(args.announce or "")
    label = sanitize_single_line(args.label or "")
    route_tokens = split_csv_args(getattr(args, "route", None) or [])
    if not label:
        if route_tokens:
            label = f"{from_role} {trigger} -> {'->'.join(route_tokens)}"
        else:
            label = f"{from_role} {trigger} -> {args.dest}" if args.dest else f"{from_role} {trigger}"

    if announce and not args.dry_run:
        chat_msg = announce if announce.upper().startswith(("[ACT]", "[INFO]", "[LOG]")) else f"[ACT] {announce}"
        try:
            http_request_status("POST", base_url, "/api/chat", payload={"actor": from_role, "message": chat_msg})
        except Exception as e:
            print(f"WARN: Could not post [ACT] VASSAL chat announcement: {e}", file=sys.stderr)

    explicit_targets: List[str] = []
    for tok in split_csv_args(args.to):
        r = normalize_role(tok)
        if not r:
            print(f"ERROR: Unknown --to role '{tok}'.", file=sys.stderr)
            return 2, "error"
        if r != from_role and r != "GM" and r not in explicit_targets:
            explicit_targets.append(r)

    board_context_bits: List[str] = []
    defender_sides: List[str] = []
    has_mercs: Optional[bool] = None
    has_haps_reg3: Optional[bool] = None
    live_map_checked = False

    if (args.dest or route_tokens) and not args.no_auto_targets:
        try:
            import board  # type: ignore

            map_json = board.load_map_json()
            viewer = from_role if from_role in ALL_POWERS else "gm"
            code, live_map = http_request_status(
                "GET",
                base_url,
                "/api/map",
                params={"name": "Map", "viewer": viewer},
            )
            if code == 200 and live_map.get("ok"):
                live_map_checked = True
                sp_idx, sea_idx = board.build_space_lookup(map_json)
                if route_tokens and len(route_tokens) >= 2 and trigger in ("move", "assault", "field_battle_step1", "field_battle_combat"):
                    # Multi-step route check: aggregate interceptors, defenders & battle facts across all legs in ONE barrier
                    mercs_any = False
                    haps3_any = False
                    for i in range(len(route_tokens) - 1):
                        leg_orig, _ = board.resolve_space_name(route_tokens[i], sp_idx, sea_idx)
                        leg_dest, _ = board.resolve_space_name(route_tokens[i + 1], sp_idx, sea_idx)
                        if not leg_dest:
                            continue
                        info = board.compute_move_reactors(live_map, map_json, from_role, leg_dest, origin=leg_orig)
                        for p in info.get("allTargetPowers") or []:
                            if p != from_role and p not in explicit_targets:
                                explicit_targets.append(p)
                        for d in info.get("defenders") or []:
                            if d["power"] != from_role and d["power"] not in defender_sides:
                                defender_sides.append(d["power"])
                        if info.get("emptyEnemyFortController") and info["emptyEnemyFortController"] not in defender_sides:
                            defender_sides.append(info["emptyEnemyFortController"])
                        if info.get("interceptors"):
                            int_desc = ", ".join(f"{x['power']}@{x['fromSpace']}({x['units']})" for x in info["interceptors"])
                            board_context_bits.append(f"[{leg_dest}] Interceptors: {int_desc}")
                        if info.get("defenders"):
                            def_desc = ", ".join(f"{x['power']}({x['units']})" for x in info["defenders"])
                            board_context_bits.append(f"[{leg_dest}] Defenders: {def_desc}")
                        elif info.get("emptyEnemyFortController"):
                            board_context_bits.append(f"[{leg_dest}] Empty enemy fort ({info['emptyEnemyFortController']})")
                        bfacts = board.compute_battle_react_facts(live_map, map_json, from_role, dest=leg_dest, origin=leg_orig)
                        mercs_any = mercs_any or bool(bfacts["hasMercs"])
                        haps3_any = haps3_any or bool(bfacts["hasHapsburgRegulars3"])
                    has_mercs = mercs_any
                    has_haps_reg3 = haps3_any
                else:
                    dest_arg = args.dest or (route_tokens[-1] if route_tokens else "")
                    sp_name, sea_name = board.resolve_space_name(dest_arg, sp_idx, sea_idx)
                    if sp_name and trigger in ("move", "assault", "field_battle_step1", "field_battle_combat"):
                        info = board.compute_move_reactors(live_map, map_json, from_role, sp_name, origin=args.origin)
                        for p in info.get("allTargetPowers") or []:
                            if p != from_role and p not in explicit_targets:
                                explicit_targets.append(p)
                        for d in info.get("defenders") or []:
                            if d["power"] != from_role and d["power"] not in defender_sides:
                                defender_sides.append(d["power"])
                        if info.get("emptyEnemyFortController") and info["emptyEnemyFortController"] not in defender_sides:
                            defender_sides.append(info["emptyEnemyFortController"])
                        if info.get("interceptors"):
                            int_desc = ", ".join(f"{x['power']}@{x['fromSpace']}({x['units']})" for x in info["interceptors"])
                            board_context_bits.append(f"Legal interceptors: {int_desc}")
                        if info.get("defenders"):
                            def_desc = ", ".join(f"{x['power']}({x['units']})" for x in info["defenders"])
                            board_context_bits.append(f"Defenders in {sp_name}: {def_desc}")
                        elif info.get("emptyEnemyFortController"):
                            board_context_bits.append(f"Empty enemy fort ({info['emptyEnemyFortController']})")
                        bfacts = board.compute_battle_react_facts(live_map, map_json, from_role, dest=sp_name, origin=args.origin)
                        has_mercs = bfacts["hasMercs"]
                        has_haps_reg3 = bfacts["hasHapsburgRegulars3"]
                    elif sea_name and trigger in ("piracy", "naval_move", "naval_combat", "naval_intercept", "naval_avoid"):
                        target_arg = explicit_targets[0] if explicit_targets else None
                        pinfo = board.compute_piracy_info(live_map, map_json, sea_name, target_power=target_arg)
                        for p in pinfo.get("nearbyNavalPowers") or []:
                            if p != from_role and p not in explicit_targets:
                                explicit_targets.append(p)
                        if trigger == "piracy":
                            board_context_bits.append(f"Anti-piracy={pinfo['antiPiracyDice']}d6")
        except Exception as e:
            print(f"WARN: Auto-target map check failed ({e}); continuing with explicit targets.", file=sys.stderr)

    explicit_targets = [p for p in ALL_POWERS if p in explicit_targets]

    combat_sides: List[str] = []
    for tok in split_csv_args(args.combat_sides):
        r = normalize_role(tok)
        if r and r not in combat_sides:
            combat_sides.append(r)
    if not combat_sides and trigger in ("field_battle_combat", "field_battle_post", "naval_combat", "naval_combat_post", "assault"):
        combat_sides = list(explicit_targets)
        if from_role in ALL_POWERS and from_role not in combat_sides:
            combat_sides.append(from_role)

    runtime = load_runtime(path, session)
    exclude_cards_by_side = _evaluate_watch_exclusions(runtime, from_role)

    gate_payload: Dict[str, Any] = {
        "trigger": trigger,
        "actor": from_role,
        "hasLeader": bool(args.leader),
        "isMandatory": bool(args.mandatory),
        "isNonPapalHome": bool(args.non_papal_home),
        "includeAttacker": bool(args.include_attacker),
        "includeHalleys": bool(args.include_halleys),
    }
    if combat_sides:
        gate_payload["combatSides"] = combat_sides
    if defender_sides:
        gate_payload["defenderSides"] = defender_sides
    if explicit_targets:
        gate_payload["threatenedSides"] = explicit_targets
    if live_map_checked:
        gate_payload["checkMercResponses"] = bool(explicit_targets)
        if has_mercs is not None:
            gate_payload["hasMercs"] = has_mercs
        if has_haps_reg3 is not None:
            gate_payload["hasHapsburgRegulars3"] = has_haps_reg3
    if exclude_cards_by_side:
        gate_payload["excludeCardsBySide"] = exclude_cards_by_side

    impulse_passers = set(runtime.get("impulsePassers") or []) if trigger in IMPULSE_OPT_OUT_TRIGGERS else set()

    secret_targets: List[str] = []
    if not args.board_only:
        status_code, gate_resp = http_request_status("POST", base_url, "/api/reactions/eligible", payload=gate_payload)
        if status_code == 200 and gate_resp.get("ok"):
            for s in gate_resp.get("eligibleSides") or []:
                r = normalize_role(str(s))
                if (
                    r
                    and r in panes
                    and r != from_role
                    and r != "GM"
                    and r != human_power
                    and r not in explicit_targets
                    and r not in secret_targets
                    and r not in impulse_passers
                ):
                    secret_targets.append(r)
        else:
            print(
                f"WARN: Bridge /api/reactions/eligible returned HTTP {status_code}: {gate_resp.get('error')}",
                file=sys.stderr,
            )

    all_targets = [p for p in ALL_POWERS if (p in explicit_targets or p in secret_targets) and p in panes and p != human_power]
    explicit_ai = [p for p in explicit_targets if p in panes and p != human_power]
    secret_ai = [p for p in secret_targets if p in panes and p != human_power]

    ctx_str = (" | " + "; ".join(board_context_bits)) if board_context_bits else ""
    body_desc = announce or prompt_note or label
    extra_q = f" {prompt_note}" if (announce and prompt_note) else ""

    if human_power and (human_power in explicit_targets or args.include_human):
        # Pause active-turn watchdog while GM & Human handle the escalation (preserve impulse ledger)
        # AND run any parallel AI board/response gate owned by GM so the active AI never wakes early!
        if not args.dry_run:
            try:
                with runtime_lock(path):
                    fresh_rt = load_runtime(path, session)
                    if fresh_rt.get("activePower") == from_role:
                        set_active_power(fresh_rt, None)
                    if all_targets:
                        open_barrier(
                            fresh_rt,
                            kind="react",
                            owner="GM",
                            label=label,
                            trigger=trigger,
                            explicit_targets=explicit_ai,
                            secret_targets=secret_ai,
                            mask_secret_passes=True,
                            order=all_targets,
                            timeout_sec=max(15.0, float(args.timeout)),
                            interrupt_on_action=bool(args.interrupt_on_action),
                        )
                    save_runtime_atomic(path, fresh_rt)
            except Exception:
                pass

        ai_deliveries: List[Tuple[str, str, str]] = []
        for role in all_targets:
            is_explicit = role in explicit_ai
            hint = _react_reply_hint(trigger, is_explicit, "./his send --to GM")
            if is_explicit:
                msg_txt = f"[REACT from {from_role} | {label}] {body_desc}{ctx_str}.{extra_q} {hint}"
            else:
                msg_txt = f"[RESPONSE CHECK from {from_role} | {label}] {body_desc}.{extra_q} {hint}"
            ai_deliveries.append((role, panes[role], msg_txt))

        if ai_deliveries:
            deliver_tmux(
                ai_deliveries,
                enter_delay_sec=args.enter_delay,
                dry_run=args.dry_run,
                session_path=path,
                quiet_roles=set(secret_ai),
            )

        gm_target = panes.get("GM")
        ctx = " | ".join(board_context_bits)
        summary_txt = announce or prompt_note or label
        if all_targets:
            ai_status = (
                f" Parallel AI gate opened (owned by GM; board AIs: {', '.join(explicit_ai) or 'none'} — "
                f"GM will receive [REACT COMPLETE] automatically while {from_role} holds)."
            )
        elif args.board_only:
            ai_status = ""
        else:
            ai_status = " AI responses: ALL CLEAR (0 eligible AI cards — only Human decision needed)."

        esc_msg = (
            f"[REACT ESCALATION: {label}] {from_role} triggers '{trigger}': {summary_txt}"
            + (f" ({ctx})" if ctx else "")
            + f" — Human power {human_power} is directly involved (board targets: {', '.join(explicit_targets) or human_power})."
            + ai_status
        )
        if gm_target:
            deliver_tmux([("GM", gm_target, esc_msg)], enter_delay_sec=args.enter_delay, dry_run=args.dry_run, session_path=path)
        print(f"[ESCALATED TO GM] Human power {human_power} is directly involved in '{label}' — GM notified; hold for GM cue.")
        return 0, ("dry_run" if args.dry_run else "escalated")

    if not all_targets:
        print(f"[ALL CLEAR] '{label}' ({trigger}): 0 board targets and 0 eligible AI responses — proceed immediately!")
        return 0, ("dry_run" if args.dry_run else "all_clear")

    reply_owner = from_role if from_role in panes else "GM"

    deliveries: List[Tuple[str, str, str]] = []
    for role in all_targets:
        reply_cmd = f"./his send --to {reply_owner}"
        is_explicit = role in explicit_ai
        hint = _react_reply_hint(trigger, is_explicit, reply_cmd)
        if is_explicit:
            msg_txt = f"[REACT from {from_role} | {label}] {body_desc}{ctx_str}.{extra_q} {hint}"
        else:
            msg_txt = f"[RESPONSE CHECK from {from_role} | {label}] {body_desc}.{extra_q} {hint}"
        deliveries.append((role, panes[role], msg_txt))

    if not args.dry_run:
        with runtime_lock(path):
            fresh_rt = load_runtime(path, session)
            open_barrier(
                fresh_rt,
                kind="react",
                owner=reply_owner,
                label=label,
                trigger=trigger,
                explicit_targets=explicit_ai,
                secret_targets=secret_ai,
                mask_secret_passes=True,
                order=all_targets,
                timeout_sec=max(15.0, float(args.timeout)),
                interrupt_on_action=bool(args.interrupt_on_action),
            )
            save_runtime_atomic(path, fresh_rt)

    # CRITICAL FOG-OF-WAR MASK: never echo secret_ai target names to caller stdout!
    errors = deliver_tmux(
        deliveries,
        enter_delay_sec=args.enter_delay,
        dry_run=args.dry_run,
        session_path=path,
        quiet_roles=set(secret_ai),
    )
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1, "error"

    board_str = ", ".join(explicit_ai) if explicit_ai else "none"
    print(
        f"[WAITING] Reaction window '{label}' opened (board targets: {board_str}; response gate active) — "
        f"{reply_owner} will wake once replies complete."
    )
    return 0, ("dry_run" if args.dry_run else "waiting")


def cmd_react(args: argparse.Namespace) -> int:
    rc, _outcome = run_react_check(args)
    return rc


def _fetch_hand_counts(base_url: str, viewer: str) -> Dict[str, int]:
    hand_counts: Dict[str, int] = {}
    code, health = http_request_status("GET", base_url, "/api/health")
    raw_counts = health.get("handCounts") if (code == 200 and health.get("ok")) else None
    if isinstance(raw_counts, dict) and raw_counts:
        for p in ALL_POWERS:
            cnt = raw_counts.get(p)
            if isinstance(cnt, int):
                hand_counts[p] = cnt
    if len(hand_counts) < len(ALL_POWERS):
        code, state = http_request_status("GET", base_url, "/api/state", params={"viewer": viewer, "maps": "none"})
        if code == 200 and state.get("ok"):
            hands = state.get("hands") or {}
            for p in ALL_POWERS:
                cnt = (hands.get(p) or {}).get("count")
                if isinstance(cnt, int):
                    hand_counts[p] = cnt
    return hand_counts


def cmd_next(args: argparse.Namespace) -> int:
    """
    Baton handoff to the next power in Impulse Order:
      - `--phase action` (default): tracks 6 consecutive passes & auto-skips 0-card AI powers.
      - `--phase spring`: Spring Deployment order (skips Protestant; stops at end of phase or Human).
      - `--phase dow`: Declarations of War order (stops at end of phase or Human).
    Always clears per-impulse `[PASS IMPULSE]` opt-outs.
    """
    path = resolve_session_path(args.config)
    session = load_session(path)
    caller_role, _ = detect_caller_role(session)
    from_role = resolve_sender_role(args.sender, session, allow_gm=False)
    if not from_role or from_role not in ALL_POWERS:
        print("ERROR: Provide --from <MajorPower> (or run inside a power pane with HIS_ROLE).", file=sys.stderr)
        return 2
    enforce_role_guardrails("next", caller_role, sender=from_role)

    phase = (args.phase or "action").strip().lower()
    summary = sanitize_single_line(" ".join(args.summary)) if args.summary else ""

    # Rule 11 illegal-pass guardrail on Action Phase `--passed` (unless `--force`)
    if phase == "action" and args.passed and not getattr(args, "force", False):
        base_url_chk = str(session.get("url") or DEFAULT_URL).rstrip("/")
        try:
            import board  # type: ignore

            hcode, hdata = http_request_status("GET", base_url_chk, "/api/hand", params={"side": from_role, "viewer": from_role})
            if hcode == 200 and hdata.get("ok") and isinstance(hdata.get("pieces"), list):
                scode, sdata = http_request_status("GET", base_url_chk, "/api/state", params={"viewer": from_role, "maps": "Power Cards"})
                rulers = board.extract_rulers(((sdata.get("maps") or {}).get("Power Cards") or {})) if (scode == 200 and sdata.get("ok")) else {}
                chk = board.check_pass_legality(from_role, hdata["pieces"], rulers)
                if not chk["legal"]:
                    print(
                        f"BLOCKED (Rule 11 Illegal Pass): {from_role} cannot pass yet — "
                        + "; ".join(chk["reasons"])
                        + ". (Re-run with --force only if permitted by a special event.)",
                        file=sys.stderr,
                    )
                    return 2
        except Exception:
            pass

    with runtime_lock(path):
        session = load_session(path)
        runtime = load_runtime(path, session)
        panes = normalize_panes(session)
        human_power = normalize_role(session.get("humanPower"))
        base_url = str(session.get("url") or DEFAULT_URL).rstrip("/")

        # Always clear impulse-scoped response passers & impulse ledger on baton handoff
        runtime["impulsePassers"] = []
        runtime["phase"] = phase
        reset_impulse_ledger(runtime)

        if phase in ("spring", "dow"):
            order = [p for p in ALL_POWERS if not (phase == "spring" and p == "Protestant")]
            idx = order.index(from_role) if from_role in order else -1
            phase_ended = (idx == -1) or (idx + 1 >= len(order))
            next_power = None if phase_ended else order[idx + 1]
            skipped: List[str] = []
            if not args.dry_run:
                set_active_power(runtime, None if phase_ended else next_power, phase=phase)
                save_runtime_atomic(path, runtime)
            if phase_ended:
                gm_msg = f"[DONE] {from_role}: {summary or phase + ' complete'} — {phase.upper()} round complete."
                if "GM" in panes:
                    deliver_tmux([("GM", panes["GM"], gm_msg)], enter_delay_sec=args.enter_delay, dry_run=args.dry_run, session_path=path)
                print(f"{phase.upper()} complete — GM notified.")
                return 0
            if next_power == human_power or not next_power or next_power not in panes:
                gm_msg = f"[DONE] {from_role}: {summary or phase + ' complete'}. Next ({phase}): {human_power or next_power} (Human)."
                if "GM" in panes:
                    deliver_tmux([("GM", panes["GM"], gm_msg)], enter_delay_sec=args.enter_delay, dry_run=args.dry_run, session_path=path)
                print(f"Handed back to GM for {human_power or next_power} ({phase}).")
                return 0
            phase_cue = "Your Spring Deployment!" if phase == "spring" else "Your Declarations of War!"
            chat_line = f"@{next_power} {summary or (from_role + ' done.')} {phase_cue}"
            if args.dry_run:
                print(f"[DRY-RUN] VASSAL chat ({from_role}): {chat_line}")
                return 0
            code, resp = http_request_status("POST", base_url, "/api/chat", payload={"actor": from_role, "message": chat_line})
            if code != 200 or not resp.get("ok"):
                print(f"ERROR: Failed posting VASSAL baton chat: {resp}", file=sys.stderr)
                return 1
            print(f"Baton passed ({phase}) -> @{next_power} (logSeq=#{resp.get('logSeq', '?')})")
            return 0

        # Action Phase
        consec_passes = int(runtime.get("consecutivePasses", 0) or 0)
        consec_passes = (consec_passes + 1) if args.passed else 0
        hand_counts = _fetch_hand_counts(base_url, from_role)

        start_idx = ALL_POWERS.index(from_role)
        skipped = []
        next_power = None
        action_phase_ended = consec_passes >= 6

        if not action_phase_ended:
            for offset in range(1, 7):
                cand = ALL_POWERS[(start_idx + offset) % 6]
                if cand == human_power:
                    next_power = cand
                    break
                if (not args.no_skip_empty) and (hand_counts.get(cand, 1) == 0):
                    skipped.append(cand)
                    consec_passes += 1
                    if consec_passes >= 6:
                        action_phase_ended = True
                        break
                    continue
                next_power = cand
                break

        if not args.dry_run:
            runtime["consecutivePasses"] = 0 if action_phase_ended else consec_passes
            set_active_power(runtime, None if action_phase_ended else next_power, phase="action")
            save_runtime_atomic(path, runtime)

    skip_note = f" (auto-passed 0-card: {', '.join(skipped)})" if skipped else ""
    if skipped and not args.dry_run:
        http_request_status(
            "POST",
            base_url,
            "/api/chat",
            payload={"actor": "GM", "message": f"[ACT] Auto-passed 0-card power(s): {', '.join(skipped)}."},
        )

    if action_phase_ended:
        gm_msg = f"[DONE] {from_role}: {summary or 'PASS'}{skip_note} — 6 consecutive passes! Action Phase ends."
        if "GM" in panes:
            deliver_tmux([("GM", panes["GM"], gm_msg)], enter_delay_sec=args.enter_delay, dry_run=args.dry_run, session_path=path)
        print(f"Action Phase ended (6 consecutive passes){skip_note} — GM notified.")
        return 0

    if next_power == human_power or not next_power or next_power not in panes:
        gm_msg = f"[DONE] {from_role}: {summary or 'impulse complete'}{skip_note}. Next: {human_power or next_power} (Human)."
        if "GM" in panes:
            deliver_tmux([("GM", panes["GM"], gm_msg)], enter_delay_sec=args.enter_delay, dry_run=args.dry_run, session_path=path)
        print(f"Handed back to GM for {human_power or next_power}{skip_note}.")
        return 0

    chat_line = f"@{next_power} {summary or (from_role + ' impulse complete.')}{skip_note} Your impulse!"
    if args.dry_run:
        print(f"[DRY-RUN] VASSAL chat ({from_role}): {chat_line}")
        return 0
    code, resp = http_request_status("POST", base_url, "/api/chat", payload={"actor": from_role, "message": chat_line})
    if code != 200 or not resp.get("ok"):
        print(f"ERROR: Failed posting VASSAL baton chat: {resp}", file=sys.stderr)
        return 1
    print(f"Baton passed -> @{next_power}{skip_note} (logSeq=#{resp.get('logSeq', '?')})")
    return 0


def cmd_flush_gm(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    panes = normalize_panes(session)
    if "GM" not in panes:
        print("ERROR: No GM pane registered.", file=sys.stderr)
        return 2
    flushed, errs = flush_all_pane_queues(
        panes,
        path,
        enter_delay_sec=args.enter_delay,
        dry_run=args.dry_run,
    )
    if errs:
        for e in errs:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    if flushed == 0:
        qpath = gm_queue_path_for(path)
        if gm_queue_has_items(qpath):
            print("GM prompt busy (human typing detected); keeping queued messages deferred.")
        else:
            print("All pane inbox queues are empty.")
        return 0
    print(f"Flushed {flushed} queued message(s).")
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    runtime = load_runtime(path, session)
    panes = normalize_panes(session)
    human_power = normalize_role(session.get("humanPower"))
    diplomacy_open = bool(runtime.get("diplomacyOpen", False))
    caller_role, _ = detect_caller_role(session)

    from_role = resolve_sender_role(args.sender, session, allow_gm=True)
    if not from_role:
        print(
            "ERROR: Unknown or missing --from role (set HIS_ROLE or pass --from GM|Ottoman|Hapsburgs|England|France|Papacy|Protestant).",
            file=sys.stderr,
        )
        return 2
    enforce_role_guardrails("send", caller_role, sender=from_role)

    if args.stdin or (args.message == ["-"]):
        message = sys.stdin.read()
    else:
        message = " ".join(args.message)
    message = sanitize_single_line(message)
    if not message:
        print("ERROR: Message cannot be empty.", file=sys.stderr)
        return 2

    recipient_roles, err = expand_recipients(
        args.to, panes, from_role=from_role, human_power=human_power, include_human_in_all=True
    )
    if err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 2

    enter_delay = args.enter_delay

    # 1. Unified Barrier fan-in hook (covers both `react` and `poll` before the diplomacyOpen gate)
    if from_role != "GM" and len(recipient_roles) == 1 and not args.bypass_poll and not args.dry_run:
        target_owner = recipient_roles[0]
        handled = False
        delivery: Optional[Tuple[str, str]] = None
        status_msg: Optional[str] = None
        with runtime_lock(path):
            fresh_rt = load_runtime(path, session)
            handled, delivery, status_msg, dirty = record_barrier_reply(
                fresh_rt, target_owner, from_role, message
            )
            if dirty:
                save_runtime_atomic(path, fresh_rt)

        if handled:
            if delivery is not None:
                owner_role, payload = delivery
                owner_target = panes.get(owner_role)
                if not owner_target:
                    print(f"ERROR: No tmux pane registered for '{owner_role}' in {path}.", file=sys.stderr)
                    return 2
                errors = deliver_tmux(
                    [(owner_role, owner_target, payload)],
                    enter_delay_sec=enter_delay,
                    dry_run=False,
                    session_path=path,
                    quiet_roles={owner_role},
                )
                if errors:
                    for e in errors:
                        print(f"ERROR: {e}", file=sys.stderr)
                    return 1
            if status_msg:
                print(status_msg)
            return 0

    # 2. Enforce secret diplomacy rule
    is_power_to_power = (from_role != "GM") and any(r != "GM" for r in recipient_roles)
    rem_sec = diplomacy_remaining_seconds(runtime) if diplomacy_open else None
    if is_power_to_power and not diplomacy_open:
        print(
            "BLOCKED: Secret tmux diplomacy is CLOSED (diplomacyOpen=false). "
            "All Power-to-Power communication outside the Negotiation Segment must go through "
            "public VASSAL chat (`./his chat \"...\"`), except replies to an active `./his react` window. "
            "Only GM <-> Power messages are allowed right now.",
            file=sys.stderr,
        )
        return 3
    if is_power_to_power and rem_sec is not None and rem_sec <= 0:
        cap_str = (
            format_duration(float(runtime["diplomacyDurationSec"]))
            if runtime.get("diplomacyDurationSec")
            else "time"
        )
        print(
            f"BLOCKED: Secret tmux diplomacy timer EXPIRED ({cap_str} hard cap reached). "
            "Stop negotiating and wait for public declarations.",
            file=sys.stderr,
        )
        return 3

    diplo_tag = (
        f"SECRET DIPLO ({format_duration(rem_sec)} left)"
        if (rem_sec is not None and rem_sec > 0)
        else "SECRET DIPLO"
    )

    deliveries: List[Tuple[str, str, str]] = []
    for role in recipient_roles:
        if role in panes:
            target = panes[role]
            if from_role == "GM":
                payload = f"[GM] {message}"
            elif role == "GM":
                payload = f"[FROM {from_role}] {message}"
            else:
                payload = f"[{diplo_tag}: {from_role} -> {role}] {message}"
            deliveries.append((role, target, payload))
        elif human_power and role == human_power and "GM" in panes:
            target = panes["GM"]
            if from_role == "GM":
                payload = f"[GM -> {human_power} (Human)] {message}"
            else:
                payload = f"[{diplo_tag}: {from_role} -> {human_power} (Human)] {message}"
            deliveries.append((f"{human_power} via GM", target, payload))
        else:
            print(
                f"ERROR: No tmux pane registered for '{role}' in {path} "
                f"(registered: {', '.join(panes.keys()) or 'none'}).",
                file=sys.stderr,
            )
            return 2

    errors = deliver_tmux(
        deliveries,
        enter_delay_sec=enter_delay,
        dry_run=args.dry_run,
        session_path=path,
        guard_ai_input=diplomacy_open,
    )
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    # Pause active-turn watchdog if an AI explicitly sends [PAUSE] to GM (preserving impulse ledger)
    if (
        not args.dry_run
        and from_role in ALL_POWERS
        and recipient_roles == ["GM"]
        and re.search(r"\[pause\b", message, re.IGNORECASE)
    ):
        try:
            with runtime_lock(path):
                fresh_rt = load_runtime(path, session)
                if fresh_rt.get("activePower") == from_role:
                    set_active_power(fresh_rt, None)
                    save_runtime_atomic(path, fresh_rt)
        except Exception:
            pass

    # Track active power when GM cues a single AI power to start or resume its impulse / phase turn
    if not args.dry_run and from_role == "GM" and len(recipient_roles) == 1 and recipient_roles[0] in ALL_POWERS:
        mlow = message.lower()
        target_p = recipient_roles[0]
        if any(k in mlow for k in ("your impulse", "your spring deployment", "your declarations of war", "action phase")):
            cue_phase = "spring" if "spring deployment" in mlow else ("dow" if "war segment" in mlow or "declarations of war" in mlow else "action")
            try:
                with runtime_lock(path):
                    fresh_rt = load_runtime(path, session)
                    reset_impulse_ledger(fresh_rt, active_power=target_p)
                    fresh_rt["phase"] = cue_phase
                    save_runtime_atomic(path, fresh_rt)
            except Exception:
                pass
        elif any(
            k in mlow
            for k in (
                "proceed",
                "all clear",
                "cleared",
                "continue",
                "finish your impulse",
                "resume",
                "no interception",
                "declines to",
                "passes",
                "retreats to",
                "retreated to",
            )
        ):
            try:
                with runtime_lock(path):
                    fresh_rt = load_runtime(path, session)
                    if not fresh_rt.get("activePower") and (fresh_rt.get("impulse") or {}).get("power") == target_p:
                        set_active_power(fresh_rt, target_p)
                        save_runtime_atomic(path, fresh_rt)
            except Exception:
                pass

    if is_power_to_power and rem_sec is not None and rem_sec > 0:
        print(f"Diplomacy timer: {format_duration(rem_sec)} remaining (hard cap).")
    return 0


# ==================== Subparser Registration for Unified `./his` ====================

def _wrap_orch(fn):
    """Adapt orchestrator handler(args) -> his.py handler(args, base_url, viewer, session, sp)."""
    def _adapter(args: argparse.Namespace, _base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
        return fn(args)
    return _adapter


def register_orchestrator_subcommands(add_sub) -> None:
    # session
    p_sess = add_sub("session", help="Show tmux pane map, harnesses, diplomacy state/timer, and active barriers.")
    p_sess.set_defaults(func=_wrap_orch(cmd_session_status))

    # init
    p_init = add_sub("init", help="[GM] Create/overwrite .his-session.json with tmux pane map & tag panes.")
    p_init.add_argument("--pane", action="append", default=[], metavar="ROLE=TARGET", help="Map role to tmux pane (repeatable)")
    p_init.add_argument("--human", default=None, help="Human-controlled power (auto-detected if omitted)")
    p_init.add_argument("--human-name", default=None, help="Human's VASSAL player nickname (optional)")
    p_init.add_argument("--saves-dir", default="saves", help="Directory for .vsav checkpoints (default: saves)")
    p_init.add_argument("--memory-dir", default=DEFAULT_MEMORY_DIR, help=f"Per-power memory/strategy directory (default: {DEFAULT_MEMORY_DIR})")
    p_init.add_argument("--no-verify", action="store_true", help="Skip checking tmux pane existence")
    p_init.add_argument("--no-tag", action="store_true", help="Skip applying color-coded tmux pane border badges")
    p_init.set_defaults(func=_wrap_orch(cmd_init))

    # tag
    p_tag = add_sub("tag", help="[GM] (Re-)apply color-coded tmux pane border badges & refresh paneIds/harnesses.")
    p_tag.set_defaults(func=_wrap_orch(cmd_tag))

    # bootstrap
    p_boot = add_sub("bootstrap", help="[GM] Split 5 panes, export HIS_ROLE, launch harness(es), init, tag, and brief AIs.")
    p_boot.add_argument("--window", required=True, help="Target tmux window for the 5 Power AI panes (e.g. his:2)")
    p_boot.add_argument("--harness", required=True, help="Single harness (claude|codex|agy) or per-power map (Ottoman=claude,England=agy,...)")
    p_boot.add_argument("--gm-pane", default=None, help="GM tmux pane target (defaults to current pane)")
    p_boot.add_argument("--human", default=None, help="Human power (auto-detected from /api/health if omitted)")
    p_boot.add_argument("--human-name", default=None, help="Human's VASSAL player nickname")
    p_boot.add_argument("--saves-dir", default="saves", help="Directory for .vsav checkpoints (default: saves)")
    p_boot.add_argument("--memory-dir", default=DEFAULT_MEMORY_DIR, help=f"Memory/strategy directory (default: {DEFAULT_MEMORY_DIR})")
    p_boot.add_argument("--agy-cmd", default="agy", help="Launch command for agy (default: agy)")
    p_boot.add_argument("--codex-cmd", default="codex", help="Launch command for codex (default: codex)")
    p_boot.add_argument("--claude-cmd", default="claude --dangerously-skip-permissions", help="Launch command for claude")
    p_boot.add_argument("--boot-wait", type=float, default=25.0, help="Max seconds to wait for TUIs to boot (default: 25)")
    p_boot.add_argument("--with-strategy", action="store_true", help="Combine initial brief + Turn 1 strategy.md update into one barrier")
    p_boot.add_argument("--poll-ready", action="store_true", help="Collect [READY] replies into one GM wakeup")
    p_boot.add_argument("--no-brief", action="store_true", help="Launch and init without sending initial briefs")
    p_boot.add_argument("--note", default="", help="Optional extra note appended to briefs")
    p_boot.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_boot.add_argument("--dry-run", action="store_true", help="Preview bootstrap plan without touching tmux")
    p_boot.set_defaults(func=_wrap_orch(cmd_bootstrap))

    # send
    p_send = add_sub("send", help="Send a safe tmux message to GM or (during Diplomacy / react) another power.")
    p_send.add_argument("--from", dest="sender", default=None, help="Sender role (auto-detected via HIS_ROLE / TMUX_PANE)")
    p_send.add_argument("--to", action="append", default=[], required=True, help="Recipient role(s), comma-separated or repeatable, or 'all'")
    p_send.add_argument("--stdin", action="store_true", help="Read message text from stdin")
    p_send.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_send.add_argument("--bypass-poll", action="store_true", help="Deliver straight to target even if an active barrier waits on sender")
    p_send.add_argument("--dry-run", action="store_true", help="Print what would be sent without calling tmux")
    p_send.add_argument("message", nargs="*", help="Message text (or '-' to read from stdin)")
    p_send.set_defaults(func=_wrap_orch(cmd_send))

    # diplomacy
    p_diplo = add_sub("diplomacy", help="[GM] open/close secret Diplomacy, or [Power] mark `done` for early close.")
    p_diplo.add_argument("state", choices=["open", "close", "done"], help="open, close (GM), or done (Power AI)")
    p_diplo.add_argument("--from", dest="sender", default=None, help="Power reporting `done` (auto-detected via HIS_ROLE)")
    p_diplo.add_argument("--minutes", type=float, default=DEFAULT_DIPLOMACY_MINUTES, help="Hard time limit in minutes (default: 5; 0 = untimed)")
    p_diplo.add_argument("--seconds", type=float, default=None, help="Override hard time limit in seconds")
    p_diplo.add_argument("--no-checkpoint", action="store_true", help="Skip rolling auto-checkpoint on `diplomacy close`")
    p_diplo.set_defaults(func=_wrap_orch(cmd_diplomacy))

    # poll
    p_poll = add_sub("poll", help="[GM] Fan-out/fan-in barrier for multi-AI checks (or `status|cancel|flush`).")
    p_poll.add_argument("--to", action="append", default=[], help="AI power(s) to poll, comma-separated or 'all'")
    p_poll.add_argument("--label", default="", help="Short label shown in [POLL COMPLETE: <label>]")
    p_poll.add_argument("--interrupt-on-action", action="store_true", help="Wake GM immediately on first non-[PASS]")
    p_poll.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Auto-expiry seconds (default: 600)")
    p_poll.add_argument("--stdin", action="store_true", help="Read prompt text from stdin")
    p_poll.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_poll.add_argument("--dry-run", action="store_true", help="Preview without touching runtime or tmux")
    p_poll.add_argument("message", nargs="*", help="Prompt text, or status|cancel|flush")
    p_poll.set_defaults(func=_wrap_orch(cmd_poll))

    # react
    p_react = add_sub("react", help="Direct AI-to-AI reaction check w/ auto-interceptors & zero-leak Response gate.")
    p_react.add_argument("--from", dest="sender", default=None, help="Active power (auto-detected via HIS_ROLE)")
    p_react.add_argument("--trigger", default=None, help=f"Trigger: {', '.join(REACT_TRIGGERS)}")
    p_react.add_argument("--origin", default=None, help="Origin space being moved from")
    p_react.add_argument("--dest", default=None, help="Destination space or sea zone")
    p_react.add_argument("--route", action="append", default=[], help="Comma-separated multi-step march route (e.g. 'Brussels,Liege,Metz') checked in 1 barrier")
    p_react.add_argument("--to", action="append", default=[], help="Explicit target power(s)")
    p_react.add_argument("--combat-sides", action="append", default=[], help="Powers in combat (for Combat card gating)")
    p_react.add_argument("--leader", action="store_true", help="Moving/assaulting formation includes an army leader (Gout)")
    p_react.add_argument("--mandatory", action="store_true", help="Event is Mandatory (Wartburg cannot cancel)")
    p_react.add_argument("--non-papal-home", action="store_true", help="Event is a non-Papal Home Card")
    p_react.add_argument("--include-attacker", action="store_true", help="Include active power in combat card gate")
    p_react.add_argument("--include-halleys", action="store_true", help="Also gate for Halley's Comet")
    p_react.add_argument("--include-human", action="store_true", help="Force escalation to GM for Human power")
    p_react.add_argument("--no-auto-targets", action="store_true", help="Skip map-based interceptor/defender detection")
    p_react.add_argument("--board-only", action="store_true", help="Skip Response/Combat card gate")
    p_react.add_argument("--label", default="", help="Short label for [REACT COMPLETE: <label>]")
    p_react.add_argument("--announce", default="", help="Live narration posted as silent [ACT] VASSAL chat")
    p_react.add_argument("--interrupt-on-action", action="store_true", help="Wake caller immediately on first non-[PASS]")
    p_react.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Auto-expiry seconds (default: 600)")
    p_react.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_react.add_argument("--dry-run", action="store_true", help="Preview without posting chat or messaging panes")
    p_react.add_argument("message", nargs="*", help="Extra prompt note, or status|cancel|flush")
    p_react.set_defaults(func=_wrap_orch(cmd_react))

    # watch
    p_watch = add_sub("watch", help="Set private standing Response card filters (avoid needless reaction wakeups).")
    p_watch.add_argument("--from", dest="sender", default=None, help="Own power (auto-detected via HIS_ROLE)")
    p_watch.add_argument("--card", default=None, help="Response card title or number (e.g. 'Foul Weather')")
    p_watch.add_argument("--actors", action="append", default=[], help="Only wake for this card when these power(s) act")
    p_watch.add_argument("--off", action="store_true", help="Mute wakeups for --card completely")
    p_watch.add_argument("--off-all", action="store_true", help="Mute all secret Response card wakeups until cleared")
    p_watch.add_argument("--clear", action="store_true", help="Clear --card rule (or all watch rules if --card omitted)")
    p_watch.set_defaults(func=_wrap_orch(cmd_watch))

    # next
    p_next = add_sub("next", help="Pass the baton to the next power in Impulse Order (action/spring/dow).")
    p_next.add_argument("--from", dest="sender", default=None, help="Power finishing its turn (auto-detected via HIS_ROLE)")
    p_next.add_argument("--phase", default="action", choices=["action", "spring", "dow"], help="Phase baton mode (default: action)")
    p_next.add_argument("--passed", action="store_true", help="Mark this Action Phase impulse as a Pass")
    p_next.add_argument("--force", action="store_true", help="Override Rule 11 illegal-pass guardrail")
    p_next.add_argument("--no-skip-empty", action="store_true", help="Do not auto-skip 0-card AI powers")
    p_next.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_next.add_argument("--dry-run", action="store_true", help="Preview next target without posting chat or messaging GM")
    p_next.add_argument("summary", nargs="*", help="1-line summary of the impulse just completed")
    p_next.set_defaults(func=_wrap_orch(cmd_next))

    # flush-gm (alias: flush-queues)
    p_fgm = add_sub("flush-gm", aliases=["flush-queues"], help="[GM] Deliver any GM or Diplomacy AI messages deferred while typing.")
    p_fgm.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_fgm.add_argument("--dry-run", action="store_true", help="Preview queued GM messages without sending")
    p_fgm.set_defaults(func=_wrap_orch(cmd_flush_gm))

    # memory
    p_mem = add_sub("memory", help="[GM] Cue all AIs to save immutable end-of-turn turn-<N>.md memory.")
    p_mem.add_argument("--turn", type=int, required=True, help="Turn number just completed (>= 1)")
    p_mem.add_argument("--memory-dir", default=None, help=f"Memory directory (default: manifest or {DEFAULT_MEMORY_DIR})")
    p_mem.add_argument("--summary", default="", help="Optional 1-line turn summary")
    p_mem.add_argument("--powers", action="append", default=[], help="Subset of powers (default: all AI powers)")
    p_mem.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Poll timeout seconds (default: 600)")
    p_mem.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_mem.add_argument("--dry-run", action="store_true", help="Preview without calling tmux")
    p_mem.set_defaults(func=_wrap_orch(cmd_memory))

    # strategy
    p_strat = add_sub("strategy", help="[GM] Cue all AIs at turn start to carefully update strategy.md.")
    p_strat.add_argument("--turn", type=int, required=True, help="Upcoming turn number (>= 1)")
    p_strat.add_argument("--memory-dir", default=None, help=f"Memory directory (default: manifest or {DEFAULT_MEMORY_DIR})")
    p_strat.add_argument("--summary", default="", help="Optional 1-line turn-start context")
    p_strat.add_argument("--powers", action="append", default=[], help="Subset of powers (default: all AI powers)")
    p_strat.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Poll timeout seconds (default: 600)")
    p_strat.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_strat.add_argument("--dry-run", action="store_true", help="Preview without calling tmux")
    p_strat.set_defaults(func=_wrap_orch(cmd_strategy))

    # reset
    p_reset = add_sub("reset", help="[GM] Reset/relaunch AI panes per harness (with HIS_ROLE), re-tag, and re-brief.")
    p_reset.add_argument("--turn", type=int, default=None, help="Upcoming turn number for the fresh context brief")
    p_reset.add_argument("--memory-dir", default=None, help=f"Memory/strategy directory (default: manifest or {DEFAULT_MEMORY_DIR})")
    p_reset.add_argument("--powers", action="append", default=[], help="Subset of powers to reset (default: all AI powers)")
    p_reset.add_argument("--harness", choices=["claude", "codex", "agy"], default=None, help="Override harness when relaunching shell panes")
    p_reset.add_argument("--agy-cmd", default="agy", help="Launch command for agy (default: agy)")
    p_reset.add_argument("--codex-cmd", default="codex", help="Launch command for codex (default: codex)")
    p_reset.add_argument("--claude-cmd", default="claude --dangerously-skip-permissions", help="Launch command for claude")
    p_reset.add_argument("--wait", type=float, default=5.0, help="Seconds to wait after /clear before re-briefs (default: 5)")
    p_reset.add_argument("--boot-wait", type=float, default=25.0, help="Max seconds to wait for relaunched TUIs (default: 25)")
    p_reset.add_argument("--note", default="", help="Optional extra sentence appended to the brief")
    p_reset.add_argument("--no-brief", action="store_true", help="Reset & re-tag only without sending re-briefs")
    p_reset.add_argument("--with-strategy", action="store_true", help="Collapse reset + Turn N strategy.md update into ONE barrier (deal Turn N cards first!)")
    p_reset.add_argument("--poll-ready", action="store_true", help="Open a poll to collect [READY] replies into one GM wakeup")
    p_reset.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_reset.add_argument("--dry-run", action="store_true", help="Preview reset plan without touching tmux")
    p_reset.set_defaults(func=_wrap_orch(cmd_reset))
