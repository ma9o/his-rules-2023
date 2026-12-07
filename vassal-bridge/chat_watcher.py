#!/usr/bin/env python3
"""
VASSAL Chat -> tmux event watcher & self-healing session supervisor
for multi-agent Here I Stand games.

Runs continuously alongside `./his`:
  1. Long-polls `/api/log/wait` and pushes VASSAL Chatter lines into target AI panes
     (respecting `@mentions`, silent `[ACT]`/`[INFO]`/`[LOG]` prefixes, and GM typing guard).
  2. Supports Human quick commands in VASSAL chat (`/done`, `/pass`, `/pause`) routed straight
     to the GM pane with recent VASSAL engine log lines attached (no AI wakeups).
  3. Automatically manages the Diplomacy countdown timer (1m warning + automatic close at 0:00).
  4. Runs a stuck-barrier & dropped-Enter watchdog over `.his-runtime.json` (`react` & `poll`).
  5. Monitors `/api/dialogs` for unexpected modal Swing dialogs and alerts the GM once.

Only reads public endpoints (/api/health, /api/log/wait, /api/dialogs) — never touches private hands.
"""

from __future__ import annotations

import argparse
from collections import deque
import os
import re
import signal
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from his_cli.infra import (
    DEFAULT_BATON_RECAP_LIMIT,
    DEFAULT_URL,
    MAJOR_POWERS,
    BridgeConnectionError,
    _is_barrier_expired,
    advance_baton,
    any_pane_queue_has_items,
    append_chronicle_event,
    can_open_parallel_religion_check,
    consume_on_deck_prepped,
    deliver_tmux,
    diplomacy_remaining_seconds,
    extract_pane_prompt_draft,
    fetch_hand_counts,
    flush_all_pane_queues,
    format_baton_recap,
    format_duration,
    format_on_deck_message,
    format_parallel_check_messages,
    get_active_power_entries,
    get_recent_baton_history,
    gm_queue_path_for,
    http_get_json,
    http_request_status,
    is_pane_idle,
    load_runtime,
    load_session,
    load_session_optional,
    norm_key,
    normalize_role,
    open_parallel_religion_check,
    pane_queue_has_items,
    parse_pane_spec,
    plan_on_deck_dispatches,
    post_act_silent,
    resolve_on_deck_config,
    run_tmux,
    runtime_lock,
    sanitize_single_line,
    save_runtime_atomic,
    verify_tmux_pane,
)


BROADCAST_MENTIONS: Set[str] = {"all", "everyone", "table", "players"}

# Matches VASSAL Chatter chat lines: "<Sender> - message" (with optional leading "- ")
CHAT_LINE_RE = re.compile(r"^(?:-\s*)?<([^<>]+)>\s*-\s*(.+)$")

# Matches @Role mentions not preceded by an identifier character
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z][A-Za-z0-9_-]*)")

# Matches leading addressee block(s) at the start of a baton/directed chat line (e.g. "@France ..." or "@France @England ...")
LEADING_MENTIONS_RE = re.compile(r"^((?:@[A-Za-z][A-Za-z0-9_-]*[\s,;:/-]*)+)")

SILENT_CHAT_PREFIX_RE = re.compile(r"^\[(?:act|action|info|log|silent)\b[^\]]*\]", re.IGNORECASE)

# Human quick commands in VASSAL Chatter (routed to GM, with optional fast-path baton handoff on /done & /pass)
HUMAN_QUICK_CMD_RE = re.compile(r"^/(done|pass|pass-impulse|pause)(?:\s+(.*))?$", re.IGNORECASE)

# Trailing baton handoff cue emitted by `./his next` and `/done` fast-pass
BATON_CUE_RE = re.compile(
    r"\bYour\s+(?:impulse|Spring\s+Deployment|Declarations?\s+of\s+War)\s*[!.?]*$",
    re.IGNORECASE,
)

# System/save noise ignored when auto-summarizing bare Human `/done` from VASSAL engine lines
ENGINE_NOISE_RE = re.compile(
    r"^(?:-\s*(?:Saving game|Game Saved|Loading game)|\*+\s*HTTP Bridge)",
    re.IGNORECASE,
)

# Unsubmitted message prefixes our own harness sends to AI panes (for dropped-Enter recovery)
HARNESS_MSG_PREFIXES: Tuple[str, ...] = (
    "[gm] ",
    "[on-deck]",
    "[parallel ",
    "[react ",
    "[react escalation",
    "[response check ",
    "[secret diplo",
    "[verified card reveal",
    "[vassal chat ",
    "[watchdog]",
    "[diplomacy timer]",
    "[pasted content",
)


def parse_chat_line(text: str) -> Optional[Tuple[str, str]]:
    """Return (raw_sender, message) if `text` is a VASSAL chat line, else None."""
    m = CHAT_LINE_RE.match(text.strip())
    if not m:
        return None
    return m.group(1).strip(), m.group(2).strip()


def extract_mentions(message: str) -> Tuple[Set[str], bool]:
    """
    Extract canonical @mentioned roles from a chat message.
    Returns (mentioned_roles, has_broadcast_mention).
    """
    roles: Set[str] = set()
    broadcast = False
    for m in MENTION_RE.finditer(message):
        token = m.group(1).lower()
        if token in BROADCAST_MENTIONS:
            broadcast = True
            continue
        role = normalize_role(token)
        if role:
            roles.add(role)
    return roles, broadcast


def extract_leading_mentions(message: str) -> Tuple[Set[str], bool]:
    """
    Extract @mentioned roles appearing ONLY in the leading addressee prefix of a message
    (e.g., `@France ... (pass to @Papacy next)` -> `({'France'}, False)`).
    Prevents incidental body mentions inside baton handoffs from waking downstream powers early.
    """
    lm = LEADING_MENTIONS_RE.match(message.strip())
    if not lm:
        return set(), False
    return extract_mentions(lm.group(1))


@dataclass
class WatcherConfig:
    url: str = DEFAULT_URL
    panes: Dict[str, str] = field(default_factory=dict)
    human_power: Optional[str] = None
    human_name: Optional[str] = None
    gm_all_chat: bool = False
    gm_reports: bool = False
    report_debounce_sec: float = 2.0
    wait_timeout_ms: int = 45_000
    enter_delay_sec: Optional[float] = None
    watchdog_enabled: bool = True
    react_nudge_sec: float = 30.0
    poll_nudge_sec: float = 150.0
    turn_nudge_sec: float = 150.0
    escalate_after_sec: float = 45.0
    dialog_watch_enabled: bool = True
    dialog_poll_sec: float = 8.0
    fast_human_done: bool = True
    dry_run: bool = False
    verbose: bool = False


def apply_config_dict(cfg: WatcherConfig, data: dict) -> None:
    if "url" in data and data["url"]:
        cfg.url = str(data["url"]).rstrip("/")
    if "humanPower" in data and data["humanPower"]:
        cfg.human_power = normalize_role(str(data["humanPower"])) or str(data["humanPower"])
    if "humanName" in data and data["humanName"]:
        cfg.human_name = str(data["humanName"]).strip()
    if "gmAllChat" in data:
        cfg.gm_all_chat = bool(data["gmAllChat"])
    if "gmReports" in data:
        cfg.gm_reports = bool(data["gmReports"])
    if "reportDebounceSec" in data:
        cfg.report_debounce_sec = float(data["reportDebounceSec"])
    if "enterDelaySec" in data:
        cfg.enter_delay_sec = float(data["enterDelaySec"])
    if "panes" in data and isinstance(data["panes"], dict):
        parsed: Dict[str, str] = {}
        for raw_role, target in data["panes"].items():
            role = normalize_role(str(raw_role))
            if not role:
                raise ValueError(f"Unknown role '{raw_role}' in config 'panes'")
            if target:
                parsed[role] = str(target).strip()
        cfg.panes = parsed


def resolve_sender(raw_sender: str, cfg: WatcherConfig) -> Tuple[Optional[str], bool, str]:
    """
    Resolve a VASSAL chat sender string into:
      (sender_role, is_human, display_label)
    """
    role = normalize_role(raw_sender)
    if role == "GM":
        return "GM", False, "GM"

    if cfg.human_name and raw_sender.strip().lower() == cfg.human_name.strip().lower():
        label = f"{cfg.human_power} / {raw_sender}" if cfg.human_power else f"Human / {raw_sender}"
        return cfg.human_power, True, label

    if role is not None:
        is_human = (cfg.human_power == role) and (role not in cfg.panes)
        return role, is_human, role

    if cfg.human_power:
        return cfg.human_power, True, f"{cfg.human_power} / {raw_sender}"
    return None, True, raw_sender


def _summarize_engine_lines(lines: Optional[List[str]], max_chars: int = 240) -> str:
    """Build a compact 1-line fallback summary from recent VASSAL engine lines for bare `/done`."""
    if not lines:
        return ""
    cleaned: List[str] = []
    for raw in lines:
        txt = sanitize_single_line(raw)
        if not txt or ENGINE_NOISE_RE.match(txt):
            continue
        txt = re.sub(r"^(?:[*•-]+\s*)+", "", txt).strip()
        if not txt:
            continue
        if cleaned and cleaned[-1] == txt:
            continue
        cleaned.append(txt)
    if not cleaned:
        return ""
    joined = "; ".join(cleaned[-5:])
    if len(joined) > max_chars:
        cut = joined[: max_chars - 3]
        if " " in cut and cut.rfind(" ") >= max_chars // 2:
            cut = cut[: cut.rfind(" ")]
        joined = cut.rstrip(" ,;:-") + "..."
    return joined


def _enrich_baton_chat_delivery(
    seq: int,
    sender_role: Optional[str],
    sender_label: str,
    message: str,
    next_power: str,
    config_path: Optional[str],
) -> Optional[str]:
    """
    When routing a baton handoff (`@NextPower ... Your impulse/Spring Deployment/Declarations of War!`),
    attach the accumulated chronological recap of up to 5 preceding impulses from `.his-runtime.json`
    so the waking power gets full context without O(N^2) duplication in VASSAL Chatter.
    """
    if not config_path or not os.path.isfile(config_path):
        return None
    try:
        session = load_session(config_path)
        rt = load_runtime(config_path, session)
    except Exception:
        return None

    recent = get_recent_baton_history(
        rt,
        for_power=next_power,
        limit=DEFAULT_BATON_RECAP_LIMIT,
    )
    if not recent:
        return None

    last_real = next((e for e in reversed(recent) if not e.get("autoSkipped")), None)
    same_sender = last_real is not None and last_real.get("power") == sender_role
    same_content = False
    if same_sender and last_real is not None:
        last_sum_norm = norm_key(str(last_real.get("summary") or ""))
        msg_norm = norm_key(message)
        same_content = (
            (bool(last_sum_norm) and last_sum_norm in msg_norm)
            or (bool(last_real.get("passed")) and "pass" in msg_norm)
        )

    prepped_tail = (
        " [Prepped on-deck: run `./his sitrep --delta` to check only what changed, then execute immediately!]"
        if rt.get("lastPreppedBaton") == next_power
        else ""
    )
    recap = format_baton_recap(recent, current_phase=rt.get("phase"))
    if same_content:
        if len(recent) <= 1:
            return (f"[VASSAL CHAT #{seq}] <{sender_label}> - {message}{prepped_tail}") if prepped_tail else None
        cue_m = BATON_CUE_RE.search(message.strip())
        cue_tail = cue_m.group(0).strip() if cue_m else "Your impulse!"
        return (
            f"[VASSAL CHAT #{seq}] <{sender_label}> - @{next_power} {cue_tail}{prepped_tail} "
            f"|| Recent impulses ({len(recent)}): {recap}"
        )

    return f"[VASSAL CHAT #{seq}] <{sender_label}> - {message}{prepped_tail} || Prior impulses ({len(recent)}): {recap}"


def _fast_handoff_human_turn(
    cmd_word: str,
    extra: str,
    cfg: WatcherConfig,
    config_path: Optional[str],
    recent_engine_lines: Optional[List[str]] = None,
) -> Tuple[Optional[str], Optional[str], bool]:
    """
    Fast-path baton handoff when the Human types `/done [summary]` or `/pass [summary]` in VASSAL chat.
    Returns (next_ai_power_or_None, phase_end_note_or_None, did_handoff).
    Never runs when `diplomacyOpen=true`, when `--gm` is in `extra`, or when `config_path` is absent.
    """
    if not cfg.fast_human_done or not config_path or not os.path.isfile(config_path):
        return None, None, False
    if cmd_word not in ("done", "pass") or "--gm" in extra.lower():
        return None, None, False
    human_p = normalize_role(cfg.human_power)
    if not human_p or human_p not in MAJOR_POWERS:
        return None, None, False

    passed = (cmd_word == "pass")
    clean_extra = sanitize_single_line(extra)
    fallback_summary = (
        clean_extra
        or ("PASS" if passed else _summarize_engine_lines(recent_engine_lines))
        or None
    )

    parallel_check_msgs: Dict[str, str] = {}
    parallel_check_powers: List[str] = []
    on_deck_deliveries: List[Tuple[str, str, str]] = []
    try:
        with runtime_lock(config_path):
            session = load_session(config_path)
            on_deck_enabled, on_deck_depth = resolve_on_deck_config(session)
            par_rel_enabled = bool(session.get("parallelReligion", True))
            rt = load_runtime(config_path, session)
            if rt.get("diplomacyOpen"):
                return None, None, False
            phase = str(rt.get("phase") or "action").strip().lower()
            if phase not in ("action", "spring", "dow"):
                return None, None, False

            hand_counts = fetch_hand_counts(cfg.url, viewer=human_p) if phase == "action" else None
            outcome = advance_baton(
                rt,
                from_power=human_p,
                phase=phase,
                passed=passed,
                human_power=human_p,
                hand_counts=hand_counts,
                skip_empty=True,
                summary=fallback_summary,
            )
            if (
                not outcome.get("parallelJoined")
                and not outcome.get("parallelWaiting")
                and not outcome.get("parallelLane")
                and not outcome.get("parallelAutoActivated")
            ):
                can_par, rel_powers = can_open_parallel_religion_check(
                    phase=phase,
                    from_power=human_p,
                    next_power=outcome["nextPower"],
                    phase_ended=outcome["phaseEnded"],
                    consecutive_passes=outcome["consecutivePasses"],
                    human_power=human_p,
                    panes=cfg.panes,
                    hand_counts=hand_counts,
                    enabled=par_rel_enabled,
                )
                if can_par:
                    consec_before = (
                        outcome["consecBeforeReligion"]
                        if outcome.get("consecBeforeReligion") is not None
                        else outcome["consecutivePasses"]
                    )
                    open_parallel_religion_check(
                        rt,
                        from_power=human_p,
                        rel_powers=rel_powers,
                        consec_before_fork=consec_before,
                        pre_skipped=outcome["skipped"],
                        hand_counts=hand_counts,
                    )
                    rt["onDeckPower"] = None
                    parallel_check_powers = rel_powers
                    waiting_hist = (
                        get_recent_baton_history(rt, for_power=rel_powers[1], limit=DEFAULT_BATON_RECAP_LIMIT)
                        if len(rel_powers) > 1
                        else None
                    )
                    parallel_check_msgs = format_parallel_check_messages(
                        from_power=human_p,
                        summary=outcome["summary"],
                        rel_powers=rel_powers,
                        skipped=outcome["skipped"],
                        active_history=outcome.get("recentHistory") or [],
                        waiting_history=waiting_hist,
                    )
            if outcome.get("nextPower"):
                consume_on_deck_prepped(rt, outcome["nextPower"], phase=phase)
            if (
                on_deck_enabled
                and not outcome["phaseEnded"]
                and not parallel_check_msgs
                and not outcome.get("parallelWaiting")
                and outcome.get("nextPower")
                and outcome["nextPower"] != human_p
                and outcome["nextPower"] in cfg.panes
            ):
                on_deck_deliveries = plan_on_deck_dispatches(
                    rt,
                    anchor_power=outcome["nextPower"],
                    active_label=outcome["nextPower"],
                    phase=phase,
                    human_power=human_p,
                    panes=cfg.panes,
                    hand_counts=hand_counts,
                    consecutive_passes=outcome["consecutivePasses"],
                    depth=on_deck_depth,
                )
            if not cfg.dry_run:
                save_runtime_atomic(config_path, rt)
    except Exception:
        return None, None, False

    phase = outcome["phase"]
    next_power = outcome["nextPower"]
    phase_ended = outcome["phaseEnded"]
    skipped = outcome["skipped"]

    if outcome.get("parallelWaiting"):
        wait_on = outcome["parallelWaiting"]
        if not cfg.dry_run:
            post_act_silent(
                cfg.url,
                human_p,
                f"{human_p} finished parallel impulse (waiting on {wait_on} before advancing baton).",
            )
        return None, f"parallel impulse recorded; waiting on {wait_on}", True

    if parallel_check_msgs:
        first_rel = parallel_check_powers[0]
        skip_note = f" (auto-passed 0-card: {', '.join(skipped)})" if skipped else ""
        act_txt = outcome.get("summary") or clean_extra or ("PASS" if passed else f"{human_p} completed {phase}.")
        if not cfg.dry_run:
            try:
                post_act_silent(
                    cfg.url,
                    human_p,
                    f"{act_txt}{skip_note} (religious-only parallel check opened for {', '.join(parallel_check_powers)} || Ottoman)",
                )
            except Exception:
                pass
            deliveries = [(role, cfg.panes[role], msg) for role, msg in parallel_check_msgs.items() if role in cfg.panes]
            deliver_tmux(
                deliveries,
                enter_delay_sec=cfg.enter_delay_sec,
                dry_run=False,
                session_path=config_path,
            )
        note_bits = [f"parallel-check: {', '.join(parallel_check_powers)}"]
        if skipped:
            note_bits.append(f"auto-passed 0-card: {', '.join(skipped)}")
        return first_rel, "; ".join(note_bits), True

    if phase_ended:
        note = f"{phase.upper()} ended" + (" (6 consecutive passes)" if phase == "action" else "")
        return None, note, True

    if not next_power or next_power == human_p or next_power not in cfg.panes:
        return None, None, False

    skip_note = f" (auto-passed 0-card: {', '.join(skipped)})" if skipped else ""
    join_note = " (parallel impulses complete)" if outcome.get("parallelJoined") else ""
    cue_tail = (
        "Your Spring Deployment!" if phase == "spring"
        else ("Your Declarations of War!" if phase == "dow" else "Your impulse!")
    )
    act_txt = outcome.get("summary") or clean_extra or ("PASS" if passed else f"{human_p} completed {phase}.")
    chat_msg = f"@{next_power} {act_txt}{join_note}{skip_note} {cue_tail}"
    if not cfg.dry_run:
        try:
            http_request_status("POST", cfg.url, "/api/chat", payload={"actor": human_p, "message": chat_msg})
        except Exception:
            return None, None, False
        if on_deck_deliveries:
            deliver_tmux(
                on_deck_deliveries,
                session_path=config_path,
                quiet_roles={r for r, _, _ in on_deck_deliveries},
            )
            append_chronicle_event(
                config_path,
                session,
                {
                    "kind": "on_deck",
                    "phase": phase,
                    "anchor": next_power,
                    "powers": [r for r, _, _ in on_deck_deliveries],
                },
            )
    return next_power, skip_note.strip() or None, True


def route_chat(
    seq: int,
    raw_sender: str,
    message: str,
    cfg: WatcherConfig,
    recent_engine_lines: Optional[List[str]] = None,
    config_path: Optional[str] = None,
) -> Tuple[List[Tuple[str, str]], str]:
    """Compute (target_panes, formatted_payload) for a parsed VASSAL chat line."""
    sender_role, is_human, sender_label = resolve_sender(raw_sender, cfg)
    stripped = message.strip()

    # 0. Human VASSAL-chat quick commands (/done, /pass, /pass-impulse, /pause)
    if is_human:
        qm = HUMAN_QUICK_CMD_RE.match(stripped)
        if qm and "GM" in cfg.panes:
            cmd_word = qm.group(1).lower()
            extra = (qm.group(2) or "").strip()
            body = f"/{cmd_word}" + (f" {extra}" if extra else "")
            log_tail = ""
            if recent_engine_lines:
                snippet = " | ".join(sanitize_single_line(x) for x in recent_engine_lines[-8:])
                log_tail = f" | Recent VASSAL log: {snippet}"
            next_ai, note, did_fast = _fast_handoff_human_turn(
                cmd_word, extra, cfg, config_path, recent_engine_lines=recent_engine_lines
            )
            if did_fast and next_ai:
                extra_note = f" [{note}]" if note else ""
                formatted = (
                    f"[HUMAN /{cmd_word} -> FAST-PASSED @{next_ai}{extra_note} #{seq}] "
                    f"<{sender_label}> {body}{log_tail} (verify async; baton already passed to {next_ai})"
                )
            elif did_fast and note:
                formatted = f"[HUMAN /{cmd_word} — {note} #{seq}] <{sender_label}> {body}{log_tail}"
            else:
                formatted = f"[HUMAN /{cmd_word} #{seq}] <{sender_label}> {body}{log_tail}"
            return [("GM", cfg.panes["GM"])], formatted

    leading_roles, leading_broadcast = extract_leading_mentions(stripped)
    mentioned_roles, has_broadcast = extract_mentions(message)

    recipient_roles: List[str] = []
    ai_power_roles = [r for r in cfg.panes if r != "GM"]

    # 1. GM pane: only wake on explicit @GM by default
    if "GM" in cfg.panes and sender_role != "GM":
        if cfg.gm_all_chat or ("GM" in mentioned_roles):
            recipient_roles.append("GM")

    # 2. Power AI routing (leading @Role baton lines route ONLY to leading addressees so incidental
    #    body mentions like `(pass to @Papacy next)` never wake downstream AIs early!)
    if leading_broadcast:
        targets = ai_power_roles
    elif leading_roles:
        targets = [r for r in ai_power_roles if r in leading_roles]
    elif has_broadcast:
        targets = ai_power_roles
    elif mentioned_roles:
        targets = [r for r in ai_power_roles if r in mentioned_roles]
    elif SILENT_CHAT_PREFIX_RE.match(stripped):
        targets = []
    elif sender_role == "GM":
        targets = []
    else:
        targets = ai_power_roles

    for r in targets:
        if r == sender_role:
            continue
        if r not in recipient_roles:
            recipient_roles.append(r)

    target_panes = [(r, cfg.panes[r]) for r in recipient_roles if r in cfg.panes]
    formatted = f"[VASSAL CHAT #{seq}] <{sender_label}> - {message}"
    if (
        len(target_panes) == 1
        and len(leading_roles) == 1
        and target_panes[0][0] in leading_roles
        and target_panes[0][0] != "GM"
        and BATON_CUE_RE.search(stripped)
    ):
        enriched = _enrich_baton_chat_delivery(
            seq, sender_role, sender_label, message, target_panes[0][0], config_path
        )
        if enriched:
            formatted = enriched
    return target_panes, formatted


def ts() -> str:
    return time.strftime("%H:%M:%S")


def log_info(msg: str) -> None:
    print(f"[{ts()}] {msg}", flush=True)


def log_warn(msg: str) -> None:
    print(f"[{ts()}] WARN: {msg}", file=sys.stderr, flush=True)


class SessionSupervisor:
    """
    Lightweight supervisor ticked from chat_watcher's main loop:
      - Diplomacy countdown (1m warning + automatic close at 0:00)
      - Stuck-barrier watchdog (auto-Enter recovery, 1x idle nudge, GM escalation)
      - Modal VASSAL Swing dialog alerts (`/api/dialogs`)
    """

    def __init__(self, cfg: WatcherConfig, config_path: Optional[str], send_fn) -> None:
        self.cfg = cfg
        self.config_path = config_path
        self.send_fn = send_fn
        self._nudged: Dict[Tuple[str, float, str], float] = {}
        self._escalated: Set[Tuple[str, float, str]] = set()
        self._enter_retried: Dict[Tuple[str, float, str], float] = {}
        self._turn_nudged: Dict[Tuple[str, float], float] = {}
        self._turn_escalated: Set[Tuple[str, float]] = set()
        self._turn_enter_retried: Dict[Tuple[str, float], float] = {}
        self._on_deck_enter_retried: Dict[Tuple[str, float], float] = {}
        self._seen_dialogs: Set[Tuple[str, Tuple[str, ...]]] = set()
        self._last_dialog_check: float = 0.0

    def _load_state(
        self,
        session: Optional[dict] = None,
        rt: Optional[dict] = None,
    ) -> Optional[Tuple[dict, dict]]:
        if session is not None and rt is not None:
            return session, rt
        if not self.config_path or not os.path.isfile(self.config_path):
            return None
        try:
            sess = session if session is not None else load_session(self.config_path)
            runtime = rt if rt is not None else load_runtime(self.config_path, sess)
            return sess, runtime
        except Exception:
            return None

    def has_urgent_timers(
        self,
        session: Optional[dict] = None,
        rt: Optional[dict] = None,
    ) -> bool:
        state = self._load_state(session, rt)
        if state is None:
            return False
        _, cur_rt = state
        if cur_rt.get("diplomacyOpen") and cur_rt.get("diplomacyDeadline") is not None:
            return True
        now = time.time()
        for b in (cur_rt.get("barriers") or {}).values():
            if not _is_barrier_expired(b, now):
                return True
        for act_p, _since in get_active_power_entries(cur_rt):
            if act_p and act_p != "GM" and act_p in self.cfg.panes:
                return True
        return False

    def tick(self) -> None:
        if self.config_path and os.path.isfile(self.config_path):
            state = self._load_state()
            if state is not None:
                session, rt = state
                updated_rt = self.check_diplomacy_timer(session=session, rt=rt)
                if updated_rt is not None:
                    rt = updated_rt
                if self.cfg.watchdog_enabled:
                    self.check_barrier_watchdog(session=session, rt=rt)
                    self.check_active_turn_watchdog(session=session, rt=rt)
                    self.check_on_deck_enter_recovery(session=session, rt=rt)
        if self.cfg.dialog_watch_enabled:
            self.check_dialogs()

    def check_diplomacy_timer(
        self,
        session: Optional[dict] = None,
        rt: Optional[dict] = None,
    ) -> Optional[dict]:
        state = self._load_state(session, rt)
        if state is None:
            return rt
        _session, cur_rt = state
        if not cur_rt.get("diplomacyOpen"):
            return cur_rt

        now = time.time()
        rem = diplomacy_remaining_seconds(cur_rt, now=now)
        if rem is None:
            return cur_rt
        needs_close = rem <= 0
        needs_warn = (not needs_close) and (rem <= 60.0) and (not cur_rt.get("diplomacyWarned60"))
        if not needs_close and not needs_warn:
            return cur_rt
        if not self.config_path:
            return cur_rt

        warn_targets: List[Tuple[str, str]] = []
        closed_alert_gm: Optional[Tuple[str, str]] = None
        post_chat_msg: Optional[str] = None
        updated_rt = cur_rt

        try:
            with runtime_lock(self.config_path):
                fresh_session = load_session(self.config_path)
                fresh_rt = load_runtime(self.config_path, fresh_session)
                updated_rt = fresh_rt
                if not fresh_rt.get("diplomacyOpen"):
                    return fresh_rt
                rem = diplomacy_remaining_seconds(fresh_rt, now=now)
                if rem is None:
                    return fresh_rt

                if rem <= 0:
                    fresh_rt["diplomacyOpen"] = False
                    fresh_rt.pop("diplomacyDeadline", None)
                    fresh_rt.pop("diplomacyDurationSec", None)
                    fresh_rt["diplomacyDone"] = []
                    fresh_rt["diplomacyWarned60"] = False
                    if not self.cfg.dry_run:
                        save_runtime_atomic(self.config_path, fresh_rt)
                    post_chat_msg = "[INFO] Diplomacy Negotiation Segment CLOSED (timer expired)."
                    if "GM" in self.cfg.panes:
                        closed_alert_gm = ("GM", self.cfg.panes["GM"])
                elif rem <= 60.0 and not fresh_rt.get("diplomacyWarned60"):
                    fresh_rt["diplomacyWarned60"] = True
                    if not self.cfg.dry_run:
                        save_runtime_atomic(self.config_path, fresh_rt)
                    done_set = set(fresh_rt.get("diplomacyDone") or [])
                    for role, target in self.cfg.panes.items():
                        if role != "GM" and role not in done_set:
                            warn_targets.append((role, target))
                    post_chat_msg = f"[INFO] Diplomacy timer: {format_duration(rem)} remaining!"
        except Exception as e:
            if self.cfg.verbose:
                log_warn(f"Diplomacy timer check error: {e}")
            return updated_rt

        if post_chat_msg and not self.cfg.dry_run:
            try:
                http_request_status("POST", self.cfg.url, "/api/chat", payload={"actor": "GM", "message": post_chat_msg})
            except Exception:
                pass

        if warn_targets:
            self.send_fn(
                warn_targets,
                "[DIPLOMACY TIMER] ~1m remaining (hard cap) — wrap up deals and run `./his diplomacy done`!",
            )
            log_info(f"Diplomacy 1-minute warning sent to {[r for r, _ in warn_targets]}")

        if closed_alert_gm:
            self.send_fn(
                [closed_alert_gm],
                "[DIPLOMACY CLOSED] Negotiation timer expired and diplomacyOpen auto-closed — proceed to public declarations.",
            )
            log_info("Diplomacy timer expired -> auto-closed and notified GM.")

        return updated_rt

    def _supervise_pane(
        self,
        *,
        role: str,
        target: str,
        key: Any,
        age: float,
        now: float,
        nudge_threshold: float,
        enter_retried: Dict[Any, float],
        nudged: Dict[Any, float],
        escalated: Set[Any],
        nudge_msg: str,
        esc_msg: str,
        enter_log: str,
        nudge_log: str,
        esc_log: str,
        extra_draft_prefixes: Tuple[str, ...] = (),
    ) -> bool:
        """
        Run the 3-step stall recovery for one pane:
          1. Dropped-Enter auto-recovery after 8s (returns True when triggered).
          2. Single polite nudge if pane is idle past `nudge_threshold`.
          3. GM escalation if stalled past `nudge_threshold + escalate_after_sec`.
        """
        if age >= 8.0 and (now - enter_retried.get(key, 0.0)) >= 15.0:
            draft = extract_pane_prompt_draft(target)
            if draft:
                dlow = draft.lower()
                if any(dlow.startswith(pref) for pref in HARNESS_MSG_PREFIXES) or any(
                    dlow.startswith(pref) for pref in extra_draft_prefixes
                ):
                    enter_retried[key] = now
                    if not self.cfg.dry_run:
                        run_tmux("send-keys", "-t", target, "Enter")
                    log_info(enter_log)
                    return True

        if age >= nudge_threshold and key not in nudged:
            if is_pane_idle(target):
                nudged[key] = now
                self.send_fn([(role, target)], nudge_msg)
                log_info(nudge_log)

        if age >= (nudge_threshold + self.cfg.escalate_after_sec) and key not in escalated:
            escalated.add(key)
            if "GM" in self.cfg.panes:
                self.send_fn([("GM", self.cfg.panes["GM"])], esc_msg)
                log_info(esc_log)

        return False

    def check_barrier_watchdog(
        self,
        session: Optional[dict] = None,
        rt: Optional[dict] = None,
    ) -> None:
        state = self._load_state(session, rt)
        if state is None:
            return
        _session, cur_rt = state
        now = time.time()

        barriers = cur_rt.get("barriers") or {}
        if not barriers:
            self._nudged.clear()
            self._escalated.clear()
            self._enter_retried.clear()
            return

        active_keys: Set[Tuple[str, float]] = set()
        for owner, b in barriers.items():
            if _is_barrier_expired(b, now):
                continue
            created = float(b.get("createdAt") or now)
            active_keys.add((owner, created))
            kind = str(b.get("kind") or "poll")
            label = str(b.get("label") or kind)
            age = now - created
            nudge_threshold = (
                self.cfg.react_nudge_sec
                if kind in ("react", "parallel_check")
                else self.cfg.poll_nudge_sec
            )

            for role in list(b.get("pending") or []):
                if role == "GM" or role not in self.cfg.panes:
                    continue
                target = self.cfg.panes[role]
                key = (owner, created, role)
                if kind == "parallel_check":
                    nudge_msg = (
                        f"[WATCHDOG] Still waiting on your parallel religious-only check ('{label}') — "
                        f"please reply via `./his respond religious` or `./his respond sequential` now."
                    )
                    esc_msg = (
                        f"[WATCHDOG] {role} has not replied to parallel check '{label}' "
                        f"after {format_duration(age)}. Inspect pane or run `./his parallel cancel`."
                    )
                else:
                    nudge_msg = (
                        f"[WATCHDOG] Still waiting on your reply to '{label}' — "
                        f"please reply via `./his send --to {owner} ...` now."
                    )
                    esc_msg = (
                        f"[WATCHDOG] {role} has not replied to {kind} '{label}' (owner={owner}) "
                        f"after {format_duration(age)}. Inspect pane or run `./his {kind} flush`."
                    )
                self._supervise_pane(
                    role=role,
                    target=target,
                    key=key,
                    age=age,
                    now=now,
                    nudge_threshold=nudge_threshold,
                    enter_retried=self._enter_retried,
                    nudged=self._nudged,
                    escalated=self._escalated,
                    nudge_msg=nudge_msg,
                    esc_msg=esc_msg,
                    enter_log=f"[WATCHDOG] Detected unsubmitted harness prompt on {role} ({target}); sent Enter.",
                    nudge_log=f"[WATCHDOG] Nudged idle pane {role} on {kind} '{label}' ({format_duration(age)} elapsed).",
                    esc_log=f"[WATCHDOG] Escalated stalled {role} on {kind} '{label}' to GM.",
                )

        # Prune old tracking keys
        self._nudged = {k: v for k, v in self._nudged.items() if (k[0], k[1]) in active_keys}
        self._escalated = {k for k in self._escalated if (k[0], k[1]) in active_keys}
        self._enter_retried = {k: v for k, v in self._enter_retried.items() if (k[0], k[1]) in active_keys}

    def check_active_turn_watchdog(
        self,
        session: Optional[dict] = None,
        rt: Optional[dict] = None,
    ) -> None:
        """
        Watch whoever currently holds an active baton (single `activePower` or concurrent
        parallel lanes) when not blocked on a barrier or Diplomacy timer:
          1. Dropped-Enter auto-recovery after 8s
          2. Single polite nudge if pane goes idle past `turn_nudge_sec`
          3. Escalation to GM if still stalled past `turn_nudge_sec + escalate_after_sec`
        """
        state = self._load_state(session, rt)
        if state is None:
            return
        _session, cur_rt = state
        now = time.time()

        if cur_rt.get("diplomacyOpen"):
            return

        # Identify which roles are currently deferred to the barrier watchdog:
        # - any live GM poll defers all active turns
        # - a live react barrier defers its owner (and in sequential mode, all active turns)
        # - a live parallel_check barrier defers roles still pending in it
        is_parallel = isinstance(cur_rt.get("parallel"), dict)
        deferred_roles: Set[str] = set()
        for owner, b in (cur_rt.get("barriers") or {}).items():
            if _is_barrier_expired(b, now):
                continue
            bkind = str(b.get("kind") or "poll")
            if bkind == "poll":
                return
            if bkind == "react":
                if not is_parallel:
                    return
                if owner:
                    deferred_roles.add(owner)
            elif bkind == "parallel_check":
                for p in (b.get("pending") or []):
                    deferred_roles.add(p)

        entries = [
            (role, since_f)
            for role, since_f in get_active_power_entries(cur_rt)
            if role and role != "GM" and role in self.cfg.panes and role not in deferred_roles
        ]
        if not entries:
            if not deferred_roles:
                self._turn_nudged.clear()
                self._turn_escalated.clear()
                self._turn_enter_retried.clear()
            return

        phase = str(cur_rt.get("phase") or "action")
        active_keys: Set[Tuple[str, float]] = set()
        for role, since_f in entries:
            age = now - since_f
            target = self.cfg.panes[role]
            key = (role, since_f)
            active_keys.add(key)

            self._supervise_pane(
                role=role,
                target=target,
                key=key,
                age=age,
                now=now,
                nudge_threshold=self.cfg.turn_nudge_sec,
                enter_retried=self._turn_enter_retried,
                nudged=self._turn_nudged,
                escalated=self._turn_escalated,
                nudge_msg=(
                    f"[WATCHDOG] You still hold the active {phase} baton ({format_duration(age)} elapsed) — "
                    f"please finish your turn and run `./his next` (or `./his send --to GM \"[PAUSE] ...\"`)."
                ),
                esc_msg=(
                    f"[WATCHDOG] {role} has held the active {phase} baton for {format_duration(age)} without calling `./his next`. "
                    f"Inspect pane {target} or intervene."
                ),
                enter_log=f"[WATCHDOG] Recovered dropped Enter on active-turn pane {role} ({target}).",
                nudge_log=f"[WATCHDOG] Nudged idle active-turn pane {role} ({format_duration(age)} elapsed).",
                esc_log=f"[WATCHDOG] Escalated stalled active-turn {role} to GM.",
                extra_draft_prefixes=(f"@{role.lower()}",),
            )

        # Prune stale keys (keeping keys for deferred roles while their barrier runs)
        self._turn_nudged = {k: v for k, v in self._turn_nudged.items() if k in active_keys or k[0] in deferred_roles}
        self._turn_escalated = {k for k in self._turn_escalated if k in active_keys or k[0] in deferred_roles}
        self._turn_enter_retried = {k: v for k, v in self._turn_enter_retried.items() if k in active_keys or k[0] in deferred_roles}

    def check_on_deck_enter_recovery(
        self,
        session: Optional[dict] = None,
        rt: Optional[dict] = None,
    ) -> None:
        """Recover dropped Enter keys on speculative `[ON-DECK]` panes (never nudges or escalates)."""
        state = self._load_state(session, rt)
        if state is None:
            return
        _session, cur_rt = state
        if cur_rt.get("diplomacyOpen"):
            return
        prepped = cur_rt.get("onDeckPrepped") or {}
        if not isinstance(prepped, dict) or not prepped:
            self._on_deck_enter_retried.clear()
            return
        now = time.time()
        live_keys: Set[Tuple[str, float]] = set()
        for role, meta in prepped.items():
            if role == "GM" or role not in self.cfg.panes or not isinstance(meta, dict):
                continue
            sent_at = float(meta.get("sentAt") or 0.0)
            age = now - sent_at
            if age < 8.0 or age > 180.0:
                continue
            key = (role, sent_at)
            live_keys.add(key)
            if (now - self._on_deck_enter_retried.get(key, 0.0)) < 15.0:
                continue
            target = self.cfg.panes[role]
            draft = extract_pane_prompt_draft(target)
            if draft and (
                draft.lower().startswith("[on-deck]") or draft.lower().startswith("[pasted content")
            ):
                self._on_deck_enter_retried[key] = now
                if not self.cfg.dry_run:
                    run_tmux("send-keys", "-t", target, "Enter")
                log_info(f"[WATCHDOG] Recovered dropped Enter on [ON-DECK] pane {role} ({target}).")
        self._on_deck_enter_retried = {k: v for k, v in self._on_deck_enter_retried.items() if k in live_keys}

    def check_dialogs(self) -> None:
        now = time.monotonic()
        if (now - self._last_dialog_check) < self.cfg.dialog_poll_sec:
            return
        self._last_dialog_check = now
        if "GM" not in self.cfg.panes:
            return
        try:
            code, data = http_request_status("GET", self.cfg.url, "/api/dialogs", timeout=3.0)
            if code != 200 or not data.get("ok"):
                return
        except Exception:
            return

        current_sigs: Set[Tuple[str, Tuple[str, ...]]] = set()
        for d in data.get("dialogs") or []:
            if not d.get("modal"):
                continue
            title = str(d.get("title") or "(untitled)")
            btns = tuple(str(b) for b in (d.get("buttons") or []))
            sig = (title, btns)
            current_sigs.add(sig)
            if sig not in self._seen_dialogs:
                self._seen_dialogs.add(sig)
                txt_preview = " / ".join(str(t) for t in (d.get("texts") or [])[:2])
                txt_part = f" ({sanitize_single_line(txt_preview)})" if txt_preview else ""
                alert = (
                    f"[DIALOG ALERT] Modal VASSAL dialog open: '{title}'{txt_part} "
                    f"buttons={list(btns)} — inspect/dismiss via `./his dialogs`."
                )
                self.send_fn([("GM", self.cfg.panes["GM"])], alert)
                log_info(f"[DIALOG ALERT] Notified GM of modal dialog '{title}'.")

        self._seen_dialogs &= current_sigs


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Watch VASSAL Chatter via /api/log/wait, push chat to AI panes, and supervise barriers/diplomacy/dialogs."
    )
    p.add_argument("--url", default=None, help=f"VASSAL bridge base URL (default: {DEFAULT_URL})")
    p.add_argument("--config", default=None, help="Path to JSON pane-map config file (auto-reloaded on change)")
    p.add_argument(
        "--pane",
        action="append",
        default=[],
        metavar="ROLE=TARGET",
        help="Map a role to a tmux pane (repeatable), e.g. --pane GM=his:0.0 --pane France=his:1.0",
    )
    p.add_argument("--human", default=None, help="Human-controlled power (auto-detected from /api/health if omitted)")
    p.add_argument("--human-name", default=None, help="Human's VASSAL player nickname (optional, for sender tagging)")
    p.add_argument("--gm-all-chat", action="store_true", help="Push all non-GM VASSAL chat into the GM pane")
    p.add_argument("--gm-reports", action="store_true", help="Forward debounced non-chat VASSAL engine reports to GM")
    p.add_argument("--report-debounce", type=float, default=None, help="Seconds to batch engine reports when --gm-reports is set (default: 2.0)")
    p.add_argument("--since", type=int, default=None, help="Starting log seq (default: current latestSeq)")
    p.add_argument("--wait-ms", type=int, default=45_000, help="Long-poll timeoutMs per /api/log/wait call (default: 45000)")
    p.add_argument("--enter-delay", type=float, default=None, help="Override tmux text-to-Enter delay")
    p.add_argument("--no-watchdog", action="store_true", help="Disable stuck-barrier / dropped-Enter watchdog")
    p.add_argument("--react-nudge-sec", type=float, default=30.0, help="Seconds before nudging an idle AI on a react barrier (default: 30)")
    p.add_argument("--poll-nudge-sec", type=float, default=150.0, help="Seconds before nudging an idle AI on a poll barrier (default: 150)")
    p.add_argument("--turn-nudge-sec", type=float, default=150.0, help="Seconds before nudging an idle active-turn AI holding the baton (default: 150)")
    p.add_argument("--escalate-after-sec", type=float, default=45.0, help="Seconds after nudge before escalating to GM (default: 45)")
    p.add_argument("--no-dialog-watch", action="store_true", help="Disable /api/dialogs modal popup alerts")
    p.add_argument("--dialog-poll-sec", type=float, default=8.0, help="Seconds between /api/dialogs checks (default: 8)")
    p.add_argument("--no-fast-human-done", action="store_true", help="Disable fast-path baton handoff on Human VASSAL chat `/done` / `/pass`")
    p.add_argument("--dry-run", action="store_true", help="Print routed deliveries without calling tmux")
    p.add_argument("--verbose", action="store_true", help="Log ignored lines and diagnostics")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    cfg = WatcherConfig()
    config_path: Optional[str] = args.config
    if not config_path and not args.pane:
        _, config_path = load_session_optional()
    config_mtime: Optional[float] = None

    def load_all_config() -> None:
        nonlocal config_mtime
        if config_path:
            st = os.stat(config_path)
            config_mtime = st.st_mtime
            apply_config_dict(cfg, load_session(config_path))
        if args.url:
            cfg.url = args.url.rstrip("/")
        for spec in args.pane:
            role, target = parse_pane_spec(spec)
            cfg.panes[role] = target
        if args.human:
            cfg.human_power = normalize_role(args.human) or args.human
        if args.human_name:
            cfg.human_name = args.human_name.strip()
        if args.gm_all_chat:
            cfg.gm_all_chat = True
        if args.gm_reports:
            cfg.gm_reports = True
        if args.report_debounce is not None:
            cfg.report_debounce_sec = max(0.0, args.report_debounce)
        if args.enter_delay is not None:
            cfg.enter_delay_sec = max(0.0, args.enter_delay)
        cfg.wait_timeout_ms = max(1_000, min(args.wait_ms, 55_000))
        cfg.watchdog_enabled = not args.no_watchdog
        cfg.react_nudge_sec = max(15.0, float(args.react_nudge_sec))
        cfg.poll_nudge_sec = max(30.0, float(args.poll_nudge_sec))
        cfg.turn_nudge_sec = max(30.0, float(args.turn_nudge_sec))
        cfg.escalate_after_sec = max(15.0, float(args.escalate_after_sec))
        cfg.dialog_watch_enabled = not args.no_dialog_watch
        cfg.dialog_poll_sec = max(2.0, float(args.dialog_poll_sec))
        cfg.fast_human_done = not args.no_fast_human_done
        cfg.dry_run = args.dry_run
        cfg.verbose = args.verbose

    try:
        load_all_config()
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if not cfg.panes:
        print(
            "ERROR: Provide at least one tmux pane via --pane ROLE=TARGET, --config, "
            "or initialize .his-session.json via `./his init`.",
            file=sys.stderr,
        )
        return 2

    running = True

    def handle_signal(_signum: int, _frame: object) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    if not cfg.dry_run:
        for role, target in cfg.panes.items():
            err = verify_tmux_pane(role, target)
            if err:
                log_warn(f"tmux target not found right now: {err}")

    since: Optional[int] = args.since
    while running:
        try:
            health = http_get_json(cfg.url, "/api/health", timeout=10.0)
            seated = normalize_role(health.get("seatedSide")) or health.get("seatedSide")
            if not cfg.human_power and seated:
                cfg.human_power = seated
            if since is None:
                since = int(health.get("logSeq", 0))
            log_info(
                f"Connected to VASSAL bridge at {cfg.url} | "
                f"human={cfg.human_power or 'unknown'} | watchdog={cfg.watchdog_enabled} | "
                f"dialogs={cfg.dialog_watch_enabled} | startSeq={since} | panes={cfg.panes}"
            )
            break
        except Exception as e:
            log_warn(f"Waiting for VASSAL bridge at {cfg.url} ({e}); retrying in 2s...")
            time.sleep(2.0)

    if not running:
        return 0
    assert since is not None

    pending_reports: List[Tuple[int, str]] = []
    recent_engine_lines: Deque[str] = deque(maxlen=12)
    last_report_time: float = 0.0
    qpath = gm_queue_path_for(config_path)

    def send_targets(targets: List[Tuple[str, str]], payload: str) -> None:
        if not targets:
            return
        deliveries = [(role, target, payload) for role, target in targets]
        errs = deliver_tmux(
            deliveries,
            enter_delay_sec=cfg.enter_delay_sec,
            dry_run=cfg.dry_run,
            session_path=config_path,
            gm_queue_path=qpath,
            guard_gm_input=True,
            log_fn=log_info,
        )
        for e in errs:
            log_warn(e)

    def flush_gm_queue() -> None:
        _, errs = flush_all_pane_queues(
            cfg.panes,
            config_path,
            enter_delay_sec=cfg.enter_delay_sec,
            dry_run=cfg.dry_run,
            log_fn=log_info,
        )
        for e in errs:
            log_warn(e)

    def flush_reports(force: bool = False) -> None:
        nonlocal pending_reports
        if not pending_reports or not cfg.gm_reports or "GM" not in cfg.panes:
            pending_reports = []
            return
        if not force and (time.monotonic() - last_report_time) < cfg.report_debounce_sec:
            return
        first_seq = pending_reports[0][0]
        last_seq = pending_reports[-1][0]
        joined = " | ".join(sanitize_single_line(t) for _, t in pending_reports)
        seq_tag = f"#{first_seq}" if first_seq == last_seq else f"#{first_seq}-{last_seq}"
        send_targets([("GM", cfg.panes["GM"])], f"[VASSAL LOG {seq_tag}] {joined}")
        pending_reports = []

    supervisor = SessionSupervisor(cfg, config_path, send_targets)

    while running:
        if config_path:
            try:
                st = os.stat(config_path)
                if config_mtime is None or st.st_mtime != config_mtime:
                    load_all_config()
                    log_info(f"Reloaded config from {config_path} | panes={cfg.panes}")
            except Exception as e:
                log_warn(f"Failed reloading config {config_path}: {e}")

        flush_gm_queue()
        supervisor.tick()

        wait_ms = cfg.wait_timeout_ms
        if pane_queue_has_items(qpath) or any_pane_queue_has_items(config_path, list(cfg.panes.keys())):
            wait_ms = min(wait_ms, 800)
        if supervisor.has_urgent_timers():
            wait_ms = min(wait_ms, 5_000)
        elif cfg.dialog_watch_enabled:
            wait_ms = min(wait_ms, int(cfg.dialog_poll_sec * 1000))
        if pending_reports:
            rem = cfg.report_debounce_sec - (time.monotonic() - last_report_time)
            if rem <= 0:
                flush_reports(force=True)
            else:
                wait_ms = max(250, min(wait_ms, int(rem * 1000)))

        try:
            resp = http_get_json(
                cfg.url,
                "/api/log/wait",
                params={"since": since, "timeoutMs": wait_ms, "limit": 200},
                timeout=(wait_ms / 1000.0) + 15.0,
            )
        except BridgeConnectionError as e:
            if not running:
                break
            log_warn(f"Bridge connection error ({e}); retrying in 2s...")
            time.sleep(2.0)
            continue
        except TimeoutError:
            flush_reports()
            flush_gm_queue()
            continue
        except Exception as e:
            if not running:
                break
            log_warn(f"Unexpected error polling /api/log/wait: {e}; retrying in 2s...")
            time.sleep(2.0)
            continue

        latest_seq = int(resp.get("latestSeq", since))
        if latest_seq < since:
            log_warn(f"Bridge logSeq reset ({latest_seq} < {since}); re-syncing to {latest_seq}")
            since = latest_seq
            continue

        entries = resp.get("entries") or []
        if not entries:
            flush_reports()
            flush_gm_queue()
            continue

        grouped_chats: List[Tuple[Tuple[Tuple[str, str], ...], List[str]]] = []

        for entry in entries:
            seq = int(entry.get("seq", since + 1))
            if seq > since:
                since = seq
            text = str(entry.get("text", "")).strip()
            if not text:
                continue

            parsed = parse_chat_line(text)
            if parsed is not None:
                raw_sender, message = parsed
                target_panes, formatted = route_chat(
                    seq, raw_sender, message, cfg, list(recent_engine_lines), config_path=config_path
                )
                if formatted.startswith("[HUMAN /") or BATON_CUE_RE.search(message.strip()):
                    recent_engine_lines.clear()
                if not target_panes:
                    if cfg.verbose:
                        log_info(f"Ignored chat #{seq} (no recipients): {text}")
                    continue
                key = tuple(target_panes)
                if grouped_chats and grouped_chats[-1][0] == key:
                    grouped_chats[-1][1].append(formatted)
                else:
                    grouped_chats.append((key, [formatted]))
            else:
                recent_engine_lines.append(text)
                if cfg.gm_reports and "GM" in cfg.panes:
                    pending_reports.append((seq, text))
                    last_report_time = time.monotonic()
                elif cfg.verbose:
                    log_info(f"Skipped report #{seq}: {text}")

        for target_tuple, msgs in grouped_chats:
            send_targets(list(target_tuple), " | ".join(msgs))

        flush_reports()
        flush_gm_queue()

    flush_reports(force=True)
    log_info("chat_watcher stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
