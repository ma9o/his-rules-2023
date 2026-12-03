#!/usr/bin/env python3
"""
Shared configuration, HTTP client, file locking, and tmux delivery helpers
for Here I Stand multi-agent scripts (`his.py`, `orchestrator.py`, `chat_watcher.py`, `board.py`).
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
DEFAULT_PANE_QUEUES_DIR = ".his-pane-queues"
DEFAULT_CURSOR_NAME = ".his-log-cursor"
DEFAULT_CURSORS_DIR = ".his-cursors"
DEFAULT_MEMORY_DIR = ".his-memories"

GM_ONLY_COMMANDS: Set[str] = {
    "init",
    "tag",
    "bootstrap",
    "flush-gm",
    "poll",
    "memory",
    "strategy",
    "reset",
    "deal",
    "deal-turn",
    "transfer-random",
    "purge-diplomacy",
    "deck",
    "winter-cleanup",
    "audit-cards",
    "turn",
    "turn-advance",
    "undo",
    "save",
    "load",
}

PASS_REPLY_RE = re.compile(
    r"^\s*\[?(?:pass(?:\s+(?:impulse|all|rest))?|no\s+response|no\s+combat\s+card|decline|none)\]?(?:\b|\s|$)",
    re.IGNORECASE,
)
IMPULSE_PASS_RE = re.compile(
    r"\[?\bpass\s+(?:impulse|all(?:\s+this\s+impulse)?|rest(?:\s+of\s+impulse)?)\b\]?",
    re.IGNORECASE,
)
NON_PASS_TAG_RE = re.compile(
    r"\[(?:response|play|declare|intercept|avoid|withdraw|reaction|react|commit|pause|fight)\b",
    re.IGNORECASE,
)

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
            "Have the GM run `./his init --pane GM=... ...` (or `./his bootstrap`) first."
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


def pane_queue_path_for(session_path: Optional[str], role: str) -> str:
    """Return the deferred-message queue path for `role` (GM uses `.his-gm-queue.json`)."""
    canon = normalize_role(role) or role
    if canon == "GM":
        return gm_queue_path_for(session_path)
    base = os.path.dirname(os.path.abspath(session_path)) if session_path else repo_root()
    safe = re.sub(r"[^a-z0-9_-]+", "_", canon.lower())
    return os.path.join(base, DEFAULT_PANE_QUEUES_DIR, f"{safe}.json")


def any_pane_queue_has_items(session_path: Optional[str], roles: Optional[List[str]] = None) -> bool:
    if gm_queue_has_items(gm_queue_path_for(session_path)):
        return True
    check_roles = roles if roles is not None else list(ALL_POWERS)
    for role in check_roles:
        if role == "GM":
            continue
        if gm_queue_has_items(pane_queue_path_for(session_path, role)):
            return True
    return False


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
    parent = os.path.dirname(os.path.abspath(qpath))
    if parent:
        os.makedirs(parent, exist_ok=True)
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
    - Uses per-harness Enter settle delays automatically (codex=0.6s, claude=0.2s, agy=0.15s) and
      verifies/retries Enter once on Codex panes if text remains unsubmitted in the prompt box.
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
                    qlen = enqueue_gm_message(qpath, clean)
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
                    qlen = enqueue_gm_message(ai_qpath, clean)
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
    across `extract_pane_prompt_draft` + `drain_gm_queue` + `send-keys`.
    Returns (count_flushed, errors).
    """
    if not target or not gm_queue_has_items(qpath):
        return 0, []

    if dry_run:
        items = peek_gm_queue(qpath)
        if not items:
            return 0, []
        combined = sanitize_single_line(" | ".join(items))
        if combined and log_fn and not quiet:
            log_fn(f"[DRY-RUN] -> {role} ({target}): {combined}")
        return len(items), []

    with tmux_targets_lock([target]):
        if not gm_queue_has_items(qpath):
            return 0, []
        if extract_pane_prompt_draft(target):
            return 0, []
        queued = drain_gm_queue(qpath)
        if not queued:
            return 0, []
        combined = sanitize_single_line(" | ".join(queued))
        if not combined:
            return 0, []
        quiet_set = {role} if quiet else set()
        errors = _send_locked_deliveries([(role, target, combined)], enter_delay_sec, quiet_set, log_fn)
        return len(queued), errors


def flush_gm_queue(
    gm_target: str,
    qpath: str,
    enter_delay_sec: Optional[float] = None,
    dry_run: bool = False,
    quiet: bool = False,
    log_fn: Optional[Callable[[str], None]] = print,
) -> Tuple[int, List[str]]:
    return flush_pane_queue(
        "GM",
        gm_target,
        qpath,
        enter_delay_sec=enter_delay_sec,
        dry_run=dry_run,
        quiet=quiet,
        log_fn=log_fn,
    )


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
        if not gm_queue_has_items(qpath):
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


# ==================== Role Identity, Guardrails & Per-Viewer Cursors ====================

def get_pane_id(target: str) -> str:
    """Return tmux's immutable pane ID (e.g. '%12') for `target`, or '' on failure."""
    proc = subprocess.run(
        ["tmux", "display-message", "-p", "-t", target, "#{pane_id}"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def detect_caller_role(session: Optional[dict] = None) -> Tuple[Optional[str], Optional[str]]:
    """
    Auto-detect the calling agent's role:
      1. Explicit `HIS_ROLE` env var (exported by `./his bootstrap` / `./his reset`).
      2. Current `$TMUX_PANE` matched against `.his-session.json` (`paneIds` or `panes`).
    Returns (canonical_role_or_None, source_or_None).
    """
    raw_env = (os.environ.get("HIS_ROLE") or "").strip()
    if raw_env:
        role = normalize_role(raw_env)
        if role:
            return role, "env"

    tmux_pane = (os.environ.get("TMUX_PANE") or "").strip()
    if tmux_pane and isinstance(session, dict):
        pane_ids = session.get("paneIds")
        if isinstance(pane_ids, dict):
            for k, v in pane_ids.items():
                if str(v).strip() == tmux_pane:
                    role = normalize_role(str(k))
                    if role:
                        return role, "tmux"
        panes = normalize_panes(session)
        if panes:
            proc = subprocess.run(
                ["tmux", "display-message", "-p", "-t", tmux_pane, "#{session_name}:#{window_index}.#{pane_index}"],
                capture_output=True,
                text=True,
            )
            if proc.returncode == 0:
                cur_target = proc.stdout.strip()
                for role, target in panes.items():
                    if target == cur_target or target == tmux_pane:
                        return role, "tmux"
    return None, None


def enforce_role_guardrails(
    command: str,
    caller_role: Optional[str],
    *,
    viewer: Optional[str] = None,
    sender: Optional[str] = None,
    actor: Optional[str] = None,
    strict_actor: bool = False,
) -> None:
    """
    Enforce fog-of-war and GM-tool boundaries when a Major Power invokes `./his`.
    Raises PermissionError on violation.
    """
    if viewer and norm_key(viewer) == "omni":
        raise PermissionError("Refusing to use viewer=omni (respect fog-of-war).")

    if not caller_role or caller_role == "GM":
        return

    if command in GM_ONLY_COMMANDS:
        raise PermissionError(
            f"Command '{command}' is GM-only (detected role: {caller_role}). "
            "Ask the GM to run it instead."
        )

    if viewer:
        v_role = normalize_role(viewer)
        if v_role != caller_role:
            raise PermissionError(
                f"Fog-of-war violation: role '{caller_role}' cannot query with --viewer '{viewer}'."
            )

    if sender:
        s_role = normalize_role(sender)
        if s_role != caller_role:
            raise PermissionError(
                f"Role mismatch: '{caller_role}' cannot send or act --from '{sender}'."
            )

    if strict_actor and actor:
        a_role = normalize_role(actor)
        if a_role != caller_role:
            raise PermissionError(
                f"Role mismatch: '{caller_role}' cannot execute '{command}' as --actor '{actor}'."
            )


def cursor_path_for(role: str, session_path: Optional[str]) -> str:
    """Return per-viewer log cursor file under `<base>/.his-cursors/<role>.cursor`."""
    base_dir = os.path.dirname(os.path.abspath(session_path)) if session_path else repo_root()
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", (role or "gm").strip().lower())
    return os.path.join(base_dir, DEFAULT_CURSORS_DIR, f"{safe}.cursor")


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


def is_pane_idle(target: str) -> bool:
    """
    Best-effort check whether an interactive CLI pane (claude / codex / agy) is idle
    waiting for input rather than mid-turn generating/executing tools.
    """
    proc = subprocess.run(
        ["tmux", "capture-pane", "-p", "-t", target],
        capture_output=True,
        text=True,
    )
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


# ==================== Shared Runtime, Diplomacy & Barrier Helpers ====================

def is_pass_reply(text: str) -> bool:
    if NON_PASS_TAG_RE.search(text):
        return False
    return bool(PASS_REPLY_RE.match(text))


def is_impulse_pass_reply(text: str) -> bool:
    if NON_PASS_TAG_RE.search(text):
        return False
    return bool(IMPULSE_PASS_RE.search(text))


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
    else:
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

    rt["diplomacyOpen"] = bool(rt.get("diplomacyOpen", False))
    rt["consecutivePasses"] = int(rt.get("consecutivePasses", 0) or 0)
    barriers = rt.get("barriers")
    rt["barriers"] = dict(barriers) if isinstance(barriers, dict) else {}
    imp_pass = rt.get("impulsePassers")
    rt["impulsePassers"] = list(imp_pass) if isinstance(imp_pass, list) else []
    watch = rt.get("watchRules")
    rt["watchRules"] = dict(watch) if isinstance(watch, dict) else {}
    ddone = rt.get("diplomacyDone")
    rt["diplomacyDone"] = list(ddone) if isinstance(ddone, list) else []
    rt["diplomacyWarned60"] = bool(rt.get("diplomacyWarned60", False))
    rt.setdefault("phase", "action")
    rt.setdefault("activePower", None)
    rt.setdefault("activeSince", None)
    imp = rt.get("impulse")
    if not isinstance(imp, dict):
        imp = default_impulse_ledger()
    else:
        imp = {
            "power": imp.get("power"),
            "card": imp.get("card"),
            "cpBudget": imp.get("cpBudget"),
            "cpSpent": int(imp.get("cpSpent") or 0),
            "refoSpaces": list(imp.get("refoSpaces") or []),
            "debaterBonusUsed": bool(imp.get("debaterBonusUsed", False)),
            "siegesStarted": list(imp.get("siegesStarted") or []),
            "battleLosers": list(imp.get("battleLosers") or []),
        }
    rt["impulse"] = imp
    return rt


def default_impulse_ledger(power: Optional[str] = None) -> dict:
    return {
        "power": power,
        "card": None,
        "cpBudget": None,
        "cpSpent": 0,
        "refoSpaces": [],
        "debaterBonusUsed": False,
        "siegesStarted": [],
        "battleLosers": [],
    }


def reset_impulse_ledger(runtime: dict, active_power: Optional[str] = None, now: Optional[float] = None) -> None:
    runtime["impulse"] = default_impulse_ledger(active_power)
    if active_power is not None:
        set_active_power(runtime, active_power, now=now)


def set_active_power(
    runtime: dict,
    power: Optional[str],
    *,
    phase: Optional[str] = None,
    now: Optional[float] = None,
) -> None:
    canon = normalize_role(power) if power else None
    runtime["activePower"] = canon if canon in ALL_POWERS else None
    runtime["activeSince"] = (time.time() if now is None else now) if runtime["activePower"] else None
    if phase:
        runtime["phase"] = phase


def record_impulse_card(runtime: dict, power: str, card_title: str, cp_budget: Optional[int]) -> dict:
    imp = runtime.get("impulse")
    if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != power):
        imp = default_impulse_ledger(power)
    imp["power"] = power
    imp["card"] = card_title
    imp["cpBudget"] = int(cp_budget) if cp_budget is not None else None
    runtime["impulse"] = imp
    return imp


def record_impulse_cp(runtime: dict, power: str, cp_delta: int) -> Tuple[dict, Optional[str]]:
    imp = runtime.get("impulse")
    if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != power):
        imp = default_impulse_ledger(power)
    imp["power"] = power
    imp["cpSpent"] = int(imp.get("cpSpent") or 0) + int(cp_delta)
    runtime["impulse"] = imp
    warn: Optional[str] = None
    budget = imp.get("cpBudget")
    if budget is not None and imp["cpSpent"] > int(budget):
        warn = (
            f"CP budget warning: {power} has spent {imp['cpSpent']} CP vs "
            f"{budget} CP from '{imp.get('card') or 'card'}' (verify event bonuses/CP rules)."
        )
    return imp, warn


def update_impulse_runtime(
    session_path: Optional[str],
    session: dict,
    mutate_fn: Callable[[dict], Any],
) -> Any:
    """Safely load, mutate, and atomically save `.his-runtime.json` if `session_path` is active."""
    if not session_path:
        return None
    try:
        with runtime_lock(session_path):
            rt = load_runtime(session_path, session)
            res = mutate_fn(rt)
            save_runtime_atomic(session_path, rt)
            return res
    except Exception:
        return None


def auto_checkpoint_save(
    base_url: str,
    tag: str,
    session_path: Optional[str] = None,
    *,
    saves_subdir: str = "saves",
) -> Optional[str]:
    """
    Save a rolling `.vsav` checkpoint (`saves/auto-<tag>.vsav`) via `/api/game/save`.
    Best-effort: returns saved file path on success, or None if bridge doesn't support/fails.
    """
    try:
        safe_tag = re.sub(r"[^A-Za-z0-9_.-]+", "-", tag.strip().lower()).strip("-") or "checkpoint"
        base_dir = os.path.dirname(os.path.abspath(session_path)) if session_path else repo_root()
        saves_dir = os.path.join(base_dir, saves_subdir)
        os.makedirs(saves_dir, exist_ok=True)
        out_path = os.path.join(saves_dir, f"auto-{safe_tag}.vsav")
        code, resp = http_request_status("POST", base_url, "/api/game/save", payload={"path": out_path}, timeout=20.0)
        if code == 200 and resp.get("ok"):
            return str(resp.get("path") or out_path)
    except Exception:
        pass
    return None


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
    Also records `[PASS IMPULSE]` opt-outs for the remainder of the current impulse.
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
    if kind == "react" and is_impulse_pass_reply(message):
        imp_passers = list(runtime.get("impulsePassers") or [])
        if sender not in imp_passers:
            imp_passers.append(sender)
        runtime["impulsePassers"] = imp_passers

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
