#!/usr/bin/env python3
"""
Session manifest & safe tmux messenger for multi-agent Here I Stand games.

Manages the shared gitignored `.his-session.json` pane registry (also consumed
by `chat_watcher.py`) and delivers single-line literal tmux messages between
the GM and Power AIs while enforcing the Diplomacy Negotiation Segment gate.

Usage:
  # 1. GM initializes `.his-session.json` once panes exist
  ./msg.py init \
    --pane GM=his:1.1 \
    --pane Ottoman=his:1.2 \
    --pane Hapsburgs=his:1.3 \
    --pane England=his:1.4 \
    --pane France=his:2.1 \
    --pane Protestant=his:2.2

  # 2. Check current pane map & diplomacy state (useful after context compaction)
  ./msg.py status

  # 3. GM opens / closes secret tmux diplomacy (Negotiation Segment, Rule 9.1; 5-min hard cap by default)
  ./msg.py diplomacy open               # defaults to --minutes 5 (use --minutes 0 for untimed)
  ./msg.py diplomacy close

  # 4. Send tmux messages safely (shorthand or `send` subcommand)
  ./msg.py --from GM --to Ottoman "Your Action Phase impulse — 5 cards in hand."
  ./msg.py --from Ottoman --to GM "[DONE] Played Janissaries (5 CP): moved Suleiman to Belgrade."
  ./msg.py --from France --to Hapsburgs "Cede Besancon for an alliance this turn?"
  ./msg.py --from France --to Papacy "Want to negotiate?"   # pings the human in the GM pane if Papacy is Human
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from typing import Dict, List, Optional, Tuple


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

ALL_POWERS = ("Ottoman", "Hapsburgs", "England", "France", "Papacy", "Protestant")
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
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+")
CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
DEFAULT_SESSION_NAME = ".his-session.json"
DEFAULT_DIPLOMACY_MINUTES = 5.0


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    mins, secs = divmod(total, 60)
    if mins > 0:
        return f"{mins}m{secs:02d}s"
    return f"{secs}s"


def diplomacy_remaining_seconds(session: dict, now: Optional[float] = None) -> Optional[float]:
    deadline = session.get("diplomacyDeadline")
    if deadline is None:
        return None
    try:
        deadline_f = float(deadline)
    except (TypeError, ValueError):
        return None
    return deadline_f - (time.time() if now is None else now)


def normalize_role(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    key = re.sub(r"[^a-z0-9-]+", "", name.strip().lower())
    return CANONICAL_ROLES.get(key)


def sanitize_single_line(text: str) -> str:
    collapsed = text.replace("\r", " ").replace("\n", " ")
    cleaned = CONTROL_CHAR_RE.sub("", collapsed)
    return re.sub(r"\s+", " ", cleaned).strip()


def repo_root() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def resolve_session_path(explicit: Optional[str], for_write: bool = False) -> str:
    if explicit:
        return os.path.abspath(explicit)
    cwd_path = os.path.join(os.getcwd(), DEFAULT_SESSION_NAME)
    root_path = os.path.join(repo_root(), DEFAULT_SESSION_NAME)
    if os.path.isfile(cwd_path):
        return cwd_path
    if os.path.isfile(root_path):
        return root_path
    return root_path if for_write else cwd_path


def load_session(path: str) -> dict:
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f"Session manifest not found at {path}. "
            "Have the GM run `python3 vassal-bridge/msg.py init --pane GM=... ...` first."
        )
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid session manifest in {path}: expected JSON object")
    return data


def save_session_atomic(path: str, data: dict) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".his-session.", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def parse_pane_spec(spec: str) -> Tuple[str, str]:
    if "=" not in spec:
        raise ValueError(f"Invalid --pane '{spec}': expected ROLE=TMUX_TARGET (e.g. France=his:2.1)")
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


def detect_human_power(url: str) -> Optional[str]:
    try:
        req = urllib.request.Request(f"{url.rstrip('/')}/api/health", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        seated = data.get("seatedSide")
        return normalize_role(seated) or seated
    except Exception:
        return None


def verify_tmux_pane(role: str, target: str) -> Optional[str]:
    proc = subprocess.run(
        ["tmux", "display-message", "-p", "-t", target, "#{session_name}:#{window_index}.#{pane_index}"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return f"{role} ('{target}'): {proc.stderr.strip()}"
    return None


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


def deliver_tmux(
    deliveries: List[Tuple[str, str, str]],
    enter_delay_sec: float = 0.12,
    dry_run: bool = False,
) -> List[str]:
    """
    deliveries: list of (label, tmux_target, payload).
    Returns list of error strings (empty on full success).
    """
    errors: List[str] = []
    prepared: List[Tuple[str, str, str]] = []
    for label, target, payload in deliveries:
        clean = sanitize_single_line(payload)
        if clean:
            prepared.append((label, target, clean))

    if not prepared:
        return ["Refusing to send empty message."]

    if dry_run:
        for label, target, clean in prepared:
            print(f"[DRY-RUN] -> {label} ({target}): {clean}")
        return []

    sent: List[Tuple[str, str, str]] = []
    for label, target, clean in prepared:
        proc = subprocess.run(
            ["tmux", "send-keys", "-t", target, "-l", "--", clean],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            errors.append(f"Failed sending text to {label} ({target}): {proc.stderr.strip()}")
        else:
            sent.append((label, target, clean))

    if sent and enter_delay_sec > 0:
        time.sleep(enter_delay_sec)

    for label, target, clean in sent:
        proc = subprocess.run(
            ["tmux", "send-keys", "-t", target, "Enter"],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            errors.append(f"Failed sending Enter to {label} ({target}): {proc.stderr.strip()}")
        else:
            print(f"Sent -> {label} ({target}): {clean}")

    return errors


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
            # Infer if exactly 5 powers are assigned panes
            unassigned = [p for p in ALL_POWERS if p not in panes]
            if len(unassigned) == 1:
                human_power = unassigned[0]

    saves_dir = args.saves_dir or "saves"
    session: dict = {
        "url": url,
        "humanPower": human_power,
        "diplomacyOpen": False,
        "savesDir": saves_dir,
        "panes": panes,
    }
    if args.human_name:
        session["humanName"] = args.human_name.strip()

    save_session_atomic(path, session)
    os.makedirs(os.path.join(os.path.dirname(path), saves_dir), exist_ok=True)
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
    panes_raw = session.get("panes") or {}
    panes: Dict[str, str] = {}
    for k, v in panes_raw.items():
        r = normalize_role(str(k))
        if r and v:
            panes[r] = str(v)
    if not panes:
        print(f"ERROR: No panes registered in {path}.", file=sys.stderr)
        return 2
    errors = tag_tmux_panes(panes)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Applied color-coded tmux pane banners for {len(panes)} role(s): {', '.join(panes.keys())}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    if args.json:
        print(json.dumps(session, indent=2))
        return 0
    print(f"Session file:   {path}")
    print(f"Bridge URL:     {session.get('url', 'http://127.0.0.1:18421')}")
    print(f"Human power:    {session.get('humanPower') or 'unknown'}")
    if session.get("humanName"):
        print(f"Human nickname: {session['humanName']}")
    diplo_open = bool(session.get("diplomacyOpen", False))
    rem = diplomacy_remaining_seconds(session) if diplo_open else None
    if diplo_open and rem is not None:
        if rem <= 0:
            print("Diplomacy open: False (timer EXPIRED — run `msg.py diplomacy close`)")
        else:
            print(f"Diplomacy open: True ({format_duration(rem)} remaining)")
    else:
        print(f"Diplomacy open: {diplo_open}")
    print(f"Saves dir:      {session.get('savesDir', 'saves')}")
    print("Panes:")
    for role, target in (session.get("panes") or {}).items():
        print(f"  {role:<12} -> {target}")
    return 0


def cmd_diplomacy(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    is_open = args.state == "open"
    session["diplomacyOpen"] = is_open
    if is_open:
        if args.seconds is not None:
            duration = max(0.0, float(args.seconds))
        else:
            duration = max(0.0, float(args.minutes) * 60.0)
        if duration > 0:
            deadline = time.time() + duration
            session["diplomacyDeadline"] = deadline
            session["diplomacyDurationSec"] = duration
            close_clock = time.strftime("%H:%M:%S", time.localtime(deadline))
            status = (
                f"OPEN (hard cap: {format_duration(duration)}, closes at {close_clock}; "
                "secret Power-to-Power tmux messages allowed)"
            )
        else:
            session.pop("diplomacyDeadline", None)
            session.pop("diplomacyDurationSec", None)
            status = "OPEN (untimed; secret Power-to-Power tmux messages allowed)"
    else:
        session.pop("diplomacyDeadline", None)
        session.pop("diplomacyDurationSec", None)
        status = "CLOSED (public VASSAL chat only)"
    save_session_atomic(path, session)
    print(f"Diplomacy Negotiation Segment is now {status} [{path}]")
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    panes_raw = session.get("panes") or {}
    panes: Dict[str, str] = {}
    for k, v in panes_raw.items():
        r = normalize_role(str(k))
        if r and v:
            panes[r] = str(v)

    human_power = normalize_role(session.get("humanPower"))
    diplomacy_open = bool(session.get("diplomacyOpen", False))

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

    # Expand --to list (supports comma-separated values and `all`)
    raw_targets: List[str] = []
    for item in args.to:
        for part in item.split(","):
            part = part.strip()
            if part:
                raw_targets.append(part)
    if not raw_targets:
        print("ERROR: Provide at least one recipient via --to.", file=sys.stderr)
        return 2

    recipient_roles: List[str] = []
    for token in raw_targets:
        if token.lower() in ("all", "everyone", "powers"):
            for r in panes:
                if r != "GM" and r != from_role and r not in recipient_roles:
                    recipient_roles.append(r)
            if from_role != "GM" and human_power and human_power != from_role and human_power not in panes:
                if human_power not in recipient_roles:
                    recipient_roles.append(human_power)
        else:
            role = normalize_role(token)
            if not role:
                print(
                    f"ERROR: Unknown --to role '{token}'. "
                    "Valid roles: GM, Ottoman, Hapsburgs, England, France, Papacy, Protestant, all.",
                    file=sys.stderr,
                )
                return 2
            if role == from_role:
                print(f"ERROR: Cannot send a message to yourself ({from_role}).", file=sys.stderr)
                return 2
            if role not in recipient_roles:
                recipient_roles.append(role)

    if not recipient_roles:
        print("ERROR: No valid recipients resolved.", file=sys.stderr)
        return 2

    # Enforce secret diplomacy rule: Power <-> Power tmux messages only allowed when diplomacyOpen=true and not expired
    is_power_to_power = (from_role != "GM") and any(r != "GM" for r in recipient_roles)
    rem_sec = diplomacy_remaining_seconds(session) if diplomacy_open else None
    if is_power_to_power and not diplomacy_open:
        print(
            "BLOCKED: Secret tmux diplomacy is CLOSED (diplomacyOpen=false). "
            "All Power-to-Power communication outside the Negotiation Segment must go through "
            "public VASSAL chat (POST http://127.0.0.1:18421/api/chat). "
            "Only GM <-> Power tmux messages are allowed right now.",
            file=sys.stderr,
        )
        return 3
    if is_power_to_power and rem_sec is not None and rem_sec <= 0:
        cap_str = (
            format_duration(float(session["diplomacyDurationSec"]))
            if session.get("diplomacyDurationSec")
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
            # Human sits in the GM pane; ping them there so they can jump to the AI's pane to negotiate directly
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

    enter_delay = float(session.get("enterDelaySec", 0.12)) if args.enter_delay is None else max(0.0, args.enter_delay)
    errors = deliver_tmux(deliveries, enter_delay_sec=enter_delay, dry_run=args.dry_run)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    if is_power_to_power and rem_sec is not None and rem_sec > 0:
        print(f"Diplomacy timer: {format_duration(rem_sec)} remaining (hard cap).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Manage .his-session.json and send safe tmux messages between Here I Stand agents."
    )
    sub = p.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="Create/overwrite .his-session.json with the tmux pane map.")
    p_init.add_argument("--config", default=None, help="Path to session JSON (default: .his-session.json)")
    p_init.add_argument("--url", default="http://127.0.0.1:18421", help="VASSAL bridge base URL")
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
    p_init.add_argument("--no-verify", action="store_true", help="Skip checking tmux pane existence")
    p_init.add_argument("--no-tag", action="store_true", help="Skip applying color-coded tmux pane border badges")
    p_init.set_defaults(func=cmd_init)

    # tag
    p_tag = sub.add_parser("tag", help="(Re-)apply color-coded tmux pane border badges for all registered panes.")
    p_tag.add_argument("--config", default=None, help="Path to session JSON (default: .his-session.json)")
    p_tag.set_defaults(func=cmd_tag)

    # status
    p_status = sub.add_parser("status", help="Show the current .his-session.json pane map and diplomacy state.")
    p_status.add_argument("--config", default=None, help="Path to session JSON (default: .his-session.json)")
    p_status.add_argument("--json", action="store_true", help="Print raw JSON")
    p_status.set_defaults(func=cmd_status)

    # diplomacy
    p_diplo = sub.add_parser("diplomacy", help="Open or close the secret tmux Diplomacy Negotiation Segment.")
    p_diplo.add_argument("state", choices=["open", "close"], help="Whether secret Power-to-Power tmux messaging is open")
    p_diplo.add_argument("--config", default=None, help="Path to session JSON (default: .his-session.json)")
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

    # send
    p_send = sub.add_parser("send", help="Send a safe literal tmux message to one or more roles.")
    p_send.add_argument("--config", default=None, help="Path to session JSON (default: .his-session.json)")
    p_send.add_argument("--from", dest="sender", required=True, help="Sender role (GM or power name)")
    p_send.add_argument(
        "--to",
        action="append",
        default=[],
        required=True,
        help="Recipient role(s), comma-separated or repeatable, or 'all'",
    )
    p_send.add_argument("--stdin", action="store_true", help="Read message text from stdin")
    p_send.add_argument("--enter-delay", type=float, default=None, help="Seconds before pressing Enter (default: 0.12)")
    p_send.add_argument("--dry-run", action="store_true", help="Print what would be sent without calling tmux")
    p_send.add_argument("message", nargs="*", help="Message text (or '-' to read from stdin)")
    p_send.set_defaults(func=cmd_send)

    return p


def normalize_argv(argv: List[str]) -> List[str]:
    """Allow shorthand `msg.py --from X --to Y "..."` as an alias for `msg.py send ...`."""
    if not argv:
        return argv
    known = {"init", "tag", "status", "diplomacy", "send", "-h", "--help"}
    if argv[0] not in known:
        # Check if a known subcommand appears after global-style --config <path>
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
