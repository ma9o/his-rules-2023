"""Multi-agent tmux orchestration, barriers, diplomacy, reactions, and baton subcommands."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
import time
from typing import Dict, List, Optional, Tuple

from his_cli.domain import (
    DiplomacyState,
    check_pass_legality,
    compute_battle_react_facts,
    compute_move_reactors,
    compute_naval_move_reactors,
    compute_piracy_info,
    decode_spaces,
    extract_rulers,
    get_leader_rating,
    get_space_lookup,
    load_map_json,
    resolve_space_name,
    space_is_fortified,
)
from his_cli.infra import (
    BATON_CUE_TAIL_RE,
    DEFAULT_BATON_RECAP_LIMIT,
    DEFAULT_MEMORY_DIR,
    DEFAULT_ON_DECK_DEPTH,
    DEFAULT_URL,
    MAJOR_POWERS,
    MAX_ON_DECK_DEPTH,
    PARALLEL_CHECK_OWNER,
    RELIGION_PARALLEL_POWERS,
    SHELL_COMMANDS,
    append_chronicle_event,
    atomic_write_json,
    auto_checkpoint_save,
    cancel_parallel_state,
    clear_barrier_sync_wait,
    clear_seen_card_ids,
    clear_sitrep_snapshot,
    consume_on_deck_prepped,
    deliver_tmux,
    diplomacy_remaining_seconds,
    effective_memory_dir,
    fetch_hand_counts,
    find_live_barrier_by_kind,
    find_pending_barrier_for_role,
    flush_all_pane_queues,
    format_barrier_summary,
    format_baton_recap,
    format_duration,
    format_on_deck_message,
    format_parallel_ottoman_message,
    get_active_powers,
    get_impulse_ledger,
    get_impulse_passers,
    get_pane_command,
    get_pane_id,
    get_pane_option,
    get_recent_baton_history,
    gm_queue_has_items,
    gm_queue_path_for,
    http_get_json,
    http_request_status,
    infer_harness_name,
    is_tui_ready,
    load_runtime,
    norm_key,
    normalize_panes,
    normalize_role,
    open_barrier,
    parse_pane_spec,
    parse_parallel_check_reply,
    pause_active_power,
    peek_gm_queue,
    plan_baton_handoff,
    plan_on_deck_dispatches,
    pop_sync_barrier_result,
    post_act_silent,
    prune_expired_barriers,
    record_barrier_reply,
    record_baton_entry,
    record_parallel_check_reply,
    redact_barrier_for_json,
    repo_root,
    reset_impulse_ledger,
    resolve_on_deck_config,
    resolve_session_path,
    resume_active_power,
    run_tmux,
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

from .context import (
    CliContext,
    SubparserAdder,
    emit_override_audit,
    emit_rule_warnings,
    format_runtime_status_lines,
    is_gm_caller,
    match_hand_card,
    print_blockers_and_fail,
    require_session,
    resolve_override,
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
DEFAULT_DIPLOMACY_MINUTES = 10.0
DEFAULT_POLL_TIMEOUT_SEC = 600.0
ENTER_DELAY_HELP = (
    "Seconds between literal text input and Enter in tmux "
    "(default: auto per harness — codex 0.80s, claude 0.20s, agy 0.15s)."
)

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
    "debate_round2",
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

# Move / pre-roll triggers executed optimistically (best-effort) wrt Human optional reactions
# instead of blocking & escalating to GM (GM backtracks via undo/checkpoint if Human intervenes;
# pass `--include-human` on standalone `./his react` to force pre-action GM escalation).
OPTIMISTIC_HUMAN_TRIGGERS = {
    "move",
    "charles_transfer",
    "naval_move",
    "naval_transport",
    "assault",
    "piracy",
}


# ==================== Shared Orchestration Helpers ====================

def resolve_sender_role(
    explicit_sender: Optional[str],
    ctx: CliContext,
    *,
    allow_gm: bool = True,
) -> Optional[str]:
    if explicit_sender:
        s = normalize_role(explicit_sender)
        if not s:
            return None
        if not allow_gm and s == "GM":
            return None
        return s
    if ctx.caller_role and (allow_gm or ctx.caller_role != "GM"):
        return ctx.caller_role
    return None


def manage_barrier(
    action: str,
    ctx: CliContext,
    kind: str,
    enter_delay: Optional[float],
    dry_run: bool,
) -> int:
    if action in ("cancel", "flush") and not is_gm_caller(ctx) and kind == "poll":
        raise PermissionError(
            f"GM-only barrier control: Power AI ({ctx.caller_role}) cannot `{action}` an active GM poll."
        )
    path, session = require_session(ctx)
    deliver_payload: Optional[Tuple[str, str, str]] = None
    with runtime_lock(path):
        panes = normalize_panes(session)
        runtime = load_runtime(path, session)
        found = find_live_barrier_by_kind(runtime, kind)
        if not found:
            if prune_expired_barriers(runtime, kind=kind) and not dry_run:
                save_runtime_atomic(path, runtime)
            print("No active poll." if kind == "poll" else "No active reaction window.")
            return 0

        owner, barrier = found
        if action in ("cancel", "flush") and not is_gm_caller(ctx) and owner != ctx.caller_role:
            raise PermissionError(
                f"Barrier ownership guardrail: {ctx.caller_role} cannot `{action}` {owner}'s active {kind} window."
            )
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
        info = run_tmux("display-message", "-p", "-t", target, "#{session_name}:#{window_index}\t#{pane_current_command}")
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
            ("set-option", "-p", "-t", target, "@his_label", label),
            ("set-option", "-p", "-t", target, "@his_fg", fg),
            ("set-option", "-p", "-t", target, "@his_bg", bg),
            ("select-pane", "-t", target, "-T", label),
        ]
        for c in cmds:
            proc = run_tmux(*c)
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
            proc = run_tmux("set-window-option", "-t", win, opt, val)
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


def refresh_session_pane_meta(path: str, session: dict, panes: Dict[str, str]) -> List[str]:
    """Tag tmux panes and persist updated `harnesses` and `paneIds` into `.his-session.json`."""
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
    return errors


def wait_for_tuis(
    pending_boot: Dict[str, Tuple[str, str]],
    boot_wait: float,
) -> Dict[str, Tuple[str, str]]:
    """Wait up to `max(12.0, boot_wait)`s for launched TUI panes to render prompts. Returns timed-out panes."""
    if not pending_boot:
        return {}
    eff_wait = max(12.0, float(boot_wait))
    deadline = time.time() + eff_wait
    remaining = dict(pending_boot)
    while remaining and time.time() < deadline:
        for role in list(remaining.keys()):
            target, harness = remaining[role]
            if is_tui_ready(target, harness):
                del remaining[role]
        if remaining:
            time.sleep(0.6)
    if len(remaining) < len(pending_boot):
        time.sleep(1.5)
    return remaining


def _relaunch_cmd_for_harness(
    harness: str,
    role: str,
    root_dir: str,
    *,
    agy_cmd: str = "agy",
    codex_cmd: str = "codex",
    claude_cmd: str = "claude --dangerously-skip-permissions",
) -> Optional[str]:
    quoted_root = shlex.quote(root_dir)
    role_env = f"HIS_ROLE={shlex.quote(role)}"
    if harness == "codex":
        extra = "" if "--no-daemon" in codex_cmd else " --no-daemon"
        role_cfg = shlex.quote(f'shell_environment_policy.set.HIS_ROLE="{role}"')
        return f"cd {quoted_root} && {role_env} {codex_cmd}{extra} -c {role_cfg}"
    if harness == "agy":
        return f"cd {quoted_root} && {role_env} {agy_cmd}"
    if harness == "claude":
        return f"cd {quoted_root} && {role_env} {claude_cmd}"
    return None


def _exit_codex_pane_safely(target: str) -> None:
    if get_pane_command(target).lower() in SHELL_COMMANDS:
        return
    run_tmux("send-keys", "-t", target, "C-u")
    time.sleep(0.15)
    if get_pane_command(target).lower() in SHELL_COMMANDS:
        return
    run_tmux("send-keys", "-t", target, "C-c")
    time.sleep(0.40)
    if get_pane_command(target).lower() in SHELL_COMMANDS:
        return
    run_tmux("send-keys", "-t", target, "C-c")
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
            f"IMMEDIATELY read (in parallel) before taking any action: "
            f"(1) AGENTS.md, player-aids/README.md, and ALL strategy guides in player-aids/strategy/ (especially {guide}); "
            f"(2) the ENTIRE ruleset (rules/01-introduction.md through rules/23-victory.md plus rules/tables.md — "
            f"query cards/map via `./his card`, `./his space`, `./his table`); "
            f"then run `./his sitrep` (and `./his --help` for commands; interact ONLY via `./his`, never raw curl)."
        )
    else:
        prev_turn = turn - 1
        mem_files = f"{mem_dir}/{role}/strategy.md, {mem_dir}/{role}/turn-{prev_turn}.md, " if mem_dir else ""
        older_note = f" (consult older {mem_dir}/{role}/turn-*.md on demand)" if mem_dir else ""
        read_part = (
            f"Fresh context — IMMEDIATELY read (in parallel) before planning: "
            f"(1) {mem_files}player-aids/README.md, and ALL strategy guides in player-aids/strategy/ (especially {guide}){older_note}; "
            f"(2) the ENTIRE ruleset (rules/01-introduction.md through rules/23-victory.md plus rules/tables.md — "
            f"query cards/map via `./his card`, `./his space`, `./his table`); "
            f"then run `./his sitrep` (interact ONLY via `./his`, never raw curl)."
        )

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


def deliver_briefs(
    path: str,
    session: dict,
    panes: Dict[str, str],
    roles: List[str],
    *,
    turn: Optional[int],
    mem_dir: str,
    with_strategy: bool = False,
    poll_ready: bool = False,
    extra_note: str = "",
    enter_delay: Optional[float] = None,
    dry_run: bool = False,
    barrier_label: Optional[str] = None,
) -> List[str]:
    """Build per-power briefs, optionally open a GM poll barrier, and deliver via tmux."""
    if not roles:
        return ["No panes were ready to receive a brief."]

    raw_human = normalize_role(session.get("humanPower"))
    human_clause = f"Human plays {raw_human}" if raw_human else "6-AI game — no human player"
    brief_deliveries = [
        (
            role,
            panes[role],
            "[GM] "
            + _build_power_brief(
                role,
                turn=turn,
                human_clause=human_clause,
                mem_dir=mem_dir,
                with_strategy=with_strategy,
                extra_note=extra_note,
            ),
        )
        for role in roles
    ]

    if (poll_ready or with_strategy) and not dry_run:
        if barrier_label:
            lbl = barrier_label
        elif with_strategy:
            lbl = f"Turn {turn} strategy" if turn is not None else "Strategy update"
        else:
            lbl = f"Turn {turn} ready" if turn is not None else "Context reset ready"
        with runtime_lock(path):
            fresh_rt = load_runtime(path, session)
            open_barrier(
                fresh_rt,
                kind="poll",
                owner="GM",
                label=lbl,
                order=roles,
                timeout_sec=DEFAULT_POLL_TIMEOUT_SEC,
                mask_secret_passes=False,
                interrupt_on_action=False,
            )
            save_runtime_atomic(path, fresh_rt)

    return deliver_tmux(brief_deliveries, enter_delay_sec=enter_delay, dry_run=dry_run, session_path=path)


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


# ==================== Core Reusable Orchestration Functions ====================

def init_session(
    ctx: CliContext,
    *,
    pane_specs: List[str],
    human: Optional[str] = None,
    human_name: Optional[str] = None,
    saves_dir: str = "saves",
    memory_dir: str = DEFAULT_MEMORY_DIR,
    on_deck: bool = True,
    on_deck_depth: int = DEFAULT_ON_DECK_DEPTH,
    sync_react: bool = False,
    parallel_religion: bool = True,
    no_verify: bool = False,
    no_tag: bool = False,
    url: Optional[str] = None,
) -> int:
    """Create or overwrite `.his-session.json`, initialize clean `.his-runtime.json`, and tag panes."""
    path = resolve_session_path(ctx.config_path, for_write=True)
    eff_url = (url or ctx.base_url or DEFAULT_URL).rstrip("/")

    panes: Dict[str, str] = {}
    for spec in pane_specs:
        role, target = parse_pane_spec(spec)
        panes[role] = target

    if not panes:
        print("ERROR: Provide at least one --pane ROLE=TARGET.", file=sys.stderr)
        return 2

    if not no_verify:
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

    if human:
        human_power: Optional[str] = normalize_role(human) or human
    else:
        human_power = detect_human_power(eff_url)
        if not human_power:
            unassigned = [p for p in MAJOR_POWERS if p not in panes]
            if len(unassigned) == 1:
                human_power = unassigned[0]

    eff_saves_dir = saves_dir or "saves"
    eff_memory_dir = (memory_dir or DEFAULT_MEMORY_DIR).strip().rstrip("/")
    session: dict = {
        "url": eff_url,
        "humanPower": human_power,
        "savesDir": eff_saves_dir,
        "memoryDir": eff_memory_dir,
        "panes": panes,
        "paneIds": {} if no_verify else collect_pane_ids(panes),
        "harnesses": {} if no_verify else detect_panes_harnesses(panes),
    }
    eff_depth = max(1, min(int(on_deck_depth or DEFAULT_ON_DECK_DEPTH), MAX_ON_DECK_DEPTH))
    session["onDeck"] = bool(on_deck)
    session["onDeckDepth"] = eff_depth
    if sync_react:
        session["syncReact"] = True
    if not parallel_religion:
        session["parallelReligion"] = False
    if human_name:
        session["humanName"] = human_name.strip()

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
                "batonHistory": [],
                "watchRules": {},
                "barriers": {},
            },
        )

    ctx.session = session
    ctx.session_path = path

    base_dir = os.path.dirname(path)
    os.makedirs(os.path.join(base_dir, eff_saves_dir), exist_ok=True)
    if eff_memory_dir:
        mem_abs = eff_memory_dir if os.path.isabs(eff_memory_dir) else os.path.join(base_dir, eff_memory_dir)
        os.makedirs(mem_abs, exist_ok=True)
    if not no_tag and not no_verify:
        tag_errors = tag_tmux_panes(panes)
        for err in tag_errors:
            print(f"WARN: {err}", file=sys.stderr)
    print(f"Wrote session manifest to {path}")
    print(json.dumps(session, indent=2))
    return 0


def reset_panes(
    ctx: CliContext,
    *,
    turn: Optional[int] = None,
    memory_dir: Optional[str] = None,
    powers: Optional[List[str]] = None,
    harness: Optional[str] = None,
    agy_cmd: str = "agy",
    codex_cmd: str = "codex",
    claude_cmd: str = "claude --dangerously-skip-permissions",
    wait: float = 5.0,
    boot_wait: float = 25.0,
    note: str = "",
    no_brief: bool = False,
    with_strategy: bool = False,
    poll_ready: bool = False,
    enter_delay: Optional[float] = None,
    dry_run: bool = False,
) -> int:
    """Reset or relaunch AI panes per harness (with `HIS_ROLE`), re-tag, and re-brief."""
    path, session = require_session(ctx)
    runtime = load_runtime(path, session)
    panes = normalize_panes(session)
    raw_human = normalize_role(session.get("humanPower"))
    mem_dir = effective_memory_dir(session, runtime, memory_dir)
    root_dir = repo_root()

    to_list = list(powers) if powers else ["all"]
    recipients, err = expand_recipients(
        to_list, panes, from_role="GM", human_power=raw_human, include_human_in_all=False
    )
    if err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 2

    if not dry_run:
        with runtime_lock(path):
            fresh_rt = load_runtime(path, session)
            if memory_dir:
                fresh_rt["memoryDir"] = mem_dir
            transition_runtime_phase(fresh_rt, "card_draw")
            watch = dict(fresh_rt.get("watchRules") or {})
            for r in recipients:
                watch.pop(r, None)
                clear_seen_card_ids(r, path)
                clear_sitrep_snapshot(r, path)
            fresh_rt["watchRules"] = watch
            save_runtime_atomic(path, fresh_rt)

    plan: List[Tuple[str, str, str, str, Optional[str]]] = []
    for role in recipients:
        target = panes[role]
        raw_cmd = get_pane_command(target)
        live_harness = infer_harness_name(raw_cmd)
        if live_harness:
            state = live_harness
            target_harness: Optional[str] = harness.strip().lower() if harness else live_harness
        elif raw_cmd.lower() in SHELL_COMMANDS:
            state = "shell"
            target_harness = resolve_saved_harness(role, target, session, harness)
        else:
            state = "unknown"
            target_harness = resolve_saved_harness(role, target, session, harness)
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
        elif state in ("codex", "agy"):
            launch_h = target_harness or state
            cmd_str = _relaunch_cmd_for_harness(
                launch_h, role, root_dir, agy_cmd=agy_cmd, codex_cmd=codex_cmd, claude_cmd=claude_cmd
            )
            if not cmd_str:
                print(f"ERROR: Unsupported harness '{launch_h}' for {role} ({target}).", file=sys.stderr)
                failed_roles.add(role)
                continue
            if state == "codex":
                codex_exit_panes.append((role, target))
            else:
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
            cmd_str = _relaunch_cmd_for_harness(
                target_harness, role, root_dir, agy_cmd=agy_cmd, codex_cmd=codex_cmd, claude_cmd=claude_cmd
            )
            if not cmd_str:
                print(f"ERROR: Unsupported harness '{target_harness}' for {role} ({target}).", file=sys.stderr)
                failed_roles.add(role)
                continue
            relaunch_panes.append((role, target, target_harness, cmd_str, False))
        else:
            print(f"ERROR: Unrecognized pane command '{raw_cmd}' on {role} ({target}); skipping reset.", file=sys.stderr)
            failed_roles.add(role)

    if clear_deliveries:
        if not dry_run:
            # Cancel any in-flight turn in agy/claude panes before sending /exit or /clear.
            for _role, target, msg in clear_deliveries:
                if msg == "/exit":
                    run_tmux("send-keys", "-t", target, "Escape")
            if any(msg == "/exit" for _r, _t, msg in clear_deliveries):
                time.sleep(0.5)
        errs = deliver_tmux(clear_deliveries, enter_delay_sec=enter_delay, dry_run=dry_run)
        for e in errs:
            print(f"WARN: {e}", file=sys.stderr)

    if codex_exit_panes:
        if dry_run:
            for role, target in codex_exit_panes:
                print(f"[DRY-RUN] exit codex safely (C-u, guarded C-c x2; never C-d) -> {role} ({target})")
        else:
            for _role, target in codex_exit_panes:
                _exit_codex_pane_safely(target)

    if relaunch_panes:
        if dry_run:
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
                        run_tmux("send-keys", "-t", target, "Escape")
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

                eff_boot_wait = max(12.0, float(boot_wait))
                pending_boot = {role: (target, launch_h) for role, target, launch_h, _c in ready_to_launch}
                timed_out = wait_for_tuis(pending_boot, eff_boot_wait)
                for role, (target, launch_h) in timed_out.items():
                    cmd_now = get_pane_command(target)
                    print(
                        f"ERROR: {role} ({target}) did not finish booting {launch_h} TUI within "
                        f"{eff_boot_wait:.0f}s (cmd='{cmd_now}'); skipping brief.",
                        file=sys.stderr,
                    )
                    failed_roles.add(role)

    if not dry_run:
        if clear_deliveries and wait > 0:
            time.sleep(wait)
        tag_errs = refresh_session_pane_meta(path, session, panes)
        for e in tag_errs:
            print(f"WARN: {e}", file=sys.stderr)

    if no_brief:
        if failed_roles:
            print(f"Reset finished with failures: {', '.join(sorted(failed_roles))}.", file=sys.stderr)
            return 1
        print("Reset complete (--no-brief set; skipped re-briefing).")
        return 0

    briefed_roles = [role for role, _target, _rc, _st, _th in plan if role not in failed_roles]
    if not briefed_roles:
        print("ERROR: No panes were ready to receive a brief.", file=sys.stderr)
        return 1

    errs = deliver_briefs(
        path,
        session,
        panes,
        briefed_roles,
        turn=turn,
        mem_dir=mem_dir,
        with_strategy=bool(with_strategy),
        poll_ready=bool(poll_ready),
        extra_note=note or "",
        enter_delay=enter_delay,
        dry_run=dry_run,
    )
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
    mode_s = " (with strategy update poll)" if with_strategy else (" (with ready poll)" if poll_ready else "")
    print(f"Reset and re-briefed {len(briefed_roles)} power(s): {', '.join(briefed_roles)}{mode_s}.")
    return 0


_EXPLICIT_REACT_TAILS: Dict[str, str] = {
    "debate_german": 'or `./his respond --card "Here I Stand"`.',
    "debate_round2": 'or declare Round 2 debater insertion (e.g. Bullinger) via `./his respond "..."`.',
    "board_check": 'or reply via `./his respond "..."`.',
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
        return f'Reply via `./his respond pass` (or `{reply_cmd} "[PASS]"`) {tail}'
    pass_hint = (
        '`./his respond pass` (or `./his respond pass-impulse` / `"[PASS IMPULSE]"` to skip further routine checks this impulse)'
        if trigger in IMPULSE_OPT_OUT_TRIGGERS
        else '`./his respond pass`'
    )
    return (
        f"Do you play an applicable Response/Combat card? "
        f'Reply via {pass_hint}, `./his respond --card "<title>"`, or `{reply_cmd} "[RESPONSE] ..."`.'
    )


def check_reactions(
    ctx: CliContext,
    *,
    sender: Optional[str] = None,
    trigger: Optional[str] = None,
    origin: Optional[str] = None,
    dest: Optional[str] = None,
    route: Optional[List[str]] = None,
    to: Optional[List[str]] = None,
    combat_sides: Optional[List[str]] = None,
    leader: bool = False,
    mandatory: bool = False,
    non_papal_home: bool = False,
    include_attacker: bool = False,
    include_halleys: bool = False,
    include_human: bool = False,
    no_auto_targets: bool = False,
    board_only: bool = False,
    label: str = "",
    announce: str = "",
    interrupt_on_action: bool = False,
    timeout: float = DEFAULT_POLL_TIMEOUT_SEC,
    wait: Optional[bool] = None,
    wait_timeout: float = 90.0,
    enter_delay: Optional[float] = None,
    dry_run: bool = False,
    event_card: Optional[str] = None,
    message: Optional[List[str]] = None,
) -> Tuple[int, str]:
    """
    Direct AI-to-AI baton reaction coordinator with fog-of-war-safe server-side Response/Combat
    card gating, board-fact filters, `[PASS IMPULSE]` opt-out, and private `watch` filters.

    Returns `(exit_code, outcome)` where outcome is one of:
      "all_clear", "waiting", "escalated", "dry_run", "status", "error".
    """
    sub_tokens = [m.strip() for m in (message or []) if m.strip()]

    if not sender and not trigger and len(sub_tokens) == 1 and sub_tokens[0].lower() in ("status", "cancel", "flush"):
        return manage_barrier(sub_tokens[0].lower(), ctx, "react", enter_delay, dry_run), "status"

    path, session = require_session(ctx)
    from_role = resolve_sender_role(sender, ctx, allow_gm=True)
    if not from_role:
        print("ERROR: Provide --from <Power|GM> (or use `./his react status|cancel|flush`).", file=sys.stderr)
        return 2, "error"

    norm_trigger = (trigger or "").strip().lower()
    if not norm_trigger:
        if board_only:
            norm_trigger = "board_check"
        else:
            print(f"ERROR: Provide --trigger <{'|'.join(REACT_TRIGGERS)}> (or pass --board-only for direct board decisions).", file=sys.stderr)
            return 2, "error"
    if norm_trigger in ("debate_round2", "board_check"):
        board_only = True

    panes = normalize_panes(session)
    human_power = normalize_role(session.get("humanPower"))
    base_url = str(session.get("url") or ctx.base_url or DEFAULT_URL).rstrip("/")

    prompt_note = sanitize_single_line(" ".join(message or [])) if message else ""
    clean_announce = sanitize_single_line(announce or "")
    clean_label = sanitize_single_line(label or "")
    route_tokens = split_csv_args(route or [])
    if not clean_label:
        if route_tokens:
            clean_label = f"{from_role} {norm_trigger} -> {'->'.join(route_tokens)}"
        else:
            clean_label = f"{from_role} {norm_trigger} -> {dest}" if dest else f"{from_role} {norm_trigger}"

    explicit_targets: List[str] = []
    for tok in split_csv_args(to or []):
        r = normalize_role(tok)
        if not r:
            print(f"ERROR: Unknown --to role '{tok}'.", file=sys.stderr)
            return 2, "error"
        if r != from_role and r != "GM" and r not in explicit_targets:
            explicit_targets.append(r)

    board_context_bits: List[str] = []
    defender_sides: List[str] = []
    human_assumed_reasons: List[str] = []
    has_mercs: Optional[bool] = None
    has_haps_reg3: Optional[bool] = None
    live_map_checked = False
    eff_leader = bool(leader)
    high_stakes_move = False

    def _add_human_reason(reason: str) -> None:
        if reason and reason not in human_assumed_reasons:
            human_assumed_reasons.append(reason)

    if (dest or route_tokens) and not no_auto_targets:
        try:
            map_json = load_map_json()
            viewer = from_role if from_role in MAJOR_POWERS else "gm"
            code, live_map = http_request_status(
                "GET",
                base_url,
                "/api/map",
                params={"name": "Map", "viewer": viewer},
            )
            if code == 200 and live_map.get("ok"):
                live_map_checked = True
                sp_idx, sea_idx = get_space_lookup()
                land_triggers = ("move", "naval_transport", "assault", "field_battle_step1", "field_battle_combat")
                naval_move_triggers = ("naval_move", "naval_combat")

                # Auto-detect whether the active power's formation contains an army leader (for Gout)
                if not eff_leader and norm_trigger in ("move", "assault"):
                    check_raw = (
                        (route_tokens[0] if len(route_tokens) >= 2 else origin)
                        if norm_trigger == "move"
                        else (dest or (route_tokens[-1] if route_tokens else None))
                    )
                    if check_raw:
                        chk_sp, _ = resolve_space_name(check_raw, sp_idx, sea_idx)
                        if chk_sp:
                            decoded_chk, _ = decode_spaces(live_map, map_json)
                            diplo_chk = DiplomacyState.from_map(live_map)
                            allies_chk = diplo_chk.allies_of(from_role)
                            sp_chk = decoded_chk.get(chk_sp) or {}
                            for ldr_o in sp_chk.get("leaders") or []:
                                l_owner = ldr_o.get("owner")
                                if (l_owner == from_role or (l_owner and l_owner in allies_chk)) and get_leader_rating(ldr_o["name"])["type"] == "army":
                                    eff_leader = True
                                    break

                # Unify single-leg (origin, dest) as a 1-leg route with multi-leg `--route`
                legs: List[Tuple[Optional[str], str, bool]] = []
                naval_dest: Optional[str] = None
                piracy_sea: Optional[str] = None
                if len(route_tokens) >= 2 and norm_trigger == "move":
                    for i in range(len(route_tokens) - 1):
                        leg_orig, _ = resolve_space_name(route_tokens[i], sp_idx, sea_idx)
                        leg_dest, _ = resolve_space_name(route_tokens[i + 1], sp_idx, sea_idx)
                        if leg_dest:
                            legs.append((leg_orig, leg_dest, True))
                else:
                    dest_arg = dest or (route_tokens[-1] if route_tokens else "")
                    sp_name, sea_name = resolve_space_name(dest_arg, sp_idx, sea_idx)
                    if sp_name and norm_trigger in land_triggers:
                        # Rule 16.3 Step 3: Naval transport lands from sea, not by land road from origin port
                        leg_orig = None if norm_trigger == "naval_transport" else origin
                        legs.append((leg_orig, sp_name, False))
                    elif (sea_name or sp_name) and norm_trigger in naval_move_triggers:
                        naval_dest = sea_name or sp_name
                    elif sea_name and norm_trigger == "piracy":
                        piracy_sea = sea_name

                if legs:
                    mercs_any = False
                    haps3_any = False
                    spaces_meta = (map_json or {}).get("spaces") or {}
                    decoded_legs, _ = decode_spaces(live_map, map_json)
                    allies_legs = DiplomacyState.from_map(live_map).allies_of(from_role)
                    for leg_orig, leg_dest, tag_leg in legs:
                        info = compute_move_reactors(live_map, map_json, from_role, leg_dest, origin=leg_orig)
                        sp_meta = spaces_meta.get(leg_dest) or {}
                        dest_ctrl = (decoded_legs.get(leg_dest) or {}).get("controller")
                        is_non_friendly_dest = bool(dest_ctrl and dest_ctrl != from_role and dest_ctrl not in allies_legs)
                        if (
                            info.get("defenders")
                            or info.get("emptyEnemyFortController")
                            or (
                                is_non_friendly_dest
                                and (sp_meta.get("key") or sp_meta.get("capital") or sp_meta.get("electorate"))
                            )
                        ):
                            high_stakes_move = True
                        for d in info.get("defenders") or []:
                            if d["power"] != from_role and d["power"] not in defender_sides:
                                defender_sides.append(d["power"])
                        if info.get("emptyEnemyFortController") and info["emptyEnemyFortController"] not in defender_sides:
                            defender_sides.append(info["emptyEnemyFortController"])

                        if norm_trigger == "assault":
                            # Rule 15.1 Assault has NO intercept/avoid/withdraw — ONLY Response/Combat cards
                            # gated by `/api/reactions/eligible` (do not wake cardless defenders as board targets).
                            if info.get("defenders"):
                                def_desc = ", ".join(f"{x['power']}({x['units']})" for x in info["defenders"])
                                board_context_bits.append(f"Garrison in {leg_dest}: {def_desc}")
                            elif info.get("emptyEnemyFortController"):
                                board_context_bits.append(f"Empty enemy fort ({info['emptyEnemyFortController']})")
                            if human_power and human_power in defender_sides:
                                _add_human_reason("optional Response/Combat cards")
                        else:
                            for p in info.get("allTargetPowers") or []:
                                if p != from_role and p not in explicit_targets:
                                    explicit_targets.append(p)
                            if info.get("interceptors"):
                                int_desc = ", ".join(f"{x['power']}@{x['fromSpace']}({x['units']})" for x in info["interceptors"])
                                prefix = f"[{leg_dest}] Interceptors" if tag_leg else "Legal interceptors"
                                board_context_bits.append(f"{prefix}: {int_desc}")
                                if human_power and any(x["power"] == human_power for x in info["interceptors"]):
                                    _add_human_reason("optional interception")
                            if info.get("defenders"):
                                def_desc = ", ".join(f"{x['power']}({x['units']})" for x in info["defenders"])
                                prefix = f"[{leg_dest}] Defenders" if tag_leg else f"Defenders in {leg_dest}"
                                board_context_bits.append(f"{prefix}: {def_desc}")
                                if human_power and any(x["power"] == human_power for x in info["defenders"]):
                                    _add_human_reason("optional pre-move reactions")
                            elif info.get("emptyEnemyFortController"):
                                prefix = f"[{leg_dest}] Empty enemy fort" if tag_leg else "Empty enemy fort"
                                board_context_bits.append(f"{prefix} ({info['emptyEnemyFortController']})")
                                if human_power and info["emptyEnemyFortController"] == human_power:
                                    _add_human_reason("empty fort (optional Response)")
                        bfacts = compute_battle_react_facts(live_map, map_json, from_role, dest=leg_dest, origin=leg_orig)
                        mercs_any = mercs_any or bool(bfacts["hasMercs"])
                        haps3_any = haps3_any or bool(bfacts["hasHapsburgRegulars3"])
                    has_mercs = mercs_any
                    has_haps_reg3 = haps3_any
                elif naval_dest:
                    ninfo = compute_naval_move_reactors(live_map, map_json, from_role, naval_dest, origin=origin)
                    if norm_trigger == "naval_combat":
                        for d in ninfo.get("defenders") or []:
                            p = d["power"]
                            if p != from_role and p not in explicit_targets:
                                explicit_targets.append(p)
                            if p != from_role and p not in defender_sides:
                                defender_sides.append(p)
                    else:
                        for p in ninfo.get("allTargetPowers") or []:
                            if p != from_role and p not in explicit_targets:
                                explicit_targets.append(p)
                        for d in ninfo.get("defenders") or []:
                            if d["power"] != from_role and d["power"] not in defender_sides:
                                defender_sides.append(d["power"])
                    if ninfo.get("interceptors") and norm_trigger == "naval_move":
                        int_desc = ", ".join(f"{x['power']}@{x['fromLocation']}({x['units']})" for x in ninfo["interceptors"])
                        board_context_bits.append(f"Legal naval interceptors: {int_desc}")
                        if human_power and any(x["power"] == human_power for x in ninfo["interceptors"]):
                            _add_human_reason("optional naval interception")
                    if ninfo.get("defenders"):
                        def_desc = ", ".join(f"{x['power']}({x['units']})" for x in ninfo["defenders"])
                        board_context_bits.append(f"Enemy naval units in {naval_dest}: {def_desc}")
                        if human_power and norm_trigger == "naval_move" and any(x["power"] == human_power for x in ninfo["defenders"]):
                            _add_human_reason("pre-move reactions (Rule 16.1 Step 2 moves ships before Step 7 combat)")
                elif piracy_sea:
                    # Rule 16.4: Pre-roll Piracy has NO board interception/avoid — only optional Foul Weather.
                    target_arg = explicit_targets[0] if explicit_targets else None
                    pinfo = compute_piracy_info(live_map, map_json, piracy_sea, target_power=target_arg)
                    board_context_bits.append(f"Anti-piracy={pinfo['antiPiracyDice']}d6")
                    if human_power and human_power in explicit_targets:
                        _add_human_reason("optional Foul Weather")
        except Exception as e:
            print(f"WARN: Auto-target map check failed ({e}); continuing with explicit targets.", file=sys.stderr)

    explicit_targets = [p for p in MAJOR_POWERS if p in explicit_targets]

    eff_combat_sides: List[str] = []
    for tok in split_csv_args(combat_sides or []):
        r = normalize_role(tok)
        if r and r not in eff_combat_sides:
            eff_combat_sides.append(r)
    if not eff_combat_sides and norm_trigger in ("field_battle_combat", "field_battle_post", "naval_combat", "naval_combat_post", "assault"):
        for s in list(explicit_targets) + list(defender_sides):
            if s not in eff_combat_sides:
                eff_combat_sides.append(s)
        if from_role in MAJOR_POWERS and from_role not in eff_combat_sides:
            eff_combat_sides.append(from_role)

    runtime = load_runtime(path, session)
    exclude_cards_by_side = _evaluate_watch_exclusions(runtime, from_role)

    gate_payload: Dict[str, object] = {
        "trigger": norm_trigger,
        "actor": from_role,
        "hasLeader": eff_leader,
        "isMandatory": bool(mandatory),
        "isNonPapalHome": bool(non_papal_home),
        "includeAttacker": bool(include_attacker),
        "includeHalleys": bool(include_halleys),
    }
    if eff_combat_sides:
        gate_payload["combatSides"] = eff_combat_sides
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

    # Never let `pass-impulse` silence Response holders on high-stakes moves
    # (entering an enemy-occupied space, enemy fort, key, capital, or electorate).
    impulse_passers = (
        set(get_impulse_passers(runtime, from_role))
        if (norm_trigger in IMPULSE_OPT_OUT_TRIGGERS and not high_stakes_move)
        else set()
    )

    secret_targets: List[str] = []
    if not board_only:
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

    all_targets = [p for p in MAJOR_POWERS if (p in explicit_targets or p in secret_targets) and p in panes and p != human_power]
    explicit_ai = [p for p in explicit_targets if p in panes and p != human_power]
    secret_ai = [p for p in secret_targets if p in panes and p != human_power]

    should_escalate_human = bool(
        human_power
        and from_role != "GM"
        and (
            include_human
            or (human_power in explicit_targets and norm_trigger not in OPTIMISTIC_HUMAN_TRIGGERS)
        )
    )
    human_optimistic = bool(
        human_power
        and from_role != "GM"
        and not should_escalate_human
        and norm_trigger in OPTIMISTIC_HUMAN_TRIGGERS
        and (
            human_power in explicit_targets
            or (norm_trigger == "assault" and human_power in defender_sides)
            or bool(human_assumed_reasons)
        )
    )
    if human_optimistic and not human_assumed_reasons:
        if norm_trigger == "assault":
            _add_human_reason("optional Response/Combat cards")
        elif norm_trigger == "piracy":
            _add_human_reason("optional Foul Weather")
        elif norm_trigger == "charles_transfer":
            _add_human_reason("optional Gout")
        else:
            _add_human_reason("optional pre-move reactions")

    if clean_announce and not dry_run:
        act_body = clean_announce
        if human_optimistic and human_power:
            low_ann = act_body.lower()
            if "best-effort" not in low_ann and "/pause" not in low_ann:
                act_body = (
                    f"{act_body.rstrip()} [best-effort: assumed {human_power} (Human) default-passes "
                    f"{', '.join(human_assumed_reasons)}; /pause to intervene]"
                )
        chat_msg = (
            act_body
            if act_body.upper().startswith(("[ACT]", "[INFO]", "[LOG]"))
            else f"[ACT] {act_body}"
        )
        try:
            http_request_status("POST", base_url, "/api/chat", payload={"actor": from_role, "message": chat_msg})
        except Exception as e:
            print(f"WARN: Could not post [ACT] VASSAL chat announcement: {e}", file=sys.stderr)

    if human_optimistic and not dry_run:
        append_chronicle_event(
            path,
            session,
            {
                "kind": "best_effort_human",
                "actor": from_role,
                "human": human_power,
                "trigger": norm_trigger,
                "label": clean_label,
                "assumed": list(human_assumed_reasons),
            },
            runtime=runtime,
        )

    ctx_str = (" | " + "; ".join(board_context_bits)) if board_context_bits else ""
    body_desc = clean_announce or prompt_note or clean_label
    extra_q = (
        f" {prompt_note}"
        if (clean_announce and prompt_note and norm_key(prompt_note) != norm_key(clean_announce))
        else ""
    )

    def _end_punct(text: str) -> str:
        t = text.rstrip()
        return t if (not t or t[-1] in ".!?") else f"{t}."

    def _build_deliveries(reply_owner_role: str) -> List[Tuple[str, str, str]]:
        out: List[Tuple[str, str, str]] = []
        reply_cmd = f"./his send --to {reply_owner_role}"
        for role in all_targets:
            is_explicit = role in explicit_ai
            hint = _react_reply_hint(norm_trigger, is_explicit, reply_cmd)
            if is_explicit:
                msg_txt = f"[REACT from {from_role} | {clean_label}] {_end_punct(body_desc + ctx_str)}{extra_q} {hint}"
            else:
                msg_txt = f"[RESPONSE CHECK from {from_role} | {clean_label}] {_end_punct(body_desc)}{extra_q} {hint}"
            out.append((role, panes[role], msg_txt))
        return out

    if should_escalate_human:
        # Pause active-turn watchdog while GM & Human handle the escalation (preserve impulse ledger)
        # AND run any parallel AI board/response gate owned by GM so active AI never wakes early.
        if not dry_run:
            try:
                with runtime_lock(path):
                    fresh_rt = load_runtime(path, session)
                    pause_active_power(fresh_rt, from_role)
                    if all_targets:
                        open_barrier(
                            fresh_rt,
                            kind="react",
                            owner="GM",
                            label=clean_label,
                            trigger=norm_trigger,
                            event_card=event_card,
                            explicit_targets=explicit_ai,
                            secret_targets=secret_ai,
                            mask_secret_passes=True,
                            order=all_targets,
                            timeout_sec=max(15.0, float(timeout)),
                            interrupt_on_action=bool(interrupt_on_action),
                        )
                    save_runtime_atomic(path, fresh_rt)
            except Exception:
                pass

        if all_targets:
            ai_deliveries = _build_deliveries("GM")
            deliver_tmux(
                ai_deliveries,
                enter_delay_sec=enter_delay,
                dry_run=dry_run,
                session_path=path,
                quiet_roles=set(secret_ai),
            )

        gm_target = panes.get("GM")
        ctx_txt = " | ".join(board_context_bits)
        summary_txt = clean_announce or prompt_note or clean_label
        if all_targets:
            ai_status = (
                f" Parallel AI gate opened (owned by GM; board AIs: {', '.join(explicit_ai) or 'none'} — "
                f"GM will receive [REACT COMPLETE] automatically while {from_role} holds)."
            )
        elif board_only:
            ai_status = ""
        else:
            ai_status = " AI responses: ALL CLEAR (0 eligible AI cards — only Human decision needed)."

        esc_msg = (
            f"[REACT ESCALATION: {clean_label}] {from_role} triggers '{norm_trigger}': {summary_txt}"
            + (f" ({ctx_txt})" if ctx_txt else "")
            + f" — Human power {human_power} is directly involved (board targets: {', '.join(explicit_targets) or human_power})."
            + ai_status
        )
        if gm_target:
            deliver_tmux([("GM", gm_target, esc_msg)], enter_delay_sec=enter_delay, dry_run=dry_run, session_path=path)
        print(f"[ESCALATED TO GM] Human power {human_power} is directly involved in '{clean_label}' — GM notified; hold for GM cue.")
        return 0, ("dry_run" if dry_run else "escalated")

    if not all_targets:
        if human_optimistic and human_power:
            print(
                f"[ALL CLEAR (BEST-EFFORT)] '{clean_label}' ({norm_trigger}): 0 AI targets; "
                f"assumed {human_power} (Human) default-passes {', '.join(human_assumed_reasons)} — "
                "proceed immediately! (GM can backtrack if Human intervenes.)"
            )
        else:
            print(f"[ALL CLEAR] '{clean_label}' ({norm_trigger}): 0 board targets and 0 eligible AI responses — proceed immediately!")
        return 0, ("dry_run" if dry_run else "all_clear")

    reply_owner = from_role if from_role in panes else "GM"
    deliveries = _build_deliveries(reply_owner)
    eff_wait = (
        False
        if dry_run
        else (bool(session.get("syncReact", False)) if wait is None else bool(wait))
    )

    if not dry_run:
        with runtime_lock(path):
            fresh_rt = load_runtime(path, session)
            open_barrier(
                fresh_rt,
                kind="react",
                owner=reply_owner,
                label=clean_label,
                trigger=norm_trigger,
                event_card=event_card,
                explicit_targets=explicit_ai,
                secret_targets=secret_ai,
                mask_secret_passes=True,
                order=all_targets,
                timeout_sec=max(15.0, float(timeout)),
                interrupt_on_action=bool(interrupt_on_action),
                sync_wait=eff_wait,
            )
            save_runtime_atomic(path, fresh_rt)
        append_chronicle_event(
            path,
            session,
            {
                "kind": "react_open",
                "actor": from_role,
                "trigger": norm_trigger,
                "label": clean_label,
                "boardTargets": explicit_ai,
                "secretTargetCount": len(secret_ai),
                "syncWait": eff_wait,
            },
            runtime=runtime,
        )

    # CRITICAL FOG-OF-WAR MASK: never echo secret_ai target names to caller stdout!
    errors = deliver_tmux(
        deliveries,
        enter_delay_sec=enter_delay,
        dry_run=dry_run,
        session_path=path,
        quiet_roles=set(secret_ai),
    )
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1, "error"

    board_str = ", ".join(explicit_ai) if explicit_ai else "none"
    if eff_wait:
        deadline = time.monotonic() + max(1.0, float(wait_timeout))
        while time.monotonic() < deadline:
            time.sleep(0.25)
            with runtime_lock(path):
                poll_rt = load_runtime(path, session)
                sync_res = pop_sync_barrier_result(poll_rt, reply_owner)
                if sync_res is not None:
                    save_runtime_atomic(path, poll_rt)
                    print(sync_res.get("summary") or f"[REACT COMPLETE: {clean_label}]")
                    outcome = "all_clear" if sync_res.get("allPassed") else "interrupted"
                    return 0, outcome
                live_b = (poll_rt.get("barriers") or {}).get(reply_owner)
                if not isinstance(live_b, dict) or live_b.get("kind") != "react":
                    # Barrier was externally cancelled/flushed/expired
                    print(f"[WAITING] Reaction window '{clean_label}' closed externally.")
                    return 0, "waiting"
        # Timeout elapsed -> gracefully downgrade to async tmux delivery
        with runtime_lock(path):
            poll_rt = load_runtime(path, session)
            sync_res = pop_sync_barrier_result(poll_rt, reply_owner)
            if sync_res is not None:
                save_runtime_atomic(path, poll_rt)
                print(sync_res.get("summary") or f"[REACT COMPLETE: {clean_label}]")
                outcome = "all_clear" if sync_res.get("allPassed") else "interrupted"
                return 0, outcome
            if clear_barrier_sync_wait(poll_rt, reply_owner):
                save_runtime_atomic(path, poll_rt)
        print(
            f"[WAITING] Reaction window '{clean_label}' still open after {int(wait_timeout)}s "
            f"(board targets: {board_str}; response gate active) — {reply_owner} will wake via tmux once replies complete."
        )
        return 0, "waiting"

    print(
        f"[WAITING] Reaction window '{clean_label}' opened (board targets: {board_str}; response gate active) — "
        f"{reply_owner} will wake once replies complete."
    )
    return 0, ("dry_run" if dry_run else "waiting")


# ==================== Subcommand Handlers ====================

def cmd_init(args: argparse.Namespace, ctx: CliContext) -> int:
    on_deck_on = not bool(getattr(args, "no_on_deck", False))
    return init_session(
        ctx,
        pane_specs=args.pane,
        human=args.human,
        human_name=args.human_name,
        saves_dir=args.saves_dir,
        memory_dir=args.memory_dir,
        on_deck=on_deck_on,
        on_deck_depth=int(getattr(args, "on_deck_depth", DEFAULT_ON_DECK_DEPTH) or DEFAULT_ON_DECK_DEPTH),
        sync_react=bool(getattr(args, "sync_react", False)),
        parallel_religion=(not bool(getattr(args, "no_parallel_religion", False))),
        no_verify=bool(args.no_verify),
        no_tag=bool(args.no_tag),
    )


def cmd_tag(args: argparse.Namespace, ctx: CliContext) -> int:
    path, session = require_session(ctx)
    panes = normalize_panes(session)
    if not panes:
        print(f"ERROR: No panes registered in {path}.", file=sys.stderr)
        return 2
    errors = refresh_session_pane_meta(path, session, panes)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    print(f"Applied color-coded tmux pane banners for {len(panes)} role(s): {', '.join(panes.keys())}")
    return 0


def cmd_session_status(args: argparse.Namespace, ctx: CliContext) -> int:
    path, session = require_session(ctx)
    runtime = load_runtime(path, session)
    caller_role, caller_src = ctx.caller_role, ctx.caller_source

    if ctx.as_json:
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
            "parallelReligion": bool(session.get("parallelReligion", True)),
            "parallel": runtime.get("parallel"),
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

    middle_lines = [f"Saves dir:      {session.get('savesDir', 'saves')}"]
    mem_dir = effective_memory_dir(session, runtime)
    if mem_dir:
        middle_lines.append(f"Memory dir:     {mem_dir}")
    if session.get("onDeck"):
        od_depth = resolve_on_deck_config(session)[1]
        prepped = sorted((runtime.get("onDeckPrepped") or {}).keys())
        prep_s = f" (prepped: {', '.join(prepped)})" if prepped else ""
        middle_lines.append(f"On-deck prep:   enabled (depth={od_depth}){prep_s}")
    if session.get("syncReact"):
        middle_lines.append("Sync react:     enabled")
    if not session.get("parallelReligion", True):
        middle_lines.append("Parallel rel:   disabled")
    for line in format_runtime_status_lines(runtime, compact=False, middle_lines=middle_lines):
        print(line)

    qitems = peek_gm_queue(gm_queue_path_for(path))
    if qitems:
        print(f"GM inbox queue: {len(qitems)} deferred message(s)")
    print("Panes:")
    harnesses = session.get("harnesses") or {}
    for role, target in (session.get("panes") or {}).items():
        h_s = f" [{harnesses[role]}]" if role in harnesses else ""
        print(f"  {role:<12} -> {target}{h_s}")
    return 0


def cmd_bootstrap(args: argparse.Namespace, ctx: CliContext) -> int:
    """
    One-command Turn 1 bootstrap:
      1. Detect human power from `/api/health` (or `--human`).
      2. Split `--window` into 5 tiled panes in repo root.
      3. Launch chosen harness(es) with `HIS_ROLE=<Power>` exported.
      4. Wait for TUI readiness, write `.his-session.json`, tag panes, and optionally brief AIs.
    """
    url = ctx.base_url
    human_power = normalize_role(args.human) if args.human else detect_human_power(url)
    ai_powers = [p for p in MAJOR_POWERS if p != human_power]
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
        proc = run_tmux("display-message", "-p", "#{session_name}:#{window_index}.#{pane_index}")
        if proc.returncode == 0 and proc.stdout.strip():
            gm_pane = proc.stdout.strip()
    if not gm_pane:
        gm_pane = "<current-gm-pane>"

    root_dir = repo_root()
    if args.dry_run:
        print(f"[DRY-RUN] Bootstrap window={args.window} | human={human_power} | GM={gm_pane}")
        for idx, p in enumerate(ai_powers, start=1):
            cmd_s = _relaunch_cmd_for_harness(
                harness_map[p],
                p,
                root_dir,
                agy_cmd=args.agy_cmd,
                codex_cmd=args.codex_cmd,
                claude_cmd=args.claude_cmd,
            )
            print(f"  Pane {idx} -> {p:<11} ({harness_map[p]}): {cmd_s}")
        print(f"[DRY-RUN] Would run `./his init`, `./his tag`, and brief={not args.no_brief} (with_strategy={args.with_strategy}).")
        return 0

    lp = run_tmux("list-panes", "-t", args.window, "-F", "#{session_name}:#{window_index}.#{pane_index}")
    if lp.returncode != 0:
        print(f"ERROR: Could not inspect tmux window '{args.window}': {lp.stderr.strip()}", file=sys.stderr)
        return 1
    existing_panes = [ln.strip() for ln in lp.stdout.splitlines() if ln.strip()]
    while len(existing_panes) < 5:
        sp_proc = run_tmux("split-window", "-t", args.window, "-c", root_dir)
        if sp_proc.returncode != 0:
            print(f"ERROR: tmux split-window failed: {sp_proc.stderr.strip()}", file=sys.stderr)
            return 1
        run_tmux("select-layout", "-t", args.window, "tiled")
        lp = run_tmux("list-panes", "-t", args.window, "-F", "#{session_name}:#{window_index}.#{pane_index}")
        existing_panes = [ln.strip() for ln in lp.stdout.splitlines() if ln.strip()]

    run_tmux("select-layout", "-t", args.window, "tiled")
    assigned_panes: Dict[str, str] = {"GM": gm_pane}
    launch_deliveries: List[Tuple[str, str, str]] = []
    for p, target in zip(ai_powers, existing_panes[:5]):
        assigned_panes[p] = target
        cmd_now = get_pane_command(target).lower()
        if cmd_now in SHELL_COMMANDS:
            launch_cmd = _relaunch_cmd_for_harness(
                harness_map[p],
                p,
                root_dir,
                agy_cmd=args.agy_cmd,
                codex_cmd=args.codex_cmd,
                claude_cmd=args.claude_cmd,
            )
            if launch_cmd:
                launch_deliveries.append((p, target, launch_cmd))

    if launch_deliveries:
        errs = deliver_tmux(launch_deliveries, enter_delay_sec=0.15, dry_run=False)
        for e in errs:
            print(f"WARN: {e}", file=sys.stderr)
        pending = {p: (assigned_panes[p], harness_map[p]) for p, _, _ in launch_deliveries}
        timed_out = wait_for_tuis(pending, args.boot_wait)
        if timed_out:
            print(f"WARN: Timed out waiting for TUI readiness on: {', '.join(timed_out.keys())}", file=sys.stderr)

    rc = init_session(
        ctx,
        pane_specs=[f"{r}={t}" for r, t in assigned_panes.items()],
        human=human_power,
        human_name=args.human_name,
        saves_dir=args.saves_dir,
        memory_dir=args.memory_dir,
        on_deck=(not bool(getattr(args, "no_on_deck", False))),
        on_deck_depth=int(getattr(args, "on_deck_depth", DEFAULT_ON_DECK_DEPTH) or DEFAULT_ON_DECK_DEPTH),
        sync_react=bool(getattr(args, "sync_react", False)),
        parallel_religion=(not bool(getattr(args, "no_parallel_religion", False))),
        no_verify=False,
        no_tag=False,
        url=url,
    )
    if rc != 0:
        return rc

    if not args.no_brief:
        path, session = require_session(ctx)
        runtime = load_runtime(path, session)
        mem_dir = effective_memory_dir(session, runtime, args.memory_dir)
        errs = deliver_briefs(
            path,
            session,
            assigned_panes,
            ai_powers,
            turn=1,
            mem_dir=mem_dir,
            with_strategy=bool(args.with_strategy),
            poll_ready=bool(args.poll_ready),
            extra_note=args.note or "",
            enter_delay=args.enter_delay,
            dry_run=False,
            barrier_label="Turn 1 strategy" if args.with_strategy else "Turn 1 ready",
        )
        for e in errs:
            print(f"WARN: {e}", file=sys.stderr)
        print(f"Bootstrapped and briefed 5 Power AIs: {', '.join(ai_powers)}.")
    print("Next: ensure `python3 vassal-bridge/chat_watcher.py` is running in the background.")
    return 0


def cmd_diplomacy(args: argparse.Namespace, ctx: CliContext) -> int:
    path, session = require_session(ctx)

    if args.state in ("open", "close"):
        if ctx.caller_role and ctx.caller_role != "GM":
            print(f"ERROR: Only GM can run `./his diplomacy {args.state}`.", file=sys.stderr)
            return 2
        with runtime_lock(path):
            runtime = load_runtime(path, session)
            is_open = args.state == "open"
            runtime["diplomacyOpen"] = is_open
            runtime["diplomacyDone"] = []
            runtime["diplomacyWarned60"] = False
            if is_open:
                transition_runtime_phase(runtime, "diplomacy")
                duration = (
                    max(0.0, float(args.seconds))
                    if args.seconds is not None
                    else max(0.0, float(args.minutes) * 60.0)
                )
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
            base_url = str(session.get("url") or ctx.base_url or DEFAULT_URL).rstrip("/")
            auto_checkpoint_save(base_url, "post-diplomacy", path)
        print(f"Diplomacy Negotiation Segment is now {status} [{runtime_path_for(path)}]")
        return 0

    from_role = resolve_sender_role(args.sender, ctx, allow_gm=False)
    if not from_role:
        print("ERROR: Provide --from <MajorPower> (or run inside a power pane with HIS_ROLE).", file=sys.stderr)
        return 2

    notify_gm: Optional[Tuple[str, str]] = None
    with runtime_lock(path):
        runtime = load_runtime(path, session)
        panes = normalize_panes(session)
        if not runtime.get("diplomacyOpen"):
            print("Diplomacy Negotiation Segment is already closed.")
            return 0
        ai_powers = [p for p in MAJOR_POWERS if p in panes]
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


def cmd_poll(args: argparse.Namespace, ctx: CliContext) -> int:
    sub_tokens = [m.strip() for m in args.message if m.strip()]

    if not args.to and len(sub_tokens) == 1 and sub_tokens[0].lower() in ("status", "cancel", "flush"):
        return manage_barrier(sub_tokens[0].lower(), ctx, "poll", args.enter_delay, args.dry_run)

    if args.stdin or (args.message == ["-"]):
        message = sys.stdin.read()
    else:
        message = " ".join(args.message)
    message = sanitize_single_line(message)
    if not message:
        print("ERROR: Poll message cannot be empty (or use `./his poll status|cancel|flush`).", file=sys.stderr)
        return 2

    path, session = require_session(ctx)
    replaced_label: Optional[str] = None
    with runtime_lock(path):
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


def _cue_turn_file_update(args: argparse.Namespace, ctx: CliContext, *, mode: str) -> int:
    if args.turn < 1:
        print("ERROR: --turn must be >= 1.", file=sys.stderr)
        return 2
    path, session = require_session(ctx)
    with runtime_lock(path):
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
                guide = STRATEGY_GUIDES.get(role, "player-aids/strategy/")
                if args.turn == 1:
                    review_clause = (
                        f"run `./his sitrep` and ensure you have read the entire ruleset (rules/01-introduction.md–rules/23-victory.md + rules/tables.md), "
                        f"player-aids/README.md, and all guides in player-aids/strategy/ (especially {guide}), "
                        f"then carefully write {strat_path}"
                    )
                else:
                    review_clause = (
                        f"run `./his sitrep` and review {strat_path}, {mem_dir}/{role}/turn-{args.turn - 1}.md, "
                        f"player-aids/README.md, all guides in player-aids/strategy/ (especially {guide}), and the ruleset, "
                        f"then carefully update {strat_path}"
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


def cmd_memory(args: argparse.Namespace, ctx: CliContext) -> int:
    return _cue_turn_file_update(args, ctx, mode="memory")


def cmd_strategy(args: argparse.Namespace, ctx: CliContext) -> int:
    return _cue_turn_file_update(args, ctx, mode="strategy")


def cmd_reset(args: argparse.Namespace, ctx: CliContext) -> int:
    return reset_panes(
        ctx,
        turn=args.turn,
        memory_dir=args.memory_dir,
        powers=args.powers,
        harness=args.harness,
        agy_cmd=args.agy_cmd,
        codex_cmd=args.codex_cmd,
        claude_cmd=args.claude_cmd,
        wait=float(args.wait),
        boot_wait=float(args.boot_wait),
        note=args.note or "",
        no_brief=bool(args.no_brief),
        with_strategy=bool(args.with_strategy),
        poll_ready=bool(args.poll_ready),
        enter_delay=args.enter_delay,
        dry_run=bool(args.dry_run),
    )


def cmd_watch(args: argparse.Namespace, ctx: CliContext) -> int:
    """Manage private per-power standing Response card watch filters (zero fog-of-war leak)."""
    path, session = require_session(ctx)
    power = resolve_sender_role(args.sender, ctx, allow_gm=False)
    if not power:
        print("ERROR: Provide --from <MajorPower> (or run inside a power pane with HIS_ROLE).", file=sys.stderr)
        return 2

    with runtime_lock(path):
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


def cmd_react(args: argparse.Namespace, ctx: CliContext) -> int:
    wait_arg: Optional[bool] = None
    if getattr(args, "wait", False):
        wait_arg = True
    elif getattr(args, "no_wait", False):
        wait_arg = False
    rc, _outcome = check_reactions(
        ctx,
        sender=args.sender,
        trigger=args.trigger,
        origin=args.origin,
        dest=args.dest,
        route=args.route,
        to=args.to,
        combat_sides=args.combat_sides,
        leader=bool(args.leader),
        mandatory=bool(args.mandatory),
        non_papal_home=bool(args.non_papal_home),
        include_attacker=bool(args.include_attacker),
        include_halleys=bool(args.include_halleys),
        include_human=bool(args.include_human),
        no_auto_targets=bool(args.no_auto_targets),
        board_only=bool(args.board_only),
        label=args.label,
        announce=args.announce,
        interrupt_on_action=bool(args.interrupt_on_action),
        timeout=float(args.timeout),
        wait=wait_arg,
        wait_timeout=float(getattr(args, "wait_timeout", 90.0) or 90.0),
        enter_delay=args.enter_delay,
        dry_run=bool(args.dry_run),
        message=args.message,
    )
    return rc


def cmd_on_deck(args: argparse.Namespace, ctx: CliContext) -> int:
    """[GM] Live toggle / configure pipelined off-turn `[ON-DECK]` pre-thinking for the active session."""
    path, session = require_session(ctx)
    action = (getattr(args, "action", None) or "status").strip().lower()
    on_deck_enabled, on_deck_depth = resolve_on_deck_config(session)

    if action == "status":
        rt = load_runtime(path, session)
        prepped = rt.get("onDeckPrepped") or {}
        if ctx.as_json:
            print(json.dumps({
                "onDeck": on_deck_enabled,
                "onDeckDepth": on_deck_depth,
                "syncReact": bool(session.get("syncReact", False)),
                "prepped": prepped,
            }, indent=2))
            return 0
        print(f"On-deck prep: {'enabled' if on_deck_enabled else 'disabled'} (depth={on_deck_depth})")
        print(f"Sync react:   {'enabled' if session.get('syncReact') else 'disabled'}")
        if prepped:
            bits = [f"{p} (phase={v.get('phase')})" for p, v in sorted(prepped.items())]
            print("Prepped now:  " + ", ".join(bits))
        else:
            print("Prepped now:  (none)")
        return 0

    if not is_gm_caller(ctx):
        raise PermissionError(f"GM-only control: Power AI ({ctx.caller_role}) cannot modify on-deck settings.")

    if action == "clear":
        with runtime_lock(path):
            rt = load_runtime(path, session)
            rt["onDeckPrepped"] = {}
            rt["onDeckPower"] = None
            save_runtime_atomic(path, rt)
        print("Cleared onDeckPrepped state.")
        return 0

    if action == "on":
        session["onDeck"] = True
        if args.value is not None:
            session["onDeckDepth"] = max(1, min(int(args.value), MAX_ON_DECK_DEPTH))
        elif "onDeckDepth" not in session:
            session["onDeckDepth"] = DEFAULT_ON_DECK_DEPTH
    elif action == "off":
        session["onDeck"] = False
    elif action == "depth":
        if args.value is None:
            print(f"ERROR: Provide a depth between 1 and {MAX_ON_DECK_DEPTH} (e.g. `./his on-deck depth 2`).", file=sys.stderr)
            return 2
        session["onDeck"] = True
        session["onDeckDepth"] = max(1, min(int(args.value), MAX_ON_DECK_DEPTH))
    elif action == "sync-react":
        val_s = str(args.value or "on").strip().lower()
        session["syncReact"] = val_s in ("on", "true", "1", "yes")
    atomic_write_json(path, session, prefix=".his-session.")
    new_en, new_d = resolve_on_deck_config(session)
    print(f"Updated {path}: onDeck={new_en}, onDeckDepth={new_d}, syncReact={bool(session.get('syncReact', False))}")
    return 0


def cmd_reveal(args: argparse.Namespace, ctx: CliContext) -> int:
    """
    Rule 9.1 verifiable private card reveal: confirms the caller actually holds `<card>`
    in VASSAL and sends a bridge-verified private message to `--to <Power(s)>`.
    """
    path, session = require_session(ctx)
    panes = normalize_panes(session)
    human_power = normalize_role(session.get("humanPower"))
    from_role = resolve_sender_role(args.sender, ctx, allow_gm=False)
    if not from_role or from_role not in MAJOR_POWERS:
        print("ERROR: Provide --from <MajorPower> (or run inside a power pane with HIS_ROLE).", file=sys.stderr)
        return 2

    recipient_roles, err = expand_recipients(
        args.to, panes, from_role=from_role, human_power=human_power, include_human_in_all=True
    )
    if err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 2
    recipient_roles = [r for r in recipient_roles if r != from_role]
    if not recipient_roles:
        print("ERROR: Specify at least one other power via --to <Power>.", file=sys.stderr)
        return 2

    force, _free, override_reason = resolve_override(args, ctx)
    rt = load_runtime(path, session)
    diplo_open = bool(rt.get("diplomacyOpen", False))
    if not diplo_open and not force:
        print(
            "BLOCKED: Private card reveals (`./his reveal`) are only allowed during the "
            "Diplomacy Negotiation Segment (Rule 9.1; diplomacyOpen=false). "
            "Talk publicly via `./his chat \"...\"` or pass `--override \"<reason>\"` if an event requires a reveal.",
            file=sys.stderr,
        )
        return 3

    hand_resp = http_get_json(ctx.base_url, "/api/hand", {"side": from_role, "viewer": ctx.viewer})
    matched = match_hand_card(args.card, hand_resp.get("pieces") or [])
    info = matched["info"]
    num_s = f"#{info['number']}" if info.get("number") is not None else "#?"
    cp_s = f"{info['cp']} CP" if info.get("cp") is not None else "no CP"
    cat_s = str(info.get("category") or "Event")
    text_s = sanitize_single_line(str(info.get("text") or ""))
    note_s = sanitize_single_line(" ".join(args.note or []))
    note_part = f" | Note: {note_s}" if note_s else ""

    deliveries: List[Tuple[str, str, str]] = []
    for role in recipient_roles:
        body = (
            f"[VERIFIED CARD REVEAL: {from_role} -> {role}] "
            f"{from_role} holds {num_s} {info['title']} ({cp_s}, {cat_s})"
            + (f' — "{text_s}"' if text_s else "")
            + note_part
        )
        if role in panes:
            deliveries.append((role, panes[role], body))
        elif human_power and role == human_power and "GM" in panes:
            deliveries.append((f"{human_power} via GM", panes["GM"], body))
        else:
            print(f"ERROR: No tmux pane registered for '{role}' in {path}.", file=sys.stderr)
            return 2

    if args.dry_run:
        for role, _tgt, msg in deliveries:
            print(f"[DRY-RUN] -> {role}: {msg}")
        return 0

    errors = deliver_tmux(
        deliveries,
        enter_delay_sec=args.enter_delay,
        dry_run=False,
        session_path=path,
        guard_ai_input=True,
    )
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    # Re-open diplomacyDone for recipients who just received a verified reveal during Diplomacy
    if diplo_open:
        with runtime_lock(path):
            fresh_rt = load_runtime(path, session)
            if fresh_rt.get("diplomacyOpen"):
                ddone = list(fresh_rt.get("diplomacyDone") or [])
                changed = False
                for r in recipient_roles:
                    if r in ddone:
                        ddone.remove(r)
                        changed = True
                if changed:
                    fresh_rt["diplomacyDone"] = ddone
                    save_runtime_atomic(path, fresh_rt)

    emit_override_audit(ctx, "reveal", override_reason, power=from_role)
    append_chronicle_event(
        path,
        session,
        {
            "kind": "card_reveal",
            "from": from_role,
            "to": recipient_roles,
            "cardNumber": info.get("number"),
            "cardTitle": info.get("title"),
            "diplomacyOpen": diplo_open,
            "note": note_s,
        },
        runtime=rt,
    )
    print(f"Verified reveal sent ({from_role} -> {', '.join(recipient_roles)}): {num_s} {info['title']} ({cp_s}, {cat_s})")
    return 0


def deliver_parallel_ottoman_launch(
    activated: dict,
    *,
    panes: Dict[str, str],
    human_power: Optional[str],
    base_url: str,
    session_path: str,
    enter_delay: Optional[float] = None,
    dry_run: bool = False,
) -> List[str]:
    """Post silent [ACT] notice and wake Ottoman (or GM if Human plays Ottoman) in parallel."""
    rel_powers = list(activated.get("relPowers") or RELIGION_PARALLEL_POWERS)
    rel_cur = activated.get("religionCurrent")
    ott_hist = list(activated.get("ottomanHistory") or [])
    rel_lbl = " & ".join(rel_powers)
    if not dry_run:
        post_act_silent(
            base_url,
            "GM",
            f"Parallel impulse active: {rel_lbl} confirmed religious-only — Ottoman taking impulse in parallel!",
        )
    if human_power == "Ottoman" or "Ottoman" not in panes:
        if "GM" not in panes:
            return []
        msg = format_parallel_ottoman_message(
            rel_powers=rel_powers,
            religion_current=rel_cur,
            ottoman_history=ott_hist,
            for_human=True,
        )
        return deliver_tmux(
            [("GM", panes["GM"], msg)],
            enter_delay_sec=enter_delay,
            dry_run=dry_run,
            session_path=session_path,
        )
    msg = format_parallel_ottoman_message(
        rel_powers=rel_powers,
        religion_current=rel_cur,
        ottoman_history=ott_hist,
        for_human=False,
    )
    return deliver_tmux(
        [("Ottoman", panes["Ottoman"], msg)],
        enter_delay_sec=enter_delay,
        dry_run=dry_run,
        session_path=session_path,
    )


def handle_parallel_check_decision(
    path: str,
    session: dict,
    *,
    from_role: str,
    decision: str,
    note: str = "",
    base_url: str,
    enter_delay: Optional[float] = None,
    dry_run: bool = False,
) -> int:
    """Record a `religious` or `sequential` reply to `parallel_check` and wake Ottoman if all confirmed."""
    panes = normalize_panes(session)
    human_power = normalize_role(session.get("humanPower"))
    if dry_run:
        print(f"[DRY-RUN] Parallel check reply {from_role}: {decision}" + (f" ({note})" if note else ""))
        return 0

    parallel_on_deck_deliveries: List[Tuple[str, str, str]] = []
    on_deck_enabled, on_deck_depth = resolve_on_deck_config(session)
    with runtime_lock(path):
        fresh_rt = load_runtime(path, session)
        res = record_parallel_check_reply(fresh_rt, from_role, decision, note=note)
        if res["status"] == "activated":
            consume_on_deck_prepped(fresh_rt, "Ottoman", phase="action")
            if on_deck_enabled:
                hand_counts = fetch_hand_counts(base_url, viewer=from_role)
                parallel_on_deck_deliveries = plan_on_deck_dispatches(
                    fresh_rt,
                    anchor_power="Ottoman",
                    active_label="Papacy/Protestant || Ottoman",
                    phase="action",
                    human_power=human_power,
                    panes=panes,
                    hand_counts=hand_counts,
                    consecutive_passes=0,
                    depth=on_deck_depth,
                    exclude_powers=("Papacy", "Protestant", "Ottoman"),
                )
        if res["status"] in ("sequential", "waiting", "activated"):
            save_runtime_atomic(path, fresh_rt)

    st = res["status"]
    if st in ("closed", "not_pending"):
        print("Parallel check is already closed (resolved sequentially or already active) — no action needed.")
        return 0

    if st == "sequential":
        post_act_silent(
            base_url,
            "GM",
            f"Parallel check resolved sequentially ({from_role} may take non-religious action) — Ottoman waits for Protestant.",
        )
        if res.get("wasActive"):
            print("Parallel check resolved sequentially — Ottoman will wait; continue your impulse normally.")
        else:
            print("Parallel check resolved sequentially — Ottoman will wait; stand by for your baton.")
        return 0

    if st == "waiting":
        rem_str = ", ".join(res.get("pending") or [])
        if res.get("wasActive"):
            print(
                f"Recorded {from_role} religious-only confirmation (waiting on {rem_str} before launching Ottoman in parallel) "
                "— continue your impulse normally!"
            )
        else:
            print(
                f"Recorded {from_role} religious-only confirmation (waiting on {rem_str} before launching Ottoman in parallel) "
                "— stand by for your baton."
            )
        return 0

    # Activated! Wake Ottoman immediately in parallel (+ pre-warm post-Ottoman powers on-deck).
    errs = deliver_parallel_ottoman_launch(
        res,
        panes=panes,
        human_power=human_power,
        base_url=base_url,
        session_path=path,
        enter_delay=enter_delay,
        dry_run=False,
    )
    if errs:
        for e in errs:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    if parallel_on_deck_deliveries:
        deliver_tmux(
            parallel_on_deck_deliveries,
            enter_delay_sec=enter_delay,
            dry_run=False,
            session_path=path,
            quiet_roles={r for r, _, _ in parallel_on_deck_deliveries},
        )
        append_chronicle_event(
            path,
            session,
            {
                "kind": "on_deck",
                "phase": "action",
                "anchor": "Ottoman",
                "powers": [r for r, _, _ in parallel_on_deck_deliveries],
            },
        )
    if res.get("religionCurrent") == from_role:
        print(
            f"Recorded {from_role} religious-only confirmation — parallel mode ACTIVE! "
            "Ottoman woken in parallel; continue your impulse normally."
        )
    else:
        print(
            f"Recorded {from_role} religious-only confirmation — parallel mode ACTIVE! "
            "Ottoman woken in parallel; stand by for Papacy's baton."
        )
    return 0


def cmd_parallel(args: argparse.Namespace, ctx: CliContext) -> int:
    """[GM] Inspect or cancel an active religious-only parallel check or dual-lane parallel window."""
    path, session = require_session(ctx)
    action = (getattr(args, "action", None) or "status").strip().lower()
    base_url = str(session.get("url") or ctx.base_url or DEFAULT_URL).rstrip("/")

    if action == "status":
        rt = load_runtime(path, session)
        pcheck = find_live_barrier_by_kind(rt, "parallel_check")
        par = rt.get("parallel")
        if ctx.as_json:
            print(json.dumps({
                "enabled": bool(session.get("parallelReligion", True)),
                "parallelCheck": pcheck[1] if pcheck else None,
                "parallel": par,
            }, indent=2))
            return 0
        print(f"Parallel religion: {'enabled' if session.get('parallelReligion', True) else 'disabled'}")
        if pcheck:
            b = pcheck[1]
            print(
                f"Parallel check:    {b.get('label')} | confirmed={list((b.get('replies') or {}).keys())} | "
                f"pending={b.get('pending') or []}"
            )
        else:
            print("Parallel check:    none")
        if isinstance(par, dict):
            rel = par.get("religion") or {}
            ott = par.get("ottoman") or {}
            print(f"Religion lane:     current={rel.get('current')} | done={rel.get('done')} | paused={rel.get('paused')}")
            print(f"Ottoman lane:      current={ott.get('current')} | done={ott.get('done')} | paused={ott.get('paused')}")
            outcomes = par.get("outcomes") or {}
            if outcomes:
                print("Completed outcomes:")
                for p, o in outcomes.items():
                    print(f"  {p}: {o.get('summary', '')}")
        else:
            print("Parallel window:   inactive")
        return 0

    if not is_gm_caller(ctx):
        raise PermissionError(f"GM-only control: Power AI ({ctx.caller_role}) cannot cancel parallel state.")

    if args.dry_run:
        print("[DRY-RUN] Would cancel active parallel check / parallel window.")
        return 0

    with runtime_lock(path):
        rt = load_runtime(path, session)
        res = cancel_parallel_state(rt)
        if res["hadCheck"] or res["hadParallel"]:
            save_runtime_atomic(path, rt)

    if not res["hadCheck"] and not res["hadParallel"]:
        print("No active parallel check or parallel window.")
        return 0
    post_act_silent(base_url, "GM", "GM cancelled active parallel religious window (resuming sequential play).")
    print(
        f"Cancelled parallel state (check={res['hadCheck']}, parallel={res['hadParallel']}; "
        f"activePower={res['activePower'] or 'none'})."
    )
    return 0


def cmd_respond(args: argparse.Namespace, ctx: CliContext) -> int:
    """
    Unified 1-call reply to an active `./his react`, `parallel_check`, or `./his poll` barrier:
      - `./his respond pass [note]` / `./his respond pass-impulse [note]`
      - `./his respond religious [note]` / `./his respond sequential [note]` (or `--religious` / `--sequential`)
      - `./his respond --card "<card>" [--as response|combat] [note]`
      - `./his respond --intercept <origin> <dest> [--units ... --leaders ... --all --mod N]`
      - `./his respond --avoid <origin> <dest> [--units ... --leaders ... --all --attacker-origin S --mod N]`
      - `./his respond --withdraw <space> [note]`
      - `./his respond <free text>`
    Auto-targets the owner of the pending barrier waiting on this power (overridable via `--to`).
    """
    path, session = require_session(ctx)
    panes = normalize_panes(session)
    from_role = resolve_sender_role(args.sender, ctx, allow_gm=False)
    if not from_role or from_role not in MAJOR_POWERS:
        print("ERROR: Provide --from <MajorPower> (or run inside a power pane with HIS_ROLE).", file=sys.stderr)
        return 2

    extra_tokens = list(getattr(args, "message", None) or [])
    extra_note_raw = sanitize_single_line(" ".join(extra_tokens)) if extra_tokens else ""
    base_url = str(session.get("url") or ctx.base_url or DEFAULT_URL).rstrip("/")

    # Explicit `--religious` / `--sequential` or positional `religious` / `sequential` targets `parallel_check` directly
    explicit_par_decision: Optional[str] = None
    par_note = extra_note_raw
    if getattr(args, "religious", False):
        explicit_par_decision = "religious"
    elif getattr(args, "sequential", False):
        explicit_par_decision = "sequential"
    elif (
        not getattr(args, "to", None)
        and not getattr(args, "card", None)
        and not getattr(args, "intercept", None)
        and not getattr(args, "avoid", None)
        and not getattr(args, "withdraw", None)
        and extra_tokens
    ):
        head_par = parse_parallel_check_reply(extra_tokens[0])
        if head_par is not None:
            rt_probe = load_runtime(path, session)
            pcheck_live = find_live_barrier_by_kind(rt_probe, "parallel_check")
            if pcheck_live or extra_tokens[0].strip().lower() in (
                "religious", "religious-only", "religion", "religion-only", "parallel",
                "sequential", "non-religious", "nonreligious",
            ):
                explicit_par_decision = head_par
                par_note = sanitize_single_line(" ".join(extra_tokens[1:])) if len(extra_tokens) > 1 else ""

    if explicit_par_decision is not None:
        return handle_parallel_check_decision(
            path,
            session,
            from_role=from_role,
            decision=explicit_par_decision,
            note=par_note,
            base_url=base_url,
            enter_delay=args.enter_delay,
            dry_run=bool(args.dry_run),
        )

    force, _free, override_reason = resolve_override(args, ctx)
    rt_cur = load_runtime(path, session)
    found_barrier = find_pending_barrier_for_role(rt_cur, from_role)

    target_owner: Optional[str] = None
    barrier_trigger = ""
    barrier_kind = ""
    if getattr(args, "to", None):
        target_owner = normalize_role(args.to)
        if not target_owner:
            print(f"ERROR: Unknown --to role '{args.to}'.", file=sys.stderr)
            return 2
        if found_barrier and found_barrier[0] == target_owner:
            barrier_trigger = str(found_barrier[1].get("trigger") or "")
            barrier_kind = str(found_barrier[1].get("kind") or "")
    elif found_barrier:
        target_owner, barrier_obj = found_barrier
        barrier_trigger = str(barrier_obj.get("trigger") or "")
        barrier_kind = str(barrier_obj.get("kind") or "")
    else:
        print(
            f"ERROR: No active reaction or poll barrier is currently waiting on {from_role} "
            "(pass `--to <Owner>` explicitly or check `./his session`).",
            file=sys.stderr,
        )
        return 2

    if barrier_kind == "parallel_check" or target_owner == PARALLEL_CHECK_OWNER:
        parsed_par = parse_parallel_check_reply(extra_note_raw)
        if parsed_par is None:
            print(
                "ERROR: Parallel religious check requires `religious` (confident religious-only or passing -> parallelize Ottoman) "
                "or `sequential` (non-religious/unsure -> keep sequential). Run `./his respond religious` or `./his respond sequential`.",
                file=sys.stderr,
            )
            return 2
        return handle_parallel_check_decision(
            path,
            session,
            from_role=from_role,
            decision=parsed_par,
            note=extra_note_raw,
            base_url=base_url,
            enter_delay=args.enter_delay,
            dry_run=bool(args.dry_run),
        )

    extra_suffix = f" — {extra_note_raw}" if extra_note_raw else ""

    reply_text = ""

    if getattr(args, "card", None):
        from .actions import execute_play_card

        play_mode = (getattr(args, "card_mode", None) or "").strip().lower()
        if not play_mode:
            hand_resp = http_get_json(ctx.base_url, "/api/hand", {"side": from_role, "viewer": ctx.viewer})
            matched = match_hand_card(args.card, hand_resp.get("pieces") or [])
            cinfo = matched["info"]
            cat_k = norm_key(cinfo.get("category") or "")
            cmds_low = " ".join(c.lower() for c in (cinfo.get("commands") or []))
            if cat_k == "combat" or ("combat" in cmds_low and "response" not in cmds_low):
                play_mode = "combat"
            elif cat_k == "response" or "response" in cmds_low:
                play_mode = "response"
            elif "combat" in barrier_trigger:
                play_mode = "combat"
            else:
                play_mode = "response"

        rc_p, play_res = execute_play_card(
            ctx,
            card=args.card,
            mode=play_mode,
            explicit_actor=from_role,
            override=getattr(args, "override", None),
            force=bool(getattr(args, "force", False)),
            dry_run=bool(args.dry_run),
        )
        if rc_p != 0 or not play_res:
            return rc_p
        cinfo = play_res["info"]
        if "here i stand" in norm_key(cinfo.get("title") or ""):
            tag = "[HERE I STAND]"
        elif play_mode == "combat":
            tag = "[COMBAT CARD]"
        else:
            tag = "[RESPONSE]"
        reply_text = f"{tag} Played #{cinfo.get('number')} {cinfo.get('title')}{extra_suffix}"

    elif getattr(args, "intercept", None):
        from .military import execute_intercept_or_avoid

        orig, dst = args.intercept
        rc_i, res_i = execute_intercept_or_avoid(
            ctx,
            mode="intercept",
            origin=orig,
            dest=dst,
            power_arg=from_role,
            units=getattr(args, "units", None),
            leaders_arg=list(getattr(args, "leaders", None) or []),
            move_all=bool(getattr(args, "all", False)),
            mod=int(getattr(args, "mod", 0) or 0),
            roll=(not bool(args.dry_run)),
            no_apply=bool(getattr(args, "no_apply", False)),
            explicit_actor=from_role,
            override=getattr(args, "override", None),
            force=bool(getattr(args, "force", False)),
        )
        if rc_i != 0 or not res_i:
            return rc_i
        rr = res_i.get("roll") or {}
        if args.dry_run:
            reply_text = f"[INTERCEPT] {from_role} {res_i['origin']} -> {res_i['dest']} (dry-run){extra_suffix}"
        else:
            verdict = "SUCCESS (moved)" if rr.get("applied") else ("SUCCESS" if rr.get("success") else "FAILED")
            reply_text = (
                f"[INTERCEPT] {from_role} {res_i['origin']} -> {res_i['dest']} "
                f"(2d6={rr.get('dice')} total={rr.get('total')}): {verdict}{extra_suffix}"
            )

    elif getattr(args, "avoid", None):
        from .military import execute_intercept_or_avoid

        orig, dst = args.avoid
        rc_a, res_a = execute_intercept_or_avoid(
            ctx,
            mode="avoid",
            origin=orig,
            dest=dst,
            power_arg=from_role,
            units=getattr(args, "units", None),
            leaders_arg=list(getattr(args, "leaders", None) or []),
            move_all=bool(getattr(args, "all", False)),
            attacker_origin=getattr(args, "attacker_origin", None),
            mod=int(getattr(args, "mod", 0) or 0),
            roll=(not bool(args.dry_run)),
            no_apply=bool(getattr(args, "no_apply", False)),
            explicit_actor=from_role,
            override=getattr(args, "override", None),
            force=bool(getattr(args, "force", False)),
        )
        if rc_a != 0 or not res_a:
            return rc_a
        rr = res_a.get("roll") or {}
        if args.dry_run:
            reply_text = f"[AVOID] {from_role} {res_a['origin']} -> {res_a['dest']} (dry-run){extra_suffix}"
        else:
            verdict = "SUCCESS (moved)" if rr.get("applied") else ("SUCCESS" if rr.get("success") else "FAILED")
            reply_text = (
                f"[AVOID] {from_role} {res_a['origin']} -> {res_a['dest']} "
                f"(2d6={rr.get('dice')} total={rr.get('total')}): {verdict}{extra_suffix}"
            )

    elif getattr(args, "withdraw", None):
        map_json = load_map_json()
        live_map = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer})
        decoded, _ = decode_spaces(live_map, map_json)
        diplo = DiplomacyState.from_map(live_map)
        sp_idx, _ = get_space_lookup()
        sp_name, _ = resolve_space_name(args.withdraw, sp_idx)
        if not sp_name:
            print(f"ERROR: Unknown space '{args.withdraw}'.", file=sys.stderr)
            return 2
        sp = decoded[sp_name]
        if not is_gm_caller(ctx) and not force:
            blockers: List[str] = []
            if not space_is_fortified(sp):
                blockers.append(f"Rule 13.4: {sp_name} is not fortified — cannot Withdraw into Fortifications.")
            if sp["controller"] not in diplo.allies_of(from_role):
                blockers.append(
                    f"Rule 13.4: {sp_name} is controlled by {sp['controller']}, not {from_role} (or an ally)."
                )
            if blockers:
                return print_blockers_and_fail(blockers)
        if not args.dry_run:
            post_act_silent(ctx.base_url, from_role, f"{from_role} withdraws into fortifications at {sp_name}.")
            emit_override_audit(ctx, "respond --withdraw", override_reason, power=from_role)
        reply_text = f"[WITHDRAW] {from_role} withdraws into fortifications at {sp_name}{extra_suffix}"

    else:
        if not extra_tokens:
            print(
                "ERROR: Specify `pass`, `pass-impulse`, `--card`, `--intercept`, `--avoid`, `--withdraw`, or a reply message.",
                file=sys.stderr,
            )
            return 2
        head_k = extra_tokens[0].strip().lower()
        rest_txt = sanitize_single_line(" ".join(extra_tokens[1:])) if len(extra_tokens) > 1 else ""
        if head_k in ("pass", "[pass]"):
            reply_text = f"[PASS] {rest_txt}".strip()
        elif head_k in ("pass-impulse", "pass_impulse", "passimpulse"):
            reply_text = f"[PASS IMPULSE] {rest_txt}".strip()
        else:
            reply_text = extra_note_raw

    if args.dry_run:
        print(f"[DRY-RUN] Respond {from_role} -> {target_owner}: {reply_text}")
        return 0

    handled = False
    delivery: Optional[Tuple[str, str]] = None
    status_msg: Optional[str] = None
    with runtime_lock(path):
        fresh_rt = load_runtime(path, session)
        handled, delivery, status_msg, dirty = record_barrier_reply(
            fresh_rt, target_owner, from_role, reply_text
        )
        if dirty:
            save_runtime_atomic(path, fresh_rt)

    if handled:
        append_chronicle_event(
            path,
            session,
            {
                "kind": "barrier_reply",
                "from": from_role,
                "owner": target_owner,
                "reply": reply_text,
            },
        )
        if delivery is not None:
            owner_role, payload = delivery
            owner_target = panes.get(owner_role)
            if not owner_target:
                print(f"ERROR: No tmux pane registered for '{owner_role}' in {path}.", file=sys.stderr)
                return 2
            errors = deliver_tmux(
                [(owner_role, owner_target, payload)],
                enter_delay_sec=args.enter_delay,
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
        else:
            print(f"Recorded {from_role} response to {target_owner}: {reply_text}")
        return 0

    if target_owner == "GM" and "GM" in panes:
        errors = deliver_tmux(
            [("GM", panes["GM"], f"[FROM {from_role}] {reply_text}")],
            enter_delay_sec=args.enter_delay,
            dry_run=False,
            session_path=path,
        )
        if errors:
            for e in errors:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1
        print(f"Sent {from_role} response directly to GM: {reply_text}")
        return 0

    print(
        f"WARN: No pending barrier owned by {target_owner} is waiting on {from_role} (it may have already closed).",
        file=sys.stderr,
    )
    return 0


def cmd_next(args: argparse.Namespace, ctx: CliContext) -> int:
    """
    Baton handoff to the next power in Impulse Order (`action`, `spring`, `dow`).
    Delegates baton advancement to `his_cli.infra.advance_baton` and uses a unified
    delivery tail for phase end, Human turn handoff, or VASSAL `@NextPower` chat.
    """
    path, session = require_session(ctx)
    from_role = resolve_sender_role(args.sender, ctx, allow_gm=False)
    if not from_role or from_role not in MAJOR_POWERS:
        print("ERROR: Provide --from <MajorPower> (or run inside a power pane with HIS_ROLE).", file=sys.stderr)
        return 2

    force, _free, override_reason = resolve_override(args, ctx)
    rt_pre = load_runtime(path, session)
    rt_phase = str(rt_pre.get("phase") or "action").strip().lower()
    if args.phase:
        req_phase = args.phase.strip().lower()
        if not is_gm_caller(ctx) and not force and rt_phase in ("action", "spring", "dow") and req_phase != rt_phase:
            emit_rule_warnings([f"Phase check: runtime phase is '{rt_phase}', passing `--phase {req_phase}`."])
        phase = req_phase
    else:
        phase = rt_phase if rt_phase in ("action", "spring", "dow") else "action"

    if not is_gm_caller(ctx) and not force:
        active_powers = get_active_powers(rt_pre, include_paused=True)
        if active_powers and from_role not in active_powers:
            return print_blockers_and_fail([
                f"Turn-order guardrail: cannot pass baton — active power is {' / '.join(active_powers)}, not {from_role} (pass --override to force)."
            ])
        if phase == "action" and not args.passed and from_role in active_powers:
            imp_pre = get_impulse_ledger(rt_pre, from_role)
            if not (imp_pre.get("power") == from_role and imp_pre.get("card")):
                emit_rule_warnings([
                    f"Rule 11 check: no impulse card recorded for {from_role} before `./his next` (verify card was played or use `--passed`)."
                ])

    summary = sanitize_single_line(" ".join(args.summary)) if args.summary else ""
    base_url = str(session.get("url") or ctx.base_url or DEFAULT_URL).rstrip("/")

    # Rule 11 illegal-pass guardrail on Action Phase `--passed`
    if phase == "action" and args.passed and not force:
        try:
            hcode, hdata = http_request_status("GET", base_url, "/api/hand", params={"side": from_role, "viewer": from_role})
            if hcode == 200 and hdata.get("ok") and isinstance(hdata.get("pieces"), list):
                scode, sdata = http_request_status("GET", base_url, "/api/state", params={"viewer": from_role, "maps": "Power Cards"})
                rulers = extract_rulers(((sdata.get("maps") or {}).get("Power Cards") or {})) if (scode == 200 and sdata.get("ok")) else {}
                chk = check_pass_legality(from_role, hdata["pieces"], rulers)
                if not chk["legal"]:
                    print(
                        f"BLOCKED (Rule 11 Illegal Pass): {from_role} cannot pass yet — "
                        + "; ".join(chk["reasons"])
                        + " (pass --override if overridden by an event).",
                        file=sys.stderr,
                    )
                    return 2
        except Exception:
            pass

    panes = normalize_panes(session)
    human_power = normalize_role(session.get("humanPower"))
    on_deck_enabled, on_deck_depth = resolve_on_deck_config(session)

    with runtime_lock(path):
        runtime = load_runtime(path, session)
        hand_counts = fetch_hand_counts(base_url, viewer=from_role) if phase == "action" else None
        handoff = plan_baton_handoff(
            runtime,
            from_power=from_role,
            phase=phase,
            passed=bool(args.passed),
            human_power=human_power,
            panes=panes,
            hand_counts=hand_counts,
            summary=summary or None,
            parallel_religion_enabled=bool(session.get("parallelReligion", True)),
            on_deck_enabled=on_deck_enabled,
            on_deck_depth=on_deck_depth,
            skip_empty=True,
        )
        baton = handoff["baton"]
        parallel_check_powers = handoff["parallelCheckPowers"]
        parallel_check_msgs = handoff["parallelCheckMsgs"]
        on_deck_deliveries = handoff["onDeckDeliveries"]
        if not args.dry_run:
            save_runtime_atomic(path, runtime)

    emit_override_audit(ctx, "next", override_reason, power=from_role, dry_run=bool(args.dry_run))
    if not args.dry_run:
        append_chronicle_event(
            path,
            session,
            {
                "kind": "baton",
                "from": from_role,
                "next": baton.get("nextPower"),
                "phase": phase,
                "passed": bool(args.passed),
                "summary": baton.get("summary") or "",
                "skipped": baton.get("skipped") or [],
                "phaseEnded": bool(baton.get("phaseEnded")),
            },
        )

    if not args.dry_run and phase == "action":
        try:
            st_shot = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map"})
            t_num = int(((st_shot.get("turn") or {}).get("turn")) or 0)
            seq_num = int(st_shot.get("latestLogSeq") or 0)
            shots_dir = os.path.join(repo_root(), "saves", "screenshots")
            os.makedirs(shots_dir, exist_ok=True)
            arch_path = os.path.join(shots_dir, f"t{t_num}-seq{seq_num}-{from_role.lower()}.png")
            http_get_json(
                ctx.base_url,
                "/api/screenshot",
                {"map": "Map", "viewer": ctx.viewer, "maxSize": 1600, "saveTo": arch_path},
            )
        except Exception:
            pass

    next_power = baton["nextPower"]
    phase_ended = baton["phaseEnded"]
    skipped = baton["skipped"]
    clean_sum = baton["summary"]
    recent = baton.get("recentHistory") or []
    recap_inline = format_baton_recap(recent, current_phase=phase) if len(recent) > 1 else ""
    skip_note = f" (auto-passed 0-card: {', '.join(skipped)})" if skipped else ""

    if skipped and not args.dry_run:
        post_act_silent(base_url, "GM", f"[ACT] Auto-passed 0-card power(s): {', '.join(skipped)}.")

    if baton.get("parallelCheckCancelled") and not args.dry_run:
        post_act_silent(
            base_url,
            "GM",
            f"Parallel check closed sequentially ({baton['parallelCheckCancelled']}).",
        )

    # Parallel fork: one lane finished while the other lane is still executing
    if baton.get("parallelWaiting"):
        wait_on = baton["parallelWaiting"]
        if args.dry_run:
            print(f"[DRY-RUN] {from_role} parallel impulse complete — waiting on {wait_on} before advancing baton.")
            return 0
        post_act_silent(
            base_url,
            from_role,
            f"{from_role} finished parallel impulse: {clean_sum} (waiting on {wait_on} before advancing baton).",
        )
        print(f"{from_role} parallel impulse recorded — waiting on {wait_on} before advancing baton.")
        return 0

    # Rare fast-pass race: Papacy passed via `--passed` after Protestant already confirmed `religious`
    if baton.get("parallelAutoActivated"):
        errs_auto = deliver_parallel_ottoman_launch(
            baton["parallelAutoActivated"],
            panes=panes,
            human_power=human_power,
            base_url=base_url,
            session_path=path,
            enter_delay=args.enter_delay,
            dry_run=bool(args.dry_run),
        )
        if errs_auto:
            for e in errs_auto:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1

    # Fresh religious-only parallel check opened after France (or 0-card skip across France)
    if parallel_check_msgs:
        first_rel = parallel_check_powers[0]
        recap_note = f", recap: {len(recent)} impulse(s)" if len(recent) > 1 else ""
        if args.dry_run:
            print(f"[DRY-RUN] Baton passed -> @{first_rel}{skip_note} (parallel-check: {', '.join(parallel_check_powers)}{recap_note})")
            for role, msg in parallel_check_msgs.items():
                print(f"[DRY-RUN] -> {role}: {msg}")
            return 0
        code, resp = http_request_status(
            "POST",
            base_url,
            "/api/chat",
            payload={
                "actor": from_role,
                "message": (
                    f"[ACT] {clean_sum}{skip_note} "
                    f"(religious-only parallel check opened for {', '.join(parallel_check_powers)} || Ottoman)"
                ),
            },
        )
        if code != 200 or not resp.get("ok"):
            print(f"ERROR: Failed posting VASSAL [ACT] chat: {resp}", file=sys.stderr)
            return 1
        deliveries = [(role, panes[role], msg) for role, msg in parallel_check_msgs.items() if role in panes]
        errs_pc = deliver_tmux(
            deliveries,
            enter_delay_sec=args.enter_delay,
            dry_run=False,
            session_path=path,
        )
        if errs_pc:
            for e in errs_pc:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1
        print(
            f"Baton passed -> @{first_rel}{skip_note} "
            f"(logSeq=#{resp.get('logSeq', '?')}{recap_note}, parallel-check: {', '.join(parallel_check_powers)})"
        )
        return 0

    # Papacy already confirmed religious-only and finished before Protestant answered parallel_check
    if baton.get("parallelCheckPending") and next_power and next_power in panes:
        sum_p = clean_sum if (not clean_sum or clean_sum[-1] in ".!?") else f"{clean_sum}."
        recap_tail = f" || Recent impulses ({len(recent)}): {recap_inline}" if recap_inline else ""
        prot_msg = (
            f"[PARALLEL CHECK + YOUR IMPULSE] {from_role}: {sum_p}{skip_note} Your impulse! "
            f"Parallel check is still open — if confident you'll do ONLY religious actions (or pass) this impulse, "
            f"run `./his respond religious` first so Ottoman starts in parallel (else `./his respond sequential`), "
            f"then play your impulse immediately!{recap_tail}"
        )
        recap_note = f", recap: {len(recent)} impulse(s)" if len(recent) > 1 else ""
        if args.dry_run:
            print(f"[DRY-RUN] Baton passed -> @{next_power}{skip_note} (parallel-check still open{recap_note})")
            print(f"[DRY-RUN] -> {next_power}: {prot_msg}")
            return 0
        code, resp = http_request_status(
            "POST",
            base_url,
            "/api/chat",
            payload={"actor": from_role, "message": f"[ACT] {clean_sum}{skip_note} (baton -> {next_power}; parallel check still open)"},
        )
        if code != 200 or not resp.get("ok"):
            print(f"ERROR: Failed posting VASSAL [ACT] chat: {resp}", file=sys.stderr)
            return 1
        errs_pr = deliver_tmux(
            [(next_power, panes[next_power], prot_msg)],
            enter_delay_sec=args.enter_delay,
            dry_run=False,
            session_path=path,
        )
        if errs_pr:
            for e in errs_pr:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1
        print(f"Baton passed -> @{next_power}{skip_note} (logSeq=#{resp.get('logSeq', '?')}{recap_note}, parallel-check still open)")
        return 0

    join_tag = " [PARALLEL JOIN]" if baton.get("parallelJoined") else ""
    if phase_ended:
        if phase == "action":
            if recap_inline:
                gm_msg = f"[DONE]{join_tag} {from_role}{skip_note} — 6 consecutive passes! Action Phase ends. || Recent impulses ({len(recent)}): {recap_inline}"
            else:
                gm_msg = f"[DONE]{join_tag} {from_role}: {clean_sum}{skip_note} — 6 consecutive passes! Action Phase ends."
            done_print = f"Action Phase ended (6 consecutive passes){skip_note} — GM notified."
        else:
            if recap_inline:
                gm_msg = f"[DONE] {from_role} — {phase.upper()} round complete. || Recent impulses ({len(recent)}): {recap_inline}"
            else:
                gm_msg = f"[DONE] {from_role}: {clean_sum} — {phase.upper()} round complete."
            done_print = f"{phase.upper()} complete — GM notified."
        if "GM" in panes:
            deliver_tmux([("GM", panes["GM"], gm_msg)], enter_delay_sec=args.enter_delay, dry_run=args.dry_run, session_path=path)
        print(done_print)
        return 0

    if next_power == human_power or not next_power or next_power not in panes:
        next_lbl = human_power or next_power
        if phase == "action":
            if baton.get("parallelJoined"):
                done_lbl = "Parallel impulses complete (Papacy/Protestant + Ottoman)"
            else:
                done_lbl = from_role
            if recap_inline:
                gm_msg = f"[DONE] {done_lbl} -> Next: {next_lbl} (Human){skip_note}. || Recent impulses ({len(recent)}): {recap_inline}"
            else:
                gm_msg = f"[DONE] {done_lbl}: {clean_sum}{skip_note}. Next: {next_lbl} (Human)."
            human_print = f"Handed back to GM for {next_lbl}{skip_note}."
        else:
            if recap_inline:
                gm_msg = f"[DONE] {from_role} -> Next ({phase}): {next_lbl} (Human). || Recent impulses ({len(recent)}): {recap_inline}"
            else:
                gm_msg = f"[DONE] {from_role}: {clean_sum}. Next ({phase}): {next_lbl} (Human)."
            human_print = f"Handed back to GM for {next_lbl} ({phase})."
        if "GM" in panes:
            deliver_tmux([("GM", panes["GM"], gm_msg)], enter_delay_sec=args.enter_delay, dry_run=args.dry_run, session_path=path)
        print(human_print)
        return 0

    sum_p = clean_sum if (not clean_sum or clean_sum[-1] in ".!?") else f"{clean_sum}."
    if phase == "spring":
        chat_line = f"@{next_power} {sum_p} Your Spring Deployment!"
        ok_prefix = f"Baton passed ({phase}) -> @{next_power}"
    elif phase == "dow":
        chat_line = f"@{next_power} {sum_p} Your Declarations of War!"
        ok_prefix = f"Baton passed ({phase}) -> @{next_power}"
    else:
        join_note = " (parallel impulses complete)" if baton.get("parallelJoined") else ""
        chat_line = f"@{next_power} {sum_p}{join_note}{skip_note} Your impulse!"
        ok_prefix = f"Baton passed -> @{next_power}{join_note}{skip_note}"

    if args.dry_run:
        print(f"[DRY-RUN] VASSAL chat ({from_role}): {chat_line}")
        if recap_inline:
            print(f"[DRY-RUN] Baton recap for {next_power} ({len(recent)}): {recap_inline}")
        return 0
    code, resp = http_request_status("POST", base_url, "/api/chat", payload={"actor": from_role, "message": chat_line})
    if code != 200 or not resp.get("ok"):
        print(f"ERROR: Failed posting VASSAL baton chat: {resp}", file=sys.stderr)
        return 1

    # Pipelined deduplicated `[ON-DECK]` read-only prep pings for upcoming AI power(s)
    if on_deck_deliveries:
        deliver_tmux(
            on_deck_deliveries,
            enter_delay_sec=args.enter_delay,
            dry_run=False,
            session_path=path,
            quiet_roles={r for r, _, _ in on_deck_deliveries},
        )
        append_chronicle_event(
            path,
            session,
            {
                "kind": "on_deck",
                "phase": phase,
                "anchor": next_power,
                "powers": [r for r, _, _ in on_deck_deliveries],
            },
        )

    recap_note = f", recap: {len(recent)} impulse(s)" if len(recent) > 1 else ""
    print(f"{ok_prefix} (logSeq=#{resp.get('logSeq', '?')}{recap_note})")
    return 0


def cmd_flush_gm(args: argparse.Namespace, ctx: CliContext) -> int:
    path, session = require_session(ctx)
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


def cmd_send(args: argparse.Namespace, ctx: CliContext) -> int:
    path, session = require_session(ctx)
    panes = normalize_panes(session)
    human_power = normalize_role(session.get("humanPower"))

    from_role = resolve_sender_role(args.sender, ctx, allow_gm=True)
    if not from_role:
        print(
            "ERROR: Unknown or missing --from role (set HIS_ROLE or pass --from GM|Ottoman|Hapsburgs|England|France|Papacy|Protestant).",
            file=sys.stderr,
        )
        return 2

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

    # 1. Unified Barrier fan-in hook (covers `react`, `poll`, and accidental GM-bound `parallel_check` replies)
    if from_role != "GM" and len(recipient_roles) == 1 and not args.dry_run:
        target_owner = recipient_roles[0]
        if target_owner == "GM" and from_role in RELIGION_PARALLEL_POWERS:
            par_dec = parse_parallel_check_reply(message)
            if par_dec is not None:
                rt_pc = load_runtime(path, session)
                pcheck_live = find_live_barrier_by_kind(rt_pc, "parallel_check")
                if pcheck_live and from_role in (pcheck_live[1].get("pending") or []):
                    base_url_pc = str(session.get("url") or ctx.base_url or DEFAULT_URL).rstrip("/")
                    return handle_parallel_check_decision(
                        path,
                        session,
                        from_role=from_role,
                        decision=par_dec,
                        note=message,
                        base_url=base_url_pc,
                        enter_delay=enter_delay,
                        dry_run=False,
                    )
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

    # 2. Enforce secret diplomacy rule (Rule 9.1): outside Diplomacy Negotiation Segment,
    # all Power-to-Power communication goes through public VASSAL chat (`./his chat`).
    runtime = load_runtime(path, session)
    diplomacy_open = bool(runtime.get("diplomacyOpen", False))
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

    is_gm_single_ai = (
        from_role == "GM"
        and len(recipient_roles) == 1
        and recipient_roles[0] in MAJOR_POWERS
        and recipient_roles[0] in panes
    )
    gm_cue_phase: Optional[str] = None
    gm_is_resume = False
    if is_gm_single_ai:
        mlow = message.lower()
        is_explicit_resume = any(
            k in mlow for k in ("finish your impulse", "resume your impulse", "continue your impulse")
        )
        is_explicit_action = (
            "action phase" in mlow
            or "your impulse" in mlow
            or "impulse 1" in mlow
            or "--phase action" in mlow
            or ("your fresh" in mlow and "impulse" in mlow)
        )
        is_dow_cue = (
            "your declarations of war" in mlow
            or "your turn in dow" in mlow
            or "your turn in 9.6" in mlow
            or "--phase dow" in mlow
            or (
                not is_explicit_action
                and ("declarations of war" in mlow or "segment 9.6" in mlow or "9.6 dow" in mlow)
                and ("your turn" in mlow or "hand off via" in mlow)
            )
        )
        is_spring_cue = (
            "your spring deployment" in mlow
            or "your turn in spring" in mlow
            or "--phase spring" in mlow
            or (
                not is_explicit_action
                and "spring deployment" in mlow
                and ("your turn" in mlow or "hand off via" in mlow)
            )
        )
        if not is_explicit_resume and (
            is_dow_cue
            or is_spring_cue
            or is_explicit_action
        ):
            gm_cue_phase = (
                "spring"
                if is_spring_cue
                else ("dow" if (is_dow_cue or ("war segment" in mlow and not is_explicit_action)) else "action")
            )
        elif is_explicit_resume or any(
            k in mlow
            for k in (
                "proceed",
                "all clear",
                "cleared",
                "continue",
                "resume",
                "no interception",
                "declines to",
                "passes",
                "retreats to",
                "retreated to",
            )
        ):
            gm_is_resume = True

    gm_prior_suffix = ""
    if gm_cue_phase:
        prior = get_recent_baton_history(
            runtime,
            for_power=recipient_roles[0],
            limit=DEFAULT_BATON_RECAP_LIMIT,
        )
        if prior:
            gm_prior_suffix = f" || Prior impulses ({len(prior)}): {format_baton_recap(prior, current_phase=gm_cue_phase)}"

    deliveries: List[Tuple[str, str, str]] = []
    for role in recipient_roles:
        if role in panes:
            target = panes[role]
            if from_role == "GM":
                payload = f"[GM] {message}{gm_prior_suffix}"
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

    # Auto-reopen diplomacyDone when a recipient receives a new [SECRET DIPLO] counter-offer
    if is_power_to_power and diplomacy_open and not args.dry_run:
        try:
            with runtime_lock(path):
                fresh_rt = load_runtime(path, session)
                if fresh_rt.get("diplomacyOpen"):
                    ddone = list(fresh_rt.get("diplomacyDone") or [])
                    reopened = False
                    for r in recipient_roles:
                        if r != "GM" and r in ddone:
                            ddone.remove(r)
                            reopened = True
                    if reopened:
                        fresh_rt["diplomacyDone"] = ddone
                        save_runtime_atomic(path, fresh_rt)
        except Exception:
            pass

    if not args.dry_run:
        ev_kind = "gm_message" if from_role == "GM" else (
            "to_gm" if recipient_roles == ["GM"] else "secret_diplo"
        )
        append_chronicle_event(
            path,
            session,
            {
                "kind": ev_kind,
                "from": from_role,
                "to": recipient_roles,
                "message": message,
            },
            runtime=runtime,
        )


    # Pause active-turn watchdog if an AI explicitly sends [PAUSE] to GM (preserving impulse ledger & other parallel lane)
    if (
        not args.dry_run
        and from_role in MAJOR_POWERS
        and recipient_roles == ["GM"]
        and re.search(r"\[pause\b", message, re.IGNORECASE)
    ):
        try:
            with runtime_lock(path):
                fresh_rt = load_runtime(path, session)
                if pause_active_power(fresh_rt, from_role):
                    save_runtime_atomic(path, fresh_rt)
        except Exception:
            pass

    # Track active power (and any unrecorded Human turn summary) when GM cues or resumes a single AI power
    if not args.dry_run and is_gm_single_ai:
        target_p = recipient_roles[0]
        if gm_cue_phase:
            try:
                with runtime_lock(path):
                    fresh_rt = load_runtime(path, session)
                    prev_p = fresh_rt.get("activePower")
                    if not prev_p:
                        imp_p = (fresh_rt.get("impulse") or {}).get("power")
                        if imp_p and imp_p == human_power:
                            prev_p = imp_p
                    if (
                        prev_p
                        and prev_p in MAJOR_POWERS
                        and prev_p != target_p
                        and str(fresh_rt.get("phase") or "action").strip().lower() == gm_cue_phase
                    ):
                        stripped_prev = BATON_CUE_TAIL_RE.sub("", message).strip()
                        stripped_prev = re.sub(r"[\s—–-]+$", "", stripped_prev).strip()
                        hist_now = fresh_rt.get("batonHistory") or []
                        active_since = float(fresh_rt.get("activeSince") or 0.0)
                        already_recorded = bool(
                            hist_now
                            and hist_now[-1].get("power") == prev_p
                            and hist_now[-1].get("phase") == gm_cue_phase
                            and float(hist_now[-1].get("ts") or 0.0) >= active_since
                        )
                        if stripped_prev and not already_recorded:
                            prev_passed = bool(
                                re.search(r"\bpass(?:ed|es)?\b", stripped_prev, re.IGNORECASE)
                            ) and not bool(
                                re.search(
                                    r"\b(?:played|plays|marched|built|assaulted|reformed|sailed|deployed|moved|captured)\b",
                                    stripped_prev,
                                    re.IGNORECASE,
                                )
                            )
                            record_baton_entry(
                                fresh_rt,
                                power=prev_p,
                                phase=gm_cue_phase,
                                summary=stripped_prev,
                                passed=prev_passed,
                                auto_skipped=False,
                                impulse=fresh_rt.get("impulse"),
                            )
                    fresh_rt["parallel"] = None
                    (fresh_rt.get("barriers") or {}).pop(PARALLEL_CHECK_OWNER, None)
                    reset_impulse_ledger(fresh_rt, active_power=target_p)
                    fresh_rt["phase"] = gm_cue_phase
                    consume_on_deck_prepped(fresh_rt, target_p, phase=gm_cue_phase)
                    gm_on_deck_deliveries: List[Tuple[str, str, str]] = []
                    od_enabled, od_depth = resolve_on_deck_config(session)
                    if od_enabled and gm_cue_phase in ("action", "spring", "dow"):
                        hc_gm = (
                            fetch_hand_counts(str(session.get("url") or ctx.base_url or DEFAULT_URL).rstrip("/"), viewer="gm")
                            if gm_cue_phase == "action"
                            else None
                        )
                        gm_on_deck_deliveries = plan_on_deck_dispatches(
                            fresh_rt,
                            anchor_power=target_p,
                            active_label=target_p,
                            phase=gm_cue_phase,
                            human_power=human_power,
                            panes=panes,
                            hand_counts=hc_gm,
                            consecutive_passes=int(fresh_rt.get("consecutivePasses", 0) or 0),
                            depth=od_depth,
                        )
                    save_runtime_atomic(path, fresh_rt)
                if gm_on_deck_deliveries:
                    deliver_tmux(
                        gm_on_deck_deliveries,
                        enter_delay_sec=enter_delay,
                        dry_run=False,
                        session_path=path,
                        quiet_roles={r for r, _, _ in gm_on_deck_deliveries},
                    )
                    append_chronicle_event(
                        path,
                        session,
                        {
                            "kind": "on_deck",
                            "phase": gm_cue_phase,
                            "anchor": target_p,
                            "powers": [r for r, _, _ in gm_on_deck_deliveries],
                        },
                    )
            except Exception:
                pass
        elif gm_is_resume:
            try:
                with runtime_lock(path):
                    fresh_rt = load_runtime(path, session)
                    if resume_active_power(fresh_rt, target_p):
                        save_runtime_atomic(path, fresh_rt)
            except Exception:
                pass

    if is_power_to_power and rem_sec is not None and rem_sec > 0:
        print(f"Diplomacy timer: {format_duration(rem_sec)} remaining (hard cap).")
    return 0


# ==================== Subparser Registration ====================

def register_orchestration_subcommands(add_sub: SubparserAdder) -> None:
    """Register multi-agent tmux orchestration, barrier, and baton subcommands."""
    p_sess = add_sub("session", help="Show tmux pane map, harnesses, diplomacy state/timer, and active barriers.")
    p_sess.set_defaults(func=cmd_session_status)

    p_init = add_sub("init", help="[GM] Create/overwrite .his-session.json with tmux pane map & tag panes.")
    p_init.add_argument("--pane", action="append", default=[], metavar="ROLE=TARGET", help="Map role to tmux pane (repeatable)")
    p_init.add_argument("--human", default=None, help="Human-controlled power (auto-detected if omitted)")
    p_init.add_argument("--human-name", default=None, help="Human's VASSAL player nickname (optional)")
    p_init.add_argument("--saves-dir", default="saves", help="Directory for .vsav checkpoints (default: saves)")
    p_init.add_argument("--memory-dir", default=DEFAULT_MEMORY_DIR, help=f"Per-power memory/strategy directory (default: {DEFAULT_MEMORY_DIR})")
    p_init.add_argument("--on-deck", action="store_true", help="(Default ON; kept for compatibility) Enable pipelined [ON-DECK] off-turn prep pings")
    p_init.add_argument("--no-on-deck", action="store_true", help="Disable pipelined [ON-DECK] off-turn prep pings")
    p_init.add_argument("--on-deck-depth", type=int, default=DEFAULT_ON_DECK_DEPTH, help=f"Number of upcoming AIs pre-warmed ahead in Action Phase (1..{MAX_ON_DECK_DEPTH}, default: {DEFAULT_ON_DECK_DEPTH})")
    p_init.add_argument("--sync-react", action="store_true", help="Enable synchronous blocking `--wait` by default on `./his react` and inline `--react`")
    p_init.add_argument("--no-parallel-religion", action="store_true", help="Disable post-France religious-only parallelization of Papacy/Protestant with Ottoman")
    p_init.add_argument("--no-verify", action="store_true", help="Skip checking tmux pane existence")
    p_init.add_argument("--no-tag", action="store_true", help="Skip applying color-coded tmux pane border badges")
    p_init.set_defaults(func=cmd_init)

    p_tag = add_sub("tag", help="[GM] (Re-)apply color-coded tmux pane border badges & refresh paneIds/harnesses.")
    p_tag.set_defaults(func=cmd_tag)

    p_boot = add_sub("bootstrap", help="[GM] Split 5 panes, export HIS_ROLE, launch harness(es), init, tag, and brief AIs.")
    p_boot.add_argument("--window", required=True, help="Target tmux window for the 5 Power AI panes (e.g. his:2)")
    p_boot.add_argument("--harness", required=True, help="Single harness (claude|codex|agy) or per-power map (Ottoman=claude,England=agy,...)")
    p_boot.add_argument("--gm-pane", default=None, help="GM tmux pane target (defaults to current pane)")
    p_boot.add_argument("--human", default=None, help="Human power (auto-detected from /api/health if omitted)")
    p_boot.add_argument("--human-name", default=None, help="Human's VASSAL player nickname")
    p_boot.add_argument("--saves-dir", default="saves", help="Directory for .vsav checkpoints (default: saves)")
    p_boot.add_argument("--memory-dir", default=DEFAULT_MEMORY_DIR, help=f"Memory/strategy directory (default: {DEFAULT_MEMORY_DIR})")
    p_boot.add_argument("--on-deck", action="store_true", help="(Default ON; kept for compatibility) Enable pipelined [ON-DECK] off-turn prep pings")
    p_boot.add_argument("--no-on-deck", action="store_true", help="Disable pipelined [ON-DECK] off-turn prep pings")
    p_boot.add_argument("--on-deck-depth", type=int, default=DEFAULT_ON_DECK_DEPTH, help=f"Number of upcoming AIs pre-warmed ahead in Action Phase (1..{MAX_ON_DECK_DEPTH}, default: {DEFAULT_ON_DECK_DEPTH})")
    p_boot.add_argument("--sync-react", action="store_true", help="Enable synchronous blocking `--wait` by default on `./his react` and inline `--react`")
    p_boot.add_argument("--no-parallel-religion", action="store_true", help="Disable post-France religious-only parallelization of Papacy/Protestant with Ottoman")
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
    p_boot.set_defaults(func=cmd_bootstrap)

    p_send = add_sub("send", help="Send a safe tmux message to GM or (during Diplomacy / react) another power.")
    p_send.add_argument("--from", dest="sender", default=None, help="Sender role (auto-detected via HIS_ROLE / TMUX_PANE)")
    p_send.add_argument("--to", action="append", default=[], required=True, help="Recipient role(s), comma-separated or repeatable, or 'all'")
    p_send.add_argument("--stdin", action="store_true", help="Read message text from stdin")
    p_send.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_send.add_argument("--dry-run", action="store_true", help="Print what would be sent without calling tmux")
    p_send.add_argument("message", nargs="*", help="Message text (or '-' to read from stdin)")
    p_send.set_defaults(func=cmd_send)

    p_diplo = add_sub("diplomacy", help="[GM] open/close secret Diplomacy, or [Power] mark `done` for early close.")
    p_diplo.add_argument("state", choices=["open", "close", "done"], help="open, close (GM), or done (Power AI)")
    p_diplo.add_argument("--from", dest="sender", default=None, help="Power reporting `done` (auto-detected via HIS_ROLE)")
    p_diplo.add_argument("--minutes", type=float, default=DEFAULT_DIPLOMACY_MINUTES, help="Hard time limit in minutes (default: 10; 0 = untimed)")
    p_diplo.add_argument("--seconds", type=float, default=None, help="Override hard time limit in seconds")
    p_diplo.add_argument("--no-checkpoint", action="store_true", help="Skip rolling auto-checkpoint on `diplomacy close`")
    p_diplo.set_defaults(func=cmd_diplomacy)

    p_poll = add_sub("poll", help="[GM] Fan-out/fan-in barrier for multi-AI checks (or `status|cancel|flush`).")
    p_poll.add_argument("--to", action="append", default=[], help="AI power(s) to poll, comma-separated or 'all'")
    p_poll.add_argument("--label", default="", help="Short label shown in [POLL COMPLETE: <label>]")
    p_poll.add_argument("--interrupt-on-action", action="store_true", help="Wake GM immediately on first non-[PASS]")
    p_poll.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Auto-expiry seconds (default: 600)")
    p_poll.add_argument("--stdin", action="store_true", help="Read prompt text from stdin")
    p_poll.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_poll.add_argument("--dry-run", action="store_true", help="Preview without touching runtime or tmux")
    p_poll.add_argument("message", nargs="*", help="Prompt text, or status|cancel|flush")
    p_poll.set_defaults(func=cmd_poll)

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
    p_react.add_argument("--include-human", action="store_true", help="Force pre-action escalation to GM for Human power (move/naval/assault/piracy otherwise run best-effort without pausing to GM)")
    p_react.add_argument("--no-auto-targets", action="store_true", help="Skip map-based interceptor/defender detection")
    p_react.add_argument("--board-only", action="store_true", help="Skip Response/Combat card gate")
    p_react.add_argument("--label", default="", help="Short label for [REACT COMPLETE: <label>]")
    p_react.add_argument("--announce", default="", help="Live narration posted as silent [ACT] VASSAL chat")
    p_react.add_argument("--interrupt-on-action", action="store_true", help="Wake caller immediately on first non-[PASS]")
    p_react.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Auto-expiry seconds (default: 600)")
    p_react.add_argument("--wait", action="store_true", help="Block synchronously until reactions resolve (or --wait-timeout falls back to async tmux wakeup)")
    p_react.add_argument("--no-wait", action="store_true", help="Disable synchronous wait even when session syncReact is enabled")
    p_react.add_argument("--wait-timeout", type=float, default=90.0, help="Max seconds for --wait before graceful async fallback (default: 90)")
    p_react.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_react.add_argument("--dry-run", action="store_true", help="Preview without posting chat or messaging panes")
    p_react.add_argument("message", nargs="*", help="Extra prompt note, or status|cancel|flush")
    p_react.set_defaults(func=cmd_react)

    p_resp = add_sub("respond", help="1-call reply to an active react/parallel_check/poll barrier (pass, pass-impulse, religious, sequential, --card, --intercept, --avoid, --withdraw).")
    p_resp.add_argument("--from", dest="sender", default=None, help="Responding power (auto-detected via HIS_ROLE)")
    p_resp.add_argument("--to", default=None, help="Barrier owner (auto-detected from active barrier waiting on you)")
    resp_g = p_resp.add_mutually_exclusive_group()
    resp_g.add_argument("--religious", action="store_true", help="Confirm religious-only (or pass) impulse in post-France parallel check so Ottoman runs in parallel")
    resp_g.add_argument("--sequential", action="store_true", help="Decline religious-only parallel check (keep Papacy -> Protestant -> Ottoman sequential)")
    resp_g.add_argument("--card", default=None, help="Play a Response/Combat card from hand and report it into the barrier")
    resp_g.add_argument("--intercept", nargs=2, metavar=("ORIGIN", "DEST"), default=None, help="Roll & apply interception (ORIGIN DEST) and report into barrier")
    resp_g.add_argument("--avoid", nargs=2, metavar=("ORIGIN", "DEST"), default=None, help="Roll & apply avoid battle (ORIGIN DEST) and report into barrier")
    resp_g.add_argument("--withdraw", default=None, metavar="SPACE", help="Declare Withdraw into Fortifications at SPACE and report into barrier")
    p_resp.add_argument("--as", dest="card_mode", choices=["response", "combat"], default=None, help="Card play mode with --card (auto-detected if omitted)")
    p_resp.add_argument("--units", default=None, help="Unit spec with --intercept/--avoid (e.g. '4reg,1merc' or '3sqdn')")
    p_resp.add_argument("--leaders", action="append", default=[], help="Leader(s) with --intercept/--avoid")
    p_resp.add_argument("--all", action="store_true", help="Move all own units/leaders with --intercept/--avoid")
    p_resp.add_argument("--attacker-origin", default=None, help="Attacker origin space with --avoid (Rule 13.3)")
    p_resp.add_argument("--mod", type=int, default=0, help="Extra die modifier with --intercept/--avoid")
    p_resp.add_argument("--no-apply", action="store_true", help="Roll --intercept/--avoid without auto-moving on 9+")
    p_resp.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force)")
    p_resp.add_argument("--force", action="store_true", help="Override guardrails")
    p_resp.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_resp.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL or sending reply")
    p_resp.add_argument("message", nargs="*", help="`pass`, `pass-impulse`, `religious`, `sequential`, optional note, or free-text reply")
    p_resp.set_defaults(func=cmd_respond)

    p_par = add_sub("parallel", help="[GM] Inspect or cancel an active religious-only parallel check / dual-lane window.")
    p_par.add_argument("action", nargs="?", default="status", choices=["status", "cancel"], help="status (default) or cancel")
    p_par.add_argument("--dry-run", action="store_true", help="Preview without modifying runtime")
    p_par.set_defaults(func=cmd_parallel)

    p_od = add_sub("on-deck", help="[GM] Inspect, toggle (`on`/`off`), tune (`depth N`, `sync-react on|off`), or `clear` off-turn prep.")
    p_od.add_argument("action", nargs="?", default="status", choices=["status", "on", "off", "depth", "clear", "sync-react"], help="status (default), on, off, depth, clear, or sync-react")
    p_od.add_argument("value", nargs="?", default=None, help="Optional depth (1..3) or on/off value")
    p_od.set_defaults(func=cmd_on_deck)

    p_rev = add_sub("reveal", help="Rule 9.1 bridge-verified private card reveal from your hand to `--to <Power>`.")
    p_rev.add_argument("card", help="Card title, substring, or number in your hand")
    p_rev.add_argument("--to", action="append", default=[], required=True, help="Recipient power(s), comma-separated or repeatable")
    p_rev.add_argument("--from", dest="sender", default=None, help="Revealing power (auto-detected via HIS_ROLE)")
    p_rev.add_argument("--override", default=None, help="Audited override reason")
    p_rev.add_argument("--force", action="store_true", help="Suppress outside-Diplomacy warning")
    p_rev.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_rev.add_argument("--dry-run", action="store_true", help="Preview without messaging panes")
    p_rev.add_argument("note", nargs="*", help="Optional private note accompanying the verified card reveal")
    p_rev.set_defaults(func=cmd_reveal)

    p_watch = add_sub("watch", help="Set private standing Response card filters (avoid needless reaction wakeups).")
    p_watch.add_argument("--from", dest="sender", default=None, help="Own power (auto-detected via HIS_ROLE)")
    p_watch.add_argument("--card", default=None, help="Response card title or number (e.g. 'Foul Weather')")
    p_watch.add_argument("--actors", action="append", default=[], help="Only wake for this card when these power(s) act")
    p_watch.add_argument("--off", action="store_true", help="Mute wakeups for --card completely")
    p_watch.add_argument("--off-all", action="store_true", help="Mute all secret Response card wakeups until cleared")
    p_watch.add_argument("--clear", action="store_true", help="Clear --card rule (or all watch rules if --card omitted)")
    p_watch.set_defaults(func=cmd_watch)

    p_next = add_sub("next", help="Pass the baton to the next power in Impulse Order (action/spring/dow).")
    p_next.add_argument("--from", dest="sender", default=None, help="Power finishing its turn (auto-detected via HIS_ROLE)")
    p_next.add_argument("--phase", default=None, choices=["action", "spring", "dow"], help="Phase baton mode (defaults to active runtime phase)")
    p_next.add_argument("--passed", action="store_true", help="Mark this Action Phase impulse as a Pass")
    p_next.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force)")
    p_next.add_argument("--force", action="store_true", help="Override phase / turn-order / card-play / pass-legality guardrails")
    p_next.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_next.add_argument("--dry-run", action="store_true", help="Preview next target without posting chat or messaging GM")
    p_next.add_argument("summary", nargs="*", help="1-line summary of the impulse just completed")
    p_next.set_defaults(func=cmd_next)

    p_fgm = add_sub("flush-gm", aliases=["flush-queues"], help="[GM] Deliver any GM or Diplomacy AI messages deferred while typing.")
    p_fgm.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_fgm.add_argument("--dry-run", action="store_true", help="Preview queued GM messages without sending")
    p_fgm.set_defaults(func=cmd_flush_gm)

    p_mem = add_sub("memory", help="[GM] Cue all AIs to save immutable end-of-turn turn-<N>.md memory.")
    p_mem.add_argument("--turn", type=int, required=True, help="Turn number just completed (>= 1)")
    p_mem.add_argument("--memory-dir", default=None, help=f"Memory directory (default: manifest or {DEFAULT_MEMORY_DIR})")
    p_mem.add_argument("--summary", default="", help="Optional 1-line turn summary")
    p_mem.add_argument("--powers", action="append", default=[], help="Subset of powers (default: all AI powers)")
    p_mem.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Poll timeout seconds (default: 600)")
    p_mem.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_mem.add_argument("--dry-run", action="store_true", help="Preview without calling tmux")
    p_mem.set_defaults(func=cmd_memory)

    p_strat = add_sub("strategy", help="[GM] Cue all AIs at turn start to carefully update strategy.md.")
    p_strat.add_argument("--turn", type=int, required=True, help="Upcoming turn number (>= 1)")
    p_strat.add_argument("--memory-dir", default=None, help=f"Memory directory (default: manifest or {DEFAULT_MEMORY_DIR})")
    p_strat.add_argument("--summary", default="", help="Optional 1-line turn-start context")
    p_strat.add_argument("--powers", action="append", default=[], help="Subset of powers (default: all AI powers)")
    p_strat.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Poll timeout seconds (default: 600)")
    p_strat.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_strat.add_argument("--dry-run", action="store_true", help="Preview without calling tmux")
    p_strat.set_defaults(func=cmd_strategy)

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
    p_reset.set_defaults(func=cmd_reset)
