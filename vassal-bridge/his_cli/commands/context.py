"""Shared CLI context, actor/checkpoint resolution, electorate deployment, and formatters."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
import re
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from his_cli.domain import (
    MINOR_POWERS,
    card_meta_index,
    format_validation_lines,
    get_space_lookup,
    load_map_json,
    load_tables_json,
    plan_electorate_deploy,
    resolve_space_name,
    sea_zone_move_payload,
)
from his_cli.infra import (
    DEFAULT_BATON_RECAP_LIMIT,
    MAJOR_POWERS,
    RELIGION_PARALLEL_POWERS,
    append_chronicle_event,
    diplomacy_remaining_seconds,
    find_live_barrier_by_kind,
    format_baton_recap,
    format_duration,
    get_active_powers,
    get_impulse_ledger,
    get_recent_baton_history,
    http_get_json,
    http_post_json,
    is_power_active,
    load_runtime,
    load_session,
    norm_key,
    normalize_power,
    normalize_role,
    post_act_silent,
    record_override_audit,
    repo_root,
    resolve_session_path,
    sanitize_single_line,
    update_impulse_runtime,
)

NON_RELIGIOUS_PARALLEL_VERBS = {
    "march",
    "transport",
    "sail",
    "build",
    "assault",
    "piracy",
    "capture-key",
    "capture key",
    "control unfortified space",
    "foreign-war build",
    "fight foreign war",
}


SubparserAdder = Callable[..., argparse.ArgumentParser]


@dataclass
class CliContext:
    """Resolved per-invocation CLI runtime context passed to all command handlers."""

    base_url: str
    viewer: str
    caller_role: Optional[str]
    actor: str
    session: dict
    session_path: Optional[str]
    as_json: bool
    config_path: Optional[str]
    caller_source: Optional[str] = None


def resolve_base_url(args: argparse.Namespace, session: dict, default_url: str) -> str:
    """Resolve bridge base URL from `--url`, session manifest, or default."""
    if getattr(args, "url", None):
        return str(args.url).rstrip("/")
    if session.get("url"):
        return str(session["url"]).rstrip("/")
    return default_url


def resolve_viewer(args: argparse.Namespace, caller_role: Optional[str]) -> str:
    """Resolve visibility viewer, blocking `omni` to respect fog-of-war."""
    explicit = getattr(args, "viewer", None)
    if explicit:
        if norm_key(explicit) == "omni":
            raise PermissionError("Refusing to use viewer=omni from ./his (respect fog-of-war).")
        norm = normalize_role(explicit)
        return norm or explicit
    if caller_role and caller_role in MAJOR_POWERS:
        return caller_role
    return "gm"


def resolve_default_actor(caller_role: Optional[str], viewer: str) -> str:
    """Resolve default actor when neither `--actor` nor explicit override is provided."""
    if caller_role:
        return caller_role
    if viewer and norm_key(viewer) not in ("gm", "omni"):
        return normalize_role(viewer) or normalize_power(viewer) or viewer
    return "GM"


def resolve_actor(args: argparse.Namespace, ctx: CliContext) -> str:
    """Resolve the acting power/GM from explicit `--actor` or `CliContext`."""
    explicit = getattr(args, "actor", None)
    if explicit:
        return normalize_role(explicit) or normalize_power(explicit) or str(explicit)
    if ctx.actor:
        return normalize_role(ctx.actor) or normalize_power(ctx.actor) or ctx.actor
    return resolve_default_actor(ctx.caller_role, ctx.viewer)


def require_session(ctx: CliContext) -> Tuple[str, dict]:
    """Return `(session_path, session)` from `ctx`, raising `FileNotFoundError` if uninitialized."""
    if ctx.session_path and ctx.session:
        return ctx.session_path, ctx.session
    path = ctx.session_path or resolve_session_path(ctx.config_path)
    return path, load_session(path)


def resolve_checkpoint_path(raw_name: str, ctx: CliContext) -> str:
    """Resolve a `.vsav` checkpoint name or path relative to `savesDir` and `session_path`."""
    raw = raw_name.strip()
    if os.path.isabs(raw) or os.sep in raw:
        return os.path.abspath(raw)
    saves_dir = ctx.session.get("savesDir") or "saves"
    base_dir = os.path.dirname(ctx.session_path) if ctx.session_path else repo_root()
    fname = raw if raw.endswith(".vsav") else f"{raw}.vsav"
    return os.path.abspath(os.path.join(base_dir, saves_dir, fname))


def deploy_electorate_if_needed(
    base_url: str,
    live_map: dict,
    sp_obj: dict,
    sl_active: bool,
) -> Tuple[List[str], Optional[str]]:
    """
    Deploy waiting Protestant Electorate regulars from `Electorate Display` when allowed
    by Rules 18.2 / 21.6. Returns `(deployed_piece_names, note)`.
    """
    plan = plan_electorate_deploy(live_map, sp_obj, sl_active)
    if plan["pieceIds"]:
        http_post_json(
            base_url,
            "/api/pieces/move",
            {
                "pieceIds": plan["pieceIds"],
                "map": "Map",
                "region": plan["region"],
                "actor": "Protestant",
            },
        )
        return list(plan["pieceNames"]), None
    return [], plan.get("note")


def format_runtime_status_lines(
    rt: dict,
    *,
    compact: bool = False,
    middle_lines: Iterable[str] = (),
    now: Optional[float] = None,
) -> List[str]:
    """
    Format mutable runtime state (phase, active baton, impulse ledger, diplomacy timer,
    and active poll/react barriers) either as a 1-line compact `Session:` line or
    as multi-line `session` status output.
    """
    cur_now = time.time() if now is None else now
    phase = rt.get("phase", "action")
    consec = int(rt.get("consecutivePasses", 0) or 0)
    active_power = rt.get("activePower")
    active_since = rt.get("activeSince")
    active_elapsed = (cur_now - float(active_since)) if active_since else None
    par = rt.get("parallel") if isinstance(rt.get("parallel"), dict) else None

    imp = rt.get("impulse") or {}
    has_imp = bool(imp.get("card") or imp.get("cpSpent"))
    bud = imp.get("cpBudget")
    bud_s = bud if bud is not None else "?"

    diplo_open = bool(rt.get("diplomacyOpen", False))
    rem = diplomacy_remaining_seconds(rt, now=cur_now) if diplo_open else None
    ddone = rt.get("diplomacyDone") or []

    poll_found = find_live_barrier_by_kind(rt, "poll", now=cur_now)
    react_found = find_live_barrier_by_kind(rt, "react", now=cur_now)
    pcheck_found = find_live_barrier_by_kind(rt, "parallel_check", now=cur_now)

    def _parallel_lane_parts() -> List[str]:
        if not par:
            return []
        parts: List[str] = []
        rel = par.get("religion") or {}
        ott = par.get("ottoman") or {}
        if rel.get("done"):
            parts.append("Rel=done")
        elif rel.get("current"):
            rel_el = (
                f"({format_duration(cur_now - float(rel['since']))})"
                if rel.get("since") is not None and not rel.get("paused")
                else ("(paused)" if rel.get("paused") else "")
            )
            parts.append(f"{rel['current']}{rel_el}")
        if ott.get("done"):
            parts.append("Ott=done")
        elif ott.get("current"):
            ott_el = (
                f"({format_duration(cur_now - float(ott['since']))})"
                if ott.get("since") is not None and not ott.get("paused")
                else ("(paused)" if ott.get("paused") else "")
            )
            parts.append(f"{ott['current']}{ott_el}")
        return parts

    if compact:
        sb: List[str] = [f"phase={phase}"]
        if par:
            sb.append("Parallel=" + "||".join(_parallel_lane_parts()))
        elif active_power:
            el = f"({format_duration(active_elapsed)})" if active_elapsed is not None else ""
            sb.append(f"Active={active_power}{el}")
        if par:
            par_imps = par.get("impulses") or {}
            cp_bits: List[str] = []
            for p_k, p_imp in par_imps.items():
                if isinstance(p_imp, dict) and (p_imp.get("card") or p_imp.get("cpSpent")):
                    pb = p_imp.get("cpBudget")
                    cp_bits.append(f"{p_k}:{p_imp.get('cpSpent', 0)}/{pb if pb is not None else '?'}")
            if cp_bits:
                sb.append("CP=" + ",".join(cp_bits))
        elif has_imp:
            sb.append(f"CP={imp.get('cpSpent', 0)}/{bud_s}")
        if diplo_open:
            sb.append(f"Diplo=OPEN({format_duration(rem)} left)" if (rem is not None and rem > 0) else "Diplo=OPEN")
        else:
            sb.append("Diplo=closed")
        if consec:
            sb.append(f"Passes={consec}/6")
        if pcheck_found:
            sb.append(f"ParallelCheck(pending={','.join(pcheck_found[1].get('pending') or [])})")
        if poll_found:
            sb.append(f"Poll='{poll_found[1].get('label') or 'active'}'(pending={len(poll_found[1].get('pending') or [])})")
        if react_found:
            sb.append(f"React='{react_found[1].get('label') or 'active'}'(owner={react_found[0]})")
        return ["Session:   " + " | ".join(sb)]

    lines: List[str] = [f"Phase:          {phase} | Consecutive passes: {consec}"]
    if par:
        lines.append("Parallel mode:  " + " || ".join(_parallel_lane_parts()))
        par_imps = par.get("impulses") or {}
        for p_k, p_imp in par_imps.items():
            if isinstance(p_imp, dict) and (p_imp.get("card") or p_imp.get("cpSpent")):
                pb = p_imp.get("cpBudget")
                lines.append(
                    f"Impulse ledger: {p_k} | card={p_imp.get('card') or '?'} | CP={p_imp.get('cpSpent', 0)}/{pb if pb is not None else '?'}"
                )
    else:
        if active_power:
            el_s = f" ({format_duration(active_elapsed)} elapsed)" if active_elapsed is not None else ""
            lines.append(f"Active power:   {active_power}{el_s}")
        if has_imp:
            lines.append(
                f"Impulse ledger: {imp.get('power') or '?'} | card={imp.get('card') or '?'} | CP={imp.get('cpSpent', 0)}/{bud_s}"
            )
    if diplo_open and rem is not None:
        if rem <= 0:
            lines.append("Diplomacy open: False (timer EXPIRED — run `./his diplomacy close`)")
        else:
            done_s = f" | done={','.join(ddone)}" if ddone else ""
            lines.append(f"Diplomacy open: True ({format_duration(rem)} remaining{done_s})")
    else:
        lines.append(f"Diplomacy open: {diplo_open}")

    lines.extend(middle_lines)

    if pcheck_found:
        _, pcheck = pcheck_found
        pc_pend = pcheck.get("pending") or []
        pc_rep = pcheck.get("replies") or {}
        lines.append(
            f"Parallel check: {pcheck.get('label') or 'religious-only'} | confirmed={list(pc_rep.keys())} | pending={pc_pend}"
        )
    if poll_found:
        _, poll = poll_found
        pending = poll.get("pending") or []
        replies = poll.get("replies") or {}
        label = poll.get("label") or "(unlabeled)"
        lines.append(f"Active poll:    {label} | received={list(replies.keys())} | pending={pending}")
    if react_found:
        owner, react = react_found
        label = react.get("label") or "(unlabeled)"
        board_targets = ", ".join(react.get("explicitTargets") or []) or "none"
        rem_r = float(react.get("expiresAt") or 0) - cur_now
        exp_str = f" | expires in {format_duration(rem_r)}" if rem_r > 0 else ""
        lines.append(f"Active react:   {label} (owner={owner}) | board_targets={board_targets}{exp_str}")

    recent_baton = get_recent_baton_history(rt, limit=DEFAULT_BATON_RECAP_LIMIT)
    if recent_baton:
        lines.append(f"Recent baton ({len(recent_baton)}):")
        lines.extend(format_baton_recap(recent_baton, current_phase=phase, inline=False).splitlines())

    return lines


def extract_hand_card_info(piece: dict, by_num: Dict[int, dict], by_title: Dict[str, dict]) -> dict:
    """Enrich a VASSAL PlayerHand card piece with card #, CP, category, commands, and verbatim text."""
    props = piece.get("properties") or {}
    img = str(piece.get("image") or "")
    m = re.search(r"HIS-(\d+)", img, re.IGNORECASE)
    num = int(m.group(1)) if m else None
    raw_name = str(piece.get("name") or piece.get("basicName") or "(unnamed)").strip()
    meta = (by_num.get(num) if num is not None else None) or by_title.get(norm_key(raw_name)) or {}

    title = meta.get("title") or raw_name
    if num is None and isinstance(meta.get("number"), int):
        num = meta["number"]
    cp = props.get("CP")
    if cp is None or cp == "":
        cp = meta.get("cp")
    category = meta.get("category")
    if not category:
        if str(props.get("Home")) == "1":
            category = "Home"
        else:
            cmds_low = " ".join(str(c.get("name") or "").lower() for c in (piece.get("commands") or []))
            if "mandatory" in cmds_low:
                category = "Mandatory"
            elif "combat" in cmds_low:
                category = "Combat"
            elif "response" in cmds_low:
                category = "Response"
            else:
                category = "Event"
    cmds = [
        str(c.get("name") or "")
        for c in (piece.get("commands") or [])
        if str(c.get("name") or "") and str(c.get("name") or "") != "Flip"
    ]
    text = meta.get("text") or str(piece.get("cardText") or "")
    return {
        "id": piece.get("id"),
        "number": num,
        "title": title,
        "cp": cp,
        "category": category,
        "removeAfterPlay": bool(meta.get("removeAfterPlay", False)),
        "commands": cmds,
        "text": text,
    }


def print_hand_cards(
    side: str,
    pieces: List[dict],
    *,
    brief: bool = False,
    show_ids: bool = True,
    seen_ids: Optional[Iterable[str]] = None,
) -> None:
    """Pretty-print a power's PlayerHand cards sorted by Home -> Mandatory -> CP."""
    by_num, by_title = card_meta_index()
    infos = [extract_hand_card_info(p, by_num, by_title) for p in pieces]
    infos.sort(
        key=lambda x: (
            0 if x["category"] == "Home" else (1 if x["category"] == "Mandatory" else 2),
            -(int(x["cp"]) if str(x["cp"]).isdigit() else 0),
            x["title"],
        )
    )
    seen_set = {str(x) for x in seen_ids} if seen_ids is not None else None
    print(f"=== {side} Hand ({len(infos)} card(s)) ===")
    if not infos:
        print("  (empty hand)")
        return
    omitted_seen = 0
    for c in infos:
        num_s = f"#{c['number']:>3}" if c["number"] is not None else "  #?"
        cp_s = f"{c['cp']} CP" if c["cp"] is not None else "no CP"
        rem_s = " [REM]" if c["removeAfterPlay"] else ""
        if show_ids:
            cmd_s = ", ".join(c["commands"]) if c["commands"] else "(none)"
            print(f"  {num_s} {c['title']:<26} ({cp_s}, {c['category']}{rem_s}) id={c['id']} | {cmd_s}")
        else:
            print(f"  {num_s} {c['title']:<26} ({cp_s}, {c['category']}{rem_s})")
        if not brief and c["text"]:
            if seen_set is not None and str(c["id"]) in seen_set:
                omitted_seen += 1
            else:
                print(f"       {c['text']}")
    if omitted_seen > 0:
        print(f"  ({omitted_seen} previously seen card text(s) omitted; pass `--full-hand` to expand)")


def match_hand_card(query: str, pieces: List[dict]) -> dict:
    """Resolve a card query (number, piece ID, exact title, prefix, or unique substring) in hand."""
    by_num, by_title = card_meta_index()
    enriched = [(extract_hand_card_info(p, by_num, by_title), p) for p in pieces]
    q = query.strip()
    q_norm = norm_key(q)
    if not q_norm:
        raise ValueError("Provide a card title, substring, or card number.")

    if q_norm.isdigit():
        num = int(q_norm)
        for info, pc in enriched:
            if info["number"] == num:
                return {"info": info, "piece": pc}
        raise ValueError(f"Card #{num} not found in hand.")

    for info, pc in enriched:
        if str(pc.get("id")) == q:
            return {"info": info, "piece": pc}

    exact = [(info, pc) for info, pc in enriched if norm_key(info["title"]) == q_norm]
    if len(exact) == 1:
        return {"info": exact[0][0], "piece": exact[0][1]}

    pref = [(info, pc) for info, pc in enriched if norm_key(info["title"]).startswith(q_norm)]
    if len(pref) == 1:
        return {"info": pref[0][0], "piece": pref[0][1]}

    sub = [(info, pc) for info, pc in enriched if q_norm in norm_key(info["title"])]
    if len(sub) == 1:
        return {"info": sub[0][0], "piece": sub[0][1]}
    if len(sub) > 1:
        names = ", ".join(info["title"] for info, _ in sub)
        raise ValueError(f"Ambiguous card query '{query}' — matches: {names}")
    raise ValueError(f"Card '{query}' not found in hand.")


def run_debater_turn_setup(
    base_url: str,
    viewer: str,
    target_turn: int,
    *,
    dry_run: bool = False,
) -> dict:
    """Uncommit all committed debaters on Religion and deploy Turn `target_turn` offboard debaters."""
    rel_map = http_get_json(base_url, "/api/map", {"name": "Religion", "viewer": viewer, "includeCommands": "true"})
    pc_state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Power Cards"})
    gp = pc_state.get("globalProperties") or {}
    henry_divorced = str(gp.get("HenryDivorced") or "").strip().lower() not in ("", "0", "false", "no", "none")

    uncommit_list: List[dict] = []
    enter_list: List[dict] = []
    skipped_conditional: List[str] = []
    tables = load_tables_json()
    note_by_name = {norm_key(d["name"]): str(d.get("entryNote") or "") for d in (tables.get("debaters") or [])}
    turn_by_name = {
        norm_key(d["name"]): int(d["entryTurn"])
        for d in (tables.get("debaters") or [])
        if d.get("entryTurn") is not None and str(d.get("entryTurn")).isdigit()
    }

    for pc in rel_map.get("pieces") or []:
        props = pc.get("properties") or {}
        if "DebateVal" not in props:
            continue
        dname = str(pc.get("basicName") or pc.get("name") or "")
        loc = str(pc.get("location") or "")
        comm = str(props.get("Commitment") or pc.get("name") or "")
        cmds = [str(c.get("name") or "") for c in (pc.get("commands") or []) if c.get("name")]
        entry_t = str(props.get("EntryTurn") or "").strip()

        if loc != "offboard" and comm.lower().startswith("comm"):
            ucmd = next((c for c in cmds if norm_key(c) == "uncommit"), "Uncommit")
            uncommit_list.append({"id": pc["id"], "name": dname, "command": ucmd})
        elif loc == "offboard":
            dk = norm_key(dname)
            enote = note_by_name.get(dk, "")
            is_post_divorce = (norm_key(entry_t) == "postdivorce") or ("anne boleyn" in enote.lower())
            if is_post_divorce:
                min_turn = turn_by_name.get(dk, 4)
                if int(target_turn) >= min_turn:
                    if not henry_divorced:
                        skipped_conditional.append(f"{dname} ({enote or 'After Henry VIII marries Anne Boleyn'})")
                        continue
                    rcmd = next((c for c in cmds if "return to pool" in c.lower()), "Return to Pool")
                    enter_list.append({"id": pc["id"], "name": dname, "command": rcmd})
            elif entry_t.isdigit() and int(entry_t) == int(target_turn):
                rcmd = next((c for c in cmds if "return to pool" in c.lower()), "Return to Pool")
                enter_list.append({"id": pc["id"], "name": dname, "command": rcmd})

    if not dry_run:
        for item in uncommit_list:
            http_post_json(base_url, "/api/pieces/command", {"pieceId": item["id"], "command": item["command"], "actor": "GM"})
        for item in enter_list:
            http_post_json(base_url, "/api/pieces/command", {"pieceId": item["id"], "command": item["command"], "actor": "GM"})

    return {
        "turn": target_turn,
        "uncommitted": [x["name"] for x in uncommit_list],
        "entered": [x["name"] for x in enter_list],
        "skippedConditional": skipped_conditional,
    }


def build_destination_payload(
    dest_raw: str,
    map_arg: Optional[str],
    is_zone: bool,
    is_deck: bool = False,
    allow_shorthands: bool = False,
) -> Dict[str, Any]:
    """
    Build destination fields for `/api/pieces/move` or `/api/pieces/spawn`.
    Resolves sea zones on `Map` to open-water coordinates via `sea_zone_move_payload()`
    so fleets never snap to adjacent ports, while letting the bridge's resolveDestination
    handle exact/accent-insensitive land regions natively.
    """
    dest = dest_raw.strip()
    dest_low = norm_key(dest)
    if allow_shorthands:
        if dest_low in ("pool", "forcepool", "force pool", "land/naval units"):
            return {"map": "Land/Naval Units", "x": 200, "y": 200}
        if dest_low in ("discard", "discard pile"):
            return {"deck": "Discard Pile"}
        if dest_low in ("removed", "removed from game"):
            return {"deck": "Removed From Game"}
    if is_deck:
        return {"deck": dest}

    target_map = map_arg or "Map"
    if norm_key(target_map) != "map":
        return {"map": target_map, "zone" if is_zone else "region": dest}

    map_json = load_map_json()
    space_idx, sea_idx = get_space_lookup()
    if is_zone:
        if dest_low in sea_idx:
            return sea_zone_move_payload(sea_idx[dest_low], map_json)
        _, sea_name = resolve_space_name(dest, {}, sea_idx)
        if sea_name:
            return sea_zone_move_payload(sea_name, map_json)
        return {"map": "Map", "zone": dest}

    if dest_low in space_idx:
        return {"map": "Map", "region": dest}
    if dest_low in sea_idx:
        return sea_zone_move_payload(sea_idx[dest_low], map_json)
    sp_name, sea_name = resolve_space_name(dest, space_idx, sea_idx)
    if sp_name:
        return {"map": "Map", "region": sp_name}
    if sea_name:
        return sea_zone_move_payload(sea_name, map_json)
    return {"map": "Map", "region": dest}


def fetch_commands_by_id(
    base_url: str,
    map_name: str,
    viewer: str,
    *,
    locations: Optional[str] = None,
) -> Dict[str, List[str]]:
    """Best-effort fetch of piece right-click commands from `/api/map` keyed by piece ID."""
    params: Dict[str, Any] = {"name": map_name, "viewer": viewer, "includeCommands": "true"}
    if locations:
        params["locations"] = locations
    commands_by_id: Dict[str, List[str]] = {}
    try:
        cmd_map = http_get_json(base_url, "/api/map", params)
        for pc in cmd_map.get("pieces") or []:
            pid = pc.get("id")
            if pid:
                commands_by_id[pid] = [str(c.get("name") or "") for c in (pc.get("commands") or []) if c.get("name")]
    except Exception:
        pass
    return commands_by_id


def load_runtime_optional(ctx: CliContext, *, ignore_errors: bool = False) -> Optional[dict]:
    """Load session runtime dict when configured, optionally suppressing read errors."""
    if not (ctx.session_path and ctx.session):
        return None
    if not ignore_errors:
        return load_runtime(ctx.session_path, ctx.session)
    try:
        return load_runtime(ctx.session_path, ctx.session)
    except Exception:
        return None


def format_cp_summary(imp: dict) -> str:
    """Format the inline impulse CP ledger suffix when a card CP budget is active."""
    if imp.get("cpBudget") is None:
        return ""
    return f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"


def print_validation_lines(val: dict) -> None:
    """Print formatted post-hoc validation lines for a command."""
    for ln in format_validation_lines(val):
        print(ln)


# ==================== Role, Phase, Ownership & CP Enforcement Helpers ====================

def is_gm_caller(ctx: CliContext) -> bool:
    """Return True when the CLI caller is GM (or running unbound outside a Power AI pane)."""
    return ctx.caller_role is None or ctx.caller_role == "GM"


def extract_meta_slots(data: dict) -> List[Tuple[str, str]]:
    """Extract `(palette_name, slot_name)` pairs from `/api/meta` (`palettes` or legacy `pieceSlots`)."""
    out: List[Tuple[str, str]] = []
    for pal in (data or {}).get("palettes") or []:
        if isinstance(pal, dict):
            pname = str(pal.get("name") or "Palette")
            for s in pal.get("slots") or []:
                sname = s.get("name") if isinstance(s, dict) else str(s)
                if sname:
                    out.append((pname, sname))
    if not out:
        for s in (data or {}).get("pieceSlots") or []:
            sname = s.get("name") if isinstance(s, dict) else str(s)
            if sname:
                out.append(("Palette", sname))
    return out


def resolve_palette_slot(base_url: str, query: str) -> Tuple[Optional[str], List[str]]:
    """
    Resolve a marker/slot query against `/api/meta` (exact normalized match first,
    then unique substring match). Returns `(matched_slot_or_None, candidate_slots)`.
    """
    q = norm_key(query)
    if not q:
        return None, []
    meta = http_get_json(base_url, "/api/meta", {"includeRegions": "false"})
    slots = [sname for _, sname in extract_meta_slots(meta)]
    exact = [s for s in slots if norm_key(s) == q]
    if exact:
        return exact[0], exact
    sub = [s for s in slots if q in norm_key(s)]
    if len(sub) == 1:
        return sub[0], sub
    return None, sub


def post_batch(ctx: CliContext, actions: List[dict], *, actor: Optional[str] = None) -> dict:
    """POST `/api/batch` with `viewer` always propagated for bridge-layer fog-of-war enforcement."""
    payload: Dict[str, Any] = {"actions": actions, "viewer": ctx.viewer}
    if actor:
        payload["actor"] = actor
    return http_post_json(ctx.base_url, "/api/batch", payload)


def resolve_override_values(
    ctx: CliContext,
    *,
    override: Optional[str] = None,
    force: bool = False,
    free: bool = False,
) -> Tuple[bool, bool, Optional[str]]:
    """Resolve `(force, free, audit_reason)` from explicit keyword override/force/free values."""
    clean_ov = sanitize_single_line(str(override)).strip() if override is not None else ""
    if override is not None and not clean_ov:
        raise ValueError("--override requires a non-empty reason (e.g. --override 'Roxelana: immediate assault').")
    raw_force = bool(force)
    raw_free = bool(free)
    eff_force = raw_force or bool(clean_ov)
    eff_free = raw_free
    audit_reason: Optional[str] = clean_ov or None
    if not audit_reason and not is_gm_caller(ctx) and (raw_force or raw_free):
        flags = [f for f, on in (("--force", raw_force), ("--free", raw_free)) if on]
        audit_reason = " ".join(flags)
    return eff_force, eff_free, audit_reason


def resolve_override(args: argparse.Namespace, ctx: CliContext) -> Tuple[bool, bool, Optional[str]]:
    """
    Resolve `(force, free, audit_reason)` from `--override "<reason>"`, `--force`, and `--free`.
    - `--override "<card/rule reason>"` enables `force` and records an audited reason while
      preserving accurate CP accounting (pass `--free` too only when an event makes the action 0 CP).
    - Legacy `--force` / `--free` remain accepted; for Power AIs, they still produce an audit tag.
    """
    return resolve_override_values(
        ctx,
        override=getattr(args, "override", None),
        force=bool(getattr(args, "force", False)),
        free=bool(getattr(args, "free", False)),
    )


def filter_noop_free_audit(
    args: argparse.Namespace,
    override_reason: Optional[str],
    *,
    cp_would_charge: int,
) -> Optional[str]:
    """Suppress synthetic '--free' audit tags when the action already cost 0 CP and no --force/--override was given."""
    if (
        override_reason == "--free"
        and int(cp_would_charge or 0) <= 0
        and not getattr(args, "override", None)
        and not getattr(args, "force", False)
    ):
        return None
    return override_reason


def emit_override_audit(
    ctx: CliContext,
    command: str,
    reason: Optional[str],
    *,
    power: Optional[str] = None,
    dry_run: bool = False,
) -> None:
    """Log an audited Power AI rule override to silent VASSAL chat `[ACT]` and `.his-runtime.json`."""
    if not reason or dry_run or is_gm_caller(ctx):
        return
    p = (ctx.caller_role if ctx.caller_role in MAJOR_POWERS else None) or power or ctx.caller_role or ctx.actor or "Power"
    clean_r = sanitize_single_line(reason)
    post_act_silent(ctx.base_url, p, f"[OVERRIDE {p} {command}] {clean_r}")
    update_impulse_runtime(
        ctx.session_path,
        ctx.session,
        lambda rt: record_override_audit(rt, p, command, clean_r),
    )
    append_chronicle_event(
        ctx.session_path,
        ctx.session,
        {"kind": "override", "power": p, "command": command, "reason": clean_r},
    )


def require_gm_flag(ctx: CliContext, flag_name: str, is_set: bool, *, hint: str = "") -> None:
    """Deprecated no-op retained for backwards compatibility (override flags are open to Player AIs)."""
    return None


def emit_rule_warnings(warnings: Iterable[Optional[str]]) -> None:
    """Print non-empty advisory rule warnings to stderr without blocking execution."""
    seen: set[str] = set()
    for w in warnings:
        ws = str(w or "").strip()
        if ws and ws not in seen:
            seen.add(ws)
            print(f"WARN: {ws}", file=sys.stderr)


def enforce_power_ownership(
    ctx: CliContext,
    target_power: str,
    *,
    what: str,
    diplo: Optional[Any] = None,
    allow_allied_minor: bool = False,
    allowed_powers: Optional[Iterable[str]] = None,
    force: bool = False,
    explicit_actor: Optional[str] = None,
) -> None:
    """
    Advisory check for `allowed_powers` and cross-power mutations: logs `WARN:` to stderr
    without hard-blocking CDG events/treaties (fog-of-war & GM lifecycle stay hard-blocked
    in `enforce_role_guardrails`).
    """
    canon = normalize_power(target_power) or target_power
    if allowed_powers is not None and not force:
        allowed_set = set(allowed_powers)
        if canon not in allowed_set:
            emit_rule_warnings([
                f"Rule check: {canon} normally cannot perform {what} (expected: {', '.join(sorted(allowed_set))})."
            ])
    if force or is_gm_caller(ctx):
        return
    if canon == ctx.caller_role:
        return
    if allow_allied_minor and diplo is not None and canon in MINOR_POWERS:
        if diplo.major_controller(canon) == ctx.caller_role:
            return
    if explicit_actor:
        exp_norm = normalize_role(explicit_actor) or normalize_power(explicit_actor) or str(explicit_actor)
        if exp_norm in (canon, "GM"):
            return
    emit_rule_warnings([
        f"Cross-power action: {ctx.caller_role} executing {what} for {canon} (verify event/treaty authorization)."
    ])


def check_phase_and_turn_block(
    ctx: CliContext,
    rt: Optional[dict],
    *,
    allowed_phases: Optional[Iterable[str]] = None,
    require_active: bool = False,
    what: str = "action",
    force: bool = False,
) -> Optional[str]:
    """
    Advisory phase/turn-order check: emits `WARN:` to stderr when a Power AI invokes `what`
    outside `allowed_phases` or out of turn, without hard-blocking CDG off-turn events.
    """
    if force or is_gm_caller(ctx) or rt is None:
        return None
    cur_phase = str(rt.get("phase") or "action").strip().lower()
    if allowed_phases is not None:
        allowed_norm = {str(p).strip().lower() for p in allowed_phases}
        if cur_phase not in allowed_norm:
            emit_rule_warnings([
                f"Phase check: {what} during '{cur_phase}' phase (normally {', '.join(sorted(allowed_norm))})."
            ])
            return None
    if require_active:
        active_powers = get_active_powers(rt, include_paused=True)
        if active_powers and ctx.caller_role not in active_powers:
            emit_rule_warnings([
                f"Turn-order check: executing {what} as {ctx.caller_role} while active power is {' / '.join(active_powers)}."
            ])
            return None
        if (
            isinstance(rt.get("parallel"), dict)
            and ctx.caller_role in RELIGION_PARALLEL_POWERS
            and norm_key(what) in NON_RELIGIOUS_PARALLEL_VERBS
        ):
            emit_rule_warnings([
                f"Parallel religious mode check: {ctx.caller_role} confirmed religious-only while Ottoman runs in parallel, "
                f"but is executing '{what}'. If this interacts with military/Ottoman state, pause to GM."
            ])
    return None


def check_cp_precondition(
    ctx: CliContext,
    rt: Optional[dict],
    power: str,
    cp_cost: int,
    *,
    free: bool = False,
    force: bool = False,
) -> Optional[str]:
    """
    Advisory Rule 11 CP budget check: emits `WARN:` to stderr on overspend or unplayed card
    without hard-blocking event-granted free actions.
    """
    if force or free or is_gm_caller(ctx) or cp_cost <= 0 or rt is None:
        return None
    imp = get_impulse_ledger(rt, power)
    imp_power = imp.get("power")
    budget = imp.get("cpBudget")
    spent = int(imp.get("cpSpent") or 0)
    cur_phase = str(rt.get("phase") or "action").strip().lower()

    if imp_power == power and budget is not None:
        if spent + int(cp_cost) > int(budget):
            rem = max(0, int(budget) - spent)
            emit_rule_warnings([
                f"Rule 11 CP check: {power} spending {cp_cost} CP ({spent + int(cp_cost)}/{budget} from '{imp.get('card') or 'card'}', {rem} left)."
            ])
        return None

    if imp_power == power and imp.get("card") and imp.get("cardMode") == "event" and budget is None:
        emit_rule_warnings([
            f"Rule 11 CP check: {power} spending {cp_cost} CP after playing '{imp['card']}' as Event (pass --free if event-granted)."
        ])
        return None

    if cur_phase == "action" and is_power_active(rt, power, include_paused=True) and not imp.get("card"):
        emit_rule_warnings([
            f"Rule 11 CP check: {power} spending {cp_cost} CP before playing a card this impulse."
        ])
    return None


def print_blockers_and_fail(
    blockers: Iterable[str],
    warnings: Optional[Iterable[str]] = None,
) -> int:
    """Print pre-execution blockers (and optional non-duplicate warnings) to stderr and return 2."""
    blk_list = [str(b) for b in blockers if b]
    for b in blk_list:
        print(f"BLOCKED: {b}", file=sys.stderr)
    seen = set(blk_list)
    for w in (warnings or ()):
        ws = str(w)
        if ws and ws not in seen:
            print(f"WARN: {ws}", file=sys.stderr)
    return 2
