#!/usr/bin/env python3
"""
VASSAL Chat -> tmux event watcher for multi-agent Here I Stand games.

Long-polls the VASSAL HTTP JSON Bridge (/api/log/wait) and immediately pushes
new VASSAL chat messages into the appropriate AI tmux panes via `tmux send-keys`
so idle AIs wake up in real time without polling loops or wasted turns.

Only reads public endpoints (/api/health, /api/log/wait) — never touches private hands.

Usage examples:
  # With inline pane map (auto-detects human power from VASSAL's seatedSide)
  ./chat_watcher.py \
    --pane GM=his:0.0 \
    --pane Ottoman=his:0.1 \
    --pane Hapsburgs=his:0.2 \
    --pane England=his:0.3 \
    --pane France=his:1.0 \
    --pane Protestant=his:1.1

  # With a JSON config file (hot-reloads automatically if edited)
  ./chat_watcher.py --config /tmp/his-panes.json

Config JSON format (or auto-loaded from `.his-session.json`):
  {
    "url": "http://127.0.0.1:18421",
    "humanPower": "Papacy",
    "humanName": "ma9o",
    "panes": {
      "GM": "his:0.0",
      "Ottoman": "his:0.1",
      "Hapsburgs": "his:0.2",
      "England": "his:0.3",
      "France": "his:1.0",
      "Protestant": "his:1.1"
    }
  }
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


CANONICAL_ROLES: Dict[str, str] = {
    "gm": "GM",
    "gamemaster": "GM",
    "game-master": "GM",
    "orchestrator": "GM",
    "ottoman": "Ottoman",
    "ottomans": "Ottoman",
    "turk": "Ottoman",
    "turks": "Ottoman",
    "hapsburg": "Hapsburgs",
    "hapsburgs": "Hapsburgs",
    "habsburg": "Hapsburgs",
    "habsburgs": "Hapsburgs",
    "england": "England",
    "english": "England",
    "france": "France",
    "french": "France",
    "papacy": "Papacy",
    "papal": "Papacy",
    "pope": "Papacy",
    "protestant": "Protestant",
    "protestants": "Protestant",
}

BROADCAST_MENTIONS: Set[str] = {"all", "everyone", "table", "players"}

# Matches VASSAL Chatter chat lines: "<Sender> - message" (with optional leading "- ")
CHAT_LINE_RE = re.compile(r"^(?:-\s*)?<([^<>]+)>\s*-\s*(.+)$")

# Matches @Role mentions not preceded by an identifier character
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z][A-Za-z0-9_-]*)")

# Strip ANSI/control chars before sending to tmux
CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


def normalize_role(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    key = re.sub(r"[^a-z0-9-]+", "", name.strip().lower())
    return CANONICAL_ROLES.get(key)


def sanitize_single_line(text: str) -> str:
    collapsed = text.replace("\r", " ").replace("\n", " ")
    cleaned = CONTROL_CHAR_RE.sub("", collapsed)
    return re.sub(r"\s+", " ", cleaned).strip()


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
    url: str = "http://127.0.0.1:18421"
    panes: Dict[str, str] = field(default_factory=dict)
    human_power: Optional[str] = None
    human_name: Optional[str] = None
    gm_all_chat: bool = False
    gm_reports: bool = False
    report_debounce_sec: float = 2.0
    wait_timeout_ms: int = 45_000
    enter_delay_sec: float = 0.12
    dry_run: bool = False
    verbose: bool = False


def find_default_session_file() -> Optional[str]:
    """Locate .his-session.json in cwd or next to the repository root."""
    candidates = [
        os.path.join(os.getcwd(), ".his-session.json"),
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".his-session.json")),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def parse_pane_spec(spec: str) -> Tuple[str, str]:
    if "=" not in spec:
        raise ValueError(f"Invalid --pane '{spec}': expected ROLE=TMUX_TARGET (e.g. France=his:1.0)")
    raw_role, target = spec.split("=", 1)
    role = normalize_role(raw_role)
    if not role:
        raise ValueError(
            f"Unknown role '{raw_role}' in --pane '{spec}'. "
            "Valid roles: GM, Ottoman, Hapsburgs, England, France, Papacy, Protestant."
        )
    target = target.strip()
    if not target:
        raise ValueError(f"Empty tmux target in --pane '{spec}'")
    return role, target


def load_config_file(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"Config file {path} must contain a JSON object")
    return data


def apply_config_dict(cfg: WatcherConfig, data: dict) -> None:
    if "url" in data and data["url"]:
        cfg.url = str(data["url"]).rstrip("/")
    if "humanPower" in data and data["humanPower"]:
        cfg.human_power = normalize_role(str(data["humanPower"])) or str(data["humanPower"])
    if "humanName" in data and data["humanName"]:
        cfg.human_name = str(data["humanName"]).strip()
    if "gmAllChat" in data:
        cfg.gm_all_chat = bool(data["gmAllChat"])
    elif "gmMentionsOnly" in data:
        cfg.gm_all_chat = not bool(data["gmMentionsOnly"])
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


def http_get_json(url: str, timeout_sec: float = 60.0) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw)


def verify_tmux_panes(panes: Dict[str, str]) -> None:
    for role, target in panes.items():
        proc = subprocess.run(
            ["tmux", "display-message", "-p", "-t", target, "#{session_name}:#{window_index}.#{pane_index}"],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            log_warn(f"tmux target for {role} ('{target}') not found right now: {proc.stderr.strip()}")


def deliver_to_panes(
    targets: List[Tuple[str, str]],
    payload: str,
    enter_delay_sec: float,
    dry_run: bool,
) -> None:
    """
    Send a single-line message to one or more tmux panes safely using literal
    `send-keys -l`, a short settle delay, then `Enter`.
    """
    if not targets:
        return
    clean = sanitize_single_line(payload)
    if not clean:
        return

    role_list = ", ".join(f"{r}({t})" for r, t in targets)
    if dry_run:
        log_info(f"[DRY-RUN] -> [{role_list}] {clean}")
        return

    sent_targets: List[Tuple[str, str]] = []
    for role, target in targets:
        proc = subprocess.run(
            ["tmux", "send-keys", "-t", target, "-l", "--", clean],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            log_warn(f"Failed sending text to {role} ({target}): {proc.stderr.strip()}")
        else:
            sent_targets.append((role, target))

    if not sent_targets:
        return

    if enter_delay_sec > 0:
        time.sleep(enter_delay_sec)

    for role, target in sent_targets:
        proc = subprocess.run(
            ["tmux", "send-keys", "-t", target, "Enter"],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            log_warn(f"Failed sending Enter to {role} ({target}): {proc.stderr.strip()}")

    log_info(f"Delivered -> [{role_list}] {clean}")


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

    # Unrecognized nickname in VASSAL Chatter -> treat as the human player
    if cfg.human_power:
        return cfg.human_power, True, f"{cfg.human_power} / {raw_sender}"
    return None, True, raw_sender


def route_chat(
    seq: int,
    raw_sender: str,
    message: str,
    cfg: WatcherConfig,
) -> Tuple[List[Tuple[str, str]], str]:
    """Compute (target_panes, formatted_payload) for a parsed VASSAL chat line."""
    sender_role, _is_human, sender_label = resolve_sender(raw_sender, cfg)
    mentioned_roles, has_broadcast = extract_mentions(message)

    recipient_roles: List[str] = []
    ai_power_roles = [r for r in cfg.panes if r != "GM"]

    # 1. GM pane: only wake on explicit @GM by default (avoids colliding with human typing in GM pane)
    if "GM" in cfg.panes and sender_role != "GM":
        if cfg.gm_all_chat or ("GM" in mentioned_roles):
            recipient_roles.append("GM")

    # 2. Power AI routing:
    #    - @all -> all non-sender Power AIs
    #    - @Power -> only the mentioned Power AI(s)
    #    - No @mention -> all non-sender Power AIs (except <GM> lines, which stay silent unless @mentioned)
    if has_broadcast:
        targets = ai_power_roles
    elif mentioned_roles:
        targets = [r for r in ai_power_roles if r in mentioned_roles]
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


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Watch VASSAL Chatter via /api/log/wait and push chat messages to AI tmux panes."
    )
    p.add_argument("--url", default=None, help="VASSAL bridge base URL (default: http://127.0.0.1:18421)")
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
    p.add_argument(
        "--gm-all-chat",
        action="store_true",
        help="Push all non-GM VASSAL chat into the GM pane (default: only explicit @GM mentions).",
    )
    p.add_argument(
        "--gm-reports",
        action="store_true",
        help="Also forward debounced non-chat VASSAL engine reports (* ...) to the GM pane.",
    )
    p.add_argument(
        "--report-debounce",
        type=float,
        default=None,
        help="Seconds to batch non-chat reports before delivering to GM when --gm-reports is set (default: 2.0).",
    )
    p.add_argument(
        "--since",
        type=int,
        default=None,
        help="Starting log seq (default: current latestSeq from /api/health so history isn't replayed).",
    )
    p.add_argument(
        "--wait-ms",
        type=int,
        default=45_000,
        help="Long-poll timeoutMs per /api/log/wait call (default: 45000, max 55000).",
    )
    p.add_argument(
        "--enter-delay",
        type=float,
        default=None,
        help="Seconds between literal text input and Enter in tmux (default: 0.12).",
    )
    p.add_argument("--dry-run", action="store_true", help="Print routed deliveries without calling tmux.")
    p.add_argument("--verbose", action="store_true", help="Log ignored non-chat lines and poll diagnostics.")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    cfg = WatcherConfig()
    config_path: Optional[str] = args.config
    if not config_path and not args.pane:
        config_path = find_default_session_file()
    config_mtime: Optional[float] = None

    def load_all_config() -> None:
        nonlocal config_mtime
        if config_path:
            st = os.stat(config_path)
            config_mtime = st.st_mtime
            apply_config_dict(cfg, load_config_file(config_path))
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
            "or initialize .his-session.json via vassal-bridge/msg.py init.",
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
        verify_tmux_panes(cfg.panes)

    # Initial handshake with /api/health to detect seatedSide & starting logSeq
    since: Optional[int] = args.since
    while running:
        try:
            health = http_get_json(f"{cfg.url}/api/health", timeout_sec=10.0)
            seated = normalize_role(health.get("seatedSide")) or health.get("seatedSide")
            if not cfg.human_power and seated:
                cfg.human_power = seated
            if since is None:
                since = int(health.get("logSeq", 0))
            log_info(
                f"Connected to VASSAL bridge at {cfg.url} | "
                f"gmAllChat={cfg.gm_all_chat} | human={cfg.human_power or 'unknown'} | "
                f"startSeq={since} | panes={cfg.panes}"
            )
            break
        except Exception as e:
            log_warn(f"Waiting for VASSAL bridge at {cfg.url} ({e}); retrying in 2s...")
            time.sleep(2.0)

    if not running:
        return 0
    assert since is not None

    pending_reports: List[Tuple[int, str]] = []
    last_report_time: float = 0.0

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
        payload = f"[VASSAL LOG {seq_tag}] {joined}"
        deliver_to_panes([("GM", cfg.panes["GM"])], payload, cfg.enter_delay_sec, cfg.dry_run)
        pending_reports = []

    while running:
        # Hot-reload config file if modified
        if config_path:
            try:
                st = os.stat(config_path)
                if config_mtime is None or st.st_mtime != config_mtime:
                    load_all_config()
                    log_info(
                        f"Reloaded config from {config_path} | "
                        f"gmAllChat={cfg.gm_all_chat} | panes={cfg.panes}"
                    )
            except Exception as e:
                log_warn(f"Failed reloading config {config_path}: {e}")

        # Use shorter wait if debounced reports are waiting to flush
        wait_ms = cfg.wait_timeout_ms
        if pending_reports:
            rem = cfg.report_debounce_sec - (time.monotonic() - last_report_time)
            if rem <= 0:
                flush_reports(force=True)
            else:
                wait_ms = max(250, min(wait_ms, int(rem * 1000)))

        qs = urllib.parse.urlencode({"since": since, "timeoutMs": wait_ms, "limit": 200})
        wait_url = f"{cfg.url}/api/log/wait?{qs}"

        try:
            resp = http_get_json(wait_url, timeout_sec=(wait_ms / 1000.0) + 15.0)
        except urllib.error.URLError as e:
            if not running:
                break
            log_warn(f"Bridge connection error ({e}); retrying in 2s...")
            time.sleep(2.0)
            continue
        except TimeoutError:
            flush_reports()
            continue
        except Exception as e:
            if not running:
                break
            log_warn(f"Unexpected error polling {wait_url}: {e}; retrying in 2s...")
            time.sleep(2.0)
            continue

        latest_seq = int(resp.get("latestSeq", since))
        # Handle VASSAL restart where logSeq resets below our cursor
        if latest_seq < since:
            log_warn(f"Bridge logSeq reset ({latest_seq} < {since}); re-syncing to {latest_seq}")
            since = latest_seq
            continue

        entries = resp.get("entries") or []
        if not entries:
            flush_reports()
            continue

        # Group simultaneous chat deliveries by identical recipient set to avoid back-to-back Enters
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
                target_panes, formatted = route_chat(seq, raw_sender, message, cfg)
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
                if cfg.gm_reports and "GM" in cfg.panes:
                    pending_reports.append((seq, text))
                    last_report_time = time.monotonic()
                elif cfg.verbose:
                    log_info(f"Skipped report #{seq}: {text}")

        for target_tuple, msgs in grouped_chats:
            combined = " | ".join(msgs)
            deliver_to_panes(list(target_tuple), combined, cfg.enter_delay_sec, cfg.dry_run)

        flush_reports()

    flush_reports(force=True)
    log_info("chat_watcher stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
