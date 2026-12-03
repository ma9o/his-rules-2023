"""Tmux invocation, locking, pane inspection, TUI delivery, and deferred pane queues."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]
import json
import os
import re
import subprocess
import tempfile
import time
from typing import Callable, Dict, Iterator, List, Optional, Set, Tuple

from .runtime import (
    DEFAULT_GM_QUEUE_NAME,
    DEFAULT_PANE_QUEUES_DIR,
    MAJOR_POWERS,
    atomic_write_json,
    file_lock,
    normalize_role,
    repo_root,
    runtime_path_for,
    sanitize_single_line,
)


SHELL_COMMANDS: Set[str] = {"zsh", "bash", "sh", "fish", "dash", "ksh", "tcsh", "csh"}
HARNESS_ENTER_DELAYS: Dict[str, float] = {
    "codex": 0.80,
    "claude": 0.20,
    "agy": 0.15,
}
PROMPT_PLACEHOLDER_PREFIXES: Tuple[str, ...] = (
    "try ",
    "ask ",
    "type ",
    "send ",
    "message ",
    "enter ",
    "what ",
    "improve ",
    "explain ",
    "write ",
    "find ",
    "run ",
)
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+")

PROMPT_FOOTER_MARKERS: Tuple[str, ...] = (
    "← for agents",
    "? for shortcuts",
    "weekly limit:",
    "context left",
    "bypass permissions",
    "shift+tab",
    "ctrl+",
    "esc to ",
    "warning ·",
    "warnings ·",
    "gpt-",
    "claude ",
    "gemini ",
)

BUSY_PANE_MARKERS: Tuple[str, ...] = (
    "esc to interrupt",
    "esc to cancel",
    "working…",
    "working...",
    "thinking…",
    "thinking...",
    "running…",
    "running...",
    "thought for ",
)
BRAILLE_SPINNER_RE = re.compile(r"[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]")


def run_tmux(*args: str, input_text: Optional[str] = None) -> subprocess.CompletedProcess:
    """Execute a tmux subcommand with captured text output."""
    return subprocess.run(
        ["tmux", *args],
        input=input_text,
        capture_output=True,
        text=True,
    )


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
    with ExitStack() as stack:
        for lp in unique_paths:
            f = stack.enter_context(open(lp, "a+", encoding="utf-8"))
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            stack.callback(fcntl.flock, f.fileno(), fcntl.LOCK_UN)
        yield


def verify_tmux_pane(role: str, target: str) -> Optional[str]:
    proc = run_tmux("display-message", "-p", "-t", target, "#{session_name}:#{window_index}.#{pane_index}")
    if proc.returncode != 0:
        return f"{role} ('{target}'): {proc.stderr.strip()}"
    return None


def get_pane_command(target: str) -> str:
    proc = run_tmux("display-message", "-p", "-t", target, "#{pane_current_command}")
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def get_pane_option(target: str, option: str) -> str:
    proc = run_tmux("show-options", "-p", "-v", "-t", target, option)
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def get_pane_id(target: str) -> str:
    """Return tmux's immutable pane ID (e.g. '%12') for `target`, or '' on failure."""
    proc = run_tmux("display-message", "-p", "-t", target, "#{pane_id}")
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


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
    return infer_harness_name(get_pane_command(target))


def is_tui_ready(target: str, harness: str) -> bool:
    """
    Return True once `target` is running `harness` (not a shell) AND its interactive
    TUI prompt + footer have finished rendering in the pane.
    """
    raw_cmd = get_pane_command(target)
    if not raw_cmd or raw_cmd.lower() in SHELL_COMMANDS:
        return False
    detected = infer_harness_name(raw_cmd)
    if detected and detected != harness:
        return False
    proc = run_tmux("capture-pane", "-p", "-t", target)
    if proc.returncode != 0:
        return False
    lines = [ln.rstrip() for ln in proc.stdout.splitlines()]
    text_low = proc.stdout.lower()
    if harness == "codex":
        has_prompt = any(re.match(r"^\s*›(\s|$)", ln) for ln in lines)
        has_chrome = any(
            tok in text_low
            for tok in ("context left", "100% left", "? for shortcuts", "openai codex", "gpt-", "weekly limit")
        )
        return has_prompt and has_chrome
    if harness == "agy":
        has_prompt = any(re.match(r"^\s*>(\s|$)", ln) for ln in lines)
        has_chrome = any(tok in text_low for tok in ("? for shortcuts", "accept-edits", "gemini"))
        return has_prompt and has_chrome
    if harness == "claude":
        has_prompt = any(re.match(r"^\s*❯(\s|$)", ln) for ln in lines)
        has_chrome = any(tok in text_low for tok in ("bypass permissions", "? for shortcuts", "shift+tab", "claude"))
        return has_prompt and has_chrome
    return True


def resolve_enter_delay(
    target: str,
    explicit_delay: Optional[float],
    harness_hint: Optional[str] = None,
) -> Tuple[float, Optional[str]]:
    harness = harness_hint or detect_pane_harness(target)
    if explicit_delay is not None:
        return max(0.0, float(explicit_delay)), harness
    if harness and harness in HARNESS_ENTER_DELAYS:
        return HARNESS_ENTER_DELAYS[harness], harness
    return 0.15, harness


def _is_prompt_footer_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    low = s.lower()
    if any(tok in low for tok in PROMPT_FOOTER_MARKERS):
        return True
    if re.match(r"^[─━═\-]{6,}$", s):
        return True
    return False


def extract_pane_prompt_draft(target: str) -> Optional[str]:
    """
    Inspect the bottom lines of an interactive CLI pane (agy / claude / codex) to detect
    unsent text currently typed at the prompt (including multi-line wrapped prompts).
    Returns the combined draft text if non-empty, else None.
    """
    proc = run_tmux("capture-pane", "-p", "-t", target)
    if proc.returncode != 0:
        return None
    raw_lines = [ln.rstrip() for ln in proc.stdout.splitlines()]
    while raw_lines and not raw_lines[-1].strip():
        raw_lines.pop()
    tail = raw_lines[-24:]
    prompt_idx = -1
    first_rest = ""
    for i in range(len(tail) - 1, -1, -1):
        m = re.match(r"^\s*[>❯›]\s?(.*)$", tail[i])
        if m:
            prompt_idx = i
            first_rest = m.group(1).strip()
            break
    if prompt_idx == -1:
        return None
    parts: List[str] = [first_rest] if first_rest else []
    for ln in tail[prompt_idx + 1 :]:
        if not ln.strip():
            break
        if _is_prompt_footer_line(ln):
            break
        parts.append(ln.strip())
    draft = " ".join(p for p in parts if p).strip()
    if not draft:
        return None
    low = draft.lower()
    if any(low.startswith(pref) for pref in PROMPT_PLACEHOLDER_PREFIXES):
        return None
    return draft


def is_pane_idle(target: str) -> bool:
    """
    Best-effort check whether an interactive CLI pane (claude / codex / agy) is idle
    waiting for input rather than mid-turn generating/executing tools.
    """
    proc = run_tmux("capture-pane", "-p", "-t", target)
    if proc.returncode != 0:
        return False
    raw_lines = [ln.rstrip() for ln in proc.stdout.splitlines()]
    while raw_lines and not raw_lines[-1].strip():
        raw_lines.pop()
    tail = raw_lines[-18:]
    joined_low = "\n".join(tail).lower()
    if any(tok in joined_low for tok in BUSY_PANE_MARKERS):
        return False
    if any(BRAILLE_SPINNER_RE.search(ln) for ln in tail):
        return False
    return any(re.match(r"^\s*[>❯›](\s|$)", ln) for ln in tail)


# ==================== Deferred Pane Queues & Tmux Delivery ====================

def gm_queue_path_for(session_path: Optional[str]) -> str:
    base = os.path.dirname(os.path.abspath(session_path)) if session_path else repo_root()
    return os.path.join(base, DEFAULT_GM_QUEUE_NAME)


def pane_queue_path_for(session_path: Optional[str], role: str) -> str:
    """Return the deferred-message queue path for `role` (GM uses `.his-gm-queue.json`)."""
    canon = normalize_role(role) or role
    if canon == "GM":
        return gm_queue_path_for(session_path)
    base = os.path.dirname(os.path.abspath(session_path)) if session_path else repo_root()
    safe = re.sub(r"[^a-z0-9_-]+", "_", canon.lower())
    return os.path.join(base, DEFAULT_PANE_QUEUES_DIR, f"{safe}.json")


def pane_queue_has_items(qpath: str) -> bool:
    return os.path.isfile(qpath) and os.path.getsize(qpath) > 2


def _read_queue_items(qpath: str) -> List[dict]:
    if not os.path.isfile(qpath):
        return []
    try:
        with open(qpath, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def peek_pane_queue(qpath: str) -> List[str]:
    if not os.path.isfile(qpath):
        return []
    with file_lock(f"{qpath}.lock"):
        items = _read_queue_items(qpath)
        return [str(x.get("payload", "")).strip() for x in items if isinstance(x, dict) and x.get("payload")]


def enqueue_pane_message(qpath: str, payload: str) -> int:
    parent = os.path.dirname(os.path.abspath(qpath))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with file_lock(f"{qpath}.lock"):
        items = _read_queue_items(qpath)
        items.append({"ts": time.time(), "payload": payload})
        atomic_write_json(qpath, items, prefix=".his-gm-q.")
        return len(items)


def drain_pane_queue(qpath: str) -> List[str]:
    if not os.path.isfile(qpath):
        return []
    with file_lock(f"{qpath}.lock"):
        if not os.path.isfile(qpath):
            return []
        items = _read_queue_items(qpath)
        try:
            os.unlink(qpath)
        except OSError:
            pass
        return [str(x.get("payload", "")).strip() for x in items if isinstance(x, dict) and x.get("payload")]


def any_pane_queue_has_items(session_path: Optional[str], roles: Optional[List[str]] = None) -> bool:
    if pane_queue_has_items(gm_queue_path_for(session_path)):
        return True
    check_roles = roles if roles is not None else list(MAJOR_POWERS)
    for role in check_roles:
        if role == "GM":
            continue
        if pane_queue_has_items(pane_queue_path_for(session_path, role)):
            return True
    return False


# Backwards-compatible aliases
gm_queue_has_items = pane_queue_has_items
peek_gm_queue = peek_pane_queue
enqueue_gm_message = enqueue_pane_message
drain_gm_queue = drain_pane_queue


def _send_text_to_tmux(target: str, clean: str, harness: Optional[str]) -> Optional[str]:
    """
    Deliver single-line literal text to a tmux pane.
    For Codex (or long TUI payloads >120 chars, excluding short slash commands and raw shells),
    use tmux bracketed paste (`load-buffer` + `paste-buffer -p -d`) so TUI input buffers never
    drop or truncate rapid keystrokes.
    """
    use_paste = (
        (not clean.startswith("/"))
        and (harness == "codex" or (harness is not None and len(clean) > 120))
    )
    if use_paste:
        buf_name = f"his_msg_{os.getpid()}_{int(time.time() * 1000) % 1000000}"
        load_proc = run_tmux("load-buffer", "-b", buf_name, "-", input_text=clean)
        if load_proc.returncode != 0:
            return load_proc.stderr.strip() or "load-buffer failed"
        paste_proc = run_tmux("paste-buffer", "-p", "-d", "-b", buf_name, "-t", target)
        if paste_proc.returncode != 0:
            run_tmux("delete-buffer", "-b", buf_name)
            return paste_proc.stderr.strip() or "paste-buffer failed"
        return None

    proc = run_tmux("send-keys", "-t", target, "-l", "--", clean)
    if proc.returncode != 0:
        return proc.stderr.strip() or "send-keys failed"
    return None


def _send_locked_deliveries(
    deliveries: List[Tuple[str, str, str]],
    enter_delay_sec: Optional[float],
    quiet: Set[str],
    log_fn: Optional[Callable[[str], None]],
) -> List[str]:
    """Send literal text + Enter to targets while `tmux_targets_lock` is already held."""
    errors: List[str] = []
    sent: List[Tuple[str, str, str, float, Optional[str]]] = []
    for label, target, clean in deliveries:
        delay, harness = resolve_enter_delay(target, enter_delay_sec)
        err = _send_text_to_tmux(target, clean, harness)
        if err:
            errors.append(f"Failed sending text to {label} ({target}): {err}")
        else:
            sent.append((label, target, clean, delay, harness))

    if sent:
        max_delay = max(d for _, _, _, d, _ in sent)
        if max_delay > 0:
            time.sleep(max_delay)

    codex_sent: List[Tuple[str, str, str]] = []
    for label, target, clean, _delay, harness in sent:
        proc = run_tmux("send-keys", "-t", target, "Enter")
        if proc.returncode != 0:
            errors.append(f"Failed sending Enter to {label} ({target}): {proc.stderr.strip()}")
        else:
            if log_fn and label not in quiet:
                log_fn(f"Sent -> {label} ({target}): {clean}")
            if harness == "codex":
                codex_sent.append((label, target, clean))

    if codex_sent:
        for _attempt in range(3):
            time.sleep(0.60)
            still_pending: List[Tuple[str, str, str]] = []
            for label, target, clean in codex_sent:
                draft = extract_pane_prompt_draft(target)
                if not draft:
                    continue
                dlow = draft.lower()
                probe = clean[:24].lower()
                tail_probe = clean[-24:].lower()
                if probe in dlow or tail_probe in dlow or "[pasted content" in dlow:
                    run_tmux("send-keys", "-t", target, "Enter")
                    still_pending.append((label, target, clean))
            codex_sent = still_pending
            if not codex_sent:
                break

    if sent:
        time.sleep(0.05)

    return errors


def _is_diplomacy_open_fast(session_path: Optional[str]) -> bool:
    if not session_path:
        return False
    rt_path = runtime_path_for(session_path)
    if not os.path.isfile(rt_path):
        return False
    try:
        with open(rt_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return bool(isinstance(data, dict) and data.get("diplomacyOpen"))
    except Exception:
        return False


def deliver_tmux(
    deliveries: List[Tuple[str, str, str]],
    enter_delay_sec: Optional[float] = None,
    dry_run: bool = False,
    session_path: Optional[str] = None,
    gm_queue_path: Optional[str] = None,
    guard_gm_input: bool = True,
    guard_ai_input: Optional[bool] = None,
    quiet_roles: Optional[Set[str]] = None,
    log_fn: Optional[Callable[[str], None]] = print,
) -> List[str]:
    """
    deliveries: list of (label, tmux_target, payload).
    - Holds per-target file locks across prompt-draft inspection + literal text + Enter so
      concurrent senders never race human-typing detection or interleave keys.
    - Uses per-harness Enter settle delays automatically (codex=0.8s, claude=0.2s, agy=0.15s) and
      verifies/retries Enter on Codex panes if text remains unsubmitted in the prompt box.
    - Protects the GM pane against clobbering mid-sentence human typing by deferring to `.his-gm-queue.json`.
    - Also protects AI panes against clobbering mid-sentence human typing during Diplomacy
      (`guard_ai_input=True`, or auto-enabled whenever `diplomacyOpen=true` in `.his-runtime.json`),
      deferring to `.his-pane-queues/<role>.json`.
    - Suppresses stdout/log echo for any label in `quiet_roles` (fog-of-war masking).
    """
    quiet = quiet_roles or set()
    prepared: List[Tuple[str, str, str]] = []
    for label, target, payload in deliveries:
        clean = sanitize_single_line(payload)
        if clean:
            prepared.append((label, target, clean))

    if not prepared:
        return ["Refusing to send empty message."]

    if dry_run:
        if log_fn:
            for label, target, clean in prepared:
                if label not in quiet:
                    log_fn(f"[DRY-RUN] -> {label} ({target}): {clean}")
        return []

    qpath = gm_queue_path or gm_queue_path_for(session_path)
    effective_guard_ai = _is_diplomacy_open_fast(session_path) if guard_ai_input is None else bool(guard_ai_input)

    with tmux_targets_lock([target for _, target, _ in prepared]):
        immediate: List[Tuple[str, str, str]] = []
        for label, target, clean in prepared:
            is_gm = (label == "GM") or label.endswith("via GM")
            if is_gm and guard_gm_input:
                draft = extract_pane_prompt_draft(target)
                if draft:
                    qlen = enqueue_pane_message(qpath, clean)
                    if log_fn and label not in quiet:
                        log_fn(
                            f"Queued -> {label} ({target}) "
                            f"[human typing detected; queue={qlen}, will auto-deliver on idle]"
                        )
                    continue
            elif (not is_gm) and effective_guard_ai:
                draft = extract_pane_prompt_draft(target)
                if draft:
                    ai_qpath = pane_queue_path_for(session_path, label)
                    qlen = enqueue_pane_message(ai_qpath, clean)
                    if log_fn and label not in quiet:
                        log_fn(
                            f"Queued -> {label} ({target}) "
                            f"[pane prompt busy during Diplomacy; queue={qlen}, will auto-deliver on idle]"
                        )
                    continue
            immediate.append((label, target, clean))

        if not immediate:
            return []

        return _send_locked_deliveries(immediate, enter_delay_sec, quiet, log_fn)


def flush_pane_queue(
    role: str,
    target: str,
    qpath: str,
    enter_delay_sec: Optional[float] = None,
    dry_run: bool = False,
    quiet: bool = False,
    log_fn: Optional[Callable[[str], None]] = print,
) -> Tuple[int, List[str]]:
    """
    Safely flush deferred messages for `role` (`target`) under `tmux_targets_lock([target])`
    across `extract_pane_prompt_draft` + `drain_pane_queue` + `send-keys`.
    Returns (count_flushed, errors).
    """
    if not target or not pane_queue_has_items(qpath):
        return 0, []

    if dry_run:
        items = peek_pane_queue(qpath)
        if not items:
            return 0, []
        combined = sanitize_single_line(" | ".join(items))
        if combined and log_fn and not quiet:
            log_fn(f"[DRY-RUN] -> {role} ({target}): {combined}")
        return len(items), []

    with tmux_targets_lock([target]):
        if not pane_queue_has_items(qpath):
            return 0, []
        if extract_pane_prompt_draft(target):
            return 0, []
        queued = drain_pane_queue(qpath)
        if not queued:
            return 0, []
        combined = sanitize_single_line(" | ".join(queued))
        if not combined:
            return 0, []
        quiet_set = {role} if quiet else set()
        errors = _send_locked_deliveries([(role, target, combined)], enter_delay_sec, quiet_set, log_fn)
        return len(queued), errors


def flush_all_pane_queues(
    panes: Dict[str, str],
    session_path: Optional[str],
    enter_delay_sec: Optional[float] = None,
    dry_run: bool = False,
    log_fn: Optional[Callable[[str], None]] = print,
) -> Tuple[int, List[str]]:
    """Drain GM and all AI deferred typing-guard queues whose prompts are now clear."""
    total = 0
    errors: List[str] = []
    for role, target in panes.items():
        if not target:
            continue
        qpath = pane_queue_path_for(session_path, role)
        if not pane_queue_has_items(qpath):
            continue
        flushed, errs = flush_pane_queue(
            role,
            target,
            qpath,
            enter_delay_sec=enter_delay_sec,
            dry_run=dry_run,
            log_fn=log_fn,
        )
        total += flushed
        errors.extend(errs)
    return total, errors
