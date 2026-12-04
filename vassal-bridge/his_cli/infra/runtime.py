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


# ==================== Shared Runtime, Diplomacy, Baton & Barrier Helpers ====================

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
        "freeBuildKind": None,
        "freeBuildRemaining": 0,
        "freeBuildCard": None,
        "overrides": [],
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
    imp = rt.get("impulse")
    if not isinstance(imp, dict):
        imp = default_impulse_ledger()
    else:
        raw_pd = imp.get("pendingDebate")
        imp = {
            "power": imp.get("power"),
            "card": imp.get("card"),
            "cardMode": imp.get("cardMode"),
            "cpBudget": imp.get("cpBudget"),
            "cpSpent": int(imp.get("cpSpent") or 0),
            "refoSpaces": list(imp.get("refoSpaces") or []),
            "refoAttemptsRemaining": int(imp.get("refoAttemptsRemaining") or 0),
            "refoTargetZone": imp.get("refoTargetZone"),
            "refoBonusDice": int(imp.get("refoBonusDice") or 0),
            "refoDieMod": int(imp.get("refoDieMod") or 0),
            "refoBundleSide": imp.get("refoBundleSide"),
            "refoBundleSource": imp.get("refoBundleSource"),
            "refoDebater": imp.get("refoDebater"),
            "carlstadtActive": bool(imp.get("carlstadtActive", False)),
            "tetzelActive": bool(imp.get("tetzelActive", False)),
            "pendingDebate": dict(raw_pd) if isinstance(raw_pd, dict) else None,
            "lastDebateRound1": list(imp.get("lastDebateRound1") or []),
            "eventReactCleared": imp.get("eventReactCleared"),
            "combatCards": list(imp.get("combatCards") or []),
            "navalMovedIds": list(imp.get("navalMovedIds") or []),
            "freeBuildKind": imp.get("freeBuildKind"),
            "freeBuildRemaining": int(imp.get("freeBuildRemaining") or 0),
            "freeBuildCard": imp.get("freeBuildCard"),
            "overrides": list(imp.get("overrides") or []),
        }
    rt["impulse"] = imp
    return rt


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
    active = runtime.get("activePower")
    cur_imp = runtime.get("impulse") if isinstance(runtime.get("impulse"), dict) else {}
    if (active and active != power) or (
        "here i stand" in norm_key(card_title)
        and cur_imp.get("power")
        and cur_imp.get("power") != power
        and cur_imp.get("card")
    ):
        return record_combat_card(runtime, power, card_title)
    imp = runtime.get("impulse")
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
    runtime["impulse"] = imp
    return imp


def record_combat_card(
    runtime: dict,
    power: str,
    card_title: str,
) -> dict:
    """Record a Response, Combat, or off-turn card played during the active impulse without overwriting the impulse card."""
    imp = runtime.get("impulse")
    if not isinstance(imp, dict):
        imp = default_impulse_ledger(runtime.get("activePower"))
    cards = list(imp.get("combatCards") or [])
    cards.append({"power": power, "card": card_title})
    imp["combatCards"] = cards
    runtime["impulse"] = imp
    return imp


def record_impulse_cp(
    runtime: dict,
    power: str,
    cp_delta: int,
    *,
    clear_naval_move: bool = True,
) -> Tuple[dict, Optional[str]]:
    imp = runtime.get("impulse")
    if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != power):
        imp = default_impulse_ledger(power)
    imp["power"] = power
    imp["cpSpent"] = int(imp.get("cpSpent") or 0) + int(cp_delta)
    if clear_naval_move:
        imp["navalMovedIds"] = []
    runtime["impulse"] = imp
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
    """Append an audited rule override entry into `runtime['impulse']['overrides']`."""
    imp = runtime.get("impulse")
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
    runtime["impulse"] = imp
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


def compute_on_deck_power(
    *,
    active_power: Optional[str],
    phase: str,
    human_power: Optional[str],
    hand_counts: Optional[Dict[str, int]] = None,
    skip_empty: bool = True,
    consecutive_passes: int = 0,
) -> Optional[str]:
    """
    Determine the next AI power immediately following `active_power` in Impulse Order so it
    can start read-only preparation one impulse ahead.

    Returns None if:
    - `active_power` is missing or not a major power,
    - `phase` is `spring` or `dow` and the round ends after `active_power`,
    - `phase` is `action` and `consecutive_passes >= 5` (phase is likely about to end),
    - the immediate next non-0-card power is the Human (Human prepares in VASSAL GUI,
      and the AI after Human gets `[ON-DECK]` once Human's impulse begins), or
    - no other eligible AI power remains.
    """
    norm_phase = (phase or "action").strip().lower()
    if norm_phase not in ("action", "spring", "dow"):
        return None
    active_canon = normalize_role(active_power) if active_power else None
    if not active_canon or active_canon not in MAJOR_POWERS:
        return None
    human_canon = normalize_role(human_power) if human_power else None

    if norm_phase in ("spring", "dow"):
        order = [p for p in MAJOR_POWERS if not (norm_phase == "spring" and p == "Protestant")]
        if active_canon not in order:
            return None
        idx = order.index(active_canon)
        if idx + 1 >= len(order):
            return None
        cand = order[idx + 1]
        return None if cand == human_canon else cand

    if int(consecutive_passes or 0) >= 5:
        return None
    counts = hand_counts or {}
    start_idx = MAJOR_POWERS.index(active_canon)
    for offset in range(1, 6):
        cand = MAJOR_POWERS[(start_idx + offset) % 6]
        if cand == active_canon:
            return None
        if cand == human_canon:
            return None
        if skip_empty and (counts.get(cand, 1) == 0):
            continue
        return cand
    return None


def format_on_deck_message(
    *,
    active_power: str,
    on_deck_power: str,
    phase: str,
    recent_history: Optional[List[dict]] = None,
) -> str:
    """Format the off-board `[ON-DECK]` read-only prep ping for the next AI power."""
    norm_phase = (phase or "action").strip().lower()
    if norm_phase == "spring":
        body = (
            f"{active_power} is doing Spring Deployment now; you are next. "
            f"Start read-only prep now (`./his sitrep`, `./his spring-targets`, `./his forces`) "
            f"so you can deploy immediately when `@{on_deck_power} ... Your Spring Deployment!` arrives."
        )
    elif norm_phase == "dow":
        body = (
            f"{active_power} is doing Declarations of War now; you are next. "
            f"Start read-only prep now (`./his sitrep`, `./his status`) "
            f"so you can act immediately when `@{on_deck_power} ... Your Declarations of War!` arrives."
        )
    else:
        body = (
            f"{active_power} is taking their impulse now; you are next. "
            f"Start read-only impulse prep now (`./his sitrep`, hand/forces/reach/rules) and plan your card + contingencies "
            f"so you can execute immediately when `@{on_deck_power} ... Your impulse!` arrives."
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
    Records `from_power`'s summary (and any 0-card auto-skips) into the rolling
    `batonHistory`, clears `impulsePassers` and the impulse ledger, tracks consecutive
    passes, updates `runtime`, and returns the transition summary + accumulated recap.
    """
    norm_phase = (phase or "action").strip().lower()
    if norm_phase not in ("action", "spring", "dow"):
        raise ValueError(f"Unsupported phase '{phase}': expected 'action', 'spring', or 'dow'")

    from_canon = normalize_role(from_power)
    if not from_canon or from_canon not in MAJOR_POWERS:
        raise ValueError(f"Unknown major power '{from_power}'")
    human_canon = normalize_role(human_power) if human_power else None
    cur_now = time.time() if now is None else float(now)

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
        "summary": recorded["summary"],
        "recentHistory": recent_history,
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
            prio = 0 if barrier.get("kind") == "react" else 1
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
        if kind == "react" and runtime.get("activePower") == owner:
            runtime["activeSince"] = cur
        if (
            kind == "react"
            and raw_barrier.get("trigger") == "event"
            and raw_barrier.get("eventCard")
            and all(is_pass_reply(txt) for txt in replies.values())
        ):
            imp = runtime.get("impulse")
            if not isinstance(imp, dict):
                imp = default_impulse_ledger(owner if owner in MAJOR_POWERS else None)
            imp["eventReactCleared"] = str(raw_barrier["eventCard"])
            runtime["impulse"] = imp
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
        if kind == "react" and runtime.get("activePower") == owner:
            runtime["activeSince"] = cur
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
