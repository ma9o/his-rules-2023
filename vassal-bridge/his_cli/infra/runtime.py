"""
Runtime state, role/session normalization, file locking, impulse ledger,
diplomacy timer, baton advancement, and barrier coordination helpers.
"""

from __future__ import annotations

from contextlib import contextmanager
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]
import json
import os
import re
import tempfile
import time
import unicodedata
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple


DEFAULT_SESSION_NAME = ".his-session.json"
DEFAULT_RUNTIME_NAME = ".his-runtime.json"
DEFAULT_GM_QUEUE_NAME = ".his-gm-queue.json"
DEFAULT_PANE_QUEUES_DIR = ".his-pane-queues"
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
    "purge-diplomacy",
    "winter-cleanup",
    "turn",
    "turn-advance",
    "save",
    "load",
    "parallel",
    "on-deck",
}

DEFAULT_ON_DECK_DEPTH = 2
MAX_ON_DECK_DEPTH = 3

PARALLEL_CHECK_OWNER = "__parallel__"
RELIGION_PARALLEL_POWERS: Tuple[str, ...] = ("Papacy", "Protestant")

PARALLEL_SEQUENTIAL_REPLY_RE = re.compile(
    r"^\s*\[?(?:sequential|non-?religious|full(?:\s+turn|\s+impulse)?|military|normal|no|decline)\]?(?:\b|\s|$)",
    re.IGNORECASE,
)
PARALLEL_RELIGIOUS_REPLY_RE = re.compile(
    r"^\s*\[?(?:religious(?:-?only)?|religion(?:-?only)?|parallel|yes|confident)\]?(?:\b|\s|$)",
    re.IGNORECASE,
)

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

CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

DEFAULT_BATON_RECAP_LIMIT = 5
MAX_BATON_HISTORY_ENTRIES = 18
MAX_BATON_SUMMARY_CHARS = 480
BATON_HISTORY_CLEAR_PHASES: Set[str] = {
    "card_draw",
    "diplomacy",
    "winter",
    "newworld",
    "end_of_turn",
}
BATON_CUE_TAIL_RE = re.compile(
    r"(?:\s*(?:Your\s+(?:impulse|Spring\s+Deployment|Declarations?\s+of\s+War)|It'?s\s+your\s+turn)[.!?]*)+$",
    re.IGNORECASE,
)
LEADING_AT_MENTION_RE = re.compile(r"^(?:@[A-Za-z][A-Za-z0-9_-]*[\s,;:/-]+)+")


def repo_root() -> str:
    """Return the repository root directory above `vassal-bridge/his_cli/infra/`."""
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


_TYPO_TRANS = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u201b": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2013": "-",
    "\u2014": "-",
})


def norm_key(text: Optional[str]) -> str:
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", str(text).translate(_TYPO_TRANS))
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


# ==================== Role Identity, Guardrails & Per-Viewer Cursors ====================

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
            from .tmux import run_tmux

            proc = run_tmux(
                "display-message",
                "-p",
                "-t",
                tmux_pane,
                "#{session_name}:#{window_index}.#{pane_index}",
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


def seen_cards_path_for(role: str, session_path: Optional[str]) -> str:
    """Return per-viewer seen-card-ID cache under `<base>/.his-cursors/<role>.seen_cards.json`."""
    base_dir = os.path.dirname(os.path.abspath(session_path)) if session_path else repo_root()
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", (role or "gm").strip().lower())
    return os.path.join(base_dir, DEFAULT_CURSORS_DIR, f"{safe}.seen_cards.json")


def load_seen_card_ids(role: str, session_path: Optional[str]) -> Set[str]:
    """Load the set of card piece IDs whose full text has already been shown to `role`."""
    path = seen_cards_path_for(role, session_path)
    if not os.path.isfile(path):
        return set()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return {str(x) for x in data if x is not None}
    except Exception:
        pass
    return set()


def save_seen_card_ids(role: str, session_path: Optional[str], card_ids: Iterable[str]) -> None:
    """Persist the set of currently seen card piece IDs for `role`."""
    path = seen_cards_path_for(role, session_path)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        atomic_write_json(path, sorted({str(x) for x in card_ids if x}), prefix=".his-seen.")
    except Exception:
        pass


def clear_seen_card_ids(role: str, session_path: Optional[str]) -> None:
    """Clear the seen-card-ID cache for `role` (e.g. on turn start or reset)."""
    path = seen_cards_path_for(role, session_path)
    try:
        if os.path.isfile(path):
            os.unlink(path)
    except OSError:
        pass


def sitrep_snapshot_path_for(role: str, session_path: Optional[str]) -> str:
    """Return per-viewer sitrep board snapshot file under `<base>/.his-cursors/<role>.snapshot.json`."""
    base_dir = os.path.dirname(os.path.abspath(session_path)) if session_path else repo_root()
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", (role or "gm").strip().lower())
    return os.path.join(base_dir, DEFAULT_CURSORS_DIR, f"{safe}.snapshot.json")


def load_sitrep_snapshot(role: str, session_path: Optional[str]) -> Optional[dict]:
    """Load the last saved sitrep board snapshot for `role`, or None if absent."""
    path = sitrep_snapshot_path_for(role, session_path)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save_sitrep_snapshot(role: str, session_path: Optional[str], snapshot: dict) -> None:
    """Persist a compact sitrep board snapshot for fast `--delta` diffs on baton arrival."""
    path = sitrep_snapshot_path_for(role, session_path)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        atomic_write_json(path, snapshot, prefix=".his-snap.")
    except Exception:
        pass


def clear_sitrep_snapshot(role: str, session_path: Optional[str]) -> None:
    """Clear `role`'s saved sitrep snapshot (e.g. on turn reset or checkpoint load)."""
    path = sitrep_snapshot_path_for(role, session_path)
    try:
        if os.path.isfile(path):
            os.unlink(path)
    except OSError:
        pass


def chronicle_path_for(session_path: Optional[str], session: Optional[dict] = None, runtime: Optional[dict] = None) -> str:
    """Return the append-only Observer/GM game chronicle JSONL path under `<memoryDir>/chronicle.jsonl`."""
    base_dir = os.path.dirname(os.path.abspath(session_path)) if session_path else repo_root()
    mem_dir = effective_memory_dir(session or {}, runtime or {})
    abs_mem = mem_dir if os.path.isabs(mem_dir) else os.path.join(base_dir, mem_dir)
    return os.path.join(abs_mem, "chronicle.jsonl")


def append_chronicle_event(
    session_path: Optional[str],
    session: Optional[dict],
    event: Dict[str, Any],
    *,
    runtime: Optional[dict] = None,
) -> Optional[str]:
    """
    Append one structured JSON event to `<memoryDir>/chronicle.jsonl` under a file lock.
    Best-effort: never raises or blocks gameplay if disk I/O fails.
    """
    if not session_path or not isinstance(event, dict):
        return None
    try:
        cpath = chronicle_path_for(session_path, session, runtime)
        os.makedirs(os.path.dirname(cpath), exist_ok=True)
        record = {"ts": time.time(), **event}
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with file_lock(f"{cpath}.lock"):
            with open(cpath, "a", encoding="utf-8") as f:
                f.write(line)
        return cpath
    except Exception:
        return None


# ==================== Shared Runtime, Diplomacy, Baton & Barrier Helpers ====================

def is_pass_reply(text: str) -> bool:
    if NON_PASS_TAG_RE.search(text):
        return False
    return bool(PASS_REPLY_RE.match(text))


def is_impulse_pass_reply(text: str) -> bool:
    if NON_PASS_TAG_RE.search(text):
        return False
    return bool(IMPULSE_PASS_RE.search(text))


def parse_parallel_check_reply(text: str) -> Optional[str]:
    """
    Parse a reply to a `parallel_check` barrier into `'religious'`, `'sequential'`, or `None`.
    Checks sequential/non-religious patterns first so `'non-religious'` never matches `'religious'`.
    """
    clean = sanitize_single_line(text or "")
    if not clean:
        return None
    if PARALLEL_SEQUENTIAL_REPLY_RE.match(clean):
        return "sequential"
    if PARALLEL_RELIGIOUS_REPLY_RE.match(clean):
        return "religious"
    if re.search(r"\[(?:sequential|non-?religious|full|military)\b", clean, re.IGNORECASE):
        return "sequential"
    if re.search(r"\[(?:religious(?:-?only)?|religion(?:-?only)?|parallel)\b", clean, re.IGNORECASE):
        return "religious"
    return None


def runtime_lock(session_path: str):
    return file_lock(f"{os.path.abspath(runtime_path_for(session_path))}.lock")


def default_impulse_ledger(power: Optional[str] = None) -> dict:
    return {
        "power": power,
        "card": None,
        "cardMode": None,
        "cpBudget": None,
        "cpSpent": 0,
        "refoSpaces": [],
        "refoAttemptsRemaining": 0,
        "refoTargetZone": None,
        "refoBonusDice": 0,
        "refoDieMod": 0,
        "refoBundleSide": None,
        "refoBundleSource": None,
        "refoDebater": None,
        "carlstadtActive": False,
        "tetzelActive": False,
        "pendingDebate": None,
        "lastDebateRound1": [],
        "eventReactCleared": None,
        "combatCards": [],
        "navalMovedIds": [],
        "siegesStarted": [],
        "freeBuildKind": None,
        "freeBuildRemaining": 0,
        "freeBuildCard": None,
        "overrides": [],
    }


def _normalize_impulse_ledger(raw: Any, fallback_power: Optional[str] = None) -> dict:
    if not isinstance(raw, dict):
        return default_impulse_ledger(fallback_power)
    raw_pd = raw.get("pendingDebate")
    return {
        "power": raw.get("power") or fallback_power,
        "card": raw.get("card"),
        "cardMode": raw.get("cardMode"),
        "cpBudget": raw.get("cpBudget"),
        "cpSpent": int(raw.get("cpSpent") or 0),
        "refoSpaces": list(raw.get("refoSpaces") or []),
        "refoAttemptsRemaining": int(raw.get("refoAttemptsRemaining") or 0),
        "refoTargetZone": raw.get("refoTargetZone"),
        "refoBonusDice": int(raw.get("refoBonusDice") or 0),
        "refoDieMod": int(raw.get("refoDieMod") or 0),
        "refoBundleSide": raw.get("refoBundleSide"),
        "refoBundleSource": raw.get("refoBundleSource"),
        "refoDebater": raw.get("refoDebater"),
        "carlstadtActive": bool(raw.get("carlstadtActive", False)),
        "tetzelActive": bool(raw.get("tetzelActive", False)),
        "pendingDebate": dict(raw_pd) if isinstance(raw_pd, dict) else None,
        "lastDebateRound1": list(raw.get("lastDebateRound1") or []),
        "eventReactCleared": raw.get("eventReactCleared"),
        "combatCards": list(raw.get("combatCards") or []),
        "navalMovedIds": list(raw.get("navalMovedIds") or []),
        "siegesStarted": list(raw.get("siegesStarted") or []),
        "freeBuildKind": raw.get("freeBuildKind"),
        "freeBuildRemaining": int(raw.get("freeBuildRemaining") or 0),
        "freeBuildCard": raw.get("freeBuildCard"),
        "overrides": list(raw.get("overrides") or []),
    }


def _normalize_parallel_state(raw: Any) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    rel_raw = raw.get("religion")
    ott_raw = raw.get("ottoman")
    if not isinstance(rel_raw, dict) or not isinstance(ott_raw, dict):
        return None
    rel_order = [
        p
        for p in (normalize_role(str(x)) for x in (rel_raw.get("order") or []))
        if p in RELIGION_PARALLEL_POWERS
    ]
    rel_cur = normalize_role(str(rel_raw.get("current") or ""))
    if rel_cur not in RELIGION_PARALLEL_POWERS:
        rel_cur = None
    ott_cur = normalize_role(str(ott_raw.get("current") or ""))
    if ott_cur != "Ottoman":
        ott_cur = None
    rel_done = bool(rel_raw.get("done", False)) or (rel_cur is None)
    ott_done = bool(ott_raw.get("done", False)) or (ott_cur is None)
    if rel_done and ott_done:
        return None
    outcomes_raw = raw.get("outcomes") or {}
    clean_outcomes: Dict[str, dict] = {}
    if isinstance(outcomes_raw, dict):
        for k, v in outcomes_raw.items():
            pk = normalize_role(str(k))
            if pk in MAJOR_POWERS and isinstance(v, dict):
                clean_outcomes[pk] = {
                    "power": pk,
                    "summary": sanitize_single_line(str(v.get("summary") or "")),
                    "passed": bool(v.get("passed", False)),
                    "autoSkipped": bool(v.get("autoSkipped", False)),
                    "ts": float(v.get("ts") or 0.0),
                }
    imp_raw = raw.get("impulses") or {}
    clean_impulses: Dict[str, dict] = {}
    if isinstance(imp_raw, dict):
        for k, v in imp_raw.items():
            pk = normalize_role(str(k))
            if pk in MAJOR_POWERS:
                clean_impulses[pk] = _normalize_impulse_ledger(v, fallback_power=pk)
    return {
        "kind": str(raw.get("kind") or "religion_ottoman"),
        "startedAt": float(raw.get("startedAt") or 0.0),
        "consecBeforeFork": int(raw.get("consecBeforeFork") or 0),
        "religion": {
            "order": rel_order or list(RELIGION_PARALLEL_POWERS),
            "current": None if rel_done else rel_cur,
            "since": (float(rel_raw["since"]) if (not rel_done and rel_raw.get("since") is not None) else None),
            "paused": bool(rel_raw.get("paused", False)) if not rel_done else False,
            "done": rel_done,
            "impulsePassers": list(rel_raw.get("impulsePassers") or []),
        },
        "ottoman": {
            "current": None if ott_done else ott_cur,
            "since": (float(ott_raw["since"]) if (not ott_done and ott_raw.get("since") is not None) else None),
            "paused": bool(ott_raw.get("paused", False)) if not ott_done else False,
            "done": ott_done,
            "impulsePassers": list(ott_raw.get("impulsePassers") or []),
        },
        "outcomes": clean_outcomes,
        "impulses": clean_impulses,
    }


def load_runtime(session_path: str, session: dict) -> dict:
    """Load mutable runtime state from `.his-runtime.json` (or initialize clean defaults)."""
    rt_path = runtime_path_for(session_path)
    if os.path.isfile(rt_path):
        with open(rt_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError(f"Invalid runtime state in {rt_path}: expected JSON object")
        rt = dict(data)
    else:
        rt = {
            "diplomacyOpen": False,
            "consecutivePasses": 0,
            "barriers": {},
        }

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
    rt.setdefault("onDeckPower", None)
    raw_od_prepped = rt.get("onDeckPrepped")
    clean_od_prepped: Dict[str, dict] = {}
    if isinstance(raw_od_prepped, dict):
        for k, v in raw_od_prepped.items():
            p_norm = normalize_role(str(k))
            if p_norm and p_norm in MAJOR_POWERS and isinstance(v, dict):
                clean_od_prepped[p_norm] = {
                    "sentAt": float(v.get("sentAt") or 0.0),
                    "phase": str(v.get("phase") or "action").strip().lower(),
                    "from": normalize_role(str(v.get("from") or "")) or str(v.get("from") or ""),
                }
    rt["onDeckPrepped"] = clean_od_prepped
    raw_sync_res = rt.get("syncBarrierResults")
    rt["syncBarrierResults"] = dict(raw_sync_res) if isinstance(raw_sync_res, dict) else {}
    raw_nw_draw = rt.get("pendingNewWorldDraw")
    rt["pendingNewWorldDraw"] = dict(raw_nw_draw) if isinstance(raw_nw_draw, dict) else None
    raw_hist = rt.get("batonHistory")
    clean_hist: List[dict] = []
    if isinstance(raw_hist, list):
        for item in raw_hist:
            if not isinstance(item, dict):
                continue
            p_norm = normalize_role(str(item.get("power") or ""))
            if not p_norm or p_norm not in MAJOR_POWERS:
                continue
            clean_hist.append({
                "power": p_norm,
                "phase": str(item.get("phase") or "action").strip().lower(),
                "summary": sanitize_single_line(str(item.get("summary") or "")),
                "passed": bool(item.get("passed", False)),
                "autoSkipped": bool(item.get("autoSkipped", False)),
                "ts": float(item.get("ts") or 0.0),
            })
    rt["batonHistory"] = clean_hist[-MAX_BATON_HISTORY_ENTRIES:]
    rt["impulse"] = _normalize_impulse_ledger(rt.get("impulse"))
    rt["parallel"] = _normalize_parallel_state(rt.get("parallel"))
    return rt


def _parallel_lane_for(runtime: Optional[dict], power: Optional[str]) -> Optional[Tuple[str, dict]]:
    if not isinstance(runtime, dict) or not power:
        return None
    par = runtime.get("parallel")
    if not isinstance(par, dict):
        return None
    canon = normalize_role(power)
    if not canon:
        return None
    rel = par.get("religion")
    if isinstance(rel, dict) and not rel.get("done") and rel.get("current") == canon:
        return "religion", rel
    ott = par.get("ottoman")
    if isinstance(ott, dict) and not ott.get("done") and ott.get("current") == canon:
        return "ottoman", ott
    return None


def get_active_powers(runtime: Optional[dict], *, include_paused: bool = False) -> List[str]:
    """Return all currently active major powers (1 normally; up to 2 during parallel religion||Ottoman)."""
    if not isinstance(runtime, dict):
        return []
    par = runtime.get("parallel")
    if isinstance(par, dict):
        out: List[str] = []
        for lane_key in ("religion", "ottoman"):
            lane = par.get(lane_key)
            if not isinstance(lane, dict) or lane.get("done"):
                continue
            cur_p = lane.get("current")
            if cur_p in MAJOR_POWERS and (include_paused or not lane.get("paused")):
                out.append(cur_p)
        return out
    active = runtime.get("activePower")
    return [active] if active in MAJOR_POWERS else []


def get_active_power_entries(runtime: Optional[dict]) -> List[Tuple[str, float]]:
    """Return `(power, activeSince)` tuples for all non-paused active lanes (for watchdogs)."""
    if not isinstance(runtime, dict):
        return []
    par = runtime.get("parallel")
    if isinstance(par, dict):
        out: List[Tuple[str, float]] = []
        for lane_key in ("religion", "ottoman"):
            lane = par.get(lane_key)
            if not isinstance(lane, dict) or lane.get("done") or lane.get("paused"):
                continue
            cur_p = lane.get("current")
            since = lane.get("since")
            if cur_p in MAJOR_POWERS and since is not None:
                out.append((cur_p, float(since)))
        return out
    active = runtime.get("activePower")
    since = runtime.get("activeSince")
    if active in MAJOR_POWERS and since is not None:
        return [(active, float(since))]
    return []


def is_power_active(runtime: Optional[dict], power: Optional[str], *, include_paused: bool = True) -> bool:
    """Return True if `power` holds an active baton (sequential or parallel lane)."""
    canon = normalize_role(power) if power else None
    if not canon or canon not in MAJOR_POWERS:
        return False
    return canon in get_active_powers(runtime, include_paused=include_paused)


def _sync_primary_active_from_parallel(runtime: dict) -> None:
    """Keep legacy `activePower` / `activeSince` / `impulse` synced with active parallel lanes."""
    par = runtime.get("parallel")
    if not isinstance(par, dict):
        return
    rel = par.get("religion") or {}
    ott = par.get("ottoman") or {}
    chosen_p: Optional[str] = None
    chosen_since: Optional[float] = None
    for lane in (rel, ott):
        if isinstance(lane, dict) and not lane.get("done") and not lane.get("paused") and lane.get("current"):
            chosen_p = lane["current"]
            chosen_since = lane.get("since")
            break
    runtime["activePower"] = chosen_p
    runtime["activeSince"] = chosen_since
    if chosen_p:
        imps = par.get("impulses") or {}
        if chosen_p in imps and isinstance(imps[chosen_p], dict):
            runtime["impulse"] = imps[chosen_p]


def pause_active_power(runtime: dict, power: str) -> bool:
    """Pause `power`'s active-turn watchdog (isolating its lane during parallel mode)."""
    canon = normalize_role(power)
    if not canon:
        return False
    found = _parallel_lane_for(runtime, canon)
    if found is not None:
        _, lane = found
        lane["paused"] = True
        lane["since"] = None
        _sync_primary_active_from_parallel(runtime)
        return True
    if runtime.get("activePower") == canon:
        set_active_power(runtime, None)
        return True
    return False


def resume_active_power(runtime: dict, power: str, *, now: Optional[float] = None) -> bool:
    """Resume `power`'s active-turn watchdog after escalation or `[PAUSE]`."""
    canon = normalize_role(power)
    if not canon:
        return False
    cur = time.time() if now is None else float(now)
    found = _parallel_lane_for(runtime, canon)
    if found is not None:
        _, lane = found
        lane["paused"] = False
        lane["since"] = cur
        if not runtime.get("activePower"):
            _sync_primary_active_from_parallel(runtime)
        return True
    if not runtime.get("activePower") and (runtime.get("impulse") or {}).get("power") == canon:
        set_active_power(runtime, canon, now=cur)
        return True
    return False


def get_impulse_ledger(runtime: Optional[dict], power: Optional[str] = None) -> dict:
    """Return `power`'s active impulse ledger (per-lane during parallel mode, else `runtime['impulse']`)."""
    if not isinstance(runtime, dict):
        return default_impulse_ledger(power)
    canon = normalize_role(power) if power else None
    par = runtime.get("parallel")
    if isinstance(par, dict) and canon:
        imps = par.get("impulses") or {}
        if canon in imps and isinstance(imps[canon], dict):
            return imps[canon]
        if _parallel_lane_for(runtime, canon) is not None:
            return default_impulse_ledger(canon)
    imp = runtime.get("impulse")
    return imp if isinstance(imp, dict) else default_impulse_ledger(canon)


def save_impulse_ledger(runtime: dict, power: Optional[str], imp: dict) -> None:
    """Persist `imp` into `power`'s parallel lane ledger if active, else `runtime['impulse']`."""
    canon = normalize_role(power) if power else normalize_role(str(imp.get("power") or ""))
    par = runtime.get("parallel")
    if isinstance(par, dict) and canon and (
        _parallel_lane_for(runtime, canon) is not None or canon in (par.get("impulses") or {})
    ):
        par.setdefault("impulses", {})[canon] = imp
        if runtime.get("activePower") == canon:
            runtime["impulse"] = imp
        return
    runtime["impulse"] = imp


def get_impulse_passers(runtime: Optional[dict], actor: Optional[str] = None) -> List[str]:
    """Return `[PASS IMPULSE]` opt-outs for `actor`'s current impulse (lane-scoped during parallel mode)."""
    if not isinstance(runtime, dict):
        return []
    found = _parallel_lane_for(runtime, actor)
    if found is not None:
        return list(found[1].get("impulsePassers") or [])
    return list(runtime.get("impulsePassers") or [])


def add_impulse_passer(runtime: dict, owner: Optional[str], sender: str) -> None:
    """Record `sender` as `[PASS IMPULSE]` for `owner`'s current impulse (lane-scoped during parallel mode)."""
    found = _parallel_lane_for(runtime, owner)
    if found is not None:
        lst = list(found[1].get("impulsePassers") or [])
        if sender not in lst:
            lst.append(sender)
        found[1]["impulsePassers"] = lst
        return
    lst = list(runtime.get("impulsePassers") or [])
    if sender not in lst:
        lst.append(sender)
    runtime["impulsePassers"] = lst


def set_active_power(
    runtime: dict,
    power: Optional[str],
    *,
    phase: Optional[str] = None,
    now: Optional[float] = None,
) -> None:
    canon = normalize_role(power) if power else None
    runtime["activePower"] = canon if canon in MAJOR_POWERS else None
    runtime["activeSince"] = (time.time() if now is None else now) if runtime["activePower"] else None
    if not runtime["activePower"]:
        runtime["onDeckPower"] = None
    if phase:
        runtime["phase"] = phase


def clear_baton_history(runtime: dict) -> None:
    """Reset the rolling baton summary history."""
    runtime["batonHistory"] = []


def transition_runtime_phase(
    runtime: dict,
    phase: Optional[str] = None,
    *,
    clear_passes: bool = True,
    clear_impulse: bool = True,
    clear_active: bool = True,
    clear_history: Optional[bool] = None,
) -> None:
    """Cleanly reset active baton / impulse / pass state across phase boundaries."""
    if phase:
        runtime["phase"] = phase
    if clear_active:
        set_active_power(runtime, None)
        runtime["parallel"] = None
        runtime["onDeckPrepped"] = {}
        runtime["syncBarrierResults"] = {}
        if isinstance(runtime.get("barriers"), dict):
            runtime["barriers"].pop(PARALLEL_CHECK_OWNER, None)
    if clear_impulse:
        reset_impulse_ledger(runtime)
        runtime["impulsePassers"] = []
    if clear_passes:
        runtime["consecutivePasses"] = 0
    should_clear_hist = (
        clear_history
        if clear_history is not None
        else (bool(phase) and str(phase).strip().lower() in BATON_HISTORY_CLEAR_PHASES)
    )
    if should_clear_hist:
        clear_baton_history(runtime)
    if phase and str(phase).strip().lower() in ("card_draw", "end_of_turn"):
        runtime["pendingNewWorldDraw"] = None


def reset_impulse_ledger(runtime: dict, active_power: Optional[str] = None, now: Optional[float] = None) -> None:
    runtime["impulse"] = default_impulse_ledger(active_power)
    if active_power is not None:
        set_active_power(runtime, active_power, now=now)


def record_impulse_card(
    runtime: dict,
    power: str,
    card_title: str,
    cp_budget: Optional[int],
    *,
    card_mode: Optional[str] = None,
    refo_attempts: int = 0,
    refo_zone: Optional[str] = None,
    refo_bonus_dice: int = 0,
    refo_die_mod: int = 0,
    refo_side: Optional[str] = None,
    refo_source: Optional[str] = None,
    free_build_kind: Optional[str] = None,
    free_build_remaining: int = 0,
) -> dict:
    # Off-turn card plays (e.g. Here I Stand during Papacy's impulse) must never clobber the active power's impulse.
    active_powers = get_active_powers(runtime, include_paused=True)
    cur_imp = get_impulse_ledger(runtime, power)
    if (active_powers and power not in active_powers) or (
        "here i stand" in norm_key(card_title)
        and cur_imp.get("power")
        and cur_imp.get("power") != power
        and cur_imp.get("card")
    ):
        return record_combat_card(runtime, power, card_title)
    imp = cur_imp
    if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != power):
        imp = default_impulse_ledger(power)
    imp["power"] = power
    imp["card"] = card_title
    if card_mode is not None:
        imp["cardMode"] = card_mode
    imp["cpBudget"] = int(cp_budget) if cp_budget is not None else None
    if refo_attempts > 0:
        imp["refoAttemptsRemaining"] = int(imp.get("refoAttemptsRemaining") or 0) + int(refo_attempts)
        if refo_side is not None:
            imp["refoBundleSide"] = refo_side
        imp["refoBundleSource"] = refo_source or "event"
    if refo_zone:
        imp["refoTargetZone"] = refo_zone
    if refo_bonus_dice:
        imp["refoBonusDice"] = max(int(imp.get("refoBonusDice") or 0), int(refo_bonus_dice))
    if refo_die_mod:
        imp["refoDieMod"] = max(int(imp.get("refoDieMod") or 0), int(refo_die_mod))
    if free_build_kind and free_build_remaining > 0:
        imp["freeBuildKind"] = free_build_kind
        imp["freeBuildRemaining"] = int(free_build_remaining)
        imp["freeBuildCard"] = card_title
    save_impulse_ledger(runtime, power, imp)
    return imp


def record_combat_card(
    runtime: dict,
    power: str,
    card_title: str,
    *,
    target_power: Optional[str] = None,
) -> dict:
    """Record a Response, Combat, or off-turn card played during the active impulse without overwriting the impulse card."""
    resolved_target = normalize_role(target_power) if target_power else None
    par = runtime.get("parallel")
    if not resolved_target and isinstance(par, dict):
        # Prefer owner of any live react barrier involving `power`
        cur_now = time.time()
        for owner, b in (runtime.get("barriers") or {}).items():
            if not isinstance(b, dict) or _is_barrier_expired(b, cur_now) or b.get("kind") != "react":
                continue
            if owner in MAJOR_POWERS and (
                power in (b.get("pending") or []) or power in (b.get("order") or [])
            ):
                resolved_target = owner
                break
        if not resolved_target:
            rel = par.get("religion") or {}
            ott = par.get("ottoman") or {}
            if ("here i stand" in norm_key(card_title) or power in RELIGION_PARALLEL_POWERS) and not rel.get("done") and rel.get("current"):
                resolved_target = rel["current"]
            elif not ott.get("done") and ott.get("current"):
                resolved_target = ott["current"]
            elif not rel.get("done") and rel.get("current"):
                resolved_target = rel["current"]
    imp = get_impulse_ledger(runtime, resolved_target)
    if not isinstance(imp, dict):
        imp = default_impulse_ledger(resolved_target or runtime.get("activePower"))
    cards = list(imp.get("combatCards") or [])
    cards.append({"power": power, "card": card_title})
    imp["combatCards"] = cards
    save_impulse_ledger(runtime, resolved_target, imp)
    return imp


def record_impulse_cp(
    runtime: dict,
    power: str,
    cp_delta: int,
    *,
    clear_naval_move: bool = True,
) -> Tuple[dict, Optional[str]]:
    imp = get_impulse_ledger(runtime, power)
    if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != power):
        imp = default_impulse_ledger(power)
    imp["power"] = power
    imp["cpSpent"] = int(imp.get("cpSpent") or 0) + int(cp_delta)
    if clear_naval_move:
        imp["navalMovedIds"] = []
    save_impulse_ledger(runtime, power, imp)
    warn: Optional[str] = None
    budget = imp.get("cpBudget")
    if budget is not None and imp["cpSpent"] > int(budget):
        warn = (
            f"CP budget warning: {power} has spent {imp['cpSpent']} CP vs "
            f"{budget} CP from '{imp.get('card') or 'card'}' (verify event bonuses/CP rules)."
        )
    return imp, warn


def record_override_audit(
    runtime: dict,
    power: str,
    command: str,
    reason: str,
    *,
    now: Optional[float] = None,
) -> dict:
    """Append an audited rule override entry into the active power's impulse ledger."""
    imp = get_impulse_ledger(runtime, power)
    if not isinstance(imp, dict):
        imp = default_impulse_ledger(power if power in MAJOR_POWERS else None)
    entry = {
        "power": power,
        "command": command,
        "reason": sanitize_single_line(reason),
        "ts": time.time() if now is None else float(now),
    }
    ov = list(imp.get("overrides") or [])
    ov.append(entry)
    imp["overrides"] = ov[-20:]
    save_impulse_ledger(runtime, power, imp)
    return entry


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


def save_runtime_atomic(session_path: str, runtime: dict) -> None:
    atomic_write_json(runtime_path_for(session_path), runtime, prefix=".his-runtime.")


def clean_baton_summary(
    summary: Optional[str],
    *,
    power: Optional[str] = None,
    phase: str = "action",
    passed: bool = False,
    impulse: Optional[dict] = None,
    max_chars: int = MAX_BATON_SUMMARY_CHARS,
) -> str:
    """
    Normalize a single-impulse baton summary: collapse whitespace, strip accidental
    leading `@Power` / `<Power>:` prefixes and redundant trailing cue tails, fall back
    to the active impulse ledger card/CP if empty, and cap length cleanly.
    """
    norm_phase = (phase or "action").strip().lower()
    power_canon = normalize_role(power) if power else None
    text = sanitize_single_line(summary or "")
    text = LEADING_AT_MENTION_RE.sub("", text).strip()
    text = BATON_CUE_TAIL_RE.sub("", text).strip()
    text = re.sub(r"[\s—–-]+$", "", text).strip()
    if power_canon:
        text = re.sub(rf"^{re.escape(power_canon)}\s*:\s*", "", text, flags=re.IGNORECASE).strip()

    if not text:
        if passed:
            return "PASS"
        if isinstance(impulse, dict) and impulse.get("card"):
            imp_p = normalize_role(str(impulse.get("power") or ""))
            if not power_canon or not imp_p or imp_p == power_canon:
                card_s = sanitize_single_line(str(impulse["card"]))
                spent = int(impulse.get("cpSpent") or 0)
                budget = impulse.get("cpBudget")
                if budget is not None:
                    text = f"Played {card_s} ({spent}/{budget} CP)"
                else:
                    text = f"Played {card_s}"
        if not text:
            text = "impulse complete" if norm_phase == "action" else f"{norm_phase} complete"

    if max_chars > 3 and len(text) > max_chars:
        cut = text[: max_chars - 3]
        if " " in cut and cut.rfind(" ") >= max_chars // 2:
            cut = cut[: cut.rfind(" ")]
        text = cut.rstrip(" ,;:-") + "..."
    return text


def record_baton_entry(
    runtime: dict,
    *,
    power: str,
    phase: str,
    summary: Optional[str] = None,
    passed: bool = False,
    auto_skipped: bool = False,
    impulse: Optional[dict] = None,
    now: Optional[float] = None,
) -> dict:
    """Append a normalized impulse summary entry to `runtime['batonHistory']` (rolling window)."""
    p_canon = normalize_role(power)
    if not p_canon or p_canon not in MAJOR_POWERS:
        raise ValueError(f"Unknown major power '{power}'")
    norm_phase = (phase or "action").strip().lower()
    cur_now = time.time() if now is None else float(now)
    clean_sum = clean_baton_summary(
        summary,
        power=p_canon,
        phase=norm_phase,
        passed=bool(passed),
        impulse=impulse,
    )
    entry = {
        "power": p_canon,
        "phase": norm_phase,
        "summary": clean_sum,
        "passed": bool(passed),
        "autoSkipped": bool(auto_skipped),
        "ts": cur_now,
    }
    hist = list(runtime.get("batonHistory") or [])
    hist.append(entry)
    runtime["batonHistory"] = hist[-MAX_BATON_HISTORY_ENTRIES:]
    return entry


def get_recent_baton_history(
    runtime: dict,
    *,
    for_power: Optional[str] = None,
    limit: int = DEFAULT_BATON_RECAP_LIMIT,
    phase: Optional[str] = None,
) -> List[dict]:
    """
    Return up to `limit` chronological baton summary entries.
    When `for_power` is specified, slices strictly AFTER `for_power`'s most recent
    non-auto-skipped entry so a power sees only the impulses since its last awake turn
    (capped at `limit`, typically 5 — the other 5 major powers).
    """
    hist = [dict(e) for e in (runtime.get("batonHistory") or []) if isinstance(e, dict)]
    if phase:
        norm_p = phase.strip().lower()
        hist = [e for e in hist if str(e.get("phase") or "action").strip().lower() == norm_p]
    if for_power:
        p_canon = normalize_role(for_power)
        if p_canon and p_canon in MAJOR_POWERS:
            last_own_idx: Optional[int] = None
            for idx in range(len(hist) - 1, -1, -1):
                if hist[idx].get("power") == p_canon and not hist[idx].get("autoSkipped"):
                    last_own_idx = idx
                    break
            if last_own_idx is not None:
                hist = hist[last_own_idx + 1 :]
    if limit > 0 and len(hist) > limit:
        hist = hist[-limit:]
    return hist


def format_baton_recap(
    entries: List[dict],
    *,
    current_phase: Optional[str] = None,
    inline: bool = True,
) -> str:
    """Format chronological baton history entries either as a single-line recap or multi-line block."""
    if not entries:
        return ""
    cur_p = current_phase.strip().lower() if current_phase else None
    parts: List[str] = []
    for idx, e in enumerate(entries, start=1):
        ep = str(e.get("phase") or "action").strip().lower()
        phase_tag = f" ({ep})" if (cur_p and ep != cur_p) else ""
        parts.append(f"[{idx}] {e.get('power', '?')}{phase_tag}: {e.get('summary', '')}")
    if inline:
        return " | ".join(parts)
    return "\n".join(f"  {p}" for p in parts)


def compute_on_deck_powers(
    *,
    active_power: Optional[str],
    phase: str,
    human_power: Optional[str],
    hand_counts: Optional[Dict[str, int]] = None,
    skip_empty: bool = True,
    consecutive_passes: int = 0,
    depth: int = DEFAULT_ON_DECK_DEPTH,
    exclude_powers: Optional[Iterable[str]] = None,
    stop_at_human: bool = True,
) -> List[str]:
    """
    Determine up to `depth` upcoming AI powers in Impulse Order after `active_power` so they
    can start read-only off-turn reasoning ahead of their baton.

    - In `spring` / `dow`, clamps depth to 1 (short sequential phases).
    - In `action`, returns up to `depth` (clamped 1..MAX_ON_DECK_DEPTH) eligible AI powers,
      skipping 0-card AIs, stopping before `human_power` when `stop_at_human=True` (so AIs
      after the Human don't prep before seeing Human's moves, unless overridden), and returning
      empty if `consecutive_passes >= 5` (phase about to snap-end).
    """
    norm_phase = (phase or "action").strip().lower()
    if norm_phase not in ("action", "spring", "dow"):
        return []
    active_canon = normalize_role(active_power) if active_power else None
    if not active_canon or active_canon not in MAJOR_POWERS:
        return []
    human_canon = normalize_role(human_power) if human_power else None
    excl: Set[str] = {normalize_role(str(p)) or str(p) for p in (exclude_powers or ())}
    excl.add(active_canon)

    eff_depth = max(1, min(int(depth or 1), MAX_ON_DECK_DEPTH))
    if norm_phase in ("spring", "dow"):
        eff_depth = 1
        order = [p for p in MAJOR_POWERS if not (norm_phase == "spring" and p == "Protestant")]
        if active_canon not in order:
            return []
        idx = order.index(active_canon)
        out: List[str] = []
        for cand in order[idx + 1 :]:
            if cand == human_canon:
                if stop_at_human:
                    break
                continue
            if cand in excl:
                continue
            out.append(cand)
            if len(out) >= eff_depth:
                break
        return out

    if int(consecutive_passes or 0) >= 5:
        return []
    counts = hand_counts or {}
    start_idx = MAJOR_POWERS.index(active_canon)
    out = []
    # Don't wake past the 6-pass snap-end boundary
    remaining_slots_before_end = max(0, 6 - int(consecutive_passes or 0) - 1)
    max_take = min(eff_depth, remaining_slots_before_end) if remaining_slots_before_end > 0 else 0
    if max_take <= 0:
        return []
    for offset in range(1, 6):
        cand = MAJOR_POWERS[(start_idx + offset) % 6]
        if cand == active_canon:
            break
        if cand == human_canon:
            if stop_at_human:
                break
            continue
        if skip_empty and (counts.get(cand, 1) == 0):
            continue
        if cand in excl:
            continue
        out.append(cand)
        if len(out) >= max_take:
            break
    return out


def compute_on_deck_power(
    *,
    active_power: Optional[str],
    phase: str,
    human_power: Optional[str],
    hand_counts: Optional[Dict[str, int]] = None,
    skip_empty: bool = True,
    consecutive_passes: int = 0,
) -> Optional[str]:
    """Backwards-compatible single-slot wrapper returning the immediate next on-deck AI power."""
    powers = compute_on_deck_powers(
        active_power=active_power,
        phase=phase,
        human_power=human_power,
        hand_counts=hand_counts,
        skip_empty=skip_empty,
        consecutive_passes=consecutive_passes,
        depth=1,
    )
    return powers[0] if powers else None


def resolve_on_deck_config(session: Optional[dict]) -> Tuple[bool, int]:
    """Return `(enabled, depth)` for speculative off-turn `[ON-DECK]` pre-thinking."""
    if not isinstance(session, dict):
        return False, 1
    enabled = bool(session.get("onDeck", False))
    raw_depth = session.get("onDeckDepth")
    if raw_depth is None:
        depth = DEFAULT_ON_DECK_DEPTH if enabled else 1
    else:
        try:
            depth = max(1, min(int(raw_depth), MAX_ON_DECK_DEPTH))
        except (TypeError, ValueError):
            depth = DEFAULT_ON_DECK_DEPTH
    return enabled, depth


def consume_on_deck_prepped(runtime: dict, power: Optional[str], *, phase: Optional[str] = None) -> bool:
    """
    Mark `power` as no longer waiting on-deck (their baton has arrived).
    Returns True if `power` had an active on-deck prep ping for `phase` (and records
    `runtime['lastPreppedBaton'] = power` so `chat_watcher` can attach the `--delta` hint).
    """
    canon = normalize_role(power) if power else None
    runtime["lastPreppedBaton"] = None
    if not canon or canon not in MAJOR_POWERS:
        return False
    prepped = runtime.setdefault("onDeckPrepped", {})
    if not isinstance(prepped, dict):
        runtime["onDeckPrepped"] = {}
        return False
    entry = prepped.pop(canon, None)
    if not isinstance(entry, dict):
        return False
    if phase:
        norm_p = str(phase).strip().lower()
        if entry.get("phase") and entry.get("phase") != norm_p:
            return False
    runtime["lastPreppedBaton"] = canon
    return True


def plan_on_deck_dispatches(
    runtime: dict,
    *,
    anchor_power: Optional[str],
    active_label: str,
    phase: str,
    human_power: Optional[str],
    panes: Dict[str, str],
    hand_counts: Optional[Dict[str, int]] = None,
    skip_empty: bool = True,
    consecutive_passes: int = 0,
    depth: int = DEFAULT_ON_DECK_DEPTH,
    exclude_powers: Optional[Iterable[str]] = None,
    now: Optional[float] = None,
) -> List[Tuple[str, str, str]]:
    """
    Compute deduplicated `[ON-DECK]` `(role, pane_target, message)` deliveries starting after
    `anchor_power`, skipping powers already prepped in `runtime['onDeckPrepped']` for `phase`
    or currently active. Records newly dispatched powers in `runtime['onDeckPrepped']`.
    """
    norm_phase = (phase or "action").strip().lower()
    cur_now = time.time() if now is None else float(now)
    excl = set(get_active_powers(runtime, include_paused=True))
    if exclude_powers:
        for p in exclude_powers:
            cp = normalize_role(str(p)) or str(p)
            excl.add(cp)

    candidates = compute_on_deck_powers(
        active_power=anchor_power,
        phase=norm_phase,
        human_power=human_power,
        hand_counts=hand_counts,
        skip_empty=skip_empty,
        consecutive_passes=consecutive_passes,
        depth=depth,
        exclude_powers=excl,
    )
    if not candidates:
        return []

    prepped = runtime.setdefault("onDeckPrepped", {})
    if not isinstance(prepped, dict):
        prepped = {}
        runtime["onDeckPrepped"] = prepped

    # Prune stale entries from a prior phase
    for k in list(prepped.keys()):
        if not isinstance(prepped.get(k), dict) or prepped[k].get("phase") != norm_phase:
            prepped.pop(k, None)

    deliveries: List[Tuple[str, str, str]] = []
    for idx, cand in enumerate(candidates, start=1):
        if cand not in panes:
            continue
        if cand in prepped:
            continue
        hist = get_recent_baton_history(runtime, for_power=cand, limit=DEFAULT_BATON_RECAP_LIMIT)
        msg = format_on_deck_message(
            active_power=active_label,
            on_deck_power=cand,
            phase=norm_phase,
            recent_history=hist,
            slots_away=idx,
        )
        deliveries.append((cand, panes[cand], msg))
        prepped[cand] = {
            "sentAt": cur_now,
            "phase": norm_phase,
            "from": anchor_power or active_label,
        }
    return deliveries


def format_on_deck_message(
    *,
    active_power: str,
    on_deck_power: str,
    phase: str,
    recent_history: Optional[List[dict]] = None,
    slots_away: int = 1,
) -> str:
    """Format the off-board `[ON-DECK]` read-only prep ping for an upcoming AI power."""
    norm_phase = (phase or "action").strip().lower()
    away_clause = "you are next" if slots_away <= 1 else f"you are {slots_away} impulses away"
    if norm_phase == "spring":
        body = (
            f"{active_power} is doing Spring Deployment now ({away_clause}). "
            f"Reason off-turn now (`./his sitrep`, `./his spring-targets`, `./his forces`, inspect your map image) "
            f"and lock your deployment + fallback so when `@{on_deck_power} ... Your Spring Deployment!` arrives you can verify `./his sitrep --delta` and deploy immediately."
        )
    elif norm_phase == "dow":
        body = (
            f"{active_power} is doing Declarations of War now ({away_clause}). "
            f"Reason off-turn now (`./his sitrep`, `./his status`) and decide your DOWs "
            f"so when `@{on_deck_power} ... Your Declarations of War!` arrives you can verify `./his sitrep --delta` and act immediately."
        )
    else:
        body = (
            f"{active_power} is taking their impulse now ({away_clause}). "
            f"Reason off-turn now: run `./his sitrep`, inspect your map image, check ranges/odds (`reach`/`path`/`refo`/`space`), "
            f"and prepare Plan A (exact card + CP commands) plus Contingency B if an intervening move disrupts it. "
            f"When `@{on_deck_power} ... Your impulse!` arrives, run `./his sitrep --delta` (fast diff, no full re-read) and execute immediately!"
        )
    guard = (
        "READ-ONLY ONLY — do NOT mutate board state, post VASSAL chat, or call `./his next` "
        "until your baton arrives (still answer any reaction prompts normally)."
    )
    msg = f"[ON-DECK] {body} {guard}"
    if recent_history:
        recap = format_baton_recap(recent_history, current_phase=norm_phase)
        if recap:
            msg += f" || Prior impulses ({len(recent_history)}): {recap}"
    return msg


def can_open_parallel_religion_check(
    *,
    phase: str,
    from_power: str,
    next_power: Optional[str],
    phase_ended: bool,
    consecutive_passes: int,
    human_power: Optional[str],
    panes: Dict[str, str],
    hand_counts: Optional[Dict[str, int]] = None,
    enabled: bool = True,
) -> Tuple[bool, List[str]]:
    """
    Return `(eligible, rel_powers)` indicating whether the post-France religious-only
    parallel check with Ottoman should open.

    Triggers in Action Phase whenever the baton crosses from a non-religious power
    (normally France, or earlier if France had 0 cards) into Papacy/Protestant, provided:
    - parallel religion is enabled,
    - Ottoman is mathematically guaranteed to get an impulse even if Papacy & Protestant both pass,
    - Ottoman has >= 1 card (or is Human),
    - every active religious power is an AI with a registered tmux pane (never auto-polls Human),
    - and Ottoman (if AI) has a registered tmux pane.
    """
    if not enabled or (phase or "").strip().lower() != "action" or phase_ended:
        return False, []
    from_canon = normalize_role(from_power)
    next_canon = normalize_role(next_power) if next_power else None
    if not from_canon or from_canon in RELIGION_PARALLEL_POWERS:
        return False, []
    if next_canon not in RELIGION_PARALLEL_POWERS:
        return False, []
    human_canon = normalize_role(human_power) if human_power else None
    counts = hand_counts or {}

    slots_before_ottoman = 2 if next_canon == "Papacy" else 1
    if int(consecutive_passes or 0) + slots_before_ottoman >= 6:
        return False, []

    if human_canon != "Ottoman":
        if counts.get("Ottoman", 1) == 0:
            return False, []
        if "Ottoman" not in panes:
            return False, []

    candidates = ["Papacy", "Protestant"] if next_canon == "Papacy" else ["Protestant"]
    rel_powers: List[str] = []
    for p in candidates:
        if p == human_canon:
            return False, []
        if p == next_canon or counts.get(p, 1) > 0:
            if p not in panes:
                return False, []
            rel_powers.append(p)
    if not rel_powers:
        return False, []
    return True, rel_powers


def open_parallel_religion_check(
    runtime: dict,
    *,
    from_power: str,
    rel_powers: List[str],
    consec_before_fork: int,
    pre_skipped: Optional[List[str]] = None,
    hand_counts: Optional[Dict[str, int]] = None,
    timeout_sec: float = 600.0,
    now: Optional[float] = None,
) -> dict:
    """Open the `parallel_check` barrier asking active religious power(s) whether they are religious-only."""
    cur = time.time() if now is None else float(now)
    pre_outcomes: Dict[str, dict] = {}
    for sp in pre_skipped or []:
        if sp in RELIGION_PARALLEL_POWERS:
            pre_outcomes[sp] = {
                "power": sp,
                "summary": "PASS (0 cards)",
                "passed": True,
                "autoSkipped": True,
                "ts": cur,
            }
    lbl = f"Religious-only parallel check ({'/'.join(rel_powers)} || Ottoman)"
    barrier, _ = open_barrier(
        runtime,
        kind="parallel_check",
        owner=PARALLEL_CHECK_OWNER,
        label=lbl,
        trigger="parallel_religion",
        explicit_targets=list(rel_powers),
        secret_targets=[],
        mask_secret_passes=False,
        order=list(rel_powers),
        timeout_sec=timeout_sec,
        interrupt_on_action=False,
        now=cur,
        meta={
            "fromPower": normalize_role(from_power) or from_power,
            "consecBeforeFork": int(consec_before_fork),
            "relPowers": list(rel_powers),
            "preSkipped": [p for p in (pre_skipped or []) if p in RELIGION_PARALLEL_POWERS],
            "outcomes": pre_outcomes,
            "handCounts": dict(hand_counts or {}),
        },
    )
    return barrier


def _activate_parallel_from_check(runtime: dict, barrier: dict, *, now: float) -> dict:
    """Promote a confirmed `parallel_check` barrier into active dual-lane `runtime['parallel']` state."""
    meta = barrier.get("meta") if isinstance(barrier.get("meta"), dict) else {}
    rel_powers = [
        p
        for p in (normalize_role(str(x)) for x in (meta.get("relPowers") or RELIGION_PARALLEL_POWERS))
        if p in RELIGION_PARALLEL_POWERS
    ] or list(RELIGION_PARALLEL_POWERS)
    outcomes = dict(meta.get("outcomes") or {})
    remaining_rel = [p for p in rel_powers if p not in outcomes]
    cur_active = runtime.get("activePower")
    rel_current = cur_active if cur_active in remaining_rel else (remaining_rel[0] if remaining_rel else None)
    rel_done = rel_current is None

    impulses: Dict[str, dict] = {"Ottoman": default_impulse_ledger("Ottoman")}
    rel_since: Optional[float] = None
    rel_passers: List[str] = []
    if rel_current:
        cur_imp = runtime.get("impulse")
        if isinstance(cur_imp, dict) and cur_imp.get("power") == rel_current:
            impulses[rel_current] = _normalize_impulse_ledger(cur_imp, fallback_power=rel_current)
        else:
            impulses[rel_current] = default_impulse_ledger(rel_current)
        if runtime.get("activePower") == rel_current and runtime.get("activeSince") is not None:
            rel_since = float(runtime["activeSince"])
        else:
            rel_since = now
        rel_passers = list(runtime.get("impulsePassers") or [])

    runtime["parallel"] = {
        "kind": "religion_ottoman",
        "startedAt": now,
        "consecBeforeFork": int(meta.get("consecBeforeFork", 0) or 0),
        "religion": {
            "order": rel_powers,
            "current": rel_current,
            "since": rel_since,
            "paused": False,
            "done": rel_done,
            "impulsePassers": rel_passers,
        },
        "ottoman": {
            "current": "Ottoman",
            "since": now,
            "paused": False,
            "done": False,
            "impulsePassers": [],
        },
        "outcomes": outcomes,
        "impulses": impulses,
    }
    runtime["onDeckPower"] = None
    runtime.setdefault("barriers", {}).pop(PARALLEL_CHECK_OWNER, None)
    _sync_primary_active_from_parallel(runtime)
    ott_hist = get_recent_baton_history(runtime, for_power="Ottoman", limit=DEFAULT_BATON_RECAP_LIMIT)
    return {
        "status": "activated",
        "relPowers": rel_powers,
        "religionCurrent": rel_current,
        "religionDone": rel_done,
        "ottomanHistory": ott_hist,
    }


def record_parallel_check_reply(
    runtime: dict,
    sender: str,
    decision: str,
    *,
    note: str = "",
    now: Optional[float] = None,
) -> dict:
    """
    Record `sender`'s `'religious'` or `'sequential'` reply to the active `parallel_check` barrier.
    Returns a dict with `status` in `('closed', 'not_pending', 'sequential', 'waiting', 'activated')`.
    """
    cur = time.time() if now is None else float(now)
    canon = normalize_role(sender) or sender
    barriers = runtime.setdefault("barriers", {})
    barrier = barriers.get(PARALLEL_CHECK_OWNER)
    if barrier is None or _is_barrier_expired(barrier, cur) or barrier.get("kind") != "parallel_check":
        if barrier is not None and _is_barrier_expired(barrier, cur):
            barriers.pop(PARALLEL_CHECK_OWNER, None)
        return {"status": "closed", "sender": canon}

    pending = list(barrier.get("pending") or [])
    if canon not in pending:
        return {"status": "not_pending", "sender": canon, "pending": pending}

    clean_note = sanitize_single_line(note)
    dec_norm = decision.strip().lower()
    if dec_norm == "sequential":
        barriers.pop(PARALLEL_CHECK_OWNER, None)
        return {
            "status": "sequential",
            "sender": canon,
            "note": clean_note,
            "wasActive": runtime.get("activePower") == canon,
        }

    replies = dict(barrier.get("replies") or {})
    replies[canon] = f"[RELIGIOUS] {clean_note}".strip() if clean_note else "[RELIGIOUS]"
    pending.remove(canon)
    barrier["replies"] = replies
    barrier["pending"] = pending

    if not pending:
        activated = _activate_parallel_from_check(runtime, barrier, now=cur)
        activated["sender"] = canon
        activated["note"] = clean_note
        return activated

    barriers[PARALLEL_CHECK_OWNER] = barrier
    return {
        "status": "waiting",
        "sender": canon,
        "pending": pending,
        "note": clean_note,
        "wasActive": runtime.get("activePower") == canon,
    }


def cancel_parallel_state(runtime: dict) -> dict:
    """GM escape hatch: cancel any active `parallel_check` barrier and/or active `parallel` fork."""
    had_check = bool((runtime.get("barriers") or {}).pop(PARALLEL_CHECK_OWNER, None))
    par = runtime.get("parallel")
    had_parallel = isinstance(par, dict)
    if had_parallel:
        rel = par.get("religion") or {}
        ott = par.get("ottoman") or {}
        if not rel.get("done") and rel.get("current"):
            active_p = rel["current"]
            active_imp = (par.get("impulses") or {}).get(active_p)
            active_since = rel.get("since")
        elif not ott.get("done") and ott.get("current"):
            active_p = ott["current"]
            active_imp = (par.get("impulses") or {}).get(active_p)
            active_since = ott.get("since")
        else:
            active_p = None
            active_imp = None
            active_since = None
        runtime["parallel"] = None
        runtime["activePower"] = active_p
        runtime["activeSince"] = active_since
        if isinstance(active_imp, dict):
            runtime["impulse"] = active_imp
    return {"hadCheck": had_check, "hadParallel": had_parallel, "activePower": runtime.get("activePower")}


def format_parallel_check_messages(
    *,
    from_power: str,
    summary: str,
    rel_powers: List[str],
    skipped: List[str],
    active_history: List[dict],
    waiting_history: Optional[List[dict]] = None,
) -> Dict[str, str]:
    """Build crisp simultaneous messages for the active religious power and waiting religious power."""
    out: Dict[str, str] = {}
    if not rel_powers:
        return out
    first = rel_powers[0]
    skip_note = f" (auto-passed 0-card: {', '.join(skipped)})" if skipped else ""
    sum_p = summary if (not summary or summary[-1] in ".!?") else f"{summary}."

    first_recap = format_baton_recap(active_history, current_phase="action") if len(active_history) > 1 else ""
    first_recap_tail = f" || Recent impulses ({len(active_history)}): {first_recap}" if first_recap else ""
    out[first] = (
        f"[PARALLEL CHECK + YOUR IMPULSE] {from_power}: {sum_p}{skip_note} Your impulse! "
        f"Before/as you start, if you're confident you will do ONLY religious actions (or pass) this impulse "
        f"(no military/naval moves or cards/events affecting Ottoman), run `./his respond religious` "
        f"(else `./his respond sequential`), then execute your impulse immediately — no need to wait!"
        f"{first_recap_tail}"
    )

    if len(rel_powers) > 1:
        second = rel_powers[1]
        sec_hist = waiting_history if waiting_history is not None else active_history
        sec_recap = format_baton_recap(sec_hist, current_phase="action") if sec_hist else ""
        sec_recap_tail = f" || Prior impulses ({len(sec_hist)}): {sec_recap}" if sec_recap else ""
        out[second] = (
            f"[PARALLEL CHECK] {from_power} finished ({summary}). "
            f"Are you confident you will do ONLY religious actions (or pass) on your upcoming impulse "
            f"(even after {first}'s religious impulse; no military moves or cards/events affecting Ottoman)? "
            f"Reply `./his respond religious` or `./his respond sequential` so Ottoman can run in parallel. "
            f"Do NOT mutate board state until {first} hands you the baton."
            f"{sec_recap_tail}"
        )
    return out


def format_parallel_ottoman_message(
    *,
    rel_powers: List[str],
    religion_current: Optional[str],
    ottoman_history: List[dict],
    for_human: bool = False,
) -> str:
    """Build the parallel baton message waking Ottoman (or GM if Human plays Ottoman)."""
    rel_lbl = " & ".join(rel_powers)
    cur_note = f" ({religion_current} active now)" if religion_current else ""
    recap = format_baton_recap(ottoman_history, current_phase="action") if ottoman_history else ""
    recap_tail = f" || Prior impulses ({len(ottoman_history)}): {recap}" if recap else ""
    if for_human:
        return (
            f"[PARALLEL IMPULSE] {rel_lbl} confirmed religious-only impulses{cur_note}. "
            f"Next: Ottoman (Human) — can execute Ottoman impulse in parallel now!{recap_tail}"
        )
    return (
        f"[PARALLEL IMPULSE] {rel_lbl} confirmed religious-only impulses and are resolving in parallel{cur_note} — "
        f"take your Ottoman impulse now! (Avoid targeting Papacy/Protestant on-board until they finish; "
        f"if you must interact with them, pause to GM.) Run `./his next \"<summary>\"` when done — "
        f"baton will join with the religious lane before advancing.{recap_tail}"
    )


def _finalize_parallel_join(
    runtime: dict,
    par: dict,
    *,
    human_canon: Optional[str],
    hand_counts: Optional[Dict[str, int]],
    skip_empty: bool,
    pre_skipped: List[str],
    trigger_summary: str,
    now: float,
) -> dict:
    """Join completed religion & Ottoman parallel lanes in canonical order and advance past Ottoman."""
    outcomes = par.get("outcomes") or {}
    ott_out = outcomes.get("Ottoman")
    if isinstance(ott_out, dict):
        record_baton_entry(
            runtime,
            power="Ottoman",
            phase="action",
            summary=ott_out.get("summary") or "impulse complete",
            passed=bool(ott_out.get("passed", False)),
            auto_skipped=bool(ott_out.get("autoSkipped", False)),
            now=float(ott_out.get("ts") or now),
        )

    consec_passes = int(par.get("consecBeforeFork", 0) or 0)
    for p in ("Papacy", "Protestant", "Ottoman"):
        out_p = outcomes.get(p)
        if not isinstance(out_p, dict):
            continue
        consec_passes = (consec_passes + 1) if out_p.get("passed") else 0

    runtime["parallel"] = None
    runtime["impulsePassers"] = []
    runtime["phase"] = "action"
    reset_impulse_ledger(runtime)

    counts = hand_counts or {}
    post_skipped: List[str] = []
    next_power: Optional[str] = None
    phase_ended = consec_passes >= 6
    if not phase_ended:
        start_idx = MAJOR_POWERS.index("Ottoman")
        for offset in range(1, 7):
            cand = MAJOR_POWERS[(start_idx + offset) % 6]
            if cand == human_canon:
                next_power = cand
                break
            if skip_empty and (counts.get(cand, 1) == 0):
                post_skipped.append(cand)
                consec_passes += 1
                if consec_passes >= 6:
                    phase_ended = True
                    break
                continue
            next_power = cand
            break
    runtime["consecutivePasses"] = 0 if phase_ended else consec_passes

    for cand in post_skipped:
        record_baton_entry(
            runtime,
            power=cand,
            phase="action",
            summary="PASS (0 cards)",
            passed=True,
            auto_skipped=True,
            now=now,
        )

    set_active_power(runtime, None if phase_ended else next_power, phase="action", now=now)
    on_deck_power: Optional[str] = None
    on_deck_history: List[dict] = []
    if phase_ended:
        recent_history = get_recent_baton_history(runtime, phase="action", limit=6)
        runtime["onDeckPower"] = None
    else:
        recent_history = get_recent_baton_history(
            runtime,
            for_power=next_power,
            limit=DEFAULT_BATON_RECAP_LIMIT,
        )
        on_deck_power = compute_on_deck_power(
            active_power=next_power,
            phase="action",
            human_power=human_canon,
            hand_counts=hand_counts,
            skip_empty=skip_empty,
            consecutive_passes=consec_passes,
        )
        runtime["onDeckPower"] = on_deck_power
        if on_deck_power:
            on_deck_history = get_recent_baton_history(
                runtime,
                for_power=on_deck_power,
                limit=DEFAULT_BATON_RECAP_LIMIT,
            )

    all_skipped = list(pre_skipped) + post_skipped
    return {
        "phase": "action",
        "nextPower": next_power,
        "onDeckPower": on_deck_power,
        "onDeckHistory": on_deck_history,
        "phaseEnded": phase_ended,
        "skipped": all_skipped,
        "consecutivePasses": consec_passes,
        "summary": (ott_out.get("summary") if isinstance(ott_out, dict) else trigger_summary) or trigger_summary,
        "recentHistory": recent_history,
        "parallelJoined": True,
        "parallelWaiting": None,
        "parallelOutcomes": outcomes,
    }


def advance_baton(
    runtime: dict,
    *,
    from_power: str,
    phase: str,
    passed: bool,
    human_power: Optional[str],
    hand_counts: Optional[Dict[str, int]] = None,
    skip_empty: bool = True,
    summary: Optional[str] = None,
    now: Optional[float] = None,
) -> dict:
    """
    Advance the baton from `from_power` across `spring`, `dow`, or `action` phase.
    Handles active dual-lane parallel execution (`Papacy`/`Protestant` || `Ottoman`)
    and live `parallel_check` barriers cleanly, records `from_power`'s summary (and any
    0-card auto-skips) into the rolling `batonHistory`, clears lane/impulse state,
    tracks consecutive passes, and returns the transition summary + accumulated recap.
    """
    norm_phase = (phase or "action").strip().lower()
    if norm_phase not in ("action", "spring", "dow"):
        raise ValueError(f"Unsupported phase '{phase}': expected 'action', 'spring', or 'dow'")

    from_canon = normalize_role(from_power)
    if not from_canon or from_canon not in MAJOR_POWERS:
        raise ValueError(f"Unknown major power '{from_power}'")
    human_canon = normalize_role(human_power) if human_power else None
    cur_now = time.time() if now is None else float(now)

    # Active dual-lane parallel mode (Action Phase: Papacy/Protestant || Ottoman)
    par = runtime.get("parallel")
    if norm_phase == "action" and isinstance(par, dict):
        rel = par.get("religion") or {}
        ott = par.get("ottoman") or {}
        outcomes = par.setdefault("outcomes", {})
        impulses = par.setdefault("impulses", {})
        counts = hand_counts or {}

        if not rel.get("done") and rel.get("current") == from_canon:
            prev_impulse = dict(get_impulse_ledger(runtime, from_canon) or {})
            recorded = record_baton_entry(
                runtime,
                power=from_canon,
                phase="action",
                summary=summary,
                passed=bool(passed),
                auto_skipped=False,
                impulse=prev_impulse,
                now=cur_now,
            )
            outcomes[from_canon] = {
                "power": from_canon,
                "summary": recorded["summary"],
                "passed": bool(passed),
                "autoSkipped": False,
                "ts": cur_now,
            }
            impulses.pop(from_canon, None)
            rel["impulsePassers"] = []

            skipped_rel: List[str] = []
            next_rel: Optional[str] = None
            if from_canon == "Papacy" and "Protestant" not in outcomes:
                rel_order = rel.get("order") or list(RELIGION_PARALLEL_POWERS)
                prot_zero = (
                    "Protestant" not in rel_order
                    or (skip_empty and human_canon != "Protestant" and counts.get("Protestant", 1) == 0)
                )
                if prot_zero:
                    skipped_rel.append("Protestant")
                    record_baton_entry(
                        runtime,
                        power="Protestant",
                        phase="action",
                        summary="PASS (0 cards)",
                        passed=True,
                        auto_skipped=True,
                        now=cur_now,
                    )
                    outcomes["Protestant"] = {
                        "power": "Protestant",
                        "summary": "PASS (0 cards)",
                        "passed": True,
                        "autoSkipped": True,
                        "ts": cur_now,
                    }
                else:
                    next_rel = "Protestant"

            if next_rel:
                rel["current"] = next_rel
                rel["since"] = cur_now
                rel["paused"] = False
                impulses[next_rel] = default_impulse_ledger(next_rel)
                _sync_primary_active_from_parallel(runtime)
                recent_history = get_recent_baton_history(
                    runtime,
                    for_power=next_rel,
                    limit=DEFAULT_BATON_RECAP_LIMIT,
                )
                return {
                    "phase": "action",
                    "nextPower": next_rel,
                    "onDeckPower": None,
                    "onDeckHistory": [],
                    "phaseEnded": False,
                    "skipped": skipped_rel,
                    "consecutivePasses": int(runtime.get("consecutivePasses", 0) or 0),
                    "summary": recorded["summary"],
                    "recentHistory": recent_history,
                    "parallelLane": "religion",
                    "parallelWaiting": None,
                    "parallelJoined": False,
                }

            rel["current"] = None
            rel["since"] = None
            rel["paused"] = False
            rel["done"] = True
            if not ott.get("done"):
                _sync_primary_active_from_parallel(runtime)
                return {
                    "phase": "action",
                    "nextPower": None,
                    "onDeckPower": None,
                    "onDeckHistory": [],
                    "phaseEnded": False,
                    "skipped": skipped_rel,
                    "consecutivePasses": int(runtime.get("consecutivePasses", 0) or 0),
                    "summary": recorded["summary"],
                    "recentHistory": [],
                    "parallelLane": "religion",
                    "parallelWaiting": ott.get("current") or "Ottoman",
                    "parallelJoined": False,
                }
            return _finalize_parallel_join(
                runtime,
                par,
                human_canon=human_canon,
                hand_counts=hand_counts,
                skip_empty=skip_empty,
                pre_skipped=skipped_rel,
                trigger_summary=recorded["summary"],
                now=cur_now,
            )

        if from_canon == "Ottoman" and not ott.get("done") and ott.get("current") == "Ottoman":
            prev_impulse = dict(get_impulse_ledger(runtime, "Ottoman") or {})
            clean_sum = clean_baton_summary(
                summary,
                power="Ottoman",
                phase="action",
                passed=bool(passed),
                impulse=prev_impulse,
            )
            outcomes["Ottoman"] = {
                "power": "Ottoman",
                "summary": clean_sum,
                "passed": bool(passed),
                "autoSkipped": False,
                "ts": cur_now,
            }
            impulses.pop("Ottoman", None)
            ott["impulsePassers"] = []
            ott["current"] = None
            ott["since"] = None
            ott["paused"] = False
            ott["done"] = True
            if not rel.get("done"):
                _sync_primary_active_from_parallel(runtime)
                return {
                    "phase": "action",
                    "nextPower": None,
                    "onDeckPower": None,
                    "onDeckHistory": [],
                    "phaseEnded": False,
                    "skipped": [],
                    "consecutivePasses": int(runtime.get("consecutivePasses", 0) or 0),
                    "summary": clean_sum,
                    "recentHistory": [],
                    "parallelLane": "ottoman",
                    "parallelWaiting": rel.get("current") or "Papacy/Protestant",
                    "parallelJoined": False,
                }
            return _finalize_parallel_join(
                runtime,
                par,
                human_canon=human_canon,
                hand_counts=hand_counts,
                skip_empty=skip_empty,
                pre_skipped=[],
                trigger_summary=clean_sum,
                now=cur_now,
            )

        # Fallback (e.g. forced out-of-order baton): clear stale parallel state before proceeding
        runtime["parallel"] = None
    elif isinstance(par, dict):
        runtime["parallel"] = None

    prev_impulse = dict(runtime.get("impulse") or {})
    recorded = record_baton_entry(
        runtime,
        power=from_canon,
        phase=norm_phase,
        summary=summary,
        passed=bool(passed),
        auto_skipped=False,
        impulse=prev_impulse,
        now=cur_now,
    )

    runtime["impulsePassers"] = []
    runtime["phase"] = norm_phase
    reset_impulse_ledger(runtime)

    skipped: List[str] = []
    next_power: Optional[str] = None
    phase_ended = False
    consec_before_religion: Optional[int] = None

    if norm_phase in ("spring", "dow"):
        order = [p for p in MAJOR_POWERS if not (norm_phase == "spring" and p == "Protestant")]
        idx = order.index(from_canon) if from_canon in order else -1
        phase_ended = (idx == -1) or (idx + 1 >= len(order))
        next_power = None if phase_ended else order[idx + 1]
        consec_passes = 0
        runtime["consecutivePasses"] = 0
    else:
        consec_passes = int(runtime.get("consecutivePasses", 0) or 0)
        consec_passes = (consec_passes + 1) if passed else 0
        counts = hand_counts or {}
        start_idx = MAJOR_POWERS.index(from_canon)
        phase_ended = consec_passes >= 6
        if not phase_ended:
            for offset in range(1, 7):
                cand = MAJOR_POWERS[(start_idx + offset) % 6]
                if cand == "Papacy" and consec_before_religion is None and from_canon not in RELIGION_PARALLEL_POWERS:
                    consec_before_religion = consec_passes
                if cand == human_canon:
                    next_power = cand
                    break
                if skip_empty and (counts.get(cand, 1) == 0):
                    skipped.append(cand)
                    consec_passes += 1
                    if consec_passes >= 6:
                        phase_ended = True
                        break
                    continue
                next_power = cand
                break
        runtime["consecutivePasses"] = 0 if phase_ended else consec_passes

    for cand in skipped:
        record_baton_entry(
            runtime,
            power=cand,
            phase=norm_phase,
            summary="PASS (0 cards)",
            passed=True,
            auto_skipped=True,
            now=cur_now,
        )

    set_active_power(runtime, None if phase_ended else next_power, phase=norm_phase, now=cur_now)

    # Reconcile any live `parallel_check` barrier when Papacy/Protestant advances sequentially
    parallel_auto_activated: Optional[dict] = None
    parallel_check_pending: List[str] = []
    parallel_check_cancelled: Optional[str] = None
    pcheck = get_live_barrier(runtime, PARALLEL_CHECK_OWNER, now=cur_now)
    if pcheck is not None and pcheck.get("kind") == "parallel_check":
        if norm_phase == "action" and from_canon == "Papacy" and not phase_ended and next_power == "Protestant":
            papacy_reply = str((pcheck.get("replies") or {}).get("Papacy") or "")
            papacy_confirmed = (parse_parallel_check_reply(papacy_reply) == "religious") or bool(passed)
            if papacy_confirmed:
                meta = pcheck.setdefault("meta", {})
                outcomes_map = meta.setdefault("outcomes", {})
                outcomes_map["Papacy"] = {
                    "power": "Papacy",
                    "summary": recorded["summary"],
                    "passed": bool(passed),
                    "autoSkipped": False,
                    "ts": cur_now,
                }
                pend = list(pcheck.get("pending") or [])
                if "Papacy" in pend:
                    pend.remove("Papacy")
                    pcheck["pending"] = pend
                    pcheck.setdefault("replies", {})["Papacy"] = "[RELIGIOUS] (passed)"
                if not pend:
                    parallel_auto_activated = _activate_parallel_from_check(runtime, pcheck, now=cur_now)
                else:
                    parallel_check_pending = pend
            else:
                runtime.setdefault("barriers", {}).pop(PARALLEL_CHECK_OWNER, None)
                parallel_check_cancelled = "Papacy finished without confirming religious-only"
        else:
            runtime.setdefault("barriers", {}).pop(PARALLEL_CHECK_OWNER, None)
            if from_canon == "Protestant":
                parallel_check_cancelled = "Protestant finished sequentially"

    on_deck_power: Optional[str] = None
    on_deck_history: List[dict] = []
    if phase_ended:
        recent_history = get_recent_baton_history(runtime, phase=norm_phase, limit=6)
        runtime["onDeckPower"] = None
    else:
        recent_history = get_recent_baton_history(
            runtime,
            for_power=next_power,
            limit=DEFAULT_BATON_RECAP_LIMIT,
        )
        if parallel_auto_activated is None:
            on_deck_power = compute_on_deck_power(
                active_power=next_power,
                phase=norm_phase,
                human_power=human_canon,
                hand_counts=hand_counts,
                skip_empty=skip_empty,
                consecutive_passes=consec_passes,
            )
            runtime["onDeckPower"] = on_deck_power
            if on_deck_power:
                on_deck_history = get_recent_baton_history(
                    runtime,
                    for_power=on_deck_power,
                    limit=DEFAULT_BATON_RECAP_LIMIT,
                )
    return {
        "phase": norm_phase,
        "nextPower": next_power,
        "onDeckPower": on_deck_power,
        "onDeckHistory": on_deck_history,
        "phaseEnded": phase_ended,
        "skipped": skipped,
        "consecutivePasses": consec_passes,
        "consecBeforeReligion": consec_before_religion,
        "summary": recorded["summary"],
        "recentHistory": recent_history,
        "parallelJoined": False,
        "parallelWaiting": None,
        "parallelAutoActivated": parallel_auto_activated,
        "parallelCheckPending": parallel_check_pending,
        "parallelCheckCancelled": parallel_check_cancelled,
    }


def plan_baton_handoff(
    runtime: dict,
    *,
    from_power: str,
    phase: str,
    passed: bool,
    human_power: Optional[str],
    panes: Dict[str, str],
    hand_counts: Optional[Dict[str, int]],
    summary: Optional[str] = None,
    parallel_religion_enabled: bool = True,
    on_deck_enabled: bool = True,
    on_deck_depth: int = DEFAULT_ON_DECK_DEPTH,
    skip_empty: bool = True,
    now: Optional[float] = None,
) -> dict:
    """
    Shared baton handoff planner used by both `./his next` and `chat_watcher.py` Human `/done`/`/pass`:
      1. Calls `advance_baton(...)`
      2. Opens a post-France religious-only `[PARALLEL CHECK]` if eligible
      3. Consumes & plans `[ON-DECK]` off-turn pre-thinking dispatches.
    Mutates `runtime` in place (caller saves under `runtime_lock`).
    """
    baton = advance_baton(
        runtime,
        from_power=from_power,
        phase=phase,
        passed=passed,
        human_power=human_power,
        hand_counts=hand_counts,
        skip_empty=skip_empty,
        summary=summary,
        now=now,
    )
    parallel_check_msgs: Dict[str, str] = {}
    parallel_check_powers: List[str] = []
    if (
        not baton.get("parallelJoined")
        and not baton.get("parallelWaiting")
        and not baton.get("parallelLane")
        and not baton.get("parallelAutoActivated")
    ):
        can_par, rel_powers = can_open_parallel_religion_check(
            phase=phase,
            from_power=from_power,
            next_power=baton["nextPower"],
            phase_ended=baton["phaseEnded"],
            consecutive_passes=baton["consecutivePasses"],
            human_power=human_power,
            panes=panes,
            hand_counts=hand_counts,
            enabled=parallel_religion_enabled,
        )
        if can_par:
            consec_before = (
                baton["consecBeforeReligion"]
                if baton.get("consecBeforeReligion") is not None
                else baton["consecutivePasses"]
            )
            open_parallel_religion_check(
                runtime,
                from_power=from_power,
                rel_powers=rel_powers,
                consec_before_fork=consec_before,
                pre_skipped=baton["skipped"],
                hand_counts=hand_counts,
                now=now,
            )
            runtime["onDeckPower"] = None
            parallel_check_powers = rel_powers
            waiting_hist = (
                get_recent_baton_history(runtime, for_power=rel_powers[1], limit=DEFAULT_BATON_RECAP_LIMIT)
                if len(rel_powers) > 1
                else None
            )
            parallel_check_msgs = format_parallel_check_messages(
                from_power=from_power,
                summary=baton["summary"],
                rel_powers=rel_powers,
                skipped=baton["skipped"],
                active_history=baton.get("recentHistory") or [],
                waiting_history=waiting_hist,
            )

    on_deck_deliveries: List[Tuple[str, str, str]] = []
    if baton.get("nextPower"):
        consume_on_deck_prepped(runtime, baton["nextPower"], phase=phase)
    if baton.get("parallelAutoActivated"):
        consume_on_deck_prepped(runtime, "Ottoman", phase="action")
        if on_deck_enabled:
            on_deck_deliveries = plan_on_deck_dispatches(
                runtime,
                anchor_power="Ottoman",
                active_label="Papacy/Protestant || Ottoman",
                phase="action",
                human_power=human_power,
                panes=panes,
                hand_counts=hand_counts,
                consecutive_passes=0,
                depth=on_deck_depth,
                exclude_powers=("Papacy", "Protestant", "Ottoman"),
            )
    elif (
        on_deck_enabled
        and not baton["phaseEnded"]
        and not parallel_check_msgs
        and not baton.get("parallelWaiting")
        and not baton.get("parallelLane")
        and baton.get("nextPower")
        and baton["nextPower"] != human_power
        and baton["nextPower"] in panes
    ):
        on_deck_deliveries = plan_on_deck_dispatches(
            runtime,
            anchor_power=baton["nextPower"],
            active_label=baton["nextPower"],
            phase=phase,
            human_power=human_power,
            panes=panes,
            hand_counts=hand_counts,
            consecutive_passes=baton["consecutivePasses"],
            depth=on_deck_depth,
        )

    return {
        "baton": baton,
        "parallelCheckPowers": parallel_check_powers,
        "parallelCheckMsgs": parallel_check_msgs,
        "onDeckDeliveries": on_deck_deliveries,
    }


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


def find_pending_barrier_for_role(
    runtime: dict,
    role: str,
    now: Optional[float] = None,
) -> Optional[Tuple[str, dict]]:
    """
    Find the most relevant live barrier waiting on `role` (preferring `react` barriers
    over `poll` barriers, newest first). Returns `(owner, barrier)` or `None`.
    """
    barriers = runtime.get("barriers")
    if not isinstance(barriers, dict):
        return None
    canon = normalize_role(role) or role
    cur = time.time() if now is None else now
    matches: List[Tuple[int, float, str, dict]] = []
    for owner, barrier in barriers.items():
        if _is_barrier_expired(barrier, cur):
            continue
        pending = barrier.get("pending") or []
        if canon in pending:
            bkind = barrier.get("kind")
            prio = 0 if bkind == "react" else (1 if bkind == "parallel_check" else 2)
            created = float(barrier.get("createdAt") or 0.0)
            matches.append((prio, -created, owner, barrier))
    if not matches:
        return None
    matches.sort(key=lambda x: (x[0], x[1]))
    _, _, owner, barrier = matches[0]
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
    event_card: Optional[str] = None,
    explicit_targets: Optional[List[str]] = None,
    secret_targets: Optional[List[str]] = None,
    mask_secret_passes: bool = False,
    interrupt_on_action: bool = False,
    sync_wait: bool = False,
    meta: Optional[dict] = None,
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
        "eventCard": event_card,
        "explicitTargets": list(explicit_targets if explicit_targets is not None else order),
        "secretTargets": list(secret_targets or []),
        "maskSecretPasses": bool(mask_secret_passes),
        "order": list(order),
        "pending": list(order),
        "replies": {},
        "interruptOnAction": bool(interrupt_on_action),
        "interrupted": False,
        "syncWait": bool(sync_wait),
        "createdAt": cur,
        "expiresAt": cur + timeout_sec,
    }
    if meta is not None:
        barrier["meta"] = dict(meta)
    barriers[owner] = barrier
    if sync_wait:
        sync_res = runtime.setdefault("syncBarrierResults", {})
        if isinstance(sync_res, dict):
            sync_res.pop(owner, None)
    return barrier, replaced


def pop_sync_barrier_result(runtime: dict, owner: str) -> Optional[dict]:
    """Pop and return a completed synchronous barrier result for `owner`, if ready."""
    sync_res = runtime.get("syncBarrierResults")
    if not isinstance(sync_res, dict) or owner not in sync_res:
        return None
    val = sync_res.pop(owner, None)
    return val if isinstance(val, dict) else None


def clear_barrier_sync_wait(runtime: dict, owner: str) -> bool:
    """Disable `syncWait` on a still-live barrier (falling back cleanly to async tmux delivery)."""
    barriers = runtime.get("barriers")
    if not isinstance(barriers, dict):
        return False
    b = barriers.get(owner)
    if isinstance(b, dict) and b.get("syncWait"):
        b["syncWait"] = False
        return True
    return False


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
        add_impulse_passer(runtime, owner, sender)

    mask_secret = bool(raw_barrier.get("maskSecretPasses", kind == "react"))
    default_label = "active reaction" if kind == "react" else "active poll"
    label = raw_barrier.get("label") or default_label
    interrupt_on_action = bool(raw_barrier.get("interruptOnAction", False))
    is_pass = is_pass_reply(message)
    total = len(raw_barrier.get("order") or [])
    got = len(replies)

    def _refresh_owner_since() -> None:
        if kind != "react":
            return
        found_lane = _parallel_lane_for(runtime, owner)
        if found_lane is not None and not found_lane[1].get("paused"):
            found_lane[1]["since"] = cur
        if runtime.get("activePower") == owner:
            runtime["activeSince"] = cur

    if not pending:
        barriers.pop(owner, None)
        _refresh_owner_since()
        if (
            kind == "react"
            and raw_barrier.get("trigger") == "event"
            and raw_barrier.get("eventCard")
            and all(is_pass_reply(txt) for txt in replies.values())
        ):
            imp = get_impulse_ledger(runtime, owner if owner in MAJOR_POWERS else None)
            if not isinstance(imp, dict):
                imp = default_impulse_ledger(owner if owner in MAJOR_POWERS else None)
            imp["eventReactCleared"] = str(raw_barrier["eventCard"])
            save_impulse_ledger(runtime, owner if owner in MAJOR_POWERS else None, imp)
        if raw_barrier.get("interrupted") and is_pass:
            if mask_secret:
                status_msg = f"Recorded final [PASS] for reaction '{label}'."
            else:
                status_msg = f"Recorded final [PASS] for already-interrupted poll '{label}' ({got}/{total})."
            return True, None, status_msg, True
        complete_prefix = "REACT COMPLETE" if kind == "react" else "POLL COMPLETE"
        summary = format_barrier_summary(raw_barrier, prefix=complete_prefix)
        all_passed = all(is_pass_reply(txt) for txt in replies.values())
        if raw_barrier.get("syncWait"):
            runtime.setdefault("syncBarrierResults", {})[owner] = {
                "kind": kind,
                "label": label,
                "status": "all_clear" if all_passed else "interrupted",
                "summary": summary,
                "allPassed": all_passed,
                "ts": cur,
            }
            status_msg = f"Recorded final reply for '{label}' — returned to waiting {owner}."
            return True, None, status_msg, True
        status_msg = f"Recorded final reply for '{label}' — summary delivered to {owner}."
        return True, (owner, summary), status_msg, True

    if interrupt_on_action and not is_pass:
        raw_barrier["interrupted"] = True
        barriers[owner] = raw_barrier
        _refresh_owner_since()
        interrupt_prefix = "REACT INTERRUPT" if kind == "react" else "POLL INTERRUPT"
        summary = format_barrier_summary(raw_barrier, prefix=interrupt_prefix)
        if raw_barrier.get("syncWait"):
            raw_barrier["syncWait"] = False
            runtime.setdefault("syncBarrierResults", {})[owner] = {
                "kind": kind,
                "label": label,
                "status": "interrupted",
                "summary": summary,
                "allPassed": False,
                "ts": cur,
            }
            status_msg = f"Recorded reply for '{label}' — interrupt returned to waiting {owner}."
            return True, None, status_msg, True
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
