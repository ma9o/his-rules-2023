#!/usr/bin/env python3
"""
Shared configuration, HTTP client, file locking, and tmux delivery helpers
for Here I Stand multi-agent scripts (`msg.py`, `chat_watcher.py`, `board.py`, `his.py`).
"""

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
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple


DEFAULT_URL = "http://127.0.0.1:18421"
DEFAULT_SESSION_NAME = ".his-session.json"
DEFAULT_RUNTIME_NAME = ".his-runtime.json"
DEFAULT_GM_QUEUE_NAME = ".his-gm-queue.json"
DEFAULT_CURSOR_NAME = ".his-log-cursor"
DEFAULT_MEMORY_DIR = ".his-memories"

MAJOR_POWERS: Tuple[str, ...] = (
    "Ottoman",
    "Hapsburgs",
    "England",
    "France",
    "Papacy",
    "Protestant",
)
ALL_POWERS: Tuple[str, ...] = MAJOR_POWERS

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

CANONICAL_POWERS: Dict[str, str] = {
    **CANONICAL_ROLES,
    "independent": "Independent",
    "scotland": "Scotland",
    "scottish": "Scotland",
    "venice": "Venice",
    "venetian": "Venice",
    "genoa": "Genoa",
    "genoese": "Genoa",
    "hungary": "Hungary",
    "hungarian": "Hungary",
}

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

CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+")


def repo_root() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def norm_key(text: Optional[str]) -> str:
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", str(text))
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", stripped).strip().lower()


def normalize_role(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    key = re.sub(r"[^a-z0-9-]+", "", norm_key(name))
    return CANONICAL_ROLES.get(key)


def normalize_power(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    key = re.sub(r"[^a-z0-9-]+", "", norm_key(name))
    return CANONICAL_POWERS.get(key)


def split_csv_args(values: Optional[List[str]]) -> List[str]:
    out: List[str] = []
    for item in values or []:
        if item is None:
            continue
        for part in str(item).split(","):
            part = part.strip()
            if part:
                out.append(part)
    return out


def sanitize_single_line(text: str) -> str:
    collapsed = str(text).replace("\r", " ").replace("\n", " ")
    cleaned = CONTROL_CHAR_RE.sub("", collapsed)
    return re.sub(r"\s+", " ", cleaned).strip()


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


def normalize_panes(session: dict) -> Dict[str, str]:
    panes_raw = session.get("panes") or {}
    if not isinstance(panes_raw, dict):
        return {}
    panes: Dict[str, str] = {}
    for k, v in panes_raw.items():
        r = normalize_role(str(k))
        if r and v:
            t = str(v).strip()
            if t:
                panes[r] = t
    return panes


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


def atomic_write_json(path: str, data: Any, prefix: str = ".his-tmp.") -> None:
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp_path, abs_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def resolve_session_path(explicit: Optional[str] = None, for_write: bool = False) -> str:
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


def load_session_optional(explicit: Optional[str] = None) -> Tuple[dict, Optional[str]]:
    if explicit:
        path = os.path.abspath(explicit)
        if not os.path.isfile(path):
            return {}, None
    else:
        cwd_path = os.path.join(os.getcwd(), DEFAULT_SESSION_NAME)
        root_path = os.path.join(repo_root(), DEFAULT_SESSION_NAME)
        if os.path.isfile(cwd_path):
            path = cwd_path
        elif os.path.isfile(root_path):
            path = root_path
        else:
            return {}, None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return (data if isinstance(data, dict) else {}), path
    except Exception:
        return {}, path


def runtime_path_for(session_path: Optional[str]) -> str:
    base = os.path.dirname(os.path.abspath(session_path)) if session_path else repo_root()
    return os.path.join(base, DEFAULT_RUNTIME_NAME)


def gm_queue_path_for(session_path: Optional[str]) -> str:
    base = os.path.dirname(os.path.abspath(session_path)) if session_path else repo_root()
    return os.path.join(base, DEFAULT_GM_QUEUE_NAME)


class BridgeHttpError(RuntimeError):
    def __init__(self, status: int, body: Any, message: Optional[str] = None) -> None:
        self.status = status
        self.body = body
        if message is None:
            detail = body.get("error") if isinstance(body, dict) else body
            message = f"HTTP {status}: {detail}"
        super().__init__(message)


class BridgeConnectionError(RuntimeError):
    pass


def _parse_json_body(raw: str) -> dict:
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
        return {"ok": True, "data": parsed}
    except Exception:
        return {"ok": False, "error": raw}


def http_request_status(
    method: str,
    base_url: str,
    path: str,
    payload: Optional[dict] = None,
    params: Optional[Dict[str, Any]] = None,
    timeout: float = 20.0,
) -> Tuple[int, dict]:
    url = base_url.rstrip("/") + path
    if params:
        clean_params = {k: v for k, v in params.items() if v is not None and v != ""}
        if clean_params:
            sep = "&" if "?" in url else "?"
            url += sep + urllib.parse.urlencode(clean_params)

    data: Optional[bytes] = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, _parse_json_body(raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        return e.code, _parse_json_body(raw)
    except urllib.error.URLError as e:
        raise BridgeConnectionError(f"Cannot reach VASSAL bridge at {base_url}: {e.reason}") from None


def http_get_json(
    base_url: str,
    path: str,
    params: Optional[Dict[str, Any]] = None,
    timeout: float = 20.0,
) -> dict:
    status, body = http_request_status("GET", base_url, path, params=params, timeout=timeout)
    if status < 200 or status >= 300:
        msg = body.get("error") if isinstance(body, dict) and body.get("error") else str(body)
        raise BridgeHttpError(status, body, f"HTTP {status} on GET {path}: {msg}")
    return body


def http_post_json(
    base_url: str,
    path: str,
    payload: dict,
    timeout: float = 25.0,
) -> dict:
    status, body = http_request_status("POST", base_url, path, payload=payload, timeout=timeout)
    if status < 200 or status >= 300:
        msg = body.get("error") if isinstance(body, dict) and body.get("error") else str(body)
        raise BridgeHttpError(status, body, f"HTTP {status} on POST {path}: {msg}")
    return body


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
    proc = subprocess.run(
        ["tmux", "display-message", "-p", "-t", target, "#{session_name}:#{window_index}.#{pane_index}"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return f"{role} ('{target}'): {proc.stderr.strip()}"
    return None


def get_pane_command(target: str) -> str:
    proc = subprocess.run(
        ["tmux", "display-message", "-p", "-t", target, "#{pane_current_command}"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def get_pane_option(target: str, option: str) -> str:
    proc = subprocess.run(
        ["tmux", "show-options", "-p", "-v", "-t", target, option],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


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
    proc = subprocess.run(
        ["tmux", "capture-pane", "-p", "-t", target],
        capture_output=True,
        text=True,
    )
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
    proc = subprocess.run(
        ["tmux", "capture-pane", "-p", "-t", target],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    raw_lines = [ln.rstrip() for ln in proc.stdout.splitlines()]
    # Strip trailing empty lines and examine the bottom slice of the pane.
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
            # Blank line separates wrapped prompt input from status footer in Codex/Claude/agy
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


def gm_queue_has_items(qpath: str) -> bool:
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


def peek_gm_queue(qpath: str) -> List[str]:
    if not os.path.isfile(qpath):
        return []
    with file_lock(f"{qpath}.lock"):
        items = _read_queue_items(qpath)
        return [str(x.get("payload", "")).strip() for x in items if isinstance(x, dict) and x.get("payload")]


def enqueue_gm_message(qpath: str, payload: str) -> int:
    with file_lock(f"{qpath}.lock"):
        items = _read_queue_items(qpath)
        items.append({"ts": time.time(), "payload": payload})
        atomic_write_json(qpath, items, prefix=".his-gm-q.")
        return len(items)


def drain_gm_queue(qpath: str) -> List[str]:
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
        load_proc = subprocess.run(
            ["tmux", "load-buffer", "-b", buf_name, "-"],
            input=clean,
            capture_output=True,
            text=True,
        )
        if load_proc.returncode != 0:
            return load_proc.stderr.strip() or "load-buffer failed"
        paste_proc = subprocess.run(
            ["tmux", "paste-buffer", "-p", "-d", "-b", buf_name, "-t", target],
            capture_output=True,
            text=True,
        )
        if paste_proc.returncode != 0:
            subprocess.run(["tmux", "delete-buffer", "-b", buf_name], capture_output=True, text=True)
            return paste_proc.stderr.strip() or "paste-buffer failed"
        return None

    proc = subprocess.run(
        ["tmux", "send-keys", "-t", target, "-l", "--", clean],
        capture_output=True,
        text=True,
    )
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
        proc = subprocess.run(
            ["tmux", "send-keys", "-t", target, "Enter"],
            capture_output=True,
            text=True,
        )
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
                    subprocess.run(["tmux", "send-keys", "-t", target, "Enter"], capture_output=True, text=True)
                    still_pending.append((label, target, clean))
            codex_sent = still_pending
            if not codex_sent:
                break

    if sent:
        time.sleep(0.05)

    return errors


def deliver_tmux(
    deliveries: List[Tuple[str, str, str]],
    enter_delay_sec: Optional[float] = None,
    dry_run: bool = False,
    session_path: Optional[str] = None,
    gm_queue_path: Optional[str] = None,
    guard_gm_input: bool = True,
    quiet_roles: Optional[Set[str]] = None,
    log_fn: Optional[Callable[[str], None]] = print,
) -> List[str]:
    """
    deliveries: list of (label, tmux_target, payload).
    - Holds per-target file locks across GM prompt-draft inspection + literal text + Enter so
      concurrent senders never race human-typing detection or interleave keys.
    - Uses per-harness Enter settle delays automatically (codex=0.6s, claude=0.2s, agy=0.15s) and
      verifies/retries Enter once on Codex panes if text remains unsubmitted in the prompt box.
    - Protects the GM pane against clobbering mid-sentence human typing by deferring to `.his-gm-queue.json`.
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
    with tmux_targets_lock([target for _, target, _ in prepared]):
        immediate: List[Tuple[str, str, str]] = []
        for label, target, clean in prepared:
            is_gm = (label == "GM") or label.endswith("via GM")
            if is_gm and guard_gm_input:
                draft = extract_pane_prompt_draft(target)
                if draft:
                    qlen = enqueue_gm_message(qpath, clean)
                    if log_fn and label not in quiet:
                        log_fn(
                            f"Queued -> {label} ({target}) "
                            f"[human typing detected; queue={qlen}, will auto-deliver on idle]"
                        )
                    continue
            immediate.append((label, target, clean))

        if not immediate:
            return []

        return _send_locked_deliveries(immediate, enter_delay_sec, quiet, log_fn)


def flush_gm_queue(
    gm_target: str,
    qpath: str,
    enter_delay_sec: Optional[float] = None,
    dry_run: bool = False,
    quiet: bool = False,
    log_fn: Optional[Callable[[str], None]] = print,
) -> Tuple[int, List[str]]:
    """
    Safely flush deferred GM messages under `tmux_targets_lock([gm_target])` across
    `extract_pane_prompt_draft` + `drain_gm_queue` + `send-keys`.
    Returns (count_flushed, errors).
    """
    if not gm_target or not gm_queue_has_items(qpath):
        return 0, []

    if dry_run:
        items = peek_gm_queue(qpath)
        if not items:
            return 0, []
        combined = sanitize_single_line(" | ".join(items))
        if combined and log_fn and not quiet:
            log_fn(f"[DRY-RUN] -> GM ({gm_target}): {combined}")
        return len(items), []

    with tmux_targets_lock([gm_target]):
        if not gm_queue_has_items(qpath):
            return 0, []
        if extract_pane_prompt_draft(gm_target):
            return 0, []
        queued = drain_gm_queue(qpath)
        if not queued:
            return 0, []
        combined = sanitize_single_line(" | ".join(queued))
        if not combined:
            return 0, []
        quiet_set = {"GM"} if quiet else set()
        errors = _send_locked_deliveries([("GM", gm_target, combined)], enter_delay_sec, quiet_set, log_fn)
        return len(queued), errors
