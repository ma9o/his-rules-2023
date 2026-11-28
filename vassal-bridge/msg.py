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

  # 5. Fan-out/fan-in Response windows & simultaneous commits (wakes GM once when all reply)
  ./msg.py poll --to Hapsburgs,France,Protestant --label "Edinburgh pre-roll" "Any Response card? Reply [PASS] or declare."
  ./msg.py poll status
  ./msg.py poll flush    # deliver partial replies early and clear poll
  ./msg.py poll cancel

  # 6. Turn-numbered memories, start-of-turn grand strategy & context reset (/clear, /new, agy /exit+relaunch)
  ./msg.py strategy --turn 1 --memory-dir .his-memories --summary "Turn 1 cards dealt"
  ./msg.py memory --turn 3 --memory-dir .his-memories --summary "Papacy 18, France 18..."
  ./msg.py reset --turn 4 --memory-dir .his-memories --poll-ready
  ./msg.py strategy --turn 4 --summary "Turn 4 cards dealt; Suleiman & Charles V active"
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
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Iterator, List, Optional, Tuple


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
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+")
CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
DEFAULT_SESSION_NAME = ".his-session.json"
DEFAULT_GM_QUEUE_NAME = ".his-gm-queue.json"
DEFAULT_MEMORY_DIR = ".his-memories"
TURN_MEMORY_GUIDE = "vassal-bridge/guides/turn-memory.md"
STRATEGY_GUIDE = "vassal-bridge/guides/strategy.md"
DEFAULT_DIPLOMACY_MINUTES = 5.0
DEFAULT_POLL_TIMEOUT_SEC = 600.0
SHELL_COMMANDS = {"zsh", "bash", "sh", "fish", "dash", "ksh", "tcsh", "csh"}
HARNESS_ENTER_DELAYS: Dict[str, float] = {
    "codex": 0.60,
    "claude": 0.20,
    "agy": 0.15,
}
PROMPT_PLACEHOLDER_PREFIXES = (
    "try ",
    "ask ",
    "type ",
    "send ",
    "message ",
    "enter ",
    "what ",
)
PASS_REPLY_RE = re.compile(r"^\s*\[?(?:pass|no\s+response|no\s+combat\s+card|decline|none)\]?(?:\b|\s|$)", re.IGNORECASE)
NON_PASS_TAG_RE = re.compile(
    r"\[(?:response|play|declare|intercept|avoid|withdraw|reaction|react|commit|pause|fight)\b",
    re.IGNORECASE,
)


def is_pass_reply(text: str) -> bool:
    if NON_PASS_TAG_RE.search(text):
        return False
    return bool(PASS_REPLY_RE.match(text))


@contextmanager
def file_lock(lock_path: str) -> Iterator[None]:
    if fcntl is None:
        yield
        return
    os.makedirs(os.path.dirname(os.path.abspath(lock_path)), exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


@contextmanager
def session_lock(session_path: str) -> Iterator[None]:
    with file_lock(f"{os.path.abspath(session_path)}.lock"):
        yield


def tmux_target_lock_path(target: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", target.strip())
    return os.path.join(tempfile.gettempdir(), f"his-tmux-send-{safe}.lock")


@contextmanager
def tmux_targets_lock(targets: List[str]) -> Iterator[None]:
    """Acquire exclusive per-target locks in deterministic sorted order to prevent pane collisions."""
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


def detect_pane_harness(target: str) -> Optional[str]:
    proc = subprocess.run(
        ["tmux", "display-message", "-p", "-t", target, "#{pane_current_command}"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return infer_harness_name(proc.stdout.strip())


def resolve_enter_delay(target: str, explicit_delay: Optional[float], harness_hint: Optional[str] = None) -> Tuple[float, Optional[str]]:
    harness = harness_hint or detect_pane_harness(target)
    if explicit_delay is not None:
        return max(0.0, float(explicit_delay)), harness
    if harness and harness in HARNESS_ENTER_DELAYS:
        return HARNESS_ENTER_DELAYS[harness], harness
    return 0.15, harness


def gm_queue_path_for(session_path: Optional[str]) -> str:
    base = os.path.dirname(os.path.abspath(session_path)) if session_path else repo_root()
    return os.path.join(base, DEFAULT_GM_QUEUE_NAME)


def extract_pane_prompt_draft(target: str) -> Optional[str]:
    """
    Inspect the bottom lines of an interactive CLI pane (agy / claude / codex) to detect
    unsent text currently typed at the prompt. Returns the draft text if non-empty, else None.
    """
    proc = subprocess.run(
        ["tmux", "capture-pane", "-p", "-t", target],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    non_empty = [ln.rstrip() for ln in proc.stdout.splitlines() if ln.strip()]
    tail = non_empty[-10:]
    # Find the LAST prompt line in the interactive input box (near bottom, above status bar)
    prompt_idx = -1
    prompt_rest = ""
    for i in range(len(tail) - 1, -1, -1):
        m = re.match(r"^\s*[>❯›]\s?(.*)$", tail[i])
        if m:
            prompt_idx = i
            prompt_rest = m.group(1).strip()
            break
    if prompt_idx == -1:
        return None
    # If the prompt line is far above the bottom (e.g., agent is currently outputting),
    # check that a border line (───) or status footer follows immediately rather than multi-line output.
    after = tail[prompt_idx + 1 :]
    if len(after) > 5:
        return None
    if not prompt_rest:
        return None
    low = prompt_rest.lower()
    if any(low.startswith(pref) for pref in PROMPT_PLACEHOLDER_PREFIXES):
        return None
    return prompt_rest


def enqueue_gm_message(session_path: Optional[str], payload: str) -> int:
    qpath = gm_queue_path_for(session_path)
    with file_lock(f"{qpath}.lock"):
        items: List[dict] = []
        if os.path.isfile(qpath):
            try:
                with open(qpath, "r", encoding="utf-8") as f:
                    raw = json.load(f)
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


def drain_gm_queue(session_path: Optional[str]) -> List[str]:
    qpath = gm_queue_path_for(session_path)
    if not os.path.isfile(qpath):
        return []
    with file_lock(f"{qpath}.lock"):
        if not os.path.isfile(qpath):
            return []
        try:
            with open(qpath, "r", encoding="utf-8") as f:
                raw = json.load(f)
            items = raw if isinstance(raw, list) else []
        except Exception:
            items = []
        try:
            os.unlink(qpath)
        except OSError:
            pass
        return [str(x.get("payload", "")).strip() for x in items if isinstance(x, dict) and x.get("payload")]


def deliver_tmux(
    deliveries: List[Tuple[str, str, str]],
    enter_delay_sec: Optional[float] = None,
    dry_run: bool = False,
    session_path: Optional[str] = None,
    guard_gm_input: bool = True,
    quiet_roles: Optional[set] = None,
    pane_harnesses: Optional[Dict[str, str]] = None,
) -> List[str]:
    """
    deliveries: list of (label, tmux_target, payload).
    - Holds per-target file locks across literal text + Enter so concurrent senders never interleave.
    - Uses per-harness Enter settle delays automatically (codex=0.6s, claude=0.2s, agy=0.15s) and
      verifies/retries Enter once on Codex panes if the text remains unsubmitted in the prompt box.
    - Protects the GM pane against clobbering mid-sentence human typing by deferring to `.his-gm-queue.json`
      (drained automatically by chat_watcher.py once the GM prompt clears).
    - Suppresses stdout echo for any label in `quiet_roles` (fog-of-war masking for secret card checks).
    """
    errors: List[str] = []
    quiet = quiet_roles or set()
    harnesses_map = pane_harnesses or {}
    prepared: List[Tuple[str, str, str]] = []
    for label, target, payload in deliveries:
        clean = sanitize_single_line(payload)
        if clean:
            prepared.append((label, target, clean))

    if not prepared:
        return ["Refusing to send empty message."]

    if dry_run:
        for label, target, clean in prepared:
            if label not in quiet:
                print(f"[DRY-RUN] -> {label} ({target}): {clean}")
        return []

    immediate: List[Tuple[str, str, str]] = []
    for label, target, clean in prepared:
        is_gm = (label == "GM") or label.endswith("via GM")
        if is_gm and guard_gm_input:
            draft = extract_pane_prompt_draft(target)
            if draft:
                qlen = enqueue_gm_message(session_path, clean)
                if label not in quiet:
                    print(f"Queued -> {label} ({target}) [human typing detected; queue={qlen}, will auto-deliver on idle]")
                continue
        immediate.append((label, target, clean))

    if not immediate:
        return errors

    with tmux_targets_lock([target for _, target, _ in immediate]):
        sent: List[Tuple[str, str, str, float, Optional[str]]] = []
        for label, target, clean in immediate:
            delay, harness = resolve_enter_delay(target, enter_delay_sec, harnesses_map.get(label))
            proc = subprocess.run(
                ["tmux", "send-keys", "-t", target, "-l", "--", clean],
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                errors.append(f"Failed sending text to {label} ({target}): {proc.stderr.strip()}")
            else:
                sent.append((label, target, clean, delay, harness))

        # Group/send Enter honoring each target's required settle delay
        if sent:
            max_delay = max(d for _, _, _, d, _ in sent)
            if max_delay > 0:
                time.sleep(max_delay)

        codex_sent: List[Tuple[str, str, str]] = []
        for label, target, clean, _delay, harness in sent:
            proc = subprocess.run(
                ["tmux", "send-keys", "-t", target, "Enter"],
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                errors.append(f"Failed sending Enter to {label} ({target}): {proc.stderr.strip()}")
            else:
                if label not in quiet:
                    print(f"Sent -> {label} ({target}): {clean}")
                if harness == "codex":
                    codex_sent.append((label, target, clean))

        # Codex reliability guard: verify prompt cleared; re-send Enter once if still stuck in input box
        if codex_sent:
            time.sleep(0.45)
            for label, target, clean in codex_sent:
                draft = extract_pane_prompt_draft(target)
                probe = clean[:24].lower()
                tail_probe = clean[-20:].lower()
                if draft and (probe in draft.lower() or tail_probe in draft.lower()):
                    subprocess.run(["tmux", "send-keys", "-t", target, "Enter"], capture_output=True, text=True)
                    time.sleep(0.1)

        if sent:
            time.sleep(0.05)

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
    memory_dir = (args.memory_dir or DEFAULT_MEMORY_DIR).strip().rstrip("/")
    session: dict = {
        "url": url,
        "humanPower": human_power,
        "diplomacyOpen": False,
        "savesDir": saves_dir,
        "memoryDir": memory_dir,
        "panes": panes,
    }
    if args.human_name:
        session["humanName"] = args.human_name.strip()

    save_session_atomic(path, session)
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


def normalize_panes(session: dict) -> Dict[str, str]:
    panes_raw = session.get("panes") or {}
    panes: Dict[str, str] = {}
    for k, v in panes_raw.items():
        r = normalize_role(str(k))
        if r and v:
            panes[r] = str(v)
    return panes


def expand_recipients(
    to_args: List[str],
    panes: Dict[str, str],
    from_role: str,
    human_power: Optional[str],
    include_human_in_all: bool = True,
) -> Tuple[List[str], Optional[str]]:
    raw_targets: List[str] = []
    for item in to_args:
        for part in item.split(","):
            part = part.strip()
            if part:
                raw_targets.append(part)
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


def get_live_poll(session: dict, now: Optional[float] = None) -> Optional[dict]:
    poll = session.get("activePoll")
    if not isinstance(poll, dict):
        return None
    expires = poll.get("expiresAt")
    cur = time.time() if now is None else now
    if expires is not None:
        try:
            if cur > float(expires):
                return None
        except (TypeError, ValueError):
            pass
    return poll


def format_poll_summary(poll: dict, prefix: str = "POLL COMPLETE") -> str:
    label = sanitize_single_line(str(poll.get("label") or "")).strip()
    header = f"[{prefix}: {label}]" if label else f"[{prefix}]"
    order = poll.get("order") or list((poll.get("replies") or {}).keys())
    replies = poll.get("replies") or {}
    parts: List[str] = []
    for role in order:
        if role in replies:
            parts.append(f"{role}: {replies[role]}")
    for role, text in replies.items():
        if role not in order:
            parts.append(f"{role}: {text}")
    pending = poll.get("pending") or []
    if pending:
        parts.append(f"(still waiting: {', '.join(pending)})")
    return f"{header} " + " | ".join(parts)


def get_live_react(session: dict, now: Optional[float] = None) -> Optional[dict]:
    react = session.get("activeReact")
    if not isinstance(react, dict):
        return None
    expires = react.get("expiresAt")
    cur = time.time() if now is None else now
    if expires is not None:
        try:
            if cur > float(expires):
                return None
        except (TypeError, ValueError):
            pass
    return react


def format_react_summary(react: dict, prefix: str = "REACT COMPLETE") -> str:
    """
    Format a direct AI-to-AI reaction summary while STRICTLY preserving fog-of-war:
    - Replies from `explicitTargets` (publicly visible board interceptors/defenders) are always shown.
    - Replies from `secretTargets` (added silently by bridge Response/Combat card gating) are ONLY shown
      if the power actually played a card/reacted (`not is_pass_reply`); all secret passes collapse into
      an opaque `Responses: all passed` so nobody learns who held or passed a Response card!
    """
    label = sanitize_single_line(str(react.get("label") or "")).strip()
    header = f"[{prefix}: {label}]" if label else f"[{prefix}]"
    explicit = set(react.get("explicitTargets") or [])
    secret = set(react.get("secretTargets") or [])
    order = react.get("order") or list((react.get("replies") or {}).keys())
    replies = react.get("replies") or {}

    parts: List[str] = []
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
    return f"{header} " + " | ".join(parts)


def cmd_status(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    if args.json:
        # Redact secretTargets from activeReact in JSON status to preserve fog of war
        safe = dict(session)
        if isinstance(safe.get("activeReact"), dict):
            ar = dict(safe["activeReact"])
            ar.pop("secretTargets", None)
            ar.pop("pending", None)
            safe["activeReact"] = ar
        print(json.dumps(safe, indent=2))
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
    if session.get("memoryDir"):
        print(f"Memory dir:     {session['memoryDir']}")
    poll = get_live_poll(session)
    if poll:
        pending = poll.get("pending") or []
        replies = poll.get("replies") or {}
        label = poll.get("label") or "(unlabeled)"
        print(f"Active poll:    {label} | received={list(replies.keys())} | pending={pending}")
    react = get_live_react(session)
    if react:
        label = react.get("label") or "(unlabeled)"
        owner = react.get("owner") or "?"
        pending_n = len(react.get("pending") or [])
        print(f"Active react:   {label} (owner={owner}) | pending_count={pending_n}")
    qpath = gm_queue_path_for(path)
    if os.path.isfile(qpath):
        try:
            qdata = json.load(open(qpath, "r", encoding="utf-8"))
            if isinstance(qdata, list) and qdata:
                print(f"GM inbox queue: {len(qdata)} deferred message(s)")
        except Exception:
            pass
    print("Panes:")
    for role, target in (session.get("panes") or {}).items():
        print(f"  {role:<12} -> {target}")
    return 0


def cmd_diplomacy(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    with session_lock(path):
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


def cmd_poll(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    sub_tokens = [m.strip() for m in args.message if m.strip()]

    # Management sub-actions when --to is not supplied: status / cancel / flush
    if not args.to and len(sub_tokens) == 1 and sub_tokens[0].lower() in ("status", "cancel", "flush"):
        action = sub_tokens[0].lower()
        deliver_payload: Optional[Tuple[str, str]] = None
        enter_delay = 0.12
        with session_lock(path):
            session = load_session(path)
            panes = normalize_panes(session)
            enter_delay = args.enter_delay
            poll = get_live_poll(session)
            if not poll:
                if "activePoll" in session:
                    session.pop("activePoll", None)
                    save_session_atomic(path, session)
                print("No active poll.")
                return 0
            if action == "status":
                label = poll.get("label") or "(unlabeled)"
                print(f"Active poll: {label}")
                print(f"  Order:   {', '.join(poll.get('order') or [])}")
                print(f"  Pending: {', '.join(poll.get('pending') or []) or '(none)'}")
                replies = poll.get("replies") or {}
                if replies:
                    print("  Replies:")
                    for r, txt in replies.items():
                        print(f"    {r}: {txt}")
                rem = float(poll.get("expiresAt", 0)) - time.time()
                if rem > 0:
                    print(f"  Expires: in {format_duration(rem)}")
                return 0
            if action == "cancel":
                session.pop("activePoll", None)
                save_session_atomic(path, session)
                print(f"Cancelled active poll ({poll.get('label') or 'unlabeled'}).")
                return 0
            # flush
            session.pop("activePoll", None)
            save_session_atomic(path, session)
            summary = format_poll_summary(poll, prefix="POLL FLUSHED")
            if "GM" in panes:
                deliver_payload = (panes["GM"], summary)
            else:
                print(summary)
                return 0
        if deliver_payload:
            gm_target, summary = deliver_payload
            errs = deliver_tmux(
                [("GM", gm_target, summary)],
                enter_delay_sec=enter_delay,
                dry_run=args.dry_run,
                session_path=path,
            )
            if errs:
                for e in errs:
                    print(f"ERROR: {e}", file=sys.stderr)
                return 1
        return 0

    if args.stdin or (args.message == ["-"]):
        message = sys.stdin.read()
    else:
        message = " ".join(args.message)
    message = sanitize_single_line(message)
    if not message:
        print("ERROR: Poll message cannot be empty (or use `msg.py poll status|cancel|flush`).", file=sys.stderr)
        return 2

    replaced_label: Optional[str] = None
    with session_lock(path):
        session = load_session(path)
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

        old_poll = get_live_poll(session)
        if old_poll:
            replaced_label = str(old_poll.get("label") or "unlabeled")

        timeout_sec = max(10.0, float(args.timeout))
        now = time.time()
        poll_obj = {
            "label": sanitize_single_line(args.label) if args.label else "",
            "order": list(recipients),
            "pending": list(recipients),
            "replies": {},
            "interruptOnAction": bool(args.interrupt_on_action),
            "interrupted": False,
            "createdAt": now,
            "expiresAt": now + timeout_sec,
        }
        enter_delay = args.enter_delay
        if not args.dry_run:
            session["activePoll"] = poll_obj
            save_session_atomic(path, session)

    if replaced_label is not None:
        print(f"NOTE: Replaced previous active poll ({replaced_label}).")

    errors = deliver_tmux(deliveries, enter_delay_sec=enter_delay, dry_run=args.dry_run, session_path=path)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    lbl = f" '{poll_obj['label']}'" if poll_obj["label"] else ""
    mode = "interrupt-on-action" if poll_obj["interruptOnAction"] else "wait-all"
    print(f"Poll{lbl} opened ({mode}) for {', '.join(recipients)} — GM will wake once replies complete.")
    return 0


def cmd_memory(args: argparse.Namespace) -> int:
    if args.turn < 1:
        print("ERROR: --turn must be >= 1.", file=sys.stderr)
        return 2
    path = resolve_session_path(args.config)
    with session_lock(path):
        session = load_session(path)
        panes = normalize_panes(session)
        human_power = normalize_role(session.get("humanPower"))
        mem_dir = (args.memory_dir or session.get("memoryDir") or DEFAULT_MEMORY_DIR).strip().rstrip("/")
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
            mem_path = f"{mem_dir}/{role}/turn-{args.turn}.md"
            msg = (
                f"End of Turn {args.turn}{summary_part}: write a new Turn {args.turn} memory at {mem_path} "
                f"(do NOT overwrite earlier turn-*.md files; format freely — see {TURN_MEMORY_GUIDE} for loose guidance), "
                "then reply `[MEMORY SAVED]` to GM via msg.py."
            )
            deliveries.append((role, panes[role], f"[GM] {msg}"))

        enter_delay = args.enter_delay
        if not args.dry_run:
            session["memoryDir"] = mem_dir
            now = time.time()
            session["activePoll"] = {
                "label": f"Turn {args.turn} memory",
                "order": list(recipients),
                "pending": list(recipients),
                "replies": {},
                "interruptOnAction": False,
                "interrupted": False,
                "createdAt": now,
                "expiresAt": now + max(60.0, float(args.timeout)),
            }
            save_session_atomic(path, session)

    errors = deliver_tmux(deliveries, enter_delay_sec=enter_delay, dry_run=args.dry_run, session_path=path)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Cued {', '.join(recipients)} to save turn-{args.turn}.md under {mem_dir} (poll active; GM wakes once all confirm).")
    return 0


def cmd_strategy(args: argparse.Namespace) -> int:
    if args.turn < 1:
        print("ERROR: --turn must be >= 1.", file=sys.stderr)
        return 2
    path = resolve_session_path(args.config)
    with session_lock(path):
        session = load_session(path)
        panes = normalize_panes(session)
        human_power = normalize_role(session.get("humanPower"))
        mem_dir = (args.memory_dir or session.get("memoryDir") or DEFAULT_MEMORY_DIR).strip().rstrip("/")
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

        enter_delay = args.enter_delay
        if not args.dry_run:
            session["memoryDir"] = mem_dir
            now = time.time()
            session["activePoll"] = {
                "label": f"Turn {args.turn} strategy",
                "order": list(recipients),
                "pending": list(recipients),
                "replies": {},
                "interruptOnAction": False,
                "interrupted": False,
                "createdAt": now,
                "expiresAt": now + max(60.0, float(args.timeout)),
            }
            save_session_atomic(path, session)

    errors = deliver_tmux(deliveries, enter_delay_sec=enter_delay, dry_run=args.dry_run, session_path=path)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Cued {', '.join(recipients)} to update strategy.md for Turn {args.turn} under {mem_dir} (poll active; GM wakes once all confirm).")
    return 0


def get_pane_command(target: str) -> str:
    proc = subprocess.run(
        ["tmux", "display-message", "-p", "-t", target, "#{pane_current_command}"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def cmd_reset(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    panes = normalize_panes(session)
    human_power = normalize_role(session.get("humanPower")) or "Human"
    mem_dir = (args.memory_dir or session.get("memoryDir") or DEFAULT_MEMORY_DIR).strip().rstrip("/")
    enter_delay = args.enter_delay

    to_list = args.powers if args.powers else ["all"]
    recipients, err = expand_recipients(
        to_list, panes, from_role="GM", human_power=normalize_role(session.get("humanPower")), include_human_in_all=False
    )
    if err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 2

    if mem_dir and not args.dry_run and session.get("memoryDir") != mem_dir:
        with session_lock(path):
            fresh = load_session(path)
            fresh["memoryDir"] = mem_dir
            save_session_atomic(path, fresh)

    plan: List[Tuple[str, str, str, str]] = []  # (role, target, raw_cmd, harness)
    for role in recipients:
        target = panes[role]
        raw_cmd = get_pane_command(target)
        harness = infer_harness_name(raw_cmd) or ("shell" if raw_cmd.lower() in SHELL_COMMANDS else "unknown")
        plan.append((role, target, raw_cmd, harness))

    print("Reset plan:")
    for role, target, raw_cmd, harness in plan:
        print(f"  {role:<11} ({target}) cmd={raw_cmd or '?'} -> harness={harness}")

    # Phase 1: send reset/exit commands per harness
    clear_deliveries: List[Tuple[str, str, str]] = []
    agy_panes: List[Tuple[str, str]] = []
    for role, target, raw_cmd, harness in plan:
        if harness == "claude":
            clear_deliveries.append((role, target, "/clear"))
        elif harness == "codex":
            clear_deliveries.append((role, target, "/new"))
        elif harness == "agy":
            clear_deliveries.append((role, target, "/exit"))
            agy_panes.append((role, target))
        elif harness == "shell":
            agy_panes.append((role, target))
        else:
            print(f"WARN: Unrecognized harness '{raw_cmd}' on {role} ({target}); skipping reset.", file=sys.stderr)

    if clear_deliveries:
        errs = deliver_tmux(clear_deliveries, enter_delay_sec=enter_delay, dry_run=args.dry_run)
        for e in errs:
            print(f"WARN: {e}", file=sys.stderr)

    # Phase 2: relaunch agy panes once they drop back to a shell
    if agy_panes:
        if args.dry_run:
            for role, target in agy_panes:
                print(f"[DRY-RUN] wait-for-shell & relaunch -> {role} ({target}): {args.agy_cmd}")
        else:
            deadline = time.time() + 12.0
            pending_shell = dict(agy_panes)
            while pending_shell and time.time() < deadline:
                for role in list(pending_shell.keys()):
                    cmd_now = get_pane_command(pending_shell[role]).lower()
                    if cmd_now in SHELL_COMMANDS:
                        del pending_shell[role]
                if pending_shell:
                    time.sleep(0.4)
            relaunch_deliveries = [(role, target, args.agy_cmd) for role, target in agy_panes]
            errs = deliver_tmux(relaunch_deliveries, enter_delay_sec=enter_delay, dry_run=False)
            for e in errs:
                print(f"WARN: {e}", file=sys.stderr)

            # Wait for agy panes to leave the shell and boot
            boot_deadline = time.time() + max(6.0, float(args.boot_wait))
            pending_boot = dict(agy_panes)
            while pending_boot and time.time() < boot_deadline:
                for role in list(pending_boot.keys()):
                    cmd_now = get_pane_command(pending_boot[role]).lower()
                    if cmd_now and cmd_now not in SHELL_COMMANDS:
                        del pending_boot[role]
                if pending_boot:
                    time.sleep(0.5)

    # Phase 3: settle + re-tag pane banners
    if not args.dry_run:
        if args.wait > 0:
            time.sleep(args.wait)
        tag_errs = tag_tmux_panes(panes)
        for e in tag_errs:
            print(f"WARN: {e}", file=sys.stderr)

    # Phase 4: send concise standardized re-briefs
    if args.no_brief:
        print("Reset complete (--no-brief set; skipped re-briefing).")
        return 0

    brief_deliveries: List[Tuple[str, str, str]] = []
    for role, target, _raw_cmd, _harness in plan:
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
            f"{turn_label} context brief: You play {role} (Human plays {human_power}). "
            f"{mem_clause}AGENTS.md, vassal-bridge/README.md, the Rule Book (README.md -> rules/ & rules/tables.md), "
            f"and player-aids/README.md (common pitfalls) plus ALL power strategy guides in player-aids/strategy/ "
            f"(starting with {guide}, plus rivals' guides to anticipate and counter their strategies); "
            f"inspect your live hand (/api/hand?side={role}&viewer={role}) and board state "
            f"(/api/state?viewer={role} or `python3 vassal-bridge/his.py status --viewer {role}`).{extra} "
            f"Reply `[READY] {role} ready` to GM via msg.py and wait for your cue."
        )
        brief_deliveries.append((role, target, f"[GM] {brief}"))

    if args.poll_ready and not args.dry_run:
        with session_lock(path):
            fresh = load_session(path)
            now = time.time()
            fresh["activePoll"] = {
                "label": f"Turn {args.turn} ready" if args.turn is not None else "Context reset ready",
                "order": list(recipients),
                "pending": list(recipients),
                "replies": {},
                "interruptOnAction": False,
                "interrupted": False,
                "createdAt": now,
                "expiresAt": now + DEFAULT_POLL_TIMEOUT_SEC,
            }
            save_session_atomic(path, fresh)

    errs = deliver_tmux(brief_deliveries, enter_delay_sec=enter_delay, dry_run=args.dry_run, session_path=path)
    if errs:
        for e in errs:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Reset and re-briefed {len(brief_deliveries)} power(s): {', '.join(recipients)}.")
    return 0


def bridge_post_json(base_url: str, endpoint: str, payload: dict, timeout: float = 15.0) -> Tuple[int, dict]:
    url = base_url.rstrip("/") + endpoint
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"ok": False, "error": raw}


def bridge_get_json(base_url: str, endpoint: str, timeout: float = 15.0) -> Tuple[int, dict]:
    url = base_url.rstrip("/") + endpoint
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"ok": False, "error": raw}


def load_his_module():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    import his  # type: ignore
    return his


def cmd_react(args: argparse.Namespace) -> int:
    """
    Direct AI-to-AI baton reaction coordinator with fog-of-war-safe server-side Response/Combat card gating.
    - Posts optional `[ACT]` live narration to VASSAL chat (human sees it, idle AIs stay asleep).
    - Auto-computes Rule 13.2/13.3/13.4/16 publicly visible board targets when `--dest` is supplied.
    - Automatically escalates to GM if the Human power is directly involved as a board target.
    - Silently queries `/api/reactions/eligible` (bridge v1.1+) to include ONLY AI powers actually holding
      a trigger-matching Response/Combat card, masking secret passes as an opaque `Responses: all passed`.
    - Returns `[ALL CLEAR]` immediately (<0.5s, 0 AI wakeups, 0 GM wakeups) if nobody needs to respond!
    """
    path = resolve_session_path(args.config)
    sub_tokens = [m.strip() for m in args.message if m.strip()]

    # Management sub-actions: status / cancel / flush
    if not args.sender and not args.trigger and len(sub_tokens) == 1 and sub_tokens[0].lower() in ("status", "cancel", "flush"):
        action = sub_tokens[0].lower()
        deliver_payload: Optional[Tuple[str, str, str]] = None
        with session_lock(path):
            session = load_session(path)
            panes = normalize_panes(session)
            react = get_live_react(session)
            if not react:
                if "activeReact" in session:
                    session.pop("activeReact", None)
                    save_session_atomic(path, session)
                print("No active reaction window.")
                return 0
            if action == "status":
                label = react.get("label") or "(unlabeled)"
                print(f"Active react: {label} (owner={react.get('owner')}, trigger={react.get('trigger')})")
                print(f"  Board targets: {', '.join(react.get('explicitTargets') or []) or '(none)'}")
                print(f"  Pending count: {len(react.get('pending') or [])}")
                rem = float(react.get("expiresAt", 0)) - time.time()
                if rem > 0:
                    print(f"  Expires:       in {format_duration(rem)}")
                return 0
            if action == "cancel":
                session.pop("activeReact", None)
                save_session_atomic(path, session)
                print(f"Cancelled active reaction window ({react.get('label') or 'unlabeled'}).")
                return 0
            # flush -> deliver partial summary to owner
            session.pop("activeReact", None)
            save_session_atomic(path, session)
            owner = str(react.get("owner") or "GM")
            summary = format_react_summary(react, prefix="REACT FLUSHED")
            if owner in panes:
                deliver_payload = (owner, panes[owner], summary)
            else:
                print(summary)
                return 0
        if deliver_payload:
            errs = deliver_tmux([deliver_payload], enter_delay_sec=args.enter_delay, dry_run=args.dry_run, session_path=path)
            if errs:
                for e in errs:
                    print(f"ERROR: {e}", file=sys.stderr)
                return 1
        return 0

    from_role = normalize_role(args.sender)
    if not from_role:
        print("ERROR: Provide --from <Power|GM> (or use `msg.py react status|cancel|flush`).", file=sys.stderr)
        return 2
    trigger = (args.trigger or "").strip().lower()
    if not trigger:
        print("ERROR: Provide --trigger <move|assault|assault_post|piracy|naval_move|naval_combat|naval_combat_post|naval_intercept|field_battle_step1|field_battle_combat|field_battle_post|event|papal_bull_cranmer|debate_german|charles_transfer>.", file=sys.stderr)
        return 2

    session = load_session(path)
    panes = normalize_panes(session)
    human_power = normalize_role(session.get("humanPower"))
    base_url = str(session.get("url") or "http://127.0.0.1:18421").rstrip("/")

    prompt_note = sanitize_single_line(" ".join(args.message)) if args.message else ""
    announce = sanitize_single_line(args.announce or "")
    label = sanitize_single_line(args.label or "")
    if not label:
        if args.dest:
            label = f"{from_role} {trigger} -> {args.dest}"
        else:
            label = f"{from_role} {trigger}"

    # 1. Post silent [ACT] live narration to VASSAL Chatter (visible to Human, ignored by chat_watcher for AIs)
    if announce and not args.dry_run:
        chat_msg = announce if announce.upper().startswith(("[ACT]", "[INFO]", "[LOG]")) else f"[ACT] {announce}"
        try:
            bridge_post_json(base_url, "/api/chat", {"actor": from_role, "message": chat_msg})
        except Exception as e:
            print(f"WARN: Could not post [ACT] VASSAL chat announcement: {e}", file=sys.stderr)

    # 2. Compute publicly visible board targets (explicit --to + auto-computed Rule 13.2/13.3/13.4/16 targets)
    explicit_targets: List[str] = []
    for item in args.to or []:
        for tok in item.split(","):
            tok = tok.strip()
            if not tok:
                continue
            r = normalize_role(tok)
            if not r:
                print(f"ERROR: Unknown --to role '{tok}'.", file=sys.stderr)
                return 2
            if r != from_role and r != "GM" and r not in explicit_targets:
                explicit_targets.append(r)

    board_context_bits: List[str] = []
    if args.dest and not args.no_auto_targets:
        try:
            his = load_his_module()
            map_json = his.load_map_json()
            viewer = from_role if from_role in ALL_POWERS else "gm"
            code, live_map = bridge_get_json(base_url, f"/api/map?name=Map&viewer={viewer}")
            if code == 200 and live_map.get("ok"):
                sp_idx, sea_idx = his.build_space_lookup(map_json)
                sp_name, sea_name = his.resolve_space_name(args.dest, sp_idx, sea_idx)
                if sp_name and trigger in ("move", "assault", "field_battle_step1", "field_battle_combat"):
                    info = his.compute_move_reactors(live_map, map_json, from_role, sp_name, origin=args.origin)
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
                    pinfo = his.compute_piracy_info(live_map, map_json, sea_name, target_power=target_arg)
                    if trigger == "piracy":
                        # Only need target if target has choice/squadrons or explicit --to
                        for p in pinfo.get("nearbyNavalPowers") or []:
                            if p != from_role and p not in explicit_targets:
                                explicit_targets.append(p)
                        board_context_bits.append(f"Anti-piracy={pinfo['antiPiracyDice']}d6")
                    else:
                        for p in pinfo.get("nearbyNavalPowers") or []:
                            if p != from_role and p not in explicit_targets:
                                explicit_targets.append(p)
        except Exception as e:
            print(f"WARN: Auto-target map check failed ({e}); continuing with explicit targets.", file=sys.stderr)

    # Order explicit targets in Impulse Order
    explicit_targets = [p for p in ALL_POWERS if p in explicit_targets]

    # 3. Escalate immediately to GM if the Human power is directly involved on the board!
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

    # 4. Fog-of-war-safe server-side Response/Combat card gating via Bridge v1.1+
    combat_sides: List[str] = []
    for item in args.combat_sides or []:
        for tok in item.split(","):
            r = normalize_role(tok.strip())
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
    gate_used = "bridge-v1.1"
    if not args.board_only:
        status_code, gate_resp = bridge_post_json(base_url, "/api/reactions/eligible", gate_payload)
        if status_code == 200 and gate_resp.get("ok"):
            for s in gate_resp.get("eligibleSides") or []:
                r = normalize_role(str(s))
                if r and r in panes and r != from_role and r != "GM" and r not in explicit_targets and r not in secret_targets:
                    secret_targets.append(r)
        elif status_code == 404:
            # Graceful fallback when running against pre-1.1 VASSAL bridge (before reload)
            gate_used = "fallback-v1.0"
            ai_others = [p for p in ALL_POWERS if p in panes and p != from_role]
            if trigger == "event":
                fb = ["Protestant"] if (not args.mandatory and not args.non_papal_home and "Protestant" in ai_others) else []
            elif trigger == "papal_bull_cranmer":
                fb = [p for p in ("England", "Protestant") if p in ai_others]
            elif trigger == "debate_german":
                fb = ["Protestant"] if "Protestant" in ai_others else []
            elif trigger in ("field_battle_combat", "naval_combat", "field_battle_post"):
                fb = [p for p in combat_sides if p in ai_others]
            else:
                fb = ai_others
            secret_targets = [p for p in fb if p not in explicit_targets]
        else:
            print(f"WARN: Bridge /api/reactions/eligible returned HTTP {status_code}: {gate_resp.get('error')}", file=sys.stderr)

    all_targets = [p for p in ALL_POWERS if p in explicit_targets or p in secret_targets]
    # Filter to registered AI panes
    all_targets = [p for p in all_targets if p in panes]
    explicit_ai = [p for p in explicit_targets if p in panes]
    secret_ai = [p for p in secret_targets if p in panes]

    # 5. Instant Fast Path: 0 board targets & 0 eligible AI Response/Combat cards!
    if not all_targets:
        print(f"[ALL CLEAR] '{label}' ({trigger}): 0 board targets and 0 eligible AI responses — proceed immediately!")
        return 0

    # 6. Open direct peer-to-peer reaction barrier (`activeReact`) returning directly to `from_role`!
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

    timeout_sec = max(15.0, float(args.timeout))
    now = time.time()
    react_obj = {
        "owner": reply_owner,
        "label": label,
        "trigger": trigger,
        "explicitTargets": explicit_ai,
        "secretTargets": secret_ai,
        "order": all_targets,
        "pending": list(all_targets),
        "replies": {},
        "interruptOnAction": bool(args.interrupt_on_action),
        "interrupted": False,
        "createdAt": now,
        "expiresAt": now + timeout_sec,
    }
    if not args.dry_run:
        with session_lock(path):
            fresh = load_session(path)
            fresh["activeReact"] = react_obj
            save_session_atomic(path, fresh)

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
    note_fb = " [v1.0 fallback]" if gate_used != "bridge-v1.1" else ""
    print(
        f"[WAITING] Reaction window '{label}' opened (board targets: {board_str}; response gate active{note_fb}) — "
        f"{reply_owner} will wake once replies complete."
    )
    return 0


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
    with session_lock(path):
        session = load_session(path)
        panes = normalize_panes(session)
        human_power = normalize_role(session.get("humanPower"))
        base_url = str(session.get("url") or "http://127.0.0.1:18421").rstrip("/")
        consec_passes = int(session.get("consecutivePasses", 0))
        consec_passes = (consec_passes + 1) if args.passed else 0

        hand_counts: Dict[str, int] = {}
        code, state = bridge_get_json(base_url, f"/api/state?viewer={from_role}&maps=Map")
        if code == 200 and state.get("ok"):
            for p in ALL_POWERS:
                cnt = (state.get("hands") or {}).get(p, {}).get("count")
                if isinstance(cnt, int):
                    hand_counts[p] = cnt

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
            session["consecutivePasses"] = 0 if action_phase_ended else consec_passes
            save_session_atomic(path, session)

    skip_note = f" (auto-passed 0-card: {', '.join(skipped)})" if skipped else ""
    if skipped and not args.dry_run:
        bridge_post_json(
            base_url,
            "/api/chat",
            {"actor": "GM", "message": f"[ACT] Auto-passed 0-card power(s): {', '.join(skipped)}."},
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
    code, resp = bridge_post_json(base_url, "/api/chat", {"actor": from_role, "message": chat_line})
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
    items = drain_gm_queue(path)
    if not items:
        print("GM queue is empty.")
        return 0
    combined = " | ".join(items)
    errs = deliver_tmux(
        [("GM", panes["GM"], combined)],
        enter_delay_sec=args.enter_delay,
        dry_run=args.dry_run,
        session_path=path,
        guard_gm_input=False,
    )
    if errs:
        for e in errs:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Flushed {len(items)} queued GM message(s).")
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    path = resolve_session_path(args.config)
    session = load_session(path)
    panes = normalize_panes(session)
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

    recipient_roles, err = expand_recipients(
        args.to, panes, from_role=from_role, human_power=human_power, include_human_in_all=True
    )
    if err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 2

    enter_delay = args.enter_delay

    # 1. Transparent direct peer-to-peer reaction fan-in (`activeReact`):
    #    Allowed even while diplomacyOpen=false ONLY when `from_role` is replying to the active reaction owner!
    if from_role != "GM" and len(recipient_roles) == 1 and not args.bypass_poll and not args.dry_run:
        target_owner = recipient_roles[0]
        react_delivery: Optional[Tuple[str, str]] = None
        react_status_msg: Optional[str] = None
        handled_by_react = False
        with session_lock(path):
            fresh = load_session(path)
            react = get_live_react(fresh)
            if react is None and "activeReact" in fresh:
                fresh.pop("activeReact", None)
                save_session_atomic(path, fresh)
            elif react is not None and react.get("owner") == target_owner:
                pending = list(react.get("pending") or [])
                if from_role in pending:
                    handled_by_react = True
                    replies = dict(react.get("replies") or {})
                    replies[from_role] = message
                    pending.remove(from_role)
                    react["replies"] = replies
                    react["pending"] = pending
                    label = react.get("label") or "active reaction"
                    interrupt_on_action = bool(react.get("interruptOnAction", False))
                    is_pass = is_pass_reply(message)

                    if not pending:
                        fresh.pop("activeReact", None)
                        save_session_atomic(path, fresh)
                        if react.get("interrupted") and is_pass:
                            react_status_msg = f"Recorded final [PASS] for reaction '{label}'."
                        else:
                            react_delivery = (target_owner, format_react_summary(react, prefix="REACT COMPLETE"))
                    elif interrupt_on_action and not is_pass:
                        react["interrupted"] = True
                        fresh["activeReact"] = react
                        save_session_atomic(path, fresh)
                        react_delivery = (target_owner, format_react_summary(react, prefix="REACT INTERRUPT"))
                    else:
                        fresh["activeReact"] = react
                        save_session_atomic(path, fresh)
                        # Fog-of-war: never print the names of remaining pending secret targets!
                        react_status_msg = f"Recorded reaction reply for '{label}' ({len(pending)} remaining)."

        if handled_by_react:
            if react_delivery is not None:
                owner_role, payload = react_delivery
                owner_target = panes.get(owner_role)
                if not owner_target:
                    print(f"ERROR: No tmux pane registered for '{owner_role}' in {path}.", file=sys.stderr)
                    return 2
                errors = deliver_tmux(
                    [(owner_role, owner_target, payload)],
                    enter_delay_sec=enter_delay,
                    dry_run=False,
                    session_path=path,
                )
                if errors:
                    for e in errors:
                        print(f"ERROR: {e}", file=sys.stderr)
                    return 1
            elif react_status_msg:
                print(react_status_msg)
            return 0

    # Enforce secret diplomacy rule: Power <-> Power tmux messages only allowed when diplomacyOpen=true and not expired
    is_power_to_power = (from_role != "GM") and any(r != "GM" for r in recipient_roles)
    rem_sec = diplomacy_remaining_seconds(session) if diplomacy_open else None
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

    # 2. Transparent GM poll fan-in: if a Power AI is replying to GM while GM has an active poll awaiting it
    if from_role != "GM" and recipient_roles == ["GM"] and not args.bypass_poll and not args.dry_run:
        poll_delivery: Optional[str] = None
        poll_status_msg: Optional[str] = None
        handled_by_poll = False
        with session_lock(path):
            fresh = load_session(path)
            poll = get_live_poll(fresh)
            if poll is None and "activePoll" in fresh:
                # Auto-clean expired poll
                fresh.pop("activePoll", None)
                save_session_atomic(path, fresh)
            elif poll is not None:
                pending = list(poll.get("pending") or [])
                if from_role in pending:
                    handled_by_poll = True
                    replies = dict(poll.get("replies") or {})
                    replies[from_role] = message
                    pending.remove(from_role)
                    poll["replies"] = replies
                    poll["pending"] = pending
                    label = poll.get("label") or "active poll"
                    total = len(poll.get("order") or [])
                    got = len(replies)
                    interrupt_on_action = bool(poll.get("interruptOnAction", False))
                    is_pass = is_pass_reply(message)

                    if not pending:
                        fresh.pop("activePoll", None)
                        save_session_atomic(path, fresh)
                        if poll.get("interrupted") and is_pass:
                            poll_status_msg = f"Recorded final [PASS] for already-interrupted poll '{label}' ({got}/{total})."
                        else:
                            poll_delivery = format_poll_summary(poll, prefix="POLL COMPLETE")
                    elif interrupt_on_action and not is_pass:
                        poll["interrupted"] = True
                        fresh["activePoll"] = poll
                        save_session_atomic(path, fresh)
                        poll_delivery = format_poll_summary(poll, prefix="POLL INTERRUPT")
                    else:
                        fresh["activePoll"] = poll
                        save_session_atomic(path, fresh)
                        poll_status_msg = (
                            f"Recorded reply for poll '{label}' ({got}/{total} received; "
                            f"waiting on {', '.join(pending)})."
                        )

        if handled_by_poll:
            if poll_delivery is not None:
                gm_target = panes.get("GM")
                if not gm_target:
                    print(f"ERROR: No tmux pane registered for 'GM' in {path}.", file=sys.stderr)
                    return 2
                errors = deliver_tmux(
                    [("GM", gm_target, poll_delivery)],
                    enter_delay_sec=enter_delay,
                    dry_run=False,
                    session_path=path,
                )
                if errors:
                    for e in errors:
                        print(f"ERROR: {e}", file=sys.stderr)
                    return 1
            elif poll_status_msg:
                print(poll_status_msg)
            return 0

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

    # poll (fan-out + fan-in barrier for Response windows, simultaneous commits, memory/ready checks)
    p_poll = sub.add_parser(
        "poll",
        help="Fan out a GM prompt to multiple AIs and wake GM once when all reply (or manage: status|cancel|flush).",
    )
    p_poll.add_argument("--config", default=None, help="Path to session JSON (default: .his-session.json)")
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
    p_poll.add_argument("--enter-delay", type=float, default=None, help="Seconds before pressing Enter (default: 0.12)")
    p_poll.add_argument("--dry-run", action="store_true", help="Print what would be sent without modifying session or tmux")
    p_poll.add_argument("message", nargs="*", help="Prompt text, or one of: status, cancel, flush")
    p_poll.set_defaults(func=cmd_poll)

    # memory (end-of-turn turn-<N>.md prompt with built-in poll barrier)
    p_mem = sub.add_parser(
        "memory",
        help="Cue all AI powers to write an immutable end-of-turn turn-<N>.md memory and wake GM once all confirm.",
    )
    p_mem.add_argument("--config", default=None, help="Path to session JSON (default: .his-session.json)")
    p_mem.add_argument("--turn", type=int, required=True, help="Turn number just completed (>= 1)")
    p_mem.add_argument(
        "--memory-dir",
        default=None,
        help=f"Per-power memory/strategy directory (default: manifest memoryDir or {DEFAULT_MEMORY_DIR})",
    )
    p_mem.add_argument("--summary", default="", help="Optional 1-line turn summary appended to the cue")
    p_mem.add_argument("--powers", action="append", default=[], help="Subset of powers (default: all AI powers)")
    p_mem.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Poll timeout seconds (default: 600)")
    p_mem.add_argument("--enter-delay", type=float, default=None, help="Seconds before pressing Enter")
    p_mem.add_argument("--dry-run", action="store_true", help="Print what would be sent without calling tmux")
    p_mem.set_defaults(func=cmd_memory)

    # strategy (start-of-turn grand strategy.md update prompt with built-in poll barrier)
    p_strat = sub.add_parser(
        "strategy",
        help="Cue all AI powers at turn start (after Card Draw) to carefully update strategy.md and wake GM once all confirm.",
    )
    p_strat.add_argument("--config", default=None, help="Path to session JSON (default: .his-session.json)")
    p_strat.add_argument("--turn", type=int, required=True, help="Upcoming turn number (>= 1)")
    p_strat.add_argument(
        "--memory-dir",
        default=None,
        help=f"Per-power memory/strategy directory (default: manifest memoryDir or {DEFAULT_MEMORY_DIR})",
    )
    p_strat.add_argument("--summary", default="", help="Optional 1-line turn-start context appended to the cue")
    p_strat.add_argument("--powers", action="append", default=[], help="Subset of powers (default: all AI powers)")
    p_strat.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SEC, help="Poll timeout seconds (default: 600)")
    p_strat.add_argument("--enter-delay", type=float, default=None, help="Seconds before pressing Enter")
    p_strat.add_argument("--dry-run", action="store_true", help="Print what would be sent without calling tmux")
    p_strat.set_defaults(func=cmd_strategy)

    # reset (end-of-turn per-harness context wipe, agy relaunch, re-tag, and re-brief)
    p_reset = sub.add_parser(
        "reset",
        help="Wipe/relaunch Power AI panes per harness (/clear, /new, agy /exit+relaunch), re-tag, and re-brief.",
    )
    p_reset.add_argument("--config", default=None, help="Path to session JSON (default: .his-session.json)")
    p_reset.add_argument("--turn", type=int, default=None, help="Upcoming turn number for the fresh context brief")
    p_reset.add_argument(
        "--memory-dir",
        default=None,
        help=f"Directory containing <Power>/strategy.md and <Power>/turn-*.md (default: manifest memoryDir or {DEFAULT_MEMORY_DIR})",
    )
    p_reset.add_argument("--powers", action="append", default=[], help="Subset of powers to reset (default: all AI powers)")
    p_reset.add_argument("--agy-cmd", default="agy", help="Command used to relaunch agy panes (default: agy)")
    p_reset.add_argument("--wait", type=float, default=5.0, help="Seconds to wait after reset before sending re-briefs (default: 5)")
    p_reset.add_argument("--boot-wait", type=float, default=12.0, help="Max seconds to wait for relaunched agy panes to boot")
    p_reset.add_argument("--note", default="", help="Optional extra sentence appended to the fresh brief")
    p_reset.add_argument("--no-brief", action="store_true", help="Only reset & re-tag panes without sending re-briefs")
    p_reset.add_argument("--poll-ready", action="store_true", help="Open a poll to collect [READY] replies into one GM wakeup")
    p_reset.add_argument("--enter-delay", type=float, default=None, help="Seconds before pressing Enter")
    p_reset.add_argument("--dry-run", action="store_true", help="Print the reset plan without touching tmux")
    p_reset.set_defaults(func=cmd_reset)

    # react (direct AI-to-AI baton reactions with fog-of-war-safe server-side card gating)
    p_react = sub.add_parser(
        "react",
        help="Direct AI-to-AI reaction window with auto-interceptors & zero-leak Response/Combat card gating (or status|cancel|flush).",
    )
    p_react.add_argument("--config", default=None, help="Path to session JSON (default: .his-session.json)")
    p_react.add_argument("--from", dest="sender", default=None, help="Active power initiating the action (e.g. Hapsburgs)")
    p_react.add_argument(
        "--trigger",
        default=None,
        help="Trigger type: move, assault, assault_post, piracy, naval_move, naval_combat, naval_combat_post, "
             "naval_intercept, field_battle_step1, field_battle_combat, field_battle_post, event, "
             "papal_bull_cranmer, debate_german, charles_transfer",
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
    p_react.add_argument("--enter-delay", type=float, default=None, help="Override per-harness Enter delay")
    p_react.add_argument("--dry-run", action="store_true", help="Preview without posting chat or messaging panes")
    p_react.add_argument("message", nargs="*", help="Extra prompt note, or one of: status, cancel, flush")
    p_react.set_defaults(func=cmd_react)

    # next (auto-skip 0-card powers in Impulse Order baton handoff)
    p_next = sub.add_parser(
        "next",
        help="Pass the Action Phase baton to the next power in Impulse Order, auto-skipping 0-card AIs.",
    )
    p_next.add_argument("--config", default=None, help="Path to session JSON (default: .his-session.json)")
    p_next.add_argument("--from", dest="sender", required=True, help="Power finishing its impulse")
    p_next.add_argument("--passed", action="store_true", help="Mark this impulse as a Pass (tracks 6 consecutive passes)")
    p_next.add_argument("--no-skip-empty", action="store_true", help="Do not auto-skip 0-card AI powers")
    p_next.add_argument("--enter-delay", type=float, default=None, help="Override per-harness Enter delay")
    p_next.add_argument("--dry-run", action="store_true", help="Preview next target without posting chat or messaging GM")
    p_next.add_argument("summary", nargs="*", help="1-line summary of the impulse just completed")
    p_next.set_defaults(func=cmd_next)

    # flush-gm (drain deferred GM inbox queue)
    p_fgm = sub.add_parser("flush-gm", help="Deliver any GM messages deferred while the human was typing.")
    p_fgm.add_argument("--config", default=None, help="Path to session JSON (default: .his-session.json)")
    p_fgm.add_argument("--enter-delay", type=float, default=None, help="Override Enter delay")
    p_fgm.add_argument("--dry-run", action="store_true", help="Preview queued GM messages without sending")
    p_fgm.set_defaults(func=cmd_flush_gm)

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
    p_send.add_argument("--enter-delay", type=float, default=None, help="Override per-harness Enter delay")
    p_send.add_argument(
        "--bypass-poll",
        action="store_true",
        help="Deliver straight to target even if an active poll/react is waiting on the sender.",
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
