#!/usr/bin/env python3
"""
Session manifest, runtime state, unified barrier coordinator & safe tmux messenger
for multi-agent Here I Stand games.

Static pane/game config lives in `.his-session.json` (written by `init`); mutable
runtime state (`diplomacyOpen`, `consecutivePasses`, `barriers`) lives separately in
`.his-runtime.json`.

Usage:
  # 1. GM initializes `.his-session.json` once panes exist
  ./msg.py init \
    --pane GM=his:1.1 \
    --pane Ottoman=his:1.2 \
    --pane Hapsburgs=his:1.3 \
    --pane England=his:1.4 \
    --pane France=his:2.1 \
    --pane Protestant=his:2.2

  # 2. Check current pane map, diplomacy state, and active barriers
  ./msg.py status

  # 3. GM opens / closes secret tmux diplomacy (Negotiation Segment, Rule 9.1; 5-min hard cap by default)
  ./msg.py diplomacy open               # defaults to --minutes 5 (use --minutes 0 for untimed)
  ./msg.py diplomacy close

  # 4. Send tmux messages safely (shorthand or `send` subcommand)
  ./msg.py --from GM --to Ottoman "Your Action Phase impulse — 5 cards in hand."
  ./msg.py --from Ottoman --to GM "[DONE] Played Janissaries (5 CP): moved Suleiman to Belgrade."
  ./msg.py --from France --to Hapsburgs "Cede Besancon for an alliance this turn?"
  ./msg.py --from France --to Papacy "Want to negotiate?"   # pings the human in the GM pane if Papacy is Human

  # 5. Fan-out/fan-in Response windows & simultaneous commits (wakes GM once when all reply)
  ./msg.py poll --to Hapsburgs,France,Protestant --label "Edinburgh pre-roll" "Any Response card? Reply [PASS] or declare."
  ./msg.py poll status
  ./msg.py poll flush    # deliver partial replies early and clear poll
  ./msg.py poll cancel

  # 6. Direct AI-to-AI baton reactions & 0-card-skipping Action Phase handoffs
  ./msg.py react --from Hapsburgs --trigger move --origin Brussels --dest Liege --leader --announce "Charles V -> Liege"
  ./msg.py next --from Hapsburgs "Built 1 merc in Vienna."

  # 7. Turn-numbered memories, start-of-turn grand strategy & context reset (claude /clear, codex/agy exit+relaunch)
  ./msg.py strategy --turn 1 --memory-dir .his-memories --summary "Turn 1 cards dealt"
  ./msg.py memory --turn 3 --memory-dir .his-memories --summary "Papacy 18, France 18..."
  ./msg.py reset --turn 4 --memory-dir .his-memories --poll-ready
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

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bridge_common import (
    ALL_POWERS,
    repo_root,
    DEFAULT_MEMORY_DIR,
    DEFAULT_SESSION_NAME,
    DEFAULT_URL,
    SHELL_COMMANDS,
    atomic_write_json,
    deliver_tmux,
    file_lock,
    flush_gm_queue,
    get_pane_command,
    get_pane_option,
    gm_queue_has_items,
    gm_queue_path_for,
    http_request_status,
    infer_harness_name,
    is_tui_ready,
    load_session,
    normalize_panes,
    normalize_role,
    parse_pane_spec,
    peek_gm_queue,
    resolve_session_path,
    runtime_path_for,
    sanitize_single_line,
    split_csv_args,
    verify_tmux_pane,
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
ENTER_DELAY_HELP = "Seconds between literal text input and Enter in tmux (default: auto per harness — codex 0.60s, claude 0.20s, agy 0.15s)."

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

PASS_REPLY_RE = re.compile(
    r"^\s*\[?(?:pass|no\s+response|no\s+combat\s+card|decline|none)\]?(?:\b|\s|$)",
    re.IGNORECASE,
)
NON_PASS_TAG_RE = re.compile(
    r"\[(?:response|play|declare|intercept|avoid|withdraw|reaction|react|commit|pause|fight)\b",
    re.IGNORECASE,
)


def is_pass_reply(text: str) -> bool:
    if NON_PASS_TAG_RE.search(text):
        return False
    return bool(PASS_REPLY_RE.match(text))


def runtime_lock(session_path: str):
    return file_lock(f"{os.path.abspath(runtime_path_for(session_path))}.lock")


def _legacy_barrier_from_poll(raw: dict) -> dict:
    owner = normalize_role(raw.get("owner")) or "GM"
    order = list(raw.get("order") or [])
    return {
        "kind": "poll",
        "owner": owner,
        "label": str(raw.get("label") or ""),
        "trigger": None,
        "explicitTargets": list(order),
        "secretTargets": [],
        "maskSecretPasses": False,
        "order": order,
        "pending": list(raw.get("pending") or []),
        "replies": dict(raw.get("replies") or {}),
        "interruptOnAction": bool(raw.get("interruptOnAction", False)),
        "interrupted": bool(raw.get("interrupted", False)),
        "createdAt": raw.get("createdAt"),
        "expiresAt": raw.get("expiresAt"),
    }


def _legacy_barrier_from_react(raw: dict) -> dict:
    owner = normalize_role(raw.get("owner")) or "GM"
    return {
        "kind": "react",
        "owner": owner,
        "label": str(raw.get("label") or ""),
        "trigger": raw.get("trigger"),
        "explicitTargets": list(raw.get("explicitTargets") or []),
        "secretTargets": list(raw.get("secretTargets") or []),
        "maskSecretPasses": True,
        "order": list(raw.get("order") or []),
        "pending": list(raw.get("pending") or []),
        "replies": dict(raw.get("replies") or {}),
        "interruptOnAction": bool(raw.get("interruptOnAction", False)),
        "interrupted": bool(raw.get("interrupted", False)),
        "createdAt": raw.get("createdAt"),
        "expiresAt": raw.get("expiresAt"),
    }


def load_runtime(session_path: str, session: dict) -> dict:
    """
    Load mutable runtime state from `.his-runtime.json`.
    If `.his-runtime.json` does not exist yet, seed cleanly from any legacy runtime
    keys in `.his-session.json` without mutating `.his-session.json`.
    """
    rt_path = runtime_path_for(session_path)
    if os.path.isfile(rt_path):
        with open(rt_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError(f"Invalid runtime state in {rt_path}: expected JSON object")
        rt = dict(data)
        rt.setdefault("diplomacyOpen", False)
        rt["diplomacyOpen"] = bool(rt["diplomacyOpen"])
        rt["consecutivePasses"] = int(rt.get("consecutivePasses", 0) or 0)
        barriers = rt.get("barriers")
        rt["barriers"] = dict(barriers) if isinstance(barriers, dict) else {}
        return rt

    rt = {
        "diplomacyOpen": bool(session.get("diplomacyOpen", False)),
        "consecutivePasses": int(session.get("consecutivePasses", 0) or 0),
        "barriers": {},
    }
    if session.get("diplomacyDeadline") is not None:
        rt["diplomacyDeadline"] = session["diplomacyDeadline"]
    if session.get("diplomacyDurationSec") is not None:
        rt["diplomacyDurationSec"] = session["diplomacyDurationSec"]
    if isinstance(session.get("activePoll"), dict):
        b = _legacy_barrier_from_poll(session["activePoll"])
        rt["barriers"][b["owner"]] = b
    if isinstance(session.get("activeReact"), dict):
        b = _legacy_barrier_from_react(session["activeReact"])
        rt["barriers"][b["owner"]] = b
    return rt


def save_runtime_atomic(session_path: str, runtime: dict) -> None:
    atomic_write_json(runtime_path_for(session_path), runtime, prefix=".his-runtime.")


def effective_memory_dir(session: dict, runtime: dict, explicit: Optional[str] = None) -> str:
    raw = explicit or runtime.get("memoryDir") or session.get("memoryDir") or DEFAULT_MEMORY_DIR
    return str(raw).strip().rstrip("/")


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    mins, secs = divmod(total, 60)
    if mins > 0:
        return f"{mins}m{secs:02d}s"
    return f"{secs}s"


def diplomacy_remaining_seconds(runtime: dict, now: Optional[float] = None) -> Optional[float]:
    deadline = runtime.get("diplomacyDeadline")
    if deadline is None:
        return None
    try:
        deadline_f = float(deadline)
    except (TypeError, ValueError):
        return None
    return deadline_f - (time.time() if now is None else now)


def _is_barrier_expired(barrier: Any, now: float) -> bool:
    if not isinstance(barrier, dict):
        return True
    expires = barrier.get("expiresAt")
    if expires is not None:
        try:
            if now > float(expires):
                return True
        except (TypeError, ValueError):
            pass
    return False


def get_live_barrier(runtime: dict, owner: str, now: Optional[float] = None) -> Optional[dict]:
    barriers = runtime.get("barriers")
    if not isinstance(barriers, dict):
        return None
    barrier = barriers.get(owner)
    cur = time.time() if now is None else now
    if _is_barrier_expired(barrier, cur):
        return None
    return barrier


def find_live_barrier_by_kind(
    runtime: dict,
    kind: str,
    now: Optional[float] = None,
) -> Optional[Tuple[str, dict]]:
    barriers = runtime.get("barriers")
    if not isinstance(barriers, dict):
        return None
    cur = time.time() if now is None else now
    matches: List[Tuple[float, str, dict]] = []
    for owner, barrier in barriers.items():
        if _is_barrier_expired(barrier, cur):
            continue
        if barrier.get("kind") == kind:
            created = float(barrier.get("createdAt") or 0.0)
            matches.append((created, owner, barrier))
    if not matches:
        return None
    matches.sort(key=lambda x: x[0], reverse=True)
    _, owner, barrier = matches[0]
    return owner, barrier


def prune_expired_barriers(runtime: dict, kind: Optional[str] = None, now: Optional[float] = None) -> bool:
    barriers = runtime.get("barriers")
    if not isinstance(barriers, dict):
        return False
    cur = time.time() if now is None else now
    to_remove = [
        owner
        for owner, b in barriers.items()
        if _is_barrier_expired(b, cur) and (kind is None or (isinstance(b, dict) and b.get("kind") == kind))
    ]
    for owner in to_remove:
        barriers.pop(owner, None)
    return bool(to_remove)


def open_barrier(
    runtime: dict,
    *,
    kind: str,
    owner: str,
    label: str,
    order: List[str],
    timeout_sec: float,
    trigger: Optional[str] = None,
    explicit_targets: Optional[List[str]] = None,
    secret_targets: Optional[List[str]] = None,
    mask_secret_passes: bool = False,
    interrupt_on_action: bool = False,
    now: Optional[float] = None,
) -> Tuple[dict, Optional[dict]]:
    cur = time.time() if now is None else now
    prune_expired_barriers(runtime, now=cur)
    barriers = runtime.setdefault("barriers", {})
    replaced = get_live_barrier(runtime, owner, now=cur)
    barrier = {
        "kind": kind,
        "owner": owner,
        "label": label,
        "trigger": trigger,
        "explicitTargets": list(explicit_targets if explicit_targets is not None else order),
        "secretTargets": list(secret_targets or []),
        "maskSecretPasses": bool(mask_secret_passes),
        "order": list(order),
        "pending": list(order),
        "replies": {},
        "interruptOnAction": bool(interrupt_on_action),
        "interrupted": False,
        "createdAt": cur,
        "expiresAt": cur + timeout_sec,
    }
    barriers[owner] = barrier
    return barrier, replaced


def format_barrier_summary(barrier: dict, prefix: Optional[str] = None) -> str:
    """
    Format a barrier summary. When `maskSecretPasses` is True (e.g., `react`), strictly preserves
    fog-of-war:
    - Replies from `explicitTargets` are always shown.
    - Replies from `secretTargets` are ONLY shown if the power actually acted (`not is_pass_reply`);
      secret passes collapse into an opaque `Responses: all passed`.
    """
    kind = barrier.get("kind", "poll")
    if prefix is None:
        prefix = "REACT COMPLETE" if kind == "react" else "POLL COMPLETE"
    label = sanitize_single_line(str(barrier.get("label") or "")).strip()
    header = f"[{prefix}: {label}]" if label else f"[{prefix}]"
    order = barrier.get("order") or list((barrier.get("replies") or {}).keys())
    replies = barrier.get("replies") or {}

    parts: List[str] = []
    if barrier.get("maskSecretPasses"):
        explicit = set(barrier.get("explicitTargets") or [])
        secret = set(barrier.get("secretTargets") or [])
        any_secret_action = False
        for role in order:
            if role not in replies:
                continue
            txt = replies[role]
            if role in explicit:
                parts.append(f"{role}: {txt}")
            elif role in secret:
                if not is_pass_reply(txt):
                    any_secret_action = True
                    parts.append(f"{role}: {txt}")
            else:
                parts.append(f"{role}: {txt}")
        if not any_secret_action:
            parts.append("Responses: all passed")
    else:
        for role in order:
            if role in replies:
                parts.append(f"{role}: {replies[role]}")
        for role, text in replies.items():
            if role not in order:
                parts.append(f"{role}: {text}")
        pending = barrier.get("pending") or []
        if pending:
            parts.append(f"(still waiting: {', '.join(pending)})")

    return f"{header} " + " | ".join(parts)


def record_barrier_reply(
    runtime: dict,
    owner: str,
    sender: str,
    message: str,
    now: Optional[float] = None,
) -> Tuple[bool, Optional[Tuple[str, str]], Optional[str], bool]:
    """
    Record `sender`'s reply to `owner`'s active barrier.
    Returns (handled, delivery_tuple_or_None, neutral_status_msg, runtime_dirty).
    """
    cur = time.time() if now is None else now
    barriers = runtime.setdefault("barriers", {})
    raw_barrier = barriers.get(owner)
    if raw_barrier is None:
        return False, None, None, False
    if _is_barrier_expired(raw_barrier, cur):
        barriers.pop(owner, None)
        return False, None, None, True

    pending = list(raw_barrier.get("pending") or [])
    if sender not in pending:
        return False, None, None, False

    replies = dict(raw_barrier.get("replies") or {})
    replies[sender] = message
    pending.remove(sender)
    raw_barrier["replies"] = replies
    raw_barrier["pending"] = pending

    kind = raw_barrier.get("kind", "poll")
    mask_secret = bool(raw_barrier.get("maskSecretPasses", kind == "react"))
    default_label = "active reaction" if kind == "react" else "active poll"
    label = raw_barrier.get("label") or default_label
    interrupt_on_action = bool(raw_barrier.get("interruptOnAction", False))
    is_pass = is_pass_reply(message)
    total = len(raw_barrier.get("order") or [])
    got = len(replies)

    if not pending:
        barriers.pop(owner, None)
        if raw_barrier.get("interrupted") and is_pass:
            if mask_secret:
                status_msg = f"Recorded final [PASS] for reaction '{label}'."
            else:
                status_msg = f"Recorded final [PASS] for already-interrupted poll '{label}' ({got}/{total})."
            return True, None, status_msg, True
        complete_prefix = "REACT COMPLETE" if kind == "react" else "POLL COMPLETE"
        summary = format_barrier_summary(raw_barrier, prefix=complete_prefix)
        status_msg = f"Recorded final reply for '{label}' — summary delivered to {owner}."
        return True, (owner, summary), status_msg, True

    if interrupt_on_action and not is_pass:
        raw_barrier["interrupted"] = True
        barriers[owner] = raw_barrier
        interrupt_prefix = "REACT INTERRUPT" if kind == "react" else "POLL INTERRUPT"
        summary = format_barrier_summary(raw_barrier, prefix=interrupt_prefix)
        status_msg = f"Recorded reply for '{label}' — interrupt delivered to {owner}."
        return True, (owner, summary), status_msg, True

    barriers[owner] = raw_barrier
    if mask_secret:
        status_msg = f"Recorded reaction reply for '{label}'."
    else:
        status_msg = (
            f"Recorded reply for poll '{label}' ({got}/{total} received; "
            f"waiting on {', '.join(pending)})."
        )
    return True, None, status_msg, True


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


def redact_barrier_for_json(barrier: dict) -> dict:
    if not barrier.get("maskSecretPasses"):
        return dict(barrier)
    return {
        "kind": barrier.get("kind"),
        "owner": barrier.get("owner"),
        "label": barrier.get("label"),
        "trigger": barrier.get("trigger"),
        "explicitTargets": list(barrier.get("explicitTargets") or []),
        "maskSecretPasses": True,
        "interruptOnAction": bool(barrier.get("interruptOnAction", False)),
        "interrupted": bool(barrier.get("interrupted", False)),
        "createdAt": barrier.get("createdAt"),
        "expiresAt": barrier.get("expiresAt"),
    }


def detect_human_power(url: str) -> Optional[str]:
    try:
        code, data = http_request_status("GET", url, "/api/health", timeout=3.0)
        if code != 200:
            return None
        seated = data.get("seatedSide")
        return normalize_role(seated) or seated
    except Exception:
        return None


def tag_tmux_panes(panes: Dict[str, str]) -> List[str]:
    """
    Apply persistent, color-coded tmux border badges (@his_label/@his_fg/@his_bg +
    pane-border-status top) so CLIs overwriting pane_title never erase power names.
    Returns list of warning/error strings (empty on full success).
    """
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


def _relaunch_cmd_for_harness(harness: str, root_dir: str, args: argparse.Namespace) -> Optional[str]:
    quoted_root = shlex.quote(root_dir)
    if harness == "codex":
        return f"cd {quoted_root} && {args.codex_cmd}"
    if harness == "agy":
        return f"cd {quoted_root} && {args.agy_cmd}"
    if harness == "claude":
        return f"cd {quoted_root} && {args.claude_cmd}"
    return None


def _exit_codex_pane_safely(target: str) -> None:
    """
    Exit Codex CLI back to its parent shell WITHOUT ever sending Ctrl-D (which would
    close the tmux pane once zsh is active). Re-checks pane_current_command before
    every keystroke.
    """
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


def cmd_init(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config, for_write=True)
    url = args.url.rstrip("/")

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
        "harnesses": detect_panes_harnesses(panes),
    }
    if args.human_name:
        session["humanName"] = args.human_name.strip()

    atomic_write_json(path, session, prefix=".his-session.")
    with runtime_lock(path):
        save_runtime_atomic(
            path,
            {
                "diplomacyOpen": False,
                "consecutivePasses": 0,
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
    if updated_harnesses != (session.get("harnesses") or {}):
        session["harnesses"] = updated_harnesses
        atomic_write_json(path, session, prefix=".his-session.")
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Applied color-coded tmux pane banners for {len(panes)} role(s): {', '.join(panes.keys())}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    runtime = load_runtime(path, session)

    if args.json:
        safe_barriers = {
            owner: redact_barrier_for_json(b)
            for owner, b in (runtime.get("barriers") or {}).items()
            if not _is_barrier_expired(b, time.time())
        }
        payload = {
            "url": session.get("url", DEFAULT_URL),
            "humanPower": session.get("humanPower"),
            "savesDir": session.get("savesDir", "saves"),
            "memoryDir": effective_memory_dir(session, runtime),
            "panes": session.get("panes") or {},
            "diplomacyOpen": bool(runtime.get("diplomacyOpen", False)),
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
    if session.get("humanName"):
        print(f"Human nickname: {session['humanName']}")
    diplo_open = bool(runtime.get("diplomacyOpen", False))
    rem = diplomacy_remaining_seconds(runtime) if diplo_open else None
    if diplo_open and rem is not None:
        if rem <= 0:
            print("Diplomacy open: False (timer EXPIRED — run `msg.py diplomacy close`)")
        else:
            print(f"Diplomacy open: True ({format_duration(rem)} remaining)")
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
    for role, target in (session.get("panes") or {}).items():
        print(f"  {role:<12} -> {target}")
    return 0


def cmd_diplomacy(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    with runtime_lock(path):
        session = load_session(path)
        runtime = load_runtime(path, session)
        is_open = args.state == "open"
        runtime["diplomacyOpen"] = is_open
        if is_open:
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
                    "secret Power-to-Power tmux messages allowed)"
                )
            else:
                runtime.pop("diplomacyDeadline", None)
                runtime.pop("diplomacyDurationSec", None)
                status = "OPEN (untimed; secret Power-to-Power tmux messages allowed)"
        else:
            runtime.pop("diplomacyDeadline", None)
            runtime.pop("diplomacyDurationSec", None)
            status = "CLOSED (public VASSAL chat only)"
        save_runtime_atomic(path, runtime)
    print(f"Diplomacy Negotiation Segment is now {status} [{runtime_path_for(path)}]")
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
        print("ERROR: Poll message cannot be empty (or use `msg.py poll status|cancel|flush`).", file=sys.stderr)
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
                f"(note: omit the human power '{human_power or 'unknown'}' from `msg.py poll`).",
                file=sys.stderr,
            )
            return 2

        label = sanitize_single_line(args.label) if args.label else ""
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
                    f"(do NOT overwrite earlier turn-*.md files; format freely — see {TURN_MEMORY_GUIDE} for loose guidance), "
                    "then reply `[MEMORY SAVED]` to GM via msg.py."
                )
            else:
                strat_path = f"{mem_dir}/{role}/strategy.md"
                if args.turn == 1:
                    review_clause = (
                        f"inspect your live Turn 1 hand (/api/hand?side={role}&viewer={role}) & board state "
                        f"(/api/state?viewer={role}) and review player-aids/README.md (common pitfalls) & "
                        f"player-aids/strategy/ (your guide plus rivals'), then carefully write {strat_path}"
                    )
                else:
                    review_clause = (
                        f"inspect your live Turn {args.turn} hand (/api/hand?side={role}&viewer={role}) & board state "
                        f"(/api/state?viewer={role}), review your existing {strat_path} and all prior "
                        f"{mem_dir}/{role}/turn-*.md memories (plus player-aids/README.md & player-aids/strategy/), "
                        f"then carefully update {strat_path}"
                    )
                msg = (
                    f"Start of Turn {args.turn}{summary_part}: {review_clause} "
                    f"to set your rolling grand strategy for Turn {args.turn} and the campaign "
                    f"(format freely — see {STRATEGY_GUIDE} for loose guidance; you may also revise {strat_path} at any time during the turn). "
                    "Reply `[STRATEGY UPDATED]` to GM via msg.py when done."
                )
            deliveries.append((role, panes[role], f"[GM] {msg}"))

        if not args.dry_run:
            if args.memory_dir:
                runtime["memoryDir"] = mem_dir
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

    if args.memory_dir and not args.dry_run and runtime.get("memoryDir") != mem_dir:
        with runtime_lock(path):
            fresh_rt = load_runtime(path, session)
            fresh_rt["memoryDir"] = mem_dir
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
    # (role, target, expected_harness, cmd_str, needs_shell_wait)
    relaunch_panes: List[Tuple[str, str, str, str, bool]] = []
    codex_exit_panes: List[Tuple[str, str]] = []
    failed_roles: set[str] = set()

    for role, target, raw_cmd, state, target_harness in plan:
        if state == "claude" and target_harness == "claude":
            clear_deliveries.append((role, target, "/clear"))
        elif state == "codex":
            # Avoid `/new` in Codex CLI (newer versions auto-spawn git worktrees).
            # Exit cleanly to shell (never C-d!) and relaunch directly in repo_root without worktrees.
            launch_h = target_harness or "codex"
            cmd_str = _relaunch_cmd_for_harness(launch_h, root_dir, args)
            if not cmd_str:
                print(f"ERROR: Unsupported harness '{launch_h}' for {role} ({target}).", file=sys.stderr)
                failed_roles.add(role)
                continue
            codex_exit_panes.append((role, target))
            relaunch_panes.append((role, target, launch_h, cmd_str, True))
        elif state == "agy":
            launch_h = target_harness or "agy"
            cmd_str = _relaunch_cmd_for_harness(launch_h, root_dir, args)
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
            cmd_str = _relaunch_cmd_for_harness(target_harness, root_dir, args)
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
                    # Gentle guarded retry for stuck codex panes (never C-d!)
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

                # Brief settle time after TUI prompt renders so bracketed paste is active
                if len(pending_boot) < len(ready_to_launch):
                    time.sleep(1.5)

    if not args.dry_run:
        if clear_deliveries and args.wait > 0:
            time.sleep(args.wait)
        tag_errs = tag_tmux_panes(panes)
        for e in tag_errs:
            print(f"WARN: {e}", file=sys.stderr)
        updated_harnesses = detect_panes_harnesses(panes, session.get("harnesses"))
        if updated_harnesses != (session.get("harnesses") or {}):
            session["harnesses"] = updated_harnesses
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
        guide = STRATEGY_GUIDES.get(role, "player-aids/strategy/")
        if mem_dir:
            if args.turn is not None and args.turn <= 1:
                mem_clause = f"Read {mem_dir}/{role}/strategy.md (if it exists) first, plus "
            else:
                mem_clause = (
                    f"Read {mem_dir}/{role}/strategy.md (if it exists) and all prior "
                    f"{mem_dir}/{role}/turn-*.md memories first, plus "
                )
        else:
            mem_clause = "Read "
        turn_label = f"Turn {args.turn}" if args.turn is not None else "Fresh context"
        extra = f" {sanitize_single_line(args.note)}" if args.note else ""
        brief = (
            f"{turn_label} context brief: You play {role} ({human_clause}). "
            f"{mem_clause}AGENTS.md, vassal-bridge/README.md, the Rule Book (README.md -> rules/ & rules/tables.md), "
            f"and player-aids/README.md (common pitfalls) plus ALL power strategy guides in player-aids/strategy/ "
            f"(starting with {guide}, plus rivals' guides to anticipate and counter their strategies); "
            f"inspect your live hand (/api/hand?side={role}&viewer={role}) and board state "
            f"(/api/state?viewer={role} or `python3 vassal-bridge/his.py status --viewer {role}`).{extra} "
            f"Reply to GM via `python3 vassal-bridge/msg.py --from {role} --to GM \"[READY] {role} ready\"` and wait for your cue."
        )
        brief_deliveries.append((role, target, f"[GM] {brief}"))
        briefed_roles.append(role)

    if not brief_deliveries:
        print("ERROR: No panes were ready to receive a brief.", file=sys.stderr)
        return 1

    if args.poll_ready and not args.dry_run:
        with runtime_lock(path):
            fresh_rt = load_runtime(path, session)
            open_barrier(
                fresh_rt,
                kind="poll",
                owner="GM",
                label=f"Turn {args.turn} ready" if args.turn is not None else "Context reset ready",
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
    print(f"Reset and re-briefed {len(briefed_roles)} power(s): {', '.join(briefed_roles)}.")
    return 0


def cmd_react(args: argparse.Namespace) -> int:
    """
    Direct AI-to-AI baton reaction coordinator with fog-of-war-safe server-side Response/Combat card gating.
    - Posts optional `[ACT]` live narration to VASSAL chat (human sees it, idle AIs stay asleep).
    - Auto-computes Rule 13.2/13.3/13.4/16 publicly visible board targets when `--dest` is supplied.
    - Automatically escalates to GM if the Human power is directly involved as a board target.
    - Silently queries `/api/reactions/eligible` to include ONLY AI powers actually holding
      a trigger-matching Response/Combat card, masking secret passes as an opaque `Responses: all passed`.
    - Returns `[ALL CLEAR]` immediately if nobody needs to respond!
    """
    path = resolve_session_path(args.config)
    sub_tokens = [m.strip() for m in args.message if m.strip()]

    if not args.sender and not args.trigger and len(sub_tokens) == 1 and sub_tokens[0].lower() in ("status", "cancel", "flush"):
        return manage_barrier(sub_tokens[0].lower(), path, "react", args.enter_delay, args.dry_run)

    from_role = normalize_role(args.sender)
    if not from_role:
        print("ERROR: Provide --from <Power|GM> (or use `msg.py react status|cancel|flush`).", file=sys.stderr)
        return 2
    trigger = (args.trigger or "").strip().lower()
    if not trigger:
        print(f"ERROR: Provide --trigger <{'|'.join(REACT_TRIGGERS)}>.", file=sys.stderr)
        return 2

    session = load_session(path)
    panes = normalize_panes(session)
    human_power = normalize_role(session.get("humanPower"))
    base_url = str(session.get("url") or DEFAULT_URL).rstrip("/")

    prompt_note = sanitize_single_line(" ".join(args.message)) if args.message else ""
    announce = sanitize_single_line(args.announce or "")
    label = sanitize_single_line(args.label or "")
    if not label:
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
            return 2
        if r != from_role and r != "GM" and r not in explicit_targets:
            explicit_targets.append(r)

    board_context_bits: List[str] = []
    if args.dest and not args.no_auto_targets:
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
                sp_idx, sea_idx = board.build_space_lookup(map_json)
                sp_name, sea_name = board.resolve_space_name(args.dest, sp_idx, sea_idx)
                if sp_name and trigger in ("move", "assault", "field_battle_step1", "field_battle_combat"):
                    info = board.compute_move_reactors(live_map, map_json, from_role, sp_name, origin=args.origin)
                    for p in info.get("allTargetPowers") or []:
                        if p != from_role and p not in explicit_targets:
                            explicit_targets.append(p)
                    if info.get("interceptors"):
                        int_desc = ", ".join(f"{x['power']}@{x['fromSpace']}({x['units']})" for x in info["interceptors"])
                        board_context_bits.append(f"Legal interceptors: {int_desc}")
                    if info.get("defenders"):
                        def_desc = ", ".join(f"{x['power']}({x['units']})" for x in info["defenders"])
                        board_context_bits.append(f"Defenders in {sp_name}: {def_desc}")
                    elif info.get("emptyEnemyFortController"):
                        board_context_bits.append(f"Empty enemy fort ({info['emptyEnemyFortController']})")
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

    if human_power and (human_power in explicit_targets or args.include_human):
        gm_target = panes.get("GM")
        ctx = " | ".join(board_context_bits)
        summary_txt = announce or prompt_note or label
        esc_msg = (
            f"[REACT ESCALATION: {label}] {from_role} triggers '{trigger}': {summary_txt}"
            + (f" ({ctx})" if ctx else "")
            + f" — Human power {human_power} is directly involved (board targets: {', '.join(explicit_targets) or human_power})."
        )
        if gm_target:
            deliver_tmux([("GM", gm_target, esc_msg)], enter_delay_sec=args.enter_delay, dry_run=args.dry_run, session_path=path)
        print(f"[ESCALATED TO GM] Human power {human_power} is directly involved in '{label}' — GM notified; hold for GM cue.")
        return 0

    combat_sides: List[str] = []
    for tok in split_csv_args(args.combat_sides):
        r = normalize_role(tok)
        if r and r not in combat_sides:
            combat_sides.append(r)
    if not combat_sides and trigger in ("field_battle_combat", "field_battle_post", "naval_combat", "naval_combat_post", "assault"):
        combat_sides = list(explicit_targets)
        if from_role in ALL_POWERS and from_role not in combat_sides:
            combat_sides.append(from_role)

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

    secret_targets: List[str] = []
    if not args.board_only:
        status_code, gate_resp = http_request_status("POST", base_url, "/api/reactions/eligible", payload=gate_payload)
        if status_code == 200 and gate_resp.get("ok"):
            for s in gate_resp.get("eligibleSides") or []:
                r = normalize_role(str(s))
                if r and r in panes and r != from_role and r != "GM" and r not in explicit_targets and r not in secret_targets:
                    secret_targets.append(r)
        else:
            print(
                f"WARN: Bridge /api/reactions/eligible returned HTTP {status_code}: {gate_resp.get('error')}",
                file=sys.stderr,
            )

    all_targets = [p for p in ALL_POWERS if (p in explicit_targets or p in secret_targets) and p in panes]
    explicit_ai = [p for p in explicit_targets if p in panes]
    secret_ai = [p for p in secret_targets if p in panes]

    if not all_targets:
        print(f"[ALL CLEAR] '{label}' ({trigger}): 0 board targets and 0 eligible AI responses — proceed immediately!")
        return 0

    reply_owner = from_role if from_role in panes else "GM"
    ctx_str = (" | " + "; ".join(board_context_bits)) if board_context_bits else ""
    body_desc = announce or prompt_note or label
    extra_q = f" {prompt_note}" if (announce and prompt_note) else ""

    deliveries: List[Tuple[str, str, str]] = []
    for role in all_targets:
        reply_cmd = f"python3 vassal-bridge/msg.py --from {role} --to {reply_owner}"
        if role in explicit_ai:
            msg_txt = (
                f"[REACT from {from_role} | {label}] {body_desc}{ctx_str}.{extra_q} "
                f"Reply directly via `{reply_cmd} \"[PASS]\"` or declare `[INTERCEPT]` / `[AVOID]` / `[WITHDRAW]` / `[RESPONSE]` / `[COMBAT CARD]`."
            )
        else:
            msg_txt = (
                f"[RESPONSE CHECK from {from_role} | {label}] {body_desc}.{extra_q} "
                f"Do you play an applicable Response/Combat card? Reply via `{reply_cmd} \"[PASS]\"` or `\"[RESPONSE] ...\"`."
            )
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
        return 1

    board_str = ", ".join(explicit_ai) if explicit_ai else "none"
    print(
        f"[WAITING] Reaction window '{label}' opened (board targets: {board_str}; response gate active) — "
        f"{reply_owner} will wake once replies complete."
    )
    return 0


def _fetch_hand_counts(base_url: str, viewer: str) -> Dict[str, int]:
    """Read handCounts from lightweight GET /api/health first, falling back to /api/state?maps=none."""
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
    Baton handoff to the next power in Impulse Order, automatically skipping 0-card AI powers
    and detecting 6 consecutive passes (end of Action Phase) or handoff to the Human via GM.
    """
    path = resolve_session_path(args.config)
    from_role = normalize_role(args.sender)
    if not from_role or from_role not in ALL_POWERS:
        print("ERROR: Provide --from <MajorPower>.", file=sys.stderr)
        return 2

    summary = sanitize_single_line(" ".join(args.summary)) if args.summary else ""
    with runtime_lock(path):
        session = load_session(path)
        runtime = load_runtime(path, session)
        panes = normalize_panes(session)
        human_power = normalize_role(session.get("humanPower"))
        base_url = str(session.get("url") or DEFAULT_URL).rstrip("/")
        consec_passes = int(runtime.get("consecutivePasses", 0) or 0)
        consec_passes = (consec_passes + 1) if args.passed else 0

        hand_counts = _fetch_hand_counts(base_url, from_role)

        start_idx = ALL_POWERS.index(from_role)
        skipped: List[str] = []
        next_power: Optional[str] = None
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
    qpath = gm_queue_path_for(path)
    if not gm_queue_has_items(qpath):
        print("GM queue is empty.")
        return 0
    flushed, errs = flush_gm_queue(
        panes["GM"],
        qpath,
        enter_delay_sec=args.enter_delay,
        dry_run=args.dry_run,
    )
    if errs:
        for e in errs:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    if flushed == 0:
        if gm_queue_has_items(qpath):
            print("GM prompt busy (human typing detected); keeping queued messages deferred.")
        else:
            print("GM queue is empty.")
        return 0
    print(f"Flushed {flushed} queued GM message(s).")
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    runtime = load_runtime(path, session)
    panes = normalize_panes(session)
    human_power = normalize_role(session.get("humanPower"))
    diplomacy_open = bool(runtime.get("diplomacyOpen", False))

    from_role = normalize_role(args.sender)
    if not from_role:
        print(
            f"ERROR: Unknown --from role '{args.sender}'. "
            "Valid roles: GM, Ottoman, Hapsburgs, England, France, Papacy, Protestant.",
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
                # Fog-of-war fix: pass quiet_roles={owner_role} so final responder never sees other replies on stdout!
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

    # 2. Enforce secret diplomacy rule: Power <-> Power tmux messages only allowed when diplomacyOpen=true and not expired
    is_power_to_power = (from_role != "GM") and any(r != "GM" for r in recipient_roles)
    rem_sec = diplomacy_remaining_seconds(runtime) if diplomacy_open else None
    if is_power_to_power and not diplomacy_open:
        print(
            "BLOCKED: Secret tmux diplomacy is CLOSED (diplomacyOpen=false). "
            "All Power-to-Power communication outside the Negotiation Segment must go through "
            "public VASSAL chat (POST http://127.0.0.1:18421/api/chat), except replies to an active `msg.py react` window. "
            "Only GM <-> Power tmux messages are allowed right now.",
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
            "Stop negotiating and ping GM [DONE] / wait for public declarations.",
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

    errors = deliver_tmux(deliveries, enter_delay_sec=enter_delay, dry_run=args.dry_run, session_path=path)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    if is_power_to_power and rem_sec is not None and rem_sec > 0:
        print(f"Diplomacy timer: {format_duration(rem_sec)} remaining (hard cap).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Manage .his-session.json / .his-runtime.json and send safe tmux messages between Here I Stand agents."
    )
    sub = p.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="Create/overwrite .his-session.json with the static tmux pane map.")
    p_init.add_argument("--config", default=None, help=f"Path to session JSON (default: {DEFAULT_SESSION_NAME})")
    p_init.add_argument("--url", default=DEFAULT_URL, help="VASSAL bridge base URL")
    p_init.add_argument(
        "--pane",
        action="append",
        default=[],
        metavar="ROLE=TARGET",
        help="Map role to tmux pane (repeatable), e.g. --pane GM=his:1.1 --pane France=his:2.1",
    )
    p_init.add_argument("--human", default=None, help="Human-controlled power (auto-detected if omitted)")
    p_init.add_argument("--human-name", default=None, help="Human's VASSAL player nickname (optional)")
    p_init.add_argument("--saves-dir", default="saves", help="Directory for .vsav checkpoints (default: saves)")
    p_init.add_argument(
        "--memory-dir",
        default=DEFAULT_MEMORY_DIR,
        help=f"Directory for private per-power turn-*.md memories and strategy.md (default: {DEFAULT_MEMORY_DIR})",
    )
    p_init.add_argument("--no-verify", action="store_true", help="Skip checking tmux pane existence")
    p_init.add_argument("--no-tag", action="store_true", help="Skip applying color-coded tmux pane border badges")
    p_init.set_defaults(func=cmd_init)

    # tag
    p_tag = sub.add_parser("tag", help="(Re-)apply color-coded tmux pane border badges for all registered panes.")
    p_tag.add_argument("--config", default=None, help=f"Path to session JSON (default: {DEFAULT_SESSION_NAME})")
    p_tag.set_defaults(func=cmd_tag)

    # status
    p_status = sub.add_parser("status", help="Show the current pane map, diplomacy state, and active barriers.")
    p_status.add_argument("--config", default=None, help=f"Path to session JSON (default: {DEFAULT_SESSION_NAME})")
    p_status.add_argument("--json", action="store_true", help="Print fog-of-war-safe JSON")
    p_status.set_defaults(func=cmd_status)

    # diplomacy
    p_diplo = sub.add_parser("diplomacy", help="Open or close the secret tmux Diplomacy Negotiation Segment.")
    p_diplo.add_argument("state", choices=["open", "close"], help="Whether secret Power-to-Power tmux messaging is open")
    p_diplo.add_argument("--config", default=None, help=f"Path to session JSON (default: {DEFAULT_SESSION_NAME})")
    p_diplo.add_argument(
        "--minutes",
        type=float,
        default=DEFAULT_DIPLOMACY_MINUTES,
        help="Hard time limit in minutes when opening diplomacy (default: 5; 0 = untimed)",
    )
    p_diplo.add_argument(
        "--seconds",
        type=float,
        default=None,
        help="Override hard time limit in seconds when opening diplomacy",
    )
    p_diplo.set_defaults(func=cmd_diplomacy)

    # poll
    p_poll = sub.add_parser(
        "poll",
        help="Fan out a GM prompt to multiple AIs and wake GM once when all reply (or manage: status|cancel|flush).",
    )
    p_poll.add_argument("--config", default=None, help=f"Path to session JSON (default: {DEFAULT_SESSION_NAME})")
    p_poll.add_argument(
        "--to",
        action="append",
        default=[],
        help="AI power(s) to poll, comma-separated or repeatable, or 'all'",
    )
    p_poll.add_argument("--label", default="", help="Short label shown in [POLL COMPLETE: <label>]")
    p_poll.add_argument(
        "--interrupt-on-action",
        action="store_true",
        help="Wake GM immediately if any power sends a non-[PASS] reply (default: wait for all polled powers).",
    )
    p_poll.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_POLL_TIMEOUT_SEC,
        help="Seconds before an unanswered poll auto-expires (default: 600).",
    )
    p_poll.add_argument("--stdin", action="store_true", help="Read prompt text from stdin")
    p_poll.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_poll.add_argument("--dry-run", action="store_true", help="Print what would be sent without modifying runtime or tmux")
    p_poll.add_argument("message", nargs="*", help="Prompt text, or one of: status, cancel, flush")
    p_poll.set_defaults(func=cmd_poll)

    # memory
    p_mem = sub.add_parser(
        "memory",
        help="Cue all AI powers to write an immutable end-of-turn turn-<N>.md memory and wake GM once all confirm.",
    )
    p_mem.add_argument("--config", default=None, help=f"Path to session JSON (default: {DEFAULT_SESSION_NAME})")
    p_mem.add_argument("--turn", type=int, required=True, help="Turn number just completed (>= 1)")
    p_mem.add_argument(
        "--memory-dir",
        default=None,
        help=f"Per-power memory/strategy directory (default: manifest memoryDir or {DEFAULT_MEMORY_DIR})",
    )
    p_mem.add_argument("--summary", default="", help="Optional 1-line turn summary appended to the cue")
    p_mem.add_argument("--powers", action="append", default=[], help="Subset of powers (default: all AI powers)")
    p_mem.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Poll timeout seconds (default: 600)")
    p_mem.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_mem.add_argument("--dry-run", action="store_true", help="Print what would be sent without calling tmux")
    p_mem.set_defaults(func=cmd_memory)

    # strategy
    p_strat = sub.add_parser(
        "strategy",
        help="Cue all AI powers at turn start (after Card Draw) to carefully update strategy.md and wake GM once all confirm.",
    )
    p_strat.add_argument("--config", default=None, help=f"Path to session JSON (default: {DEFAULT_SESSION_NAME})")
    p_strat.add_argument("--turn", type=int, required=True, help="Upcoming turn number (>= 1)")
    p_strat.add_argument(
        "--memory-dir",
        default=None,
        help=f"Per-power memory/strategy directory (default: manifest memoryDir or {DEFAULT_MEMORY_DIR})",
    )
    p_strat.add_argument("--summary", default="", help="Optional 1-line turn-start context appended to the cue")
    p_strat.add_argument("--powers", action="append", default=[], help="Subset of powers (default: all AI powers)")
    p_strat.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Poll timeout seconds (default: 600)")
    p_strat.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_strat.add_argument("--dry-run", action="store_true", help="Print what would be sent without calling tmux")
    p_strat.set_defaults(func=cmd_strategy)

    # reset
    p_reset = sub.add_parser(
        "reset",
        help="Wipe/relaunch Power AI panes per harness (claude /clear, codex/agy exit+relaunch), re-tag, and re-brief.",
    )
    p_reset.add_argument("--config", default=None, help=f"Path to session JSON (default: {DEFAULT_SESSION_NAME})")
    p_reset.add_argument("--turn", type=int, default=None, help="Upcoming turn number for the fresh context brief")
    p_reset.add_argument(
        "--memory-dir",
        default=None,
        help=f"Directory containing <Power>/strategy.md and <Power>/turn-*.md (default: manifest memoryDir or {DEFAULT_MEMORY_DIR})",
    )
    p_reset.add_argument("--powers", action="append", default=[], help="Subset of powers to reset (default: all AI powers)")
    p_reset.add_argument(
        "--harness",
        choices=["claude", "codex", "agy"],
        default=None,
        help="Explicit harness override when relaunching shell panes without a saved harness.",
    )
    p_reset.add_argument("--agy-cmd", default="agy", help="Command used to relaunch agy panes (default: agy)")
    p_reset.add_argument("--codex-cmd", default="codex", help="Command used to relaunch codex panes without worktrees (default: codex)")
    p_reset.add_argument(
        "--claude-cmd",
        default="claude --dangerously-skip-permissions",
        help="Command used to relaunch claude panes from shell (default: claude --dangerously-skip-permissions)",
    )
    p_reset.add_argument("--wait", type=float, default=5.0, help="Seconds to wait after /clear before sending re-briefs (default: 5)")
    p_reset.add_argument("--boot-wait", type=float, default=25.0, help="Max seconds to wait for relaunched TUIs to render their prompt (default: 25)")
    p_reset.add_argument("--note", default="", help="Optional extra sentence appended to the fresh brief")
    p_reset.add_argument("--no-brief", action="store_true", help="Only reset & re-tag panes without sending re-briefs")
    p_reset.add_argument("--poll-ready", action="store_true", help="Open a poll to collect [READY] replies into one GM wakeup")
    p_reset.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_reset.add_argument("--dry-run", action="store_true", help="Print the reset plan without touching tmux")
    p_reset.set_defaults(func=cmd_reset)

    # react
    p_react = sub.add_parser(
        "react",
        help="Direct AI-to-AI reaction window with auto-interceptors & zero-leak Response/Combat card gating (or status|cancel|flush).",
    )
    p_react.add_argument("--config", default=None, help=f"Path to session JSON (default: {DEFAULT_SESSION_NAME})")
    p_react.add_argument("--from", dest="sender", default=None, help="Active power initiating the action (e.g. Hapsburgs)")
    p_react.add_argument(
        "--trigger",
        default=None,
        help=f"Trigger type: {', '.join(REACT_TRIGGERS)}",
    )
    p_react.add_argument("--origin", default=None, help="Origin space being moved from")
    p_react.add_argument("--dest", default=None, help="Destination space or sea zone (auto-detects Rule 13.2/13.3/16 board targets)")
    p_react.add_argument("--to", action="append", default=[], help="Explicit target power(s), comma-separated or repeatable")
    p_react.add_argument("--combat-sides", action="append", default=[], help="Powers participating in combat (for Combat card gating)")
    p_react.add_argument("--leader", action="store_true", help="Moving/assaulting formation includes an army leader (enables Gout)")
    p_react.add_argument("--mandatory", action="store_true", help="Event is Mandatory (Wartburg cannot cancel)")
    p_react.add_argument("--non-papal-home", action="store_true", help="Event is a non-Papal Home Card (Wartburg cannot cancel)")
    p_react.add_argument("--include-attacker", action="store_true", help="Include active power in combat card gate")
    p_react.add_argument("--include-halleys", action="store_true", help="Also gate for Halley's Comet")
    p_react.add_argument("--include-human", action="store_true", help="Force escalation to GM for Human power")
    p_react.add_argument("--no-auto-targets", action="store_true", help="Skip map-based interceptor/defender auto-detection")
    p_react.add_argument("--board-only", action="store_true", help="Skip Response/Combat card gate (only query explicit/board targets)")
    p_react.add_argument("--label", default="", help="Short label shown in [REACT COMPLETE: <label>]")
    p_react.add_argument("--announce", default="", help="Live narration posted as silent [ACT] VASSAL chat for the Human")
    p_react.add_argument("--interrupt-on-action", action="store_true", help="Wake caller immediately on first non-[PASS]")
    p_react.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Seconds before auto-expiry (default: 600)")
    p_react.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_react.add_argument("--dry-run", action="store_true", help="Preview without posting chat or messaging panes")
    p_react.add_argument("message", nargs="*", help="Extra prompt note, or one of: status, cancel, flush")
    p_react.set_defaults(func=cmd_react)

    # next
    p_next = sub.add_parser(
        "next",
        help="Pass the Action Phase baton to the next power in Impulse Order, auto-skipping 0-card AIs.",
    )
    p_next.add_argument("--config", default=None, help=f"Path to session JSON (default: {DEFAULT_SESSION_NAME})")
    p_next.add_argument("--from", dest="sender", required=True, help="Power finishing its impulse")
    p_next.add_argument("--passed", action="store_true", help="Mark this impulse as a Pass (tracks 6 consecutive passes)")
    p_next.add_argument("--no-skip-empty", action="store_true", help="Do not auto-skip 0-card AI powers")
    p_next.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_next.add_argument("--dry-run", action="store_true", help="Preview next target without posting chat or messaging GM")
    p_next.add_argument("summary", nargs="*", help="1-line summary of the impulse just completed")
    p_next.set_defaults(func=cmd_next)

    # flush-gm
    p_fgm = sub.add_parser("flush-gm", help="Deliver any GM messages deferred while the human was typing.")
    p_fgm.add_argument("--config", default=None, help=f"Path to session JSON (default: {DEFAULT_SESSION_NAME})")
    p_fgm.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_fgm.add_argument("--dry-run", action="store_true", help="Preview queued GM messages without sending")
    p_fgm.set_defaults(func=cmd_flush_gm)

    # send
    p_send = sub.add_parser("send", help="Send a safe literal tmux message to one or more roles.")
    p_send.add_argument("--config", default=None, help=f"Path to session JSON (default: {DEFAULT_SESSION_NAME})")
    p_send.add_argument("--from", dest="sender", required=True, help="Sender role (GM or power name)")
    p_send.add_argument(
        "--to",
        action="append",
        default=[],
        required=True,
        help="Recipient role(s), comma-separated or repeatable, or 'all'",
    )
    p_send.add_argument("--stdin", action="store_true", help="Read message text from stdin")
    p_send.add_argument("--enter-delay", type=float, default=None, help=ENTER_DELAY_HELP)
    p_send.add_argument(
        "--bypass-poll",
        action="store_true",
        help="Deliver straight to target even if an active barrier is waiting on the sender.",
    )
    p_send.add_argument("--dry-run", action="store_true", help="Print what would be sent without calling tmux")
    p_send.add_argument("message", nargs="*", help="Message text (or '-' to read from stdin)")
    p_send.set_defaults(func=cmd_send)

    return p


def normalize_argv(argv: List[str]) -> List[str]:
    """Allow shorthand `msg.py --from X --to Y "..."` as an alias for `msg.py send ...`."""
    if not argv:
        return argv
    known = {"init", "tag", "status", "diplomacy", "poll", "react", "next", "flush-gm", "memory", "strategy", "reset", "send", "-h", "--help"}
    if argv[0] not in known:
        if len(argv) >= 3 and argv[0] == "--config" and argv[2] in known:
            return [argv[2], argv[0], argv[1]] + argv[3:]
        if len(argv) >= 2 and argv[0].startswith("--config=") and argv[1] in known:
            return [argv[1], argv[0]] + argv[2:]
        return ["send"] + argv
    return argv


def main(argv: Optional[List[str]] = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(normalize_argv(raw))
    try:
        return args.func(args)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
