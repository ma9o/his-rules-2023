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
from contextlib import contextmanager
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Set, Tuple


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
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+")
SILENT_CHAT_PREFIX_RE = re.compile(r"^\[(?:act|action|info|log|silent)\b[^\]]*\]", re.IGNORECASE)
DEFAULT_GM_QUEUE_NAME = ".his-gm-queue.json"
HARNESS_ENTER_DELAYS: Dict[str, float] = {
    "codex": 0.60,
    "claude": 0.20,
    "agy": 0.15,
}
PROMPT_PLACEHOLDER_PREFIXES = ("try ", "ask ", "type ", "send ", "message ", "enter ", "what ")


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
    enter_delay_sec: Optional[float] = None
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


def tmux_target_lock_path(target: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", target.strip())
    return os.path.join(tempfile.gettempdir(), f"his-tmux-send-{safe}.lock")


@contextmanager
def tmux_targets_lock(targets: List[str]) -> Iterator[None]:
    """Acquire exclusive per-target locks in deterministic sorted order (shared with msg.py)."""
    if fcntl is None:
        yield
        return
    unique_paths = sorted({tmux_target_lock_path(t) for t in targets if t})
    handles = []
    try:
        for lp in unique_paths:
            f = open(lp, "a+", encoding="utf-8")
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            handles.append(f)
        yield
    finally:
        for f in reversed(handles):
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            finally:
                f.close()


def infer_harness_name(pane_cmd: str) -> Optional[str]:
    cmd = pane_cmd.strip().lower()
    if not cmd:
        return None
    if cmd in ("agy", "antigravity"):
        return "agy"
    if cmd == "codex":
        return "codex"
    if cmd == "claude" or SEMVER_RE.match(cmd):
        return "claude"
    return None


def detect_pane_harness(target: str) -> Optional[str]:
    proc = subprocess.run(
        ["tmux", "display-message", "-p", "-t", target, "#{pane_current_command}"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return infer_harness_name(proc.stdout.strip())


def extract_pane_prompt_draft(target: str) -> Optional[str]:
    proc = subprocess.run(
        ["tmux", "capture-pane", "-p", "-t", target],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    non_empty = [ln.rstrip() for ln in proc.stdout.splitlines() if ln.strip()]
    tail = non_empty[-10:]
    prompt_idx = -1
    prompt_rest = ""
    for i in range(len(tail) - 1, -1, -1):
        m = re.match(r"^\s*[>❯›]\s?(.*)$", tail[i])
        if m:
            prompt_idx = i
            prompt_rest = m.group(1).strip()
            break
    if prompt_idx == -1 or len(tail[prompt_idx + 1 :]) > 5 or not prompt_rest:
        return None
    low = prompt_rest.lower()
    if any(low.startswith(pref) for pref in PROMPT_PLACEHOLDER_PREFIXES):
        return None
    return prompt_rest


def gm_queue_path_for(config_path: Optional[str]) -> str:
    base = os.path.dirname(os.path.abspath(config_path)) if config_path else os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..")
    )
    return os.path.join(base, DEFAULT_GM_QUEUE_NAME)


def gm_queue_has_items(qpath: str) -> bool:
    return os.path.isfile(qpath) and os.path.getsize(qpath) > 2


@contextmanager
def file_lock(lock_path: str) -> Iterator[None]:
    if fcntl is None:
        yield
        return
    os.makedirs(os.path.dirname(os.path.abspath(lock_path)), exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def enqueue_gm_message(qpath: str, payload: str) -> int:
    with file_lock(f"{qpath}.lock"):
        items: List[dict] = []
        if os.path.isfile(qpath):
            try:
                raw = json.load(open(qpath, "r", encoding="utf-8"))
                if isinstance(raw, list):
                    items = raw
            except Exception:
                items = []
        items.append({"ts": time.time(), "payload": payload})
        fd, tmp = tempfile.mkstemp(prefix=".his-gm-q.", suffix=".tmp", dir=os.path.dirname(qpath))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(items, f, indent=2)
                f.write("\n")
            os.replace(tmp, qpath)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return len(items)


def drain_gm_queue(qpath: str) -> List[str]:
    if not os.path.isfile(qpath):
        return []
    with file_lock(f"{qpath}.lock"):
        if not os.path.isfile(qpath):
            return []
        try:
            raw = json.load(open(qpath, "r", encoding="utf-8"))
            items = raw if isinstance(raw, list) else []
        except Exception:
            items = []
        try:
            os.unlink(qpath)
        except OSError:
            pass
        return [str(x.get("payload", "")).strip() for x in items if isinstance(x, dict) and x.get("payload")]


def deliver_to_panes(
    targets: List[Tuple[str, str]],
    payload: str,
    enter_delay_sec: Optional[float],
    dry_run: bool,
    gm_queue_path: Optional[str] = None,
    guard_gm_input: bool = True,
) -> None:
    """
    Send a single-line message to one or more tmux panes safely using literal
    `send-keys -l`, per-harness settle delay (with Codex Enter retry), and GM prompt clobber protection.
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

    immediate: List[Tuple[str, str]] = []
    for role, target in targets:
        if role == "GM" and guard_gm_input and gm_queue_path:
            if extract_pane_prompt_draft(target):
                qlen = enqueue_gm_message(gm_queue_path, clean)
                log_info(f"Deferred -> GM({target}) [human typing; queue={qlen}]")
                continue
        immediate.append((role, target))

    if not immediate:
        return

    with tmux_targets_lock([target for _, target in immediate]):
        sent_targets: List[Tuple[str, str, float, Optional[str]]] = []
        for role, target in immediate:
            harness = detect_pane_harness(target)
            delay = (
                max(0.0, float(enter_delay_sec))
                if enter_delay_sec is not None
                else HARNESS_ENTER_DELAYS.get(harness or "", 0.15)
            )
            proc = subprocess.run(
                ["tmux", "send-keys", "-t", target, "-l", "--", clean],
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                log_warn(f"Failed sending text to {role} ({target}): {proc.stderr.strip()}")
            else:
                sent_targets.append((role, target, delay, harness))

        if not sent_targets:
            return

        max_delay = max(d for _, _, d, _ in sent_targets)
        if max_delay > 0:
            time.sleep(max_delay)

        codex_targets: List[Tuple[str, str]] = []
        for role, target, _delay, harness in sent_targets:
            proc = subprocess.run(
                ["tmux", "send-keys", "-t", target, "Enter"],
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                log_warn(f"Failed sending Enter to {role} ({target}): {proc.stderr.strip()}")
            elif harness == "codex":
                codex_targets.append((role, target))

        if codex_targets:
            time.sleep(0.45)
            probe = clean[:24].lower()
            tail_probe = clean[-20:].lower()
            for role, target in codex_targets:
                draft = extract_pane_prompt_draft(target)
                if draft and (probe in draft.lower() or tail_probe in draft.lower()):
                    subprocess.run(["tmux", "send-keys", "-t", target, "Enter"], capture_output=True, text=True)
                    log_info(f"Retried Enter for Codex pane {role}({target})")
                    time.sleep(0.1)

        time.sleep(0.05)

    imm_list = ", ".join(f"{r}({t})" for r, t in immediate)
    log_info(f"Delivered -> [{imm_list}] {clean}")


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
    #    - Silent narration prefix ([ACT] / [INFO] / [LOG]) with no @mentions -> human-visible only, 0 AI wakeups
    #    - No @mention -> all non-sender Power AIs (except <GM> lines, which stay silent unless @mentioned)
    if has_broadcast:
        targets = ai_power_roles
    elif mentioned_roles:
        targets = [r for r in ai_power_roles if r in mentioned_roles]
    elif SILENT_CHAT_PREFIX_RE.match(message.strip()):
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
    qpath = gm_queue_path_for(config_path)

    def flush_gm_queue() -> None:
        if "GM" not in cfg.panes or not gm_queue_has_items(qpath):
            return
        gm_target = cfg.panes["GM"]
        if extract_pane_prompt_draft(gm_target):
            return
        queued = drain_gm_queue(qpath)
        if not queued:
            return
        combined = " | ".join(queued)
        deliver_to_panes(
            [("GM", gm_target)],
            combined,
            cfg.enter_delay_sec,
            cfg.dry_run,
            gm_queue_path=qpath,
            guard_gm_input=False,
        )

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
        deliver_to_panes(
            [("GM", cfg.panes["GM"])],
            payload,
            cfg.enter_delay_sec,
            cfg.dry_run,
            gm_queue_path=qpath,
        )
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

        # Drain any GM messages deferred while the human was typing once the GM prompt clears
        flush_gm_queue()

        # Use shorter wait if debounced reports OR deferred GM queue items are waiting to flush
        wait_ms = cfg.wait_timeout_ms
        if gm_queue_has_items(qpath):
            wait_ms = min(wait_ms, 800)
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
            flush_gm_queue()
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
            flush_gm_queue()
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
            deliver_to_panes(
                list(target_tuple),
                combined,
                cfg.enter_delay_sec,
                cfg.dry_run,
                gm_queue_path=qpath,
            )

        flush_reports()
        flush_gm_queue()

    flush_reports(force=True)
    log_info("chat_watcher stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
