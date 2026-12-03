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
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Set, Tuple

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bridge_common import (
    ALL_POWERS,
    DEFAULT_URL,
    BridgeConnectionError,
    deliver_tmux,
    diplomacy_remaining_seconds,
    extract_pane_prompt_draft,
    flush_gm_queue as common_flush_gm_queue,
    format_duration,
    gm_queue_has_items,
    gm_queue_path_for,
    http_get_json,
    http_request_status,
    is_pane_idle,
    load_runtime,
    load_session,
    load_session_optional,
    normalize_role,
    parse_pane_spec,
    runtime_lock,
    sanitize_single_line,
    save_runtime_atomic,
    verify_tmux_pane,
    _is_barrier_expired,
)


BROADCAST_MENTIONS: Set[str] = {"all", "everyone", "table", "players"}

# Matches VASSAL Chatter chat lines: "<Sender> - message" (with optional leading "- ")
CHAT_LINE_RE = re.compile(r"^(?:-\s*)?<([^<>]+)>\s*-\s*(.+)$")

# Matches @Role mentions not preceded by an identifier character
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z][A-Za-z0-9_-]*)")

SILENT_CHAT_PREFIX_RE = re.compile(r"^\[(?:act|action|info|log|silent)\b[^\]]*\]", re.IGNORECASE)

# Human quick commands in VASSAL Chatter (routed straight to GM without waking idle AIs)
HUMAN_QUICK_CMD_RE = re.compile(r"^/(done|pass|pass-impulse|pause)(?:\s+(.*))?$", re.IGNORECASE)

# Unsubmitted message prefixes our own harness sends to AI panes (for dropped-Enter recovery)
HARNESS_MSG_PREFIXES: Tuple[str, ...] = (
    "[gm] ",
    "[react ",
    "[response check ",
    "[secret diplo",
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
    react_nudge_sec: float = 60.0
    poll_nudge_sec: float = 150.0
    escalate_after_sec: float = 60.0
    dialog_watch_enabled: bool = True
    dialog_poll_sec: float = 8.0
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


def route_chat(
    seq: int,
    raw_sender: str,
    message: str,
    cfg: WatcherConfig,
    recent_engine_lines: Optional[List[str]] = None,
) -> Tuple[List[Tuple[str, str]], str]:
    """Compute (target_panes, formatted_payload) for a parsed VASSAL chat line."""
    sender_role, is_human, sender_label = resolve_sender(raw_sender, cfg)
    stripped = message.strip()

    # 0. Human VASSAL-chat quick commands (/done, /pass, /pass-impulse, /pause) -> GM only!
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
            formatted = f"[HUMAN /{cmd_word} #{seq}] <{sender_label}> {body}{log_tail}"
            return [("GM", cfg.panes["GM"])], formatted

    mentioned_roles, has_broadcast = extract_mentions(message)

    recipient_roles: List[str] = []
    ai_power_roles = [r for r in cfg.panes if r != "GM"]

    # 1. GM pane: only wake on explicit @GM by default
    if "GM" in cfg.panes and sender_role != "GM":
        if cfg.gm_all_chat or ("GM" in mentioned_roles):
            recipient_roles.append("GM")

    # 2. Power AI routing
    if has_broadcast:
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
        self._seen_dialogs: Set[Tuple[str, Tuple[str, ...]]] = set()
        self._last_dialog_check: float = 0.0

    def has_urgent_timers(self) -> bool:
        if not self.config_path or not os.path.isfile(self.config_path):
            return False
        try:
            session = load_session(self.config_path)
            rt = load_runtime(self.config_path, session)
        except Exception:
            return False
        if rt.get("diplomacyOpen") and rt.get("diplomacyDeadline") is not None:
            return True
        now = time.time()
        for b in (rt.get("barriers") or {}).values():
            if not _is_barrier_expired(b, now):
                return True
        return False

    def tick(self) -> None:
        if self.config_path and os.path.isfile(self.config_path):
            self.check_diplomacy_timer()
            if self.cfg.watchdog_enabled:
                self.check_barrier_watchdog()
        if self.cfg.dialog_watch_enabled:
            self.check_dialogs()

    def check_diplomacy_timer(self) -> None:
        assert self.config_path is not None
        now = time.time()
        warn_targets: List[Tuple[str, str]] = []
        closed_alert_gm: Optional[Tuple[str, str]] = None
        post_chat_msg: Optional[str] = None

        try:
            with runtime_lock(self.config_path):
                session = load_session(self.config_path)
                rt = load_runtime(self.config_path, session)
                if not rt.get("diplomacyOpen"):
                    return
                rem = diplomacy_remaining_seconds(rt, now=now)
                if rem is None:
                    return

                if rem <= 0:
                    rt["diplomacyOpen"] = False
                    rt.pop("diplomacyDeadline", None)
                    rt.pop("diplomacyDurationSec", None)
                    rt["diplomacyDone"] = []
                    rt["diplomacyWarned60"] = False
                    if not self.cfg.dry_run:
                        save_runtime_atomic(self.config_path, rt)
                    post_chat_msg = "[INFO] Diplomacy Negotiation Segment CLOSED (timer expired)."
                    if "GM" in self.cfg.panes:
                        closed_alert_gm = ("GM", self.cfg.panes["GM"])
                elif rem <= 60.0 and not rt.get("diplomacyWarned60"):
                    rt["diplomacyWarned60"] = True
                    if not self.cfg.dry_run:
                        save_runtime_atomic(self.config_path, rt)
                    done_set = set(rt.get("diplomacyDone") or [])
                    for role, target in self.cfg.panes.items():
                        if role != "GM" and role not in done_set:
                            warn_targets.append((role, target))
                    post_chat_msg = f"[INFO] Diplomacy timer: {format_duration(rem)} remaining!"
        except Exception as e:
            if self.cfg.verbose:
                log_warn(f"Diplomacy timer check error: {e}")
            return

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

    def check_barrier_watchdog(self) -> None:
        assert self.config_path is not None
        now = time.time()
        try:
            session = load_session(self.config_path)
            rt = load_runtime(self.config_path, session)
        except Exception:
            return

        barriers = rt.get("barriers") or {}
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
            nudge_threshold = self.cfg.react_nudge_sec if kind == "react" else self.cfg.poll_nudge_sec

            for role in list(b.get("pending") or []):
                if role == "GM" or role not in self.cfg.panes:
                    continue
                target = self.cfg.panes[role]
                key = (owner, created, role)

                # 1. Dropped-Enter auto-recovery after 12s
                if age >= 12.0 and (now - self._enter_retried.get(key, 0.0)) >= 20.0:
                    draft = extract_pane_prompt_draft(target)
                    if draft and any(draft.lower().startswith(pref) for pref in HARNESS_MSG_PREFIXES):
                        self._enter_retried[key] = now
                        if not self.cfg.dry_run:
                            subprocess.run(["tmux", "send-keys", "-t", target, "Enter"], capture_output=True, text=True)
                        log_info(f"[WATCHDOG] Detected unsubmitted harness prompt on {role} ({target}); sent Enter.")
                        continue

                # 2. Single polite nudge if pane is idle past threshold
                if age >= nudge_threshold and key not in self._nudged:
                    if is_pane_idle(target):
                        self._nudged[key] = now
                        nudge_msg = (
                            f"[WATCHDOG] Still waiting on your reply to '{label}' — "
                            f"please reply via `./his send --to {owner} ...` now."
                        )
                        self.send_fn([(role, target)], nudge_msg)
                        log_info(f"[WATCHDOG] Nudged idle pane {role} on {kind} '{label}' ({format_duration(age)} elapsed).")

                # 3. Escalate to GM if still stalled past threshold + escalate_after_sec
                if age >= (nudge_threshold + self.cfg.escalate_after_sec) and key not in self._escalated:
                    self._escalated.add(key)
                    if "GM" in self.cfg.panes:
                        esc_msg = (
                            f"[WATCHDOG] {role} has not replied to {kind} '{label}' (owner={owner}) "
                            f"after {format_duration(age)}. Inspect pane or run `./his {kind} flush`."
                        )
                        self.send_fn([("GM", self.cfg.panes["GM"])], esc_msg)
                        log_info(f"[WATCHDOG] Escalated stalled {role} on {kind} '{label}' to GM.")

        # Prune old tracking keys
        self._nudged = {k: v for k, v in self._nudged.items() if (k[0], k[1]) in active_keys}
        self._escalated = {k for k in self._escalated if (k[0], k[1]) in active_keys}
        self._enter_retried = {k: v for k, v in self._enter_retried.items() if (k[0], k[1]) in active_keys}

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
    p.add_argument("--react-nudge-sec", type=float, default=60.0, help="Seconds before nudging an idle AI on a react barrier (default: 60)")
    p.add_argument("--poll-nudge-sec", type=float, default=150.0, help="Seconds before nudging an idle AI on a poll barrier (default: 150)")
    p.add_argument("--escalate-after-sec", type=float, default=60.0, help="Seconds after nudge before escalating to GM (default: 60)")
    p.add_argument("--no-dialog-watch", action="store_true", help="Disable /api/dialogs modal popup alerts")
    p.add_argument("--dialog-poll-sec", type=float, default=8.0, help="Seconds between /api/dialogs checks (default: 8)")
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
        cfg.escalate_after_sec = max(15.0, float(args.escalate_after_sec))
        cfg.dialog_watch_enabled = not args.no_dialog_watch
        cfg.dialog_poll_sec = max(2.0, float(args.dialog_poll_sec))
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
            gm_queue_path=qpath,
            guard_gm_input=True,
            log_fn=log_info,
        )
        for e in errs:
            log_warn(e)

    def flush_gm_queue() -> None:
        if "GM" not in cfg.panes or not gm_queue_has_items(qpath):
            return
        _, errs = common_flush_gm_queue(
            cfg.panes["GM"],
            qpath,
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
        if gm_queue_has_items(qpath):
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
                    seq, raw_sender, message, cfg, list(recent_engine_lines)
                )
                if formatted.startswith("[HUMAN /"):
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
