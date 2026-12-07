"""HTTP bridge client, dice parsing, silent chat narration, hand-count lookup, and checkpoint helpers."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from .runtime import MAJOR_POWERS, repo_root


DEFAULT_URL = "http://127.0.0.1:18421"

_DICE_ROLL_RE = re.compile(r"rolls?\s+\d+\s*d\d+[^:]*:\s*([0-9,\s]+)", re.IGNORECASE)
_DICE_FALLBACK_RE = re.compile(r"=\s*([\d,\s]+)")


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
        try:
            raw = e.read().decode("utf-8", errors="replace")
            return e.code, _parse_json_body(raw)
        finally:
            e.close()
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


def parse_dice_results(new_log_lines: List[str]) -> List[int]:
    """
    Parse dice integers from VASSAL Chatter lines.
    Matches VASSAL's `rolls? N dM ...: x, y` first, falling back to `= x, y`
    only when a line does not match the primary pattern.
    """
    dice: List[int] = []
    for line in new_log_lines or []:
        text = str(line)
        m = _DICE_ROLL_RE.search(text)
        if m:
            dice.extend(int(x) for x in re.findall(r"\d+", m.group(1)))
            continue
        m_fb = _DICE_FALLBACK_RE.search(text)
        if m_fb:
            nums = [int(x) for x in re.findall(r"\d+", m_fb.group(1))]
            if nums:
                dice.extend(nums)
    return dice


def roll_vassal_dice(
    base_url: str,
    count: Optional[int] = None,
    *,
    actor: Optional[str] = None,
    label: Optional[str] = None,
    button: Optional[str] = None,
    timeout: float = 25.0,
) -> Dict[str, Any]:
    """
    Roll native VASSAL dice via `POST /api/dice/roll` and parse rolled dice from `newLogLines`.

    Pass either `count` (`1..50` d6, defaults to `1` when neither `count` nor `button` is given)
    or a non-prompt `button` name, plus optional `actor` and `label` (omitted when empty/None).
    Returns the bridge response dict augmented with `"dice": List[int]` and `"newLogLines": List[str]`.
    """
    if button is not None and count is not None:
        raise ValueError("Pass either 'count' or 'button', not both.")
    payload: Dict[str, Any] = {}
    if actor:
        payload["actor"] = actor
    if button is not None:
        clean_btn = str(button).strip()
        if not clean_btn:
            raise ValueError("Dice button name cannot be empty.")
        payload["button"] = clean_btn
    else:
        n = 1 if count is None else count
        if isinstance(n, bool) or not isinstance(n, int) or n < 1 or n > 50:
            raise ValueError(f"Dice count must be an integer between 1 and 50 (got {n!r}).")
        payload["count"] = n
    if label:
        payload["label"] = label

    resp = http_post_json(base_url, "/api/dice/roll", payload, timeout=timeout)
    if resp.get("ok") is False:
        raise BridgeHttpError(200, resp, str(resp.get("error") or "Dice roll failed"))
    lines = list(resp.get("newLogLines") or [])
    return {
        **resp,
        "dice": parse_dice_results(lines),
        "newLogLines": lines,
    }


def post_act_silent(base_url: str, actor: str, msg: str) -> None:
    """Post an `[ACT]`-prefixed silent narration line to VASSAL chat best-effort."""
    try:
        clean = msg if msg.lstrip().upper().startswith(("[ACT]", "[INFO]", "[LOG]")) else f"[ACT] {msg}"
        http_request_status("POST", base_url, "/api/chat", payload={"actor": actor, "message": clean}, timeout=5.0)
    except Exception:
        pass


def fetch_hand_counts(base_url: str, viewer: str = "gm", timeout: float = 5.0) -> Dict[str, int]:
    """
    Return `{power: card_count}` by inspecting `/api/health` (`handCounts`),
    falling back to `/api/state?maps=none` when health counts are missing or incomplete.
    """
    hand_counts: Dict[str, int] = {}
    try:
        code, health = http_request_status("GET", base_url, "/api/health", timeout=timeout)
        raw_counts = health.get("handCounts") if (code == 200 and health.get("ok")) else None
        if isinstance(raw_counts, dict) and raw_counts:
            for p in MAJOR_POWERS:
                cnt = raw_counts.get(p)
                if isinstance(cnt, int) and not isinstance(cnt, bool):
                    hand_counts[p] = cnt
    except Exception:
        pass

    if len(hand_counts) < len(MAJOR_POWERS):
        try:
            code, state = http_request_status(
                "GET",
                base_url,
                "/api/state",
                params={"viewer": viewer, "maps": "none"},
                timeout=timeout,
            )
            if code == 200 and state.get("ok"):
                hands = state.get("hands") or {}
                for p in MAJOR_POWERS:
                    cnt = (hands.get(p) or {}).get("count")
                    if isinstance(cnt, int) and not isinstance(cnt, bool):
                        hand_counts[p] = cnt
        except Exception:
            pass
    return hand_counts
