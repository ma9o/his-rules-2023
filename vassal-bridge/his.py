#!/usr/bin/env python3
"""
Unified Here I Stand multi-agent CLI (`./his`).

Single agent-facing interface for both Power AIs and the Game Master:
  - Queries:    sitrep, hand, status, log, space, refo, interceptors, path, card, table,
                debaters, pool, piece, dialogs, meta, screenshot
  - Actions:    play, move, adjust (recruit), command, flip, capture-key, spawn, delete,
                prop, roll, chat, button
  - Multi-AI:   send, react, watch, next, diplomacy, poll, memory, strategy, reset,
                session, init, tag, bootstrap, flush-gm
  - GM tools:   deal, deal-turn, transfer-random, purge-diplomacy, deck, debate,
                winter-check, winter-cleanup, audit-cards, turn, undo, save, load

Auto-detects caller identity from `HIS_ROLE` or `$TMUX_PANE` + `.his-session.json`,
enforces fog-of-war & GM-only guardrails, and namespaces log cursors per role.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
import json
import os
import re
import secrets
import sys
import time
from typing import Any, Dict, List, Optional, Set, Tuple

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bridge_common import (
    DEFAULT_URL,
    MAJOR_POWERS,
    auto_checkpoint_save,
    cursor_path_for,
    default_impulse_ledger,
    detect_caller_role,
    diplomacy_remaining_seconds,
    enforce_role_guardrails,
    find_live_barrier_by_kind,
    format_duration,
    http_get_json,
    http_post_json,
    http_request_status,
    load_runtime,
    load_session_optional,
    norm_key,
    normalize_power,
    normalize_role,
    record_impulse_card,
    record_impulse_cp,
    repo_root,
    split_csv_args,
    transition_runtime_phase,
    update_impulse_runtime,
)
from board import (
    LEADER_OWNERS,
    LEADER_RATINGS,
    POWERS,
    DiplomacyState,
    analyze_refo_space,
    build_space_lookup,
    can_deploy_electorate_regulars,
    compute_all_forces,
    compute_move_reactors,
    compute_new_world_plan,
    compute_piracy_info,
    compute_power_forces,
    compute_sitrep_alerts,
    compute_turn_draw_counts,
    compute_vp_audit,
    debater_bonus_map,
    decode_spaces,
    exact_refo_win_prob,
    extract_diplomacy,
    extract_rulers,
    filter_spaces,
    find_electorate_display_pieces,
    format_all_forces_lines,
    format_leader_badge,
    format_validation_lines,
    is_naval_piece,
    load_cards_json,
    load_map_json,
    load_tables_json,
    make_validation,
    piece_display_name,
    plan_key_capture,
    plan_unit_adjustment,
    resolve_space_name,
    sea_zone_move_payload,
    space_has_jesuit,
    space_is_fortified,
    validate_build_posthoc,
    validate_capture_key_posthoc,
    validate_debate_posthoc,
    validate_flip_posthoc,
    validate_move_posthoc,
    validate_play_posthoc,
    validate_refo_posthoc,
    validate_unrest_posthoc,
)
from gameplay import register_gameplay_subcommands
from orchestrator import register_orchestrator_subcommands, run_react_check


def resolve_base_url(args: argparse.Namespace, session: dict) -> str:
    if getattr(args, "url", None):
        return str(args.url).rstrip("/")
    if session.get("url"):
        return str(session["url"]).rstrip("/")
    return DEFAULT_URL


def resolve_viewer(args: argparse.Namespace, caller_role: Optional[str]) -> str:
    explicit = getattr(args, "viewer", None)
    if explicit:
        if norm_key(explicit) == "omni":
            raise PermissionError("Refusing to use viewer=omni from ./his (respect fog-of-war).")
        norm = normalize_role(explicit)
        return norm or explicit
    if caller_role and caller_role in MAJOR_POWERS:
        return caller_role
    return "gm"


# ==================== Hand & Status Formatting Helpers ====================

def _card_meta_index() -> Tuple[Dict[int, dict], Dict[str, dict]]:
    try:
        cards = load_cards_json()
    except Exception:
        return {}, {}
    by_num: Dict[int, dict] = {}
    by_title: Dict[str, dict] = {}
    for c in cards:
        if isinstance(c.get("number"), int):
            by_num[c["number"]] = c
        if c.get("title"):
            by_title[norm_key(c["title"])] = c
    return by_num, by_title


def _extract_hand_card_info(piece: dict, by_num: Dict[int, dict], by_title: Dict[str, dict]) -> dict:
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


def _print_hand_cards(side: str, pieces: List[dict], *, brief: bool = False) -> None:
    by_num, by_title = _card_meta_index()
    infos = [_extract_hand_card_info(p, by_num, by_title) for p in pieces]
    infos.sort(key=lambda x: (0 if x["category"] == "Home" else (1 if x["category"] == "Mandatory" else 2), -(int(x["cp"]) if str(x["cp"]).isdigit() else 0), x["title"]))
    print(f"=== {side} Hand ({len(infos)} card(s)) ===")
    if not infos:
        print("  (empty hand)")
        return
    for c in infos:
        num_s = f"#{c['number']:>3}" if c["number"] is not None else "  #?"
        cp_s = f"{c['cp']} CP" if c["cp"] is not None else "no CP"
        rem_s = " [REM]" if c["removeAfterPlay"] else ""
        cmd_s = ", ".join(c["commands"]) if c["commands"] else "(none)"
        print(f"  {num_s} {c['title']:<26} ({cp_s}, {c['category']}{rem_s}) id={c['id']} | {cmd_s}")
        if not brief and c["text"]:
            print(f"       {c['text']}")


def _print_status_from_state(state: dict, session: dict, session_path: Optional[str]) -> Tuple[dict, dict, DiplomacyState]:
    turn = (state.get("turn") or {}).get("turn", "?")
    seated = state.get("seatedSide") or "?"
    log_seq = state.get("logSeq", 0)
    gp = state.get("globalProperties") or {}
    hands = state.get("hands") or {}
    decks = state.get("decks") or []
    maps = state.get("maps") or {}
    live_map = maps.get("Map") or {}
    pc_map = maps.get("Power Cards") or {}
    rulers = extract_rulers(pc_map)
    wars, allies = extract_diplomacy(live_map)
    diplo = DiplomacyState(wars, allies)

    print(f"=== HIS Turn {turn} | Human: {seated} | LogSeq: #{log_seq} ===")
    vp_pairs = [(p, gp.get(POWERS[p]["vpProp"])) for p in MAJOR_POWERS]
    vp_sorted = sorted(vp_pairs, key=lambda kv: -(int(kv[1]) if str(kv[1]).lstrip("-").isdigit() else -999))
    print("VPs:       " + " | ".join(f"{p} {v}" for p, v in vp_sorted))

    hand_parts = [f"{p} {(hands.get(p) or {}).get('count', '?')}" for p in MAJOR_POWERS]
    print("Hands:     " + " | ".join(hand_parts))

    decoded: Dict[str, dict] = {}
    sea_pieces: Dict[str, List[dict]] = {}
    try:
        map_json = load_map_json()
        decoded, sea_pieces = decode_spaces(live_map, map_json)
        key_counts: Counter = Counter()
        elec_prot_pol = 0
        elec_prot_rel = 0
        jesuits: List[str] = []
        for sp in decoded.values():
            if sp["key"]:
                key_counts[sp["controller"]] += 1
            if sp["electorate"]:
                if sp["controller"] == "Protestant":
                    elec_prot_pol += 1
                if sp["religion"] == "Protestant":
                    elec_prot_rel += 1
            if space_has_jesuit(sp):
                jesuits.append(sp["name"])
        key_parts = [f"{p} {key_counts[p]}" for p in ("Ottoman", "Hapsburgs", "England", "France", "Papacy")]
        key_parts.append(f"ProtElec {elec_prot_pol}pol/{elec_prot_rel}rel")
        print("Keys:      " + " | ".join(key_parts))
    except Exception:
        jesuits = []

    if rulers:
        print("Rulers:    " + " | ".join(f"{k}: {v}" for k, v in rulers.items()))

    rel_bits = [
        f"ProtSpaces={gp.get('ProtestantSpaces', '?')}",
        f"ProtEng={gp.get('ProtEngSpaces', '?')}",
        f"StPeters={gp.get('StPetersCP', '?')}CP/{gp.get('StPetersVP', '?')}VP",
        f"NT(G/E/F)={gp.get('GermanNTCP', 0)}/{gp.get('EnglishNTCP', 0)}/{gp.get('FrenchNTCP', 0)}",
        f"Bibles(G/E/F)={gp.get('GermanBibleCP', 0)}/{gp.get('EnglishBibleCP', 0)}/{gp.get('FrenchBibleCP', 0)}",
        f"Chateaux={gp.get('ChateauxVP', 0)}VP",
        f"Piracy={gp.get('PiracyVP', 0)}VP",
    ]
    print("Tracks:    " + " | ".join(rel_bits))

    captives: List[str] = []
    minus_cards: List[str] = []
    for p in pc_map.get("pieces") or []:
        bn = str(p.get("basicName") or "")
        nm = str(p.get("name") or "")
        props = p.get("properties") or {}
        loc = str(p.get("location") or p.get("zone") or "")
        if "Captured" in props or bn in LEADER_OWNERS:
            captives.append(f"{bn or nm} (@ {loc})")
        elif "-1 Card" in bn or "-1 Card" in nm or "Fugger" in bn:
            minus_cards.append(f"{bn or nm} (@ {loc})")

    special_markers: List[str] = []
    for p in live_map.get("pieces") or []:
        if p.get("deck"):
            continue
        bn = str(p.get("basicName") or "")
        nm = str(p.get("name") or "")
        zn = str(p.get("zone") or "")
        loc = str(p.get("location") or zn)
        low = f"{bn} {nm}".lower()
        if "printing press" in low or ("augsburg" in low and bn != "Augsburg"):
            special_markers.append(f"{bn}@{loc}")
        elif "piracy" in low and zn not in ("Ottoman Piracy",):
            special_markers.append(f"Piracy@{loc}")
        elif zn == "Crossing Atlantic" and norm_key(bn) != "crossing atlantic":
            special_markers.append(f"Atlantic:{bn or nm}")

    excomm = [k.replace("Excomm", "") for k, v in sorted(gp.items()) if k.endswith("Excomm") and v]
    flags = []
    if excomm:
        flags.append("Excomm=" + ",".join(excomm))
    if gp.get("HenryDivorced"):
        flags.append("HenryDivorced")
    if gp.get("HenryDead"):
        flags.append("HenryDead")
    if captives:
        flags.append("Captives=" + ", ".join(captives))
    if minus_cards:
        flags.append("CardMods=" + ", ".join(minus_cards))
    if jesuits:
        flags.append("Jesuits=" + ",".join(sorted(jesuits)))
    if special_markers:
        flags.append("Active=" + ", ".join(special_markers))
    if flags:
        print("Flags:     " + " | ".join(flags))

    key_decks = [
        f"{d['name']}={d['count']}"
        for d in decks
        if d.get("name") in ("Cards", "Discard Pile", "Removed From Game", "Diplomacy Deck", "Variable")
        or (d.get("count", 0) > 0 and str(d.get("name", "")).startswith(("Turn ", "Add Turn")))
    ]
    print("Decks:     " + " | ".join(key_decks))
    print("At War:    " + (", ".join(wars) if wars else "(none)"))
    print("Allied:    " + (", ".join(allies) if allies else "(none)"))

    if session_path and session:
        try:
            rt = load_runtime(session_path, session)
            sb: List[str] = [f"phase={rt.get('phase', 'action')}"]
            if rt.get("activePower"):
                act_since = rt.get("activeSince")
                el = f"({format_duration(time.time() - float(act_since))})" if act_since else ""
                sb.append(f"Active={rt['activePower']}{el}")
            imp = rt.get("impulse") or {}
            if imp.get("card") or imp.get("cpSpent"):
                bud = imp.get("cpBudget")
                sb.append(f"CP={imp.get('cpSpent', 0)}/{bud if bud is not None else '?'}")
            if rt.get("diplomacyOpen"):
                rem = diplomacy_remaining_seconds(rt)
                sb.append(f"Diplo=OPEN({format_duration(rem)} left)" if (rem is not None and rem > 0) else "Diplo=OPEN")
            else:
                sb.append("Diplo=closed")
            if rt.get("consecutivePasses"):
                sb.append(f"Passes={rt['consecutivePasses']}/6")
            pf = find_live_barrier_by_kind(rt, "poll")
            if pf:
                sb.append(f"Poll='{pf[1].get('label') or 'active'}'(pending={len(pf[1].get('pending') or [])})")
            rf = find_live_barrier_by_kind(rt, "react")
            if rf:
                sb.append(f"React='{rf[1].get('label') or 'active'}'(owner={rf[0]})")
            print("Session:   " + " | ".join(sb))
        except Exception:
            pass

    return decoded, sea_pieces, diplo


# ==================== Subcommand Handlers ====================

def cmd_status(args: argparse.Namespace, base_url: str, viewer: str, session: dict, sp: Optional[str]) -> int:
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards"})
    if args.json:
        print(json.dumps(state, indent=2))
        return 0
    _print_status_from_state(state, session, sp)
    return 0


def _fetch_log_delta(
    base_url: str,
    viewer: str,
    session_path: Optional[str],
    *,
    since: Optional[int] = None,
    last: Optional[int] = None,
    read_all: bool = False,
    limit: int = 200,
    advance: bool = True,
    cursor_file: Optional[str] = None,
    first_run_tail: Optional[int] = None,
) -> Tuple[int, int, List[dict], dict]:
    cpath = os.path.abspath(cursor_file) if cursor_file else cursor_path_for(viewer, session_path)
    stored_since: Optional[int] = None
    if os.path.isfile(cpath):
        try:
            with open(cpath, "r", encoding="utf-8") as f:
                stored_since = int(f.read().strip() or "0")
        except Exception:
            stored_since = 0

    if read_all:
        eff_since = 0
    elif since is not None:
        eff_since = max(0, int(since))
    elif last is not None:
        health = http_get_json(base_url, "/api/health")
        latest = int(health.get("logSeq", 0))
        eff_since = max(0, latest - int(last))
    elif stored_since is not None:
        eff_since = stored_since
    elif first_run_tail is not None:
        health = http_get_json(base_url, "/api/health")
        latest = int(health.get("logSeq", 0))
        eff_since = max(0, latest - int(first_run_tail))
    else:
        eff_since = 0

    data = http_get_json(base_url, "/api/log", {"since": eff_since, "limit": limit})
    latest_seq = int(data.get("latestSeq", eff_since))

    if not read_all and since is None and last is None and latest_seq < eff_since:
        eff_since = 0
        data = http_get_json(base_url, "/api/log", {"since": 0, "limit": limit})
        latest_seq = int(data.get("latestSeq", 0))

    entries = data.get("entries") or []
    if advance and last is None and since is None:
        new_cursor = max(latest_seq, max((int(e.get("seq", 0)) for e in entries), default=latest_seq))
        try:
            os.makedirs(os.path.dirname(os.path.abspath(cpath)), exist_ok=True)
            with open(cpath, "w", encoding="utf-8") as f:
                f.write(f"{new_cursor}\n")
        except OSError:
            pass
    return eff_since, latest_seq, entries, data


_AUDIT_ACTOR_PATTERNS = (
    re.compile(r"^<human \(([^)]+)\)>", re.IGNORECASE),
    re.compile(r"^<([^>]+)>\s*-"),
    re.compile(r"^\*\s*\[([^\]]+)\]"),
    re.compile(r"^\*\*\s+([A-Za-z]+)\s+rolls\b", re.IGNORECASE),
    re.compile(r"^\*\s+([A-Za-z]+)\s+(?:plays?|discards?)\b", re.IGNORECASE),
)
_AUDIT_SYSTEM_RE = re.compile(r"^(?:-\s+(?:Saving game|Game Saved|Loading game)|\*+\s+HTTP Bridge)", re.IGNORECASE)
_AUDIT_SUSPICIOUS_RE = re.compile(
    r"\[VALIDATION VIOLATION\]|\[VALIDATION WARNING\]|\[DRIFT|\b(?:VALIDATION VIOLATION|BLOCKED:|FORBIDDEN:|ILLEGAL)\b|^\s*ERROR:|\[HOLD\]|\bUndid\s+\d+\s+VASSAL",
    re.IGNORECASE,
)


def _classify_log_entry(text: str) -> Tuple[Optional[str], List[str], bool]:
    """Extract explicit actor (if any), action tags, and suspicious flag from a VASSAL log line."""
    actor: Optional[str] = None
    if _AUDIT_SYSTEM_RE.search(text):
        actor = "System"
    else:
        for pat in _AUDIT_ACTOR_PATTERNS:
            m = pat.search(text)
            if m:
                raw_a = m.group(1).strip()
                norm_a = normalize_role(raw_a)
                actor = norm_a or raw_a
                break

    tags: List[str] = []
    if "[ACT]" in text:
        tags.append("act")
    if not _AUDIT_SYSTEM_RE.search(text):
        if re.search(r"\b(?:plays?|discards?)\b", text, re.IGNORECASE):
            tags.append("card_play")
        if re.search(r"\brolls\s+\d+\s*d6\b", text, re.IGNORECASE):
            tags.append("roll")
        if re.search(r"\b(?:moves?\s+from|marches?|sails?|deploys?|retreats?|added\s+to|removed\s+from|sent\s+to|returned\s+to)\b|Crossing Atlantic", text, re.IGNORECASE):
            tags.append("movement")
        if re.search(r"\b(?:captures?|captured|is\s+now\s+controlled\s+by|Key\s+capture)\b", text, re.IGNORECASE):
            tags.append("capture")
        if re.search(r"\b(?:reforms|counter-reforms|converted\s+to|unrest|flips?)\b", text, re.IGNORECASE):
            tags.append("flip")
        if re.search(r"^\s*<[^>]+>\s*-.*@(?:Ottoman|Hapsburgs|England|France|Papacy|Protestant|GM)\b", text, re.IGNORECASE):
            tags.append("baton")

    suspicious = bool(_AUDIT_SUSPICIOUS_RE.search(text))
    if suspicious:
        tags.append("flagged")
    return actor, tags, suspicious


_AUDIT_DEFENSE_HEADER_RE = re.compile(
    r"^\*\s*\[([^\]]+)\]\s+(?:Reformation|Counter-Refo|.*Debate|.*Battle|Naval|Piracy)\b.*—\s*\w+",
    re.IGNORECASE,
)


def _build_log_audit(
    entries: List[dict],
    state: dict,
    map_json: dict,
    *,
    since: int,
    latest_seq: int,
    viewer: str,
) -> dict:
    """Group VASSAL log entries chronologically by actor/power and attach Turn, Hands, and VP Audit."""
    groups: List[dict] = []
    flagged: List[dict] = []
    current_group: Optional[dict] = None
    in_defense_roll = False

    for e in entries:
        seq = int(e.get("seq", 0))
        text = str(e.get("text") or "")
        explicit_actor, tags, suspicious = _classify_log_entry(text)

        # Keep automated opposing defense rolls inside the active Reformation/Debate/Battle group
        keep_in_current = False
        if current_group is not None and current_group["actor"] in MAJOR_POWERS:
            if explicit_actor and explicit_actor != current_group["actor"]:
                if _AUDIT_DEFENSE_HEADER_RE.search(text) and any(
                    re.search(r"\b(?:Reformation|Counter-Refo|Debate|Battle|Naval|Piracy|plays)\b", item["text"], re.IGNORECASE)
                    for item in current_group["entries"]
                ):
                    keep_in_current = True
                    in_defense_roll = True
                elif in_defense_roll and re.match(r"^\*\*\s+\w+\s+rolls\b", text, re.IGNORECASE):
                    keep_in_current = True
                else:
                    in_defense_roll = False
            elif explicit_actor == current_group["actor"]:
                in_defense_roll = False

        eff_actor = (
            current_group["actor"]
            if (keep_in_current and current_group is not None)
            else (explicit_actor or (current_group["actor"] if current_group else "System"))
        )

        if current_group is None or (not keep_in_current and explicit_actor is not None and explicit_actor != current_group["actor"]):
            in_defense_roll = False
            current_group = {
                "actor": eff_actor,
                "startSeq": seq,
                "endSeq": seq,
                "counts": Counter(),
                "entries": [],
            }
            groups.append(current_group)

        current_group["endSeq"] = seq
        for t in tags:
            current_group["counts"][t] += 1
        current_group["entries"].append({"seq": seq, "text": text, "tags": tags})
        if suspicious:
            flagged.append({"seq": seq, "actor": eff_actor, "text": text})

    for g in groups:
        g["counts"] = dict(g["counts"])

    hands = state.get("hands") or {}
    hand_counts = {p: (hands.get(p) or {}).get("count", "?") for p in MAJOR_POWERS}
    audit = compute_vp_audit(state, map_json)
    drifts = audit.get("drifts") or []
    return {
        "viewer": viewer,
        "since": since,
        "latestSeq": latest_seq,
        "entryCount": len(entries),
        "turn": audit.get("turn", (state.get("turn") or {}).get("turn", "?")),
        "seatedSide": state.get("seatedSide") or "?",
        "logSeq": state.get("logSeq", latest_seq),
        "hands": hand_counts,
        "groups": groups,
        "flagged": flagged,
        "vpAudit": audit,
        "vpStatus": "DRIFT" if drifts else "OK",
        "entries": entries,
    }


def _print_log_audit(report: dict) -> None:
    entries = report["entries"]
    if entries:
        span = f"#{entries[0].get('seq')}..#{entries[-1].get('seq')}"
    else:
        span = f"after #{report['since']}"
    print(
        f"=== GM Baton-Chain Audit (viewer={report['viewer']}, {span}, "
        f"{report['entryCount']} new entry(s), latestSeq=#{report['latestSeq']}) ==="
    )
    print(f"Turn {report['turn']} | Seated: {report['seatedSide']} | LogSeq: #{report['logSeq']}")
    print("Hands:     " + " | ".join(f"{p} {report['hands'].get(p, '?')}" for p in MAJOR_POWERS))

    groups = report["groups"]
    print(f"\n--- Chronological Actions ({len(groups)} group(s)) ---")
    if not groups:
        print(f"  (no new log entries for {report['viewer']} after #{report['since']})")
    for idx, g in enumerate(groups, start=1):
        cnts = g["counts"]
        summary_bits = [
            f"{lbl}={cnts[key]}"
            for key, lbl in (
                ("act", "act"),
                ("card_play", "card"),
                ("roll", "roll"),
                ("movement", "move"),
                ("capture", "cap"),
                ("flip", "flip"),
                ("baton", "baton"),
                ("flagged", "FLAG"),
            )
            if cnts.get(key)
        ]
        meta_s = f" [{', '.join(summary_bits)}]" if summary_bits else ""
        seq_s = f"#{g['startSeq']}" if g["startSeq"] == g["endSeq"] else f"#{g['startSeq']}..#{g['endSeq']}"
        print(f"  [{idx}] {g['actor']} ({seq_s}, {len(g['entries'])} line(s)){meta_s}")
        for item in g["entries"]:
            tag_s = f"[{','.join(t.upper() for t in item['tags'])}] " if item["tags"] else ""
            print(f"      #{item['seq']}: {tag_s}{item['text']}")

    flagged = report["flagged"]
    audit = report["vpAudit"]
    victory_alerts = audit.get("victoryAlerts") or []
    print("\n--- Alerts & Suspicious Lines ---")
    if not flagged and not victory_alerts:
        print("  (none detected)")
    else:
        for f in flagged:
            print(f"  ! [FLAG] #{f['seq']} ({f['actor']}): {f['text']}")
        for v in victory_alerts:
            print(f"  *** {v}")

    print(
        f"\n--- VP Audit Summary (Turn {audit['turn']} | ProtSpaces={audit['protSpacesClean']} clean, "
        f"{audit['protSpacesUnrest']} unrest | Status: [{report['vpStatus']}]) ---"
    )
    ranked = sorted(MAJOR_POWERS, key=lambda p: (-audit["breakdown"][p]["computed"], p))
    for p in ranked:
        row = audit["breakdown"][p]
        diff_s = f" [DRIFT {row['diff']:+d}!]" if row["diff"] != 0 else " [OK]"
        unr_s = f" ({row['keysUnrest']} key unrest!)" if row["keysUnrest"] else ""
        print(f"  {p:<11} calc={row['computed']:>2} | VASSAL={row['vassal']:>2}{diff_s:<14} | keys={row['keysClean']}{unr_s}")
    if audit.get("drifts"):
        print("  [DRIFT] Drifts detected:")
        for d in audit["drifts"]:
            print(f"    ! {d}")
    else:
        print("  [OK] All VASSAL VP counters match board calculation.")


def cmd_log(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, session_path: Optional[str]) -> int:
    since, latest_seq, entries, data = _fetch_log_delta(
        base_url,
        viewer,
        session_path,
        since=args.since,
        last=args.last,
        read_all=bool(args.all),
        limit=args.limit,
        advance=not args.no_advance,
        cursor_file=args.cursor_file,
    )
    if getattr(args, "audit", False):
        map_json = load_map_json()
        state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards,Religion"})
        report = _build_log_audit(entries, state, map_json, since=since, latest_seq=latest_seq, viewer=viewer)
        if args.json:
            print(json.dumps(report, indent=2))
            return 0
        _print_log_audit(report)
        return 0
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    if not entries:
        print(f"(no new log entries for {viewer} after #{since}; latestSeq=#{latest_seq})")
    else:
        for e in entries:
            print(f"#{e.get('seq')}: {e.get('text', '')}")
    return 0


def cmd_hand(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    side = normalize_role(args.side) if args.side else (viewer if viewer in MAJOR_POWERS else None)
    if not side or side not in MAJOR_POWERS:
        print("ERROR: Specify --side <MajorPower> (or run inside a power pane / pass --viewer <Power>).", file=sys.stderr)
        return 2
    data = http_get_json(base_url, "/api/hand", {"side": side, "viewer": viewer})
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    _print_hand_cards(side, data.get("pieces") or [], brief=bool(args.brief))
    return 0


def cmd_sitrep(args: argparse.Namespace, base_url: str, viewer: str, session: dict, sp: Optional[str]) -> int:
    """
    One-call impulse startup digest:
      1. Compact status (VP, hands, keys, rulers, tracks, flags, decks, wars/allies, session)
      2. Actionable Alerts (pass legality, Mandatory/Home cards, sieges, unrest, uncommitted debaters, CP)
      3. Recent VASSAL log delta since this viewer's last check (advances per-viewer cursor)
      4. Own private hand (if viewer is a Major Power)
      5. Own on-map armies, leaders, fleets, sieges, unrest, and force-pool summary (omitted in `--compact`)
    """
    compact = bool(getattr(args, "compact", False))
    target_power = normalize_role(args.power) if args.power else (viewer if viewer in MAJOR_POWERS else None)
    need_rel = target_power in ("Papacy", "Protestant")
    maps_arg = "Map,Power Cards" + (",Religion" if need_rel else "") + ("" if compact else ",Land/Naval Units")
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": maps_arg})
    eff_log_limit = min(args.log_limit, 12) if compact else args.log_limit
    fetch_limit = max(eff_log_limit + 50, 500)
    should_advance = (not args.no_advance) and (not compact)
    since, latest_seq, entries, _log_raw = _fetch_log_delta(
        base_url,
        viewer,
        sp,
        limit=fetch_limit,
        advance=should_advance,
        first_run_tail=12 if compact else 25,
    )
    total_new = len(entries)
    shown_entries = entries[-eff_log_limit:] if (eff_log_limit > 0 and total_new > eff_log_limit) else entries
    omitted_local = total_new - len(shown_entries)
    first_shown_seq = int(shown_entries[0].get("seq", since + 1)) if shown_entries else (since + 1)
    omitted_any = omitted_local > 0 or (bool(shown_entries) and first_shown_seq > since + 1 and latest_seq > since)

    rt: Optional[dict] = None
    if sp and session:
        try:
            rt = load_runtime(sp, session)
        except Exception:
            rt = None

    if args.json:
        out: Dict[str, Any] = {
            "state": state,
            "logSince": since,
            "latestSeq": latest_seq,
            "logTotalNew": total_new,
            "logOmitted": omitted_local,
            "logEntries": shown_entries,
        }
        map_json = load_map_json()
        live_map = (state.get("maps") or {}).get("Map") or {}
        pc_map = (state.get("maps") or {}).get("Power Cards") or {}
        rel_map = (state.get("maps") or {}).get("Religion") or {}
        pool_map = (state.get("maps") or {}).get("Land/Naval Units") or {}
        decoded, sea_pieces = decode_spaces(live_map, map_json)
        diplo = DiplomacyState.from_map(live_map)
        if not compact:
            out["allForces"] = compute_all_forces(decoded, sea_pieces, diplo)
        if target_power and target_power in MAJOR_POWERS:
            forces = compute_power_forces(decoded, sea_pieces, target_power, diplo, pool_map.get("pieces") or [])
            hand_pieces = ((state.get("hands") or {}).get(target_power) or {}).get("pieces") or []
            rulers = extract_rulers(pc_map)
            out["forces"] = forces
            out["alerts"] = compute_sitrep_alerts(target_power, hand_pieces, forces, rulers, runtime=rt, religion_map=rel_map)
        print(json.dumps(out, indent=2))
        return 0

    decoded, sea_pieces, diplo = _print_status_from_state(state, session, sp)

    forces: Optional[dict] = None
    hand_pieces: List[dict] = []
    if target_power and target_power in MAJOR_POWERS:
        hdata = (state.get("hands") or {}).get(target_power) or {}
        if hdata.get("accessible") and "pieces" in hdata:
            hand_pieces = hdata["pieces"]
        pool_pieces = ((state.get("maps") or {}).get("Land/Naval Units") or {}).get("pieces") or []
        forces = compute_power_forces(decoded, sea_pieces, target_power, diplo, pool_pieces)
        rulers = extract_rulers((state.get("maps") or {}).get("Power Cards") or {})
        rel_map = (state.get("maps") or {}).get("Religion") or {}
        alerts = compute_sitrep_alerts(target_power, hand_pieces, forces, rulers, runtime=rt, religion_map=rel_map)
        if alerts:
            print("Alerts:    " + " | ".join(alerts))

    if omitted_any:
        omitted_cnt = omitted_local if omitted_local > 0 else max(0, first_shown_seq - (since + 1))
        print(
            f"\n=== Recent Log (#{since + 1}..#{latest_seq}, showing last {len(shown_entries)} of {total_new}; "
            f"{omitted_cnt} older omitted — run `./his log --since {since}`) ==="
        )
    else:
        print(f"\n=== Recent Log (#{since + 1}..#{latest_seq}, {len(shown_entries)} line(s)) ===")
    if not shown_entries:
        print("  (no new entries since last check)")
    else:
        for e in shown_entries:
            print(f"  #{e.get('seq')}: {e.get('text', '')}")

    if target_power and target_power in MAJOR_POWERS:
        hdata = (state.get("hands") or {}).get(target_power) or {}
        if hdata.get("accessible") and "pieces" in hdata:
            print()
            _print_hand_cards(target_power, hand_pieces, brief=bool(args.brief_hand or compact))

        if not compact and forces is not None:
            print(f"\n=== {target_power} Forces ===")
            if forces["armies"]:
                for a in forces["armies"]:
                    u_str = ", ".join(f"{v} {k}" for k, v in a["units"].items())
                    ldr_s = f" + {', '.join(format_leader_badge(x) for x in a['leaders'])}" if a["leaders"] else ""
                    fort_s = " [fort]" if a["fortified"] else ""
                    ctrl_s = f" (ctrl={a['controller']})" if a["controller"] != target_power else ""
                    print(f"  {a['space']:<16} {u_str or 'leader only'}{ldr_s}{fort_s}{ctrl_s}")
            else:
                print("  Armies: (none)")
            nav_parts = [f"{n['space']}({n['count']})" for n in forces["navalPorts"]] + [
                f"[{n['seaZone']}]({n['count']})" for n in forces["navalSeas"]
            ]
            if nav_parts:
                print("  Naval:  " + ", ".join(nav_parts))
            if forces["sieges"]:
                print("  Sieges: " + ", ".join(forces["sieges"]))
            if forces["unrestSpaces"]:
                print("  Unrest: " + ", ".join(forces["unrestSpaces"]))
            pool_s = forces.get("pool") or {}
            if pool_s:
                denoms = ", ".join(f"{v}x{k}" for k, v in pool_s.get("landCounters", {}).items()) or "none"
                print(f"  Pool:   {pool_s.get('landStrength', 0)} land ({denoms}) | {pool_s.get('squadrons', 0)} ship(s)")

    if not compact:
        all_forces = compute_all_forces(decoded, sea_pieces, diplo)
        other_lines = format_all_forces_lines(all_forces, exclude_power=target_power)
        if other_lines:
            hdr = "=== Other Forces on Map ===" if target_power else "=== All Forces on Map ==="
            print(f"\n{hdr}")
            for ln in other_lines:
                print(ln)

    if getattr(args, "turn_start", False):
        map_json = load_map_json()
        # 1. VP Audit summary
        audit = compute_vp_audit(state, map_json)
        ranked = sorted(MAJOR_POWERS, key=lambda p: (-audit["breakdown"][p]["computed"], p))
        vp_bits = [f"{p}:{audit['breakdown'][p]['computed']}" + (f"(drift{audit['breakdown'][p]['diff']:+d})" if audit["breakdown"][p]["diff"] else "") for p in ranked]
        print(f"\n=== Turn-Start Bundle (Turn {audit['turn']}) ===")
        print("  VP Audit:    " + " | ".join(vp_bits))
        # 2. Active Debaters summary
        rel_map = (state.get("maps") or {}).get("Religion") or {}
        by_rel: Dict[str, List[str]] = defaultdict(list)
        for p in rel_map.get("pieces") or []:
            props = p.get("properties") or {}
            if "DebateVal" not in props or str(p.get("location") or "") == "offboard":
                continue
            rel = str(props.get("Religion") or "Other")
            tag = "*" if str(props.get("Commitment") or p.get("name") or "").lower().startswith("comm") else ""
            by_rel[rel].append(f"{p.get('basicName')}({props.get('DebateVal')}){tag}")
        if by_rel:
            deb_s = " | ".join(f"{rel}: {', '.join(items)}" for rel, items in by_rel.items())
            print(f"  Debaters:    {deb_s}")
        # 3. Public Discards & Removed cards
        by_num, by_title = _card_meta_index()
        disc_names: List[str] = []
        rem_names: List[str] = []
        for deck_n, out_l in (("Discard Pile", disc_names), ("Removed From Game", rem_names)):
            try:
                dk = http_get_json(base_url, "/api/map", {"name": "Map", "viewer": viewer, "deck": deck_n})
                for pc in dk.get("pieces") or []:
                    ci = _extract_hand_card_info(pc, by_num, by_title)
                    out_l.append(f"#{ci['number'] or '?'} {ci['title']}")
            except Exception:
                pass
        print(f"  Discards({len(disc_names)}): {', '.join(disc_names) or '(none)'}")
        print(f"  Removed({len(rem_names)}):  {', '.join(rem_names) or '(none)'}")
        # 4. New World summary
        nw = compute_new_world_plan(state)
        exp_s = ", ".join(f"{e['power']}:{e['name']}" for e in nw["explorations"]) or "none"
        conq_s = ", ".join(f"{c['power']}:{c['name']}" for c in nw["conquests"]) or "none"
        clm_d = ", ".join(f"{k}={v}" for k, v in nw["claimedDiscoveries"].items()) or "none"
        clm_c = ", ".join(f"{k}={v}" for k, v in nw["claimedConquests"].items()) or "none"
        print(f"  New World:   underway exp=[{exp_s}] conq=[{conq_s}] | claimed disc=[{clm_d}] conq=[{clm_c}]")

    return 0


def cmd_forces(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    map_json = load_map_json()
    live_map = http_get_json(base_url, "/api/map", {"name": "Map", "viewer": viewer})
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    all_forces = compute_all_forces(decoded, sea_pieces, diplo)

    filter_power = normalize_power(args.power) if args.power else None
    if args.power and not filter_power:
        print(f"ERROR: Unknown power '{args.power}'.", file=sys.stderr)
        return 2

    if filter_power:
        filtered = {filter_power: all_forces.get(filter_power) or {"power": filter_power, "armies": [], "navalPorts": [], "navalSeas": [], "sieges": []}}
    else:
        filtered = all_forces

    if args.json:
        print(json.dumps(filtered, indent=2))
        return 0

    lines = format_all_forces_lines(filtered)
    title = f"=== {filter_power} Forces ===" if filter_power else "=== All Forces on Map ==="
    print(title)
    if not lines:
        print("  (no units on map)")
    else:
        for ln in lines:
            print(ln)
    return 0


def format_space_block(sp: dict, commands_by_id: Optional[Dict[str, List[str]]] = None) -> str:
    tags = []
    if sp["capital"]:
        tags.append("Capital")
    if sp["key"]:
        tags.append("Key")
    if sp["electorate"]:
        tags.append("Electorate")
    if sp["fortress"]:
        tags.append("Fortress")
    elif sp["fortified"]:
        tags.append("Fortified")
    if sp["ports"]:
        tags.append("Port:" + "/".join(sp["ports"]))
    if sp["language"]:
        tags.append(sp["language"])
    if sp["unrest"]:
        tags.append("UNREST")

    header = f"{sp['name']} [{sp['controller']} | {sp['religion']}]"
    if tags:
        header += " (" + ", ".join(tags) + ")"
    lines = [header]

    topo = []
    if sp["roads"]:
        topo.append("roads=" + ",".join(sp["roads"]))
    if sp["passes"]:
        topo.append("passes=" + ",".join(sp["passes"]))
    if topo:
        lines.append("  Topology: " + " | ".join(topo))

    marker_parts = []
    if sp["keyMarkerId"]:
        m = f"Key:{sp['keyMarkerId']}"
        if commands_by_id and sp["keyMarkerId"] in commands_by_id:
            m += f" cmds={commands_by_id[sp['keyMarkerId']]}"
        marker_parts.append(m)
    if sp["hexMarkerId"]:
        m = f"Base:{sp['hexMarkerId']}"
        if commands_by_id and sp["hexMarkerId"] in commands_by_id:
            m += f" cmds={commands_by_id[sp['hexMarkerId']]}"
        marker_parts.append(m)
    if marker_parts:
        lines.append("  Markers:  " + " ; ".join(marker_parts))

    if sp["leaders"]:
        lines.append("  Leaders:  " + ", ".join(f"{format_leader_badge(x['name'])} ({x['id']})" for x in sp["leaders"]))
    if sp["reformers"]:
        lines.append("  Reformer: " + ", ".join(f"{x['name']} ({x['id']})" for x in sp["reformers"]))
    if sp["landUnits"]:
        by_owner: Dict[str, int] = Counter()
        for u in sp["landUnits"]:
            by_owner[u["owner"]] += u["count"]
        totals = ", ".join(f"{k}:{v}" for k, v in sorted(by_owner.items()))
        parts = []
        for u in sp["landUnits"]:
            s = f"{u['label']} ({u['id']})"
            if commands_by_id and u["id"] in commands_by_id:
                s += f" cmds={commands_by_id[u['id']]}"
            parts.append(s)
        lines.append(f"  Land [{totals}]: " + ", ".join(parts))
    if sp["navalUnits"]:
        parts = []
        for u in sp["navalUnits"]:
            s = f"{u['label']} ({u['id']})"
            if commands_by_id and u["id"] in commands_by_id:
                s += f" cmds={commands_by_id[u['id']]}"
            parts.append(s)
        lines.append("  Naval:    " + ", ".join(parts))
    if sp["markers"]:
        detail = ", ".join(f"{m['label']} ({m['id']})" for m in sp["markers"])
        lines.append(f"  Other:    {detail}")
    return "\n".join(lines)


def cmd_space(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    map_json = load_map_json()
    live_map = http_get_json(base_url, "/api/map", {"name": "Map", "viewer": viewer})
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    space_idx, sea_idx = build_space_lookup(map_json)

    selected_spaces: List[str] = []
    selected_seas: List[str] = []
    raw_queries = split_csv_args(args.names)

    if raw_queries:
        for q in raw_queries:
            sp_name, sea_name = resolve_space_name(q, space_idx, sea_idx)
            if sp_name:
                if sp_name not in selected_spaces:
                    selected_spaces.append(sp_name)
            elif sea_name:
                if sea_name not in selected_seas:
                    selected_seas.append(sea_name)
            else:
                print(f"WARN: Unknown space or sea zone '{q}'", file=sys.stderr)
    else:
        rel_arg = "Protestant" if args.all_protestant else getattr(args, "religion", None)
        matched = filter_spaces(
            decoded,
            home=getattr(args, "home", None),
            controller=args.controller,
            religion=rel_arg,
            unrest=True if args.unrest else None,
            fortified=True if getattr(args, "forts", False) else None,
            key=True if args.keys else None,
            electorate=True if getattr(args, "electorates", False) else None,
            language=args.language,
            has_units=getattr(args, "units", None),
            port=True if getattr(args, "ports", False) else None,
        )
        selected_spaces = [sp["name"] for sp in matched]

    commands_by_id: Dict[str, List[str]] = {}
    if args.commands and selected_spaces:
        vassal_regions = list(dict.fromkeys(decoded[name]["vassalRegion"] for name in selected_spaces))
        cmd_map = http_get_json(
            base_url,
            "/api/map",
            {"name": "Map", "viewer": viewer, "locations": ",".join(vassal_regions), "includeCommands": "true"},
        )
        for p in cmd_map.get("pieces") or []:
            commands_by_id[p["id"]] = [c.get("name", "") for c in (p.get("commands") or [])]

    if args.json:
        out = {
            "spaces": [decoded[n] for n in selected_spaces],
            "seas": {
                s: [{"id": p["id"], "label": piece_display_name(p)} for p in sea_pieces.get(s, [])]
                for s in selected_seas
            },
        }
        print(json.dumps(out, indent=2))
        return 0

    if not selected_spaces and not selected_seas:
        print("No matching spaces found.")
        return 1

    if not raw_queries and len(selected_spaces) > 15 and not args.verbose:
        print(f"Matching spaces ({len(selected_spaces)}):")
        for name in selected_spaces:
            sp = decoded[name]
            u_sum = sum(u["count"] for u in sp["landUnits"])
            extra = []
            if sp["key"]:
                extra.append("Key")
            if sp["electorate"]:
                extra.append("Elec")
            if sp["unrest"]:
                extra.append("UNREST")
            if u_sum:
                extra.append(f"{u_sum} land")
            if sp["reformers"]:
                extra.append(",".join(r["name"] for r in sp["reformers"]))
            tag = f" ({', '.join(extra)})" if extra else ""
            print(f"  {name:<16} {sp['controller']:<12} {sp['religion']:<11} lang={sp['language'] or '-':<8}{tag}")
        return 0

    for i, name in enumerate(selected_spaces):
        if i > 0:
            print()
        print(format_space_block(decoded[name], commands_by_id if args.commands else None))

    for sea in selected_seas:
        sz = map_json["seaZones"][sea]
        ps = sea_pieces.get(sea, [])
        print(f"\nSea Zone: {sea}")
        print(f"  Adjacent seas: {', '.join(sz.get('adjacent') or [])}")
        print(f"  Ports:         {', '.join(sz.get('ports') or [])}")
        if ps:
            print("  Pieces:        " + ", ".join(f"{piece_display_name(p)} ({p['id']})" for p in ps))
        else:
            print("  Pieces:        (empty)")
    return 0


def cmd_refo(args: argparse.Namespace, base_url: str, viewer: str, session: dict, sp: Optional[str]) -> int:
    map_json = load_map_json()
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards"})
    live_map = state["maps"]["Map"]
    decoded, _ = decode_spaces(live_map, map_json)
    space_idx, _ = build_space_lookup(map_json)

    rulers = extract_rulers(state["maps"].get("Power Cards"))
    english_ruler = rulers.get("England", "Henry VIII")
    papal_ruler = rulers.get("Papacy", "Leo X")
    diplo = DiplomacyState.from_map(live_map)
    scot_eng_ally = diplo.scotland_allied_england
    printing_press = any(
        "printing press" in str(p.get("basicName") or "").lower() or "printing press" in str(p.get("name") or "").lower()
        for p in (live_map.get("pieces") or [])
        if not p.get("deck")
    )
    is_counter = bool(args.counter)
    attempt_name = "Counter Reformation (Rule 18.4)" if is_counter else "Reformation (Rule 18.3)"

    if args.zone or not args.space:
        scan_zone = args.zone or args.target_zone or "All"
        tzone = args.target_zone or scan_zone
        rows = []
        for sp_name, sp_obj in sorted(decoded.items()):
            if not sp_obj["christian"]:
                continue
            if norm_key(scan_zone) != "all" and norm_key(sp_obj["language"]) != norm_key(scan_zone):
                continue
            info = analyze_refo_space(
                sp_name, decoded, map_json, is_counter, english_ruler, papal_ruler, scot_eng_ally, printing_press, tzone
            )
            if not info["eligible"]:
                continue
            att = info["catholicDice"] if is_counter else info["protestantTotalDice"]
            dfn = info["protestantTotalDice"] if is_counter else info["catholicDice"]
            prob = exact_refo_win_prob(att, dfn, info["attackerWinsTies"])
            info["attDice"] = att
            info["defDice"] = dfn
            info["winProb"] = round(prob * 100.0, 1)
            rows.append(info)

        rows.sort(key=lambda r: (-r["winProb"], -(r["attDice"] - r["defDice"]), r["space"]))
        if args.json:
            print(json.dumps(rows, indent=2))
            return 0
        print(f"=== {attempt_name} Scan | Zone={scan_zone} | Papal={papal_ruler} | Eng={english_ruler} ({len(rows)} eligible) ===")
        if not rows:
            print("  (no eligible spaces found)")
            return 0
        att_lbl = "Pap" if is_counter else "Prot"
        def_lbl = "Prot" if is_counter else "Pap"
        for r in rows[: args.limit]:
            tags = []
            if r["electorate"]:
                tags.append("Electorate")
            elif r["key"]:
                tags.append("Key")
            if r["home"] == "England":
                tags.append("EngHome")
            tag_s = f" ({', '.join(tags)})" if tags else ""
            tie_s = "tie=ATT" if r["attackerWinsTies"] else "tie=DEF"
            print(
                f"  {r['space']:<15} {r['language'] or '-':<8} {att_lbl} {r['attDice']}d6 vs {def_lbl} {r['defDice']}d6 "
                f"({r['winProb']:5.1f}%, {tie_s}){tag_s}"
            )
        return 0

    sp_name, _ = resolve_space_name(args.space, space_idx)
    if not sp_name:
        print(f"ERROR: Unknown space '{args.space}'.", file=sys.stderr)
        return 2

    info = analyze_refo_space(
        sp_name, decoded, map_json, is_counter, english_ruler, papal_ruler, scot_eng_ally, printing_press, args.target_zone
    )

    want_roll = bool(getattr(args, "roll", False) or getattr(args, "apply", False))
    deb_bonus = getattr(args, "debater_bonus", None)
    extra_dice = int(getattr(args, "extra_dice", 0) or 0)
    force = bool(getattr(args, "force", False))

    if not want_roll:
        if args.json:
            print(json.dumps(info, indent=2))
            return 0

        print(f"=== {attempt_name}: {sp_name} [{info['controller']} | {info['religion']} | lang={info['language'] or 'None'}] ===")
        if info["eligibilityError"]:
            print(f"Eligibility: INELIGIBLE — {info['eligibilityError']}")
        elif info["eligibilityReasons"]:
            print(f"Eligibility: ELIGIBLE ({'; '.join(info['eligibilityReasons'][:4])})")
        else:
            print("Eligibility: INELIGIBLE (not adjacent to opposing religion / reformer / Jesuit / shared sea port)")

        prot_total = info["protestantTotalDice"]
        prot_base = info["protestantBaseDice"]
        prot_bonus = info["protestantBonusDice"]
        print(f"Protestant:  {prot_total}d6" + (f" (base {prot_base} + bonus {prot_bonus})" if prot_bonus else ""))
        for s in info["protestantSources"]:
            print(f"  {s}")
        print(f"Papacy:      {info['catholicDice']}d6")
        for s in info["catholicSources"]:
            print(f"  {s}")
        print(f"Ties/Auto:   {info['tieRule']}")
        print(f"Context:     English ruler={english_ruler} | Papal ruler={papal_ruler} | PrintingPress={printing_press}")
        if info["ignoredAdjacent"]:
            print("Ignored adj: " + ", ".join(info["ignoredAdjacent"]))
        print("Tip:         Run with `--roll --apply` (and `--debater-bonus <Name>` / `--extra-dice N`) to roll & flip in 1 call.")
        return 0

    # Rolling / Applying Reformation or Counter-Reformation attempt
    att_side = "Papacy" if is_counter else "Protestant"
    def_side = "Protestant" if is_counter else "Papacy"
    cp_cost = int(getattr(args, "cp", 0) or 0)
    if cp_cost < 0:
        print("ERROR: --cp must be non-negative.", file=sys.stderr)
        return 2
    eff_cp = 0 if bool(getattr(args, "free", False)) else cp_cost
    if not info["eligible"] and not force:
        err_msg = info["eligibilityError"] or "space is not eligible for Reformation/Counter-Reformation"
        print(f"BLOCKED: {sp_name} is INELIGIBLE — {err_msg} (pass --force for special event overrides).", file=sys.stderr)
        return 2

    # Check per-impulse guardrails (Rule 18.2 / 18.3: max 1 attempt/space/impulse, max 1 debater bonus/impulse)
    if sp and session and not force:
        try:
            rt = load_runtime(sp, session)
            imp = rt.get("impulse") or {}
            if imp.get("power") == att_side:
                if sp_name in (imp.get("refoSpaces") or []):
                    print(f"BLOCKED: {sp_name} was already targeted by a Reformation/Counter-Reformation attempt this impulse (Rule 18.3; --force to override).", file=sys.stderr)
                    return 2
                if deb_bonus and imp.get("debaterBonusUsed"):
                    print("BLOCKED: A debater bonus was already used this impulse (Rule 18.2 max 1/impulse; --force to override).", file=sys.stderr)
                    return 2
        except Exception:
            pass

    att_dice = (info["catholicDice"] if is_counter else info["protestantTotalDice"]) + extra_dice + (1 if deb_bonus else 0)
    def_dice = info["protestantTotalDice"] if is_counter else info["catholicDice"]

    # Commit named debater if requested and currently uncommitted
    committed_deb: Optional[str] = None
    if deb_bonus:
        rel_state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Religion"})
        for p in (rel_state.get("maps", {}).get("Religion") or {}).get("pieces") or []:
            props = p.get("properties") or {}
            if "DebateVal" not in props or str(p.get("location") or "") == "offboard":
                continue
            dname = str(p.get("basicName") or p.get("name") or "")
            if norm_key(dname) == norm_key(deb_bonus):
                comm = str(props.get("Commitment") or p.get("name") or "")
                if not comm.lower().startswith("comm"):
                    http_post_json(base_url, "/api/pieces/command", {"pieceId": p["id"], "command": "Commit", "actor": att_side})
                    committed_deb = dname
                break

    lbl = f"{'Counter-Refo' if is_counter else 'Reformation'} at {sp_name}"
    d_att: List[int] = []
    d_def: List[int] = []
    if att_dice > 0:
        r_att = http_post_json(base_url, "/api/dice/roll", {"actor": att_side, "count": att_dice, "label": f"{lbl} — {att_side}"})
        d_att = parse_dice_results(r_att.get("newLogLines") or [])
    if def_dice > 0:
        r_def = http_post_json(base_url, "/api/dice/roll", {"actor": def_side, "count": def_dice, "label": f"{lbl} — {def_side}"})
        d_def = parse_dice_results(r_def.get("newLogLines") or [])

    hi_att = max(d_att) if d_att else 0
    hi_def = max(d_def) if d_def else 0
    att_wins = (def_dice == 0 and att_dice > 0) or (hi_att > hi_def) or (hi_att == hi_def and info["attackerWinsTies"] and att_dice > 0)

    # Record CP spent, space, & debater bonus in impulse ledger
    cp_summary = ""
    def _rec_refo(rt: dict) -> Tuple[dict, Optional[str]]:
        w: Optional[str] = None
        if eff_cp > 0:
            imp, w = record_impulse_cp(rt, att_side, eff_cp)
        else:
            imp = rt.get("impulse")
            if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != att_side):
                imp = default_impulse_ledger(att_side)
            imp["power"] = att_side
        if sp_name not in imp.setdefault("refoSpaces", []):
            imp["refoSpaces"].append(sp_name)
        if deb_bonus:
            imp["debaterBonusUsed"] = True
        rt["impulse"] = imp
        return imp, w

    upd_res = update_impulse_runtime(sp, session, _rec_refo)
    if upd_res:
        imp, _ = upd_res
        if imp.get("cpBudget") is not None:
            cp_summary = f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"

    applied = False
    deployed_elec: List[str] = []
    elec_note: Optional[str] = None
    target_rel = "Catholic" if is_counter else "Protestant"
    if att_wins and bool(getattr(args, "apply", False)):
        sp_obj = decoded[sp_name]
        pid = sp_obj.get("keyMarkerId") or sp_obj.get("hexMarkerId")
        if pid:
            cmd_flip_name = "Convert to Catholic" if is_counter else "Convert to Protestant"
            http_post_json(base_url, "/api/pieces/command", {"pieceId": pid, "command": cmd_flip_name, "actor": att_side})
            applied = True
            if not is_counter and sp_obj.get("electorate") and not getattr(args, "no_electorate_troops", False):
                gp = state.get("globalProperties") or {}
                sl_active = str(gp.get("SLeague") or "no").strip().lower() not in ("", "no", "false", "0", "none")
                can_dep, reason = can_deploy_electorate_regulars(sp_obj, sl_active)
                waiting = find_electorate_display_pieces(live_map, sp_name)
                if waiting:
                    if can_dep:
                        http_post_json(
                            base_url,
                            "/api/pieces/move",
                            {
                                "pieceIds": [p["id"] for p in waiting],
                                "map": "Map",
                                "region": sp_obj["vassalRegion"],
                                "actor": "Protestant",
                            },
                        )
                        deployed_elec = [piece_display_name(p) for p in waiting]
                    elif reason:
                        elec_note = reason

    post_rt = load_runtime(sp, session) if (sp and session) else None
    val = validate_refo_posthoc(
        info,
        att_side,
        sp_name,
        is_counter=is_counter,
        debater_bonus=deb_bonus,
        cp_cost=eff_cp,
        runtime=post_rt,
    )

    result_obj = {
        "space": sp_name,
        "counter": is_counter,
        "attSide": att_side,
        "defSide": def_side,
        "attDice": att_dice,
        "defDice": def_dice,
        "attRolls": d_att,
        "defRolls": d_def,
        "attHigh": hi_att,
        "defHigh": hi_def,
        "attackerWinsTies": info["attackerWinsTies"],
        "attackerWins": att_wins,
        "committedDebater": committed_deb,
        "applied": applied,
        "deployedElectorateTroops": deployed_elec,
        "electorateNote": elec_note,
        "cpCost": eff_cp,
        "validation": val,
    }
    if args.json:
        print(json.dumps(result_obj, indent=2))
        return 0

    print(f"=== {lbl} ({att_side} {att_dice}d6 vs {def_side} {def_dice}d6){cp_summary} ===")
    if committed_deb:
        print(f"  Committed {committed_deb} (+1d6 bonus)")
    print(f"  {att_side:<10}: {d_att} (high={hi_att})")
    print(f"  {def_side:<10}: {d_def} (high={hi_def})" if def_dice > 0 else f"  {def_side:<10}: 0d6 (automatic win!)")
    if att_wins:
        verb = f"CONVERTED to {target_rel}!" if applied else f"SUCCEEDS! Run `./his flip {sp_name} --religion {target_rel}` (or pass `--apply`)."
        print(f"  Result:     {att_side} WINS ({hi_att} vs {hi_def}) -> {sp_name} {verb}")
        if deployed_elec:
            print(f"  Electorate: Deployed {', '.join(deployed_elec)} from Electorate Display -> {sp_name} (Rule 18.2/21.6).")
        elif elec_note:
            print(f"  Electorate: {elec_note}")
    else:
        print(f"  Result:     {def_side} HOLDS ({hi_def} vs {hi_att}) -> {sp_name} remains {info['religion']}.")
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_interceptors(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    map_json = load_map_json()
    live_map = http_get_json(base_url, "/api/map", {"name": "Map", "viewer": viewer})
    space_idx, sea_idx = build_space_lookup(map_json)
    sp_name, sea_name = resolve_space_name(args.dest, space_idx, sea_idx)

    if sea_name:
        info = compute_piracy_info(live_map, map_json, sea_name, target_power=args.target)
        if args.json:
            print(json.dumps(info, indent=2))
            return 0
        print(f"=== Sea/Piracy Check: {sea_name} ===")
        print(f"Port controllers:   {', '.join(info['portControllers']) or '(none)'}")
        print(f"Nearby naval pwrs:  {', '.join(info['nearbyNavalPowers']) or '(none)'}")
        print(f"Anti-piracy dice:   {info['antiPiracyDice']}d6")
        for s in info["antiPiracySources"]:
            print(f"  {s}")
        return 0

    if not sp_name:
        print(f"ERROR: Unknown space or sea zone '{args.dest}'.", file=sys.stderr)
        return 2
    if not args.mover:
        print("ERROR: Provide --mover <Power> for land interception analysis.", file=sys.stderr)
        return 2

    info = compute_move_reactors(live_map, map_json, args.mover, sp_name, origin=args.origin)
    if args.json:
        print(json.dumps(info, indent=2))
        return 0

    print(f"=== Move Reaction Check: {info['mover']} -> {info['dest']} [{info['controller']}, fort={info['fortified']}] ===")
    if info.get("preSLElectorateBlocked"):
        print("  WARN (Rule 21.6): Units may not move or retreat into an Electorate prior to the Schmalkaldic League.")
    if info["friendlyFortifiedBlocked"]:
        print("  Friendly fortified space (unbesieged): NO interceptions permitted (Rule 13.2).")
    if info["defenders"]:
        print("Defenders in destination:")
        for d in info["defenders"]:
            opts = []
            if d["canAvoid"]:
                opts.append("Avoid Battle")
            if d["canWithdraw"]:
                opts.append("Withdraw into Fortifications")
            ldrs = f" + {', '.join(d['leaders'])}" if d.get("leaders") else ""
            print(f"  {d['power']}: {d['units']} unit(s){ldrs} | options: {', '.join(opts) or 'Field Battle'}")
    elif info["emptyEnemyFortController"]:
        print(f"Empty enemy fortified space controlled by: {info['emptyEnemyFortController']}")
    else:
        print("Defenders in destination: (none)")

    if info["interceptors"]:
        print("Legal Interceptors (Rule 13.2, road-adjacent at war):")
        for it in info["interceptors"]:
            ldrs = f" + {', '.join(it['leaders'])}" if it["leaders"] else ""
            cav = " [cav]" if it["hasCavalry"] else ""
            print(f"  {it['power']} from {it['fromSpace']}: {it['units']} unit(s){ldrs}{cav}")
    else:
        print("Legal Interceptors: (none)")

    print("Direct board target power(s): " + (", ".join(info["allTargetPowers"]) if info["allTargetPowers"] else "(none)"))
    return 0


def cmd_path(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    map_json = load_map_json()
    live_map = http_get_json(base_url, "/api/map", {"name": "Map", "viewer": viewer})
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    space_idx, _sea_idx = build_space_lookup(map_json)

    src, _ = resolve_space_name(args.origin, space_idx)
    dst, _ = resolve_space_name(args.dest, space_idx)
    if not src:
        print(f"ERROR: Unknown origin space '{args.origin}'.", file=sys.stderr)
        return 2
    if not dst:
        print(f"ERROR: Unknown destination space '{args.dest}'.", file=sys.stderr)
        return 2

    q: deque = deque([(src, [src], [])])
    visited = {src}
    land_path = None
    land_edges = None
    while q:
        cur, path, edges = q.popleft()
        if cur == dst:
            land_path, land_edges = path, edges
            break
        sp = decoded[cur]
        for nxt in sp["roads"]:
            if nxt not in visited:
                visited.add(nxt)
                q.append((nxt, path + [nxt], edges + ["road"]))
        if not args.no_passes:
            for nxt in sp["passes"]:
                if nxt not in visited:
                    visited.add(nxt)
                    q.append((nxt, path + [nxt], edges + ["PASS"]))

    print(f"=== Path: {src} -> {dst} ===")
    if land_path:
        segs = [land_path[0]]
        for edge, node in zip(land_edges, land_path[1:]):
            segs.append(f"--({edge})--> {node}")
        print(f"Shortest land ({len(land_edges)} steps): " + " ".join(segs))
        for node in land_path:
            sp = decoded[node]
            u_by_owner = Counter()
            for u in sp["landUnits"]:
                u_by_owner[u["owner"]] += u["count"]
            u_str = ", ".join(f"{k}:{v}" for k, v in sorted(u_by_owner.items())) if u_by_owner else "empty"
            unr = " UNREST" if sp["unrest"] else ""
            elec = " [Electorate]" if sp["electorate"] else ""
            print(f"  {node:<15} ctrl={sp['controller']:<11} fort={str(sp['fortified']):<5} units={u_str}{unr}{elec}")
    else:
        print("Shortest land: NO land path exists (island/overseas).")

    if args.power:
        diplo = DiplomacyState.from_map(live_map)
        power = normalize_power(args.power) or args.power
        friendly = diplo.allies_of(power)
        sea_zones = map_json.get("seaZones") or {}

        def has_friendly_naval(sea_name: str) -> bool:
            for p in sea_pieces.get(sea_name, []):
                disp = piece_display_name(p)
                owner = normalize_power(disp.split()[0]) if disp.split() else None
                if owner in friendly:
                    return True
            return False

        def is_space_clear_for_transit(name: str) -> bool:
            sp = decoded[name]
            if sp["controller"] not in friendly:
                return False
            if sp["unrest"]:
                return False
            for u in sp["landUnits"] + sp["navalUnits"]:
                if u["owner"] not in friendly:
                    return False
            return True

        start_node = ("sp", src)
        goal_node = ("sp", dst)
        q2: deque = deque([(start_node, [start_node])])
        seen2 = {start_node}
        friendly_path = None
        while q2:
            cur, path = q2.popleft()
            if cur == goal_node:
                friendly_path = path
                break
            kind, name = cur
            if kind == "sp":
                if cur != start_node and not is_space_clear_for_transit(name):
                    continue
                sp = decoded[name]
                for nxt in sp["roads"] + sp["passes"]:
                    node = ("sp", nxt)
                    if node not in seen2 and (node == goal_node or is_space_clear_for_transit(nxt)):
                        seen2.add(node)
                        q2.append((node, path + [node]))
                if is_space_clear_for_transit(name):
                    for sea in sp["ports"]:
                        if has_friendly_naval(sea):
                            node = ("sea", sea)
                            if node not in seen2:
                                seen2.add(node)
                                q2.append((node, path + [node]))
            else:
                sz = sea_zones.get(name) or {}
                for adj_sea in sz.get("adjacent") or []:
                    if has_friendly_naval(adj_sea):
                        node = ("sea", adj_sea)
                        if node not in seen2:
                            seen2.add(node)
                            q2.append((node, path + [node]))
                for port in sz.get("ports") or []:
                    node = ("sp", port)
                    if node not in seen2 and (node == goal_node or is_space_clear_for_transit(port)):
                        seen2.add(node)
                        q2.append((node, path + [node]))

        print(f"\nFriendly/LOC trace for {power} (allies={sorted(friendly)}):")
        if friendly_path:
            formatted = " -> ".join(f"[{n}]" if k == "sea" else n for k, n in friendly_path)
            print(f"  VALID ({len(friendly_path) - 1} hops): {formatted}")
            elecs = [n for k, n in friendly_path[1:-1] if k == "sp" and decoded[n]["electorate"]]
            if elecs:
                print(f"  NOTE: Passes through Electorate(s) {', '.join(elecs)} — LOC blocked until Schmalkaldic League (Rule 12.1)!")
        else:
            print("  NO valid friendly/LOC path found.")
    return 0


def _match_cards_for_query(
    cards: List[dict],
    raw_query: str,
    cat_filter: Optional[str],
    deck_filter: Optional[str],
    search_text: bool,
) -> List[dict]:
    q_norm = norm_key(raw_query)
    out: List[dict] = []
    for c in cards:
        if cat_filter and cat_filter not in norm_key(c.get("category")):
            continue
        if deck_filter and deck_filter not in norm_key(c.get("deck")):
            continue
        if q_norm:
            if q_norm.isdigit():
                if str(c.get("number")) != q_norm:
                    continue
            else:
                hay = norm_key(f"{c.get('id', '')} {c.get('title', '')}")
                if search_text:
                    hay += " " + norm_key(c.get("text", ""))
                if q_norm not in hay:
                    continue
        out.append(c)
    return out


def cmd_card(args: argparse.Namespace, _base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    cards = load_cards_json()
    cat_filter = norm_key(args.category) if args.category else None
    deck_filter = norm_key(args.deck) if args.deck else None
    raw_terms = [q.strip() for q in (args.query or []) if q.strip()]
    joined = " ".join(raw_terms).strip()

    matches: List[dict] = _match_cards_for_query(cards, joined, cat_filter, deck_filter, bool(args.text))
    unmatched_terms: List[str] = []

    # Support multi-card queries (like `./his card "Foul Weather" "Gout"` or `./his card 31,32,37`)
    # whenever the single joined phrase yields no match.
    if not matches and raw_terms:
        split_terms: List[str] = []
        if len(raw_terms) > 1:
            for t in raw_terms:
                split_terms.extend([p.strip() for p in t.split(",") if p.strip()])
        elif "," in raw_terms[0]:
            split_terms = [p.strip() for p in raw_terms[0].split(",") if p.strip()]
        if len(split_terms) > 1:
            seen_nums: Set[Any] = set()
            for term in split_terms:
                sub = _match_cards_for_query(cards, term, cat_filter, deck_filter, bool(args.text))
                if not sub:
                    unmatched_terms.append(term)
                for c in sub:
                    key = c.get("number") if c.get("number") is not None else c.get("title")
                    if key not in seen_nums:
                        seen_nums.add(key)
                        matches.append(c)

    if args.json:
        print(json.dumps(matches, indent=2))
        return 0

    for ut in unmatched_terms:
        print(f"WARN: No card matched '{ut}'.", file=sys.stderr)

    if not matches:
        print("No matching cards found.")
        return 1

    print(f"Found {len(matches)} card(s):")
    for c in matches:
        rem = " [REMOVE]" if c.get("removeAfterPlay") else ""
        cp = c.get("cp")
        cp_s = f"{cp} CP" if cp is not None else "no CP"
        print(f"  #{c.get('number'):>3} {c.get('title')} ({cp_s}, {c.get('category')}, {c.get('deck')}){rem}")
        print(f"       {c.get('text', '')}")
    return 0


def cmd_discards(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    """List public cards in Discard Pile, Removed From Game, and Played Home Cards on Power Cards."""
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Power Cards"})
    cards_db = load_cards_json()
    by_title: Dict[str, dict] = {norm_key(c.get("title")): c for c in cards_db if c.get("title")}
    cat_filter = norm_key(args.category) if args.category else None

    def enrich(p: dict, source: str) -> Optional[dict]:
        title = str(p.get("basicName") or p.get("name") or "").strip()
        meta = by_title.get(norm_key(title)) or {}
        cat = str(meta.get("category") or ("Home" if str((p.get("properties") or {}).get("Home") or "") == "1" else "Event"))
        if cat_filter and cat_filter not in norm_key(cat):
            return None
        cp = meta.get("cp")
        if cp is None:
            cp = (p.get("properties") or {}).get("CP")
        return {
            "source": source,
            "id": p.get("id"),
            "number": meta.get("number"),
            "title": meta.get("title") or title,
            "cp": cp,
            "category": cat,
            "removeAfterPlay": bool(meta.get("removeAfterPlay")),
            "text": meta.get("text") or p.get("cardText") or "",
            "location": p.get("location") or p.get("zone") or source,
        }

    discard_cards: List[dict] = []
    removed_cards: List[dict] = []
    for d in state.get("decks") or []:
        dname = str(d.get("name") or "")
        if dname == "Discard Pile":
            for p in d.get("pieces") or []:
                rec = enrich(p, "Discard Pile")
                if rec:
                    discard_cards.append(rec)
        elif dname == "Removed From Game":
            for p in d.get("pieces") or []:
                rec = enrich(p, "Removed From Game")
                if rec:
                    removed_cards.append(rec)

    played_home: List[dict] = []
    for p in ((state.get("maps") or {}).get("Power Cards") or {}).get("pieces") or []:
        props = p.get("properties") or {}
        if str(props.get("Home") or "") == "1":
            rec = enrich(p, "Power Cards")
            if rec:
                played_home.append(rec)

    payload = {
        "discardPile": discard_cards,
        "removedFromGame": removed_cards,
        "playedHomeCards": played_home,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0

    def _print_section(header: str, items: List[dict]) -> None:
        print(f"=== {header} ({len(items)}) ===")
        if not items:
            print("  (none)")
            return
        for c in items:
            num_s = f"#{c['number']:>3}" if c.get("number") is not None else "#  ?"
            cp_s = f"{c['cp']} CP" if c.get("cp") is not None else "? CP"
            rem = " [REMOVE]" if c.get("removeAfterPlay") else ""
            print(f"  {num_s} {c['title']:<32} ({cp_s}, {c['category']}){rem} id={c['id']}")
            if args.text and c.get("text"):
                print(f"       {c['text']}")

    _print_section("Discard Pile", discard_cards)
    print()
    _print_section("Removed From Game", removed_cards)
    print()
    _print_section("Played Home Cards (Power Cards)", played_home)
    return 0


def cmd_debaters(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Religion,Power Cards,Map"})
    bonus_idx = debater_bonus_map()
    groups: Dict[str, List[dict]] = defaultdict(list)

    for map_name in ("Religion", "Power Cards", "Map"):
        for p in (state["maps"].get(map_name) or {}).get("pieces") or []:
            props = p.get("properties") or {}
            if "DebateVal" not in props:
                continue
            loc = str(p.get("location") or "")
            if loc == "offboard" and not args.all:
                continue
            rel = str(props.get("Religion") or "Other")
            dname = str(p.get("basicName") or p.get("name"))
            meta = bonus_idx.get(norm_key(dname)) or {}
            groups[rel].append({
                "id": p["id"],
                "name": dname,
                "val": props.get("DebateVal"),
                "commitment": props.get("Commitment") or p.get("name"),
                "map": map_name,
                "location": loc,
                "entryTurn": props.get("EntryTurn"),
                "bonus": meta.get("bonus") or "",
            })

    if args.json:
        print(json.dumps(groups, indent=2))
        return 0

    for rel in ("Catholic", "Lutheran", "Calvinist", "Anglican", "Other"):
        items = groups.get(rel) or []
        if not items:
            continue
        print(f"=== {rel} Debaters ({len(items)}) ===")
        for d in sorted(items, key=lambda x: (x["location"] == "offboard", str(x["commitment"]), -int(x["val"] or 0), x["name"])):
            where = f"{d['map']}/{d['location']}" if d["map"] != "Religion" else d["location"]
            et = f" (T{d['entryTurn']})" if d["location"] == "offboard" and d["entryTurn"] else ""
            btxt = f" | {d['bonus']}" if d["bonus"] else ""
            print(f"  {d['name']:<14} val={d['val']}  {d['commitment']:<11} @ {where}{et}  id={d['id']}{btxt}")
    return 0


def cmd_pool(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    data = http_get_json(base_url, "/api/map", {"name": "Land/Naval Units", "viewer": viewer, "search": args.search or ""})
    power_filter = normalize_power(args.power) if args.power else None
    pieces = data.get("pieces") or []

    grouped: Dict[str, List[dict]] = defaultdict(list)
    for p in pieces:
        disp = piece_display_name(p)
        if power_filter:
            hay = norm_key(f"{disp} {p.get('basicName', '')} {p.get('location', '')} {p.get('zone', '')}")
            pmeta = POWERS.get(power_filter) or {}
            p_variants = (
                {norm_key(power_filter), norm_key(pmeta.get("adjective"))}
                | {norm_key(v) for v in (pmeta.get("variants") or ())}
            )
            p_variants.discard("")
            if not any(v in hay for v in p_variants):
                continue
        grouped[disp].append(p)

    if args.json:
        print(json.dumps({k: [x["id"] for x in v] for k, v in sorted(grouped.items())}, indent=2))
        return 0

    if not grouped:
        print("No matching force pool pieces.")
        return 0

    for label, items in sorted(grouped.items()):
        ids = ", ".join(x["id"] for x in items[:8])
        more = f" (+{len(items) - 8} more)" if len(items) > 8 else ""
        print(f"  {len(items):2d}x  {label:<28} ids: {ids}{more}")
    return 0


def cmd_piece(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    results = []
    for pid in split_csv_args(args.ids):
        d = http_get_json(base_url, "/api/piece", {"id": pid, "viewer": viewer})
        results.append(d.get("piece") or d)

    if args.json:
        print(json.dumps(results, indent=2))
        return 0

    for p in results:
        cmds = [c.get("name", "") for c in (p.get("commands") or [])]
        print(
            f"id={p.get('id')} | {piece_display_name(p)} (basic={p.get('basicName')!r}) "
            f"@ {p.get('map')}/{p.get('location') or p.get('zone')} ({p.get('x')},{p.get('y')})"
        )
        if p.get("properties"):
            print(f"  props:    {p['properties']}")
        if p.get("cardText"):
            print(f"  cardText: {p['cardText']}")
        print(f"  commands: {cmds}")
    return 0


def cmd_audit_cards(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards"})
    hands = state.get("hands") or {}
    decks = state.get("decks") or []
    maps = state.get("maps") or {}

    hand_total = sum(int((hands.get(p) or {}).get("count", 0)) for p in MAJOR_POWERS)
    by_deck = {d["name"]: d for d in decks}

    played_homes = []
    for p in (maps.get("Power Cards") or {}).get("pieces") or []:
        props = p.get("properties") or {}
        if str(props.get("Home")) == "1":
            played_homes.append((p.get("location"), p.get("name"), p.get("id")))

    loose_map_cards = []
    for p in (maps.get("Map") or {}).get("pieces") or []:
        props = p.get("properties") or {}
        if not p.get("deck") and (str(props.get("Card")) == "1" or str(props.get("Home")) == "1"):
            loose_map_cards.append((p.get("name"), p.get("location"), (p.get("x"), p.get("y")), p.get("id")))

    print("=== Card Lifecycle & Reconciliation Audit ===")
    print(f"Hands ({hand_total} total): " + " | ".join(f"{p}={(hands.get(p) or {}).get('count', 0)}" for p in MAJOR_POWERS))
    print(f"Played Home Cards on Power Cards ({len(played_homes)}):")
    for loc, nm, pid in played_homes:
        print(f"  {nm} @ {loc} (id={pid})")
    if loose_map_cards:
        print(f"Loose Cards on Map outside decks ({len(loose_map_cards)}):")
        for nm, loc, pos, pid in loose_map_cards:
            print(f"  {nm} @ {loc} {pos} (id={pid})")

    print("Decks:")
    for d in decks:
        if d.get("count", 0) > 0 or d.get("name") in ("Cards", "Discard Pile", "Removed From Game", "Diplomacy Deck"):
            print(f"  {d['map']}/{d['name']:<26} count={d['count']}")

    in_play_main = (
        hand_total
        + len(played_homes)
        + len(loose_map_cards)
        + int((by_deck.get("Cards") or {}).get("count", 0))
        + int((by_deck.get("Discard Pile") or {}).get("count", 0))
        + int((by_deck.get("Removed From Game") or {}).get("count", 0))
    )
    future_main = sum(
        int(d.get("count", 0))
        for d in decks
        if d.get("name") in ("1517", "Turn 3", "Turn 4", "Turn 5", "Turn 6", "Turn 7", "Variable", "Add Turn After SL")
    )
    print(f"Main deck + hands + played homes + discard + removed = {in_play_main} | future/variable decks = {future_main}")
    return 0


def parse_dice_results(new_log_lines: List[str]) -> List[int]:
    dice: List[int] = []
    for line in new_log_lines:
        m = re.search(r"rolls?\s+\d+\s*d\d+[^:]*:\s*([0-9,\s]+)", line, re.IGNORECASE)
        if m:
            dice.extend(int(x) for x in re.findall(r"\d+", m.group(1)))
    return dice


def cmd_roll(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    results = []
    for spec in args.specs:
        if ":" in spec:
            raw_actor, raw_count = spec.split(":", 1)
            actor = normalize_power(raw_actor) or raw_actor
            count = int(raw_count)
        else:
            actor = normalize_power(args.actor) or args.actor
            count = int(spec)
        label = args.label or ""
        if len(args.specs) > 1 and label:
            roll_label = f"{label} ({actor} {count}d6)"
        else:
            roll_label = label
        payload: Dict[str, Any] = {"actor": actor, "count": count}
        if roll_label:
            payload["label"] = roll_label
        resp = http_post_json(base_url, "/api/dice/roll", payload)
        lines = resp.get("newLogLines") or []
        dice = parse_dice_results(lines)
        hits_56 = sum(1 for d in dice if d >= 5)
        hits_36 = sum(1 for d in dice if d >= 3)
        hi = max(dice) if dice else None
        results.append({
            "actor": actor,
            "count": count,
            "dice": dice,
            "hits56": hits_56,
            "hits36": hits_36,
            "highest": hi,
            "newLogLines": lines,
        })

    if args.json:
        print(json.dumps(results, indent=2))
        return 0

    for r in results:
        dice_s = ", ".join(str(d) for d in r["dice"]) if r["dice"] else "(check log)"
        extra = f" | 3-6 hits={r['hits36']}" if args.siege_artillery else ""
        print(f"{r['actor']} ({r['count']}d6): [{dice_s}] -> 5-6 hits={r['hits56']}, high={r['highest']}{extra}")
    return 0


def cmd_chat(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    msg = " ".join(args.message).strip()
    if not msg:
        print("ERROR: Chat message cannot be empty.", file=sys.stderr)
        return 2
    actor = normalize_power(args.actor) or args.actor
    resp = http_post_json(base_url, "/api/chat", {"actor": actor, "message": msg})
    if args.json:
        print(json.dumps(resp, indent=2))
    else:
        print(f"Posted chat as {actor} (logSeq=#{resp.get('logSeq', '?')}): {msg}")
    return 0


def cmd_save(args: argparse.Namespace, base_url: str, _viewer: str, session: dict, session_path: Optional[str]) -> int:
    raw = args.name.strip()
    if os.path.isabs(raw) or os.sep in raw:
        out_path = os.path.abspath(raw)
    else:
        saves_dir = session.get("savesDir") or "saves"
        base_dir = os.path.dirname(session_path) if session_path else repo_root()
        fname = raw if raw.endswith(".vsav") else f"{raw}.vsav"
        out_path = os.path.abspath(os.path.join(base_dir, saves_dir, fname))
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    resp = http_post_json(base_url, "/api/game/save", {"path": out_path})
    if args.json:
        print(json.dumps(resp, indent=2))
    else:
        print(f"Saved checkpoint: {out_path}")
    return 0


def cmd_table(args: argparse.Namespace, _base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    tables = load_tables_json()
    if not tables:
        print("ERROR: rules/tables.json not found.", file=sys.stderr)
        return 1
    topic = norm_key(args.topic or "")
    if not topic:
        print("Available tables: debaters, dow, chateau, newworld, pregnancy, protestant, powers, leaders")
        return 0
    if args.json:
        print(json.dumps(tables, indent=2))
        return 0

    if topic.startswith("deb"):
        for rel in ("Catholic", "Lutheran", "Calvinist", "Anglican"):
            items = [d for d in tables.get("debaters", []) if d["religion"] == rel]
            print(f"=== {rel} Debaters ({len(items)}) ===")
            for d in items:
                print(f"  {d['name']:<14} val={d['value']}  T{d['entryTurn']}  {d['bonus']}")
    elif topic in ("dow", "war", "diplomacy", "diplo"):
        print("=== Declarations of War Cost Matrix (Rule 9.6) ===")
        for p, row in (tables.get("dowCosts") or {}).items():
            pairs = " | ".join(f"{k}:{v}" for k, v in row.items())
            print(f"  {p:<10} -> {pairs}")
    elif topic.startswith("chat"):
        ch = tables.get("chateauTable") or {}
        print("=== Chateau Table (Patron of the Arts) ===")
        print(f"Requirement: {ch.get('requirement')}")
        print("Modifiers:   " + " ; ".join(ch.get("modifiers") or []))
        for r in ch.get("rows") or []:
            print(f"  {r['roll']:<10} VP=+{r['vp']}  {r['cards']}")
    elif topic in ("newworld", "nw", "riches", "explore", "conquest"):
        nw = tables.get("newWorld") or {}
        print("=== New World Riches Table (2d6; +1 Colony/Potosi w/ Plantations) ===")
        print("  Roll   Inca        Aztec       Maya        Potosi      Colony")
        for roll in range(2, 13):
            r = (nw.get("richesTable") or {}).get("rows", {}).get(str(roll), {})
            print(f"  {roll:>4}   {r.get('Inca',''):<11} {r.get('Aztec',''):<11} {r.get('Maya',''):<11} {r.get('Potosi',''):<11} {r.get('Colony','')}")
        print("\n=== Exploration Table (2d6 + Explorer + 2 Mercator) ===")
        for row in nw.get("explorationTable") or []:
            print(f"  {row['roll']:<10} {row['result']}")
        print("\n=== Conquests Table (2d6 + Conquistador + 2 Smallpox) ===")
        for row in nw.get("conquestsTable") or []:
            print(f"  {row['roll']:<10} {row['result']}")
    elif topic.startswith("preg"):
        pr = tables.get("pregnancyChart") or {}
        print("=== Henry's Wives' Pregnancy Chart ===")
        print(pr.get("note", ""))
        for row in pr.get("rows") or []:
            print(f"  {row['roll']:<4} {row['result']}")
    elif topic.startswith("prot"):
        print("=== Protestant Spaces Track (Papal VP / Protestant VP) ===")
        rows = tables.get("protestantSpacesTrack") or []
        i = 0
        while i < len(rows):
            j = i
            while j + 1 < len(rows) and rows[j + 1]["papacyVP"] == rows[i]["papacyVP"] and rows[j + 1]["protestantVP"] == rows[i]["protestantVP"]:
                j += 1
            rng = f"{rows[i]['spaces']}" if i == j else f"{rows[i]['spaces']}-{rows[j]['spaces']}"
            print(f"  Spaces {rng:<6} -> Papacy {rows[i]['papacyVP']:>2} VP | Protestant {rows[i]['protestantVP']} VP")
            i = j + 1
    elif topic.startswith("pow") or topic.startswith("key") or topic.startswith("rul"):
        for p, pdata in (tables.get("powers") or {}).items():
            print(f"=== {p} ===")
            if pdata.get("keysChart"):
                print("  Keys:   " + " | ".join(f"{k['keys']}k={k['cards']}c/{k['vp']}VP" for k in pdata["keysChart"]))
            elif pdata.get("cardsRule"):
                print(f"  Cards:  {pdata['cardsRule']}")
            for r in pdata.get("rulers") or []:
                note = f" ({r['note']})" if r.get("note") else ""
                print(f"  Ruler:  {r['name']} — Admin {r['admin']}, CardBonus +{r['cardBonus']}{note}")
    elif topic.startswith("lead"):
        print("=== Army & Naval Leaders (Battle / Command / Piracy) ===")
        by_owner: Dict[str, List[Tuple[str, dict]]] = defaultdict(list)
        seen_l: Set[str] = set()
        for lname, meta in LEADER_RATINGS.items():
            if lname == "Doria":  # alias for Andrea Doria
                continue
            if lname in seen_l:
                continue
            seen_l.add(lname)
            by_owner[str(meta.get("owner") or "Neutral")].append((lname, meta))
        for p in list(MAJOR_POWERS) + ["Neutral"]:
            items = by_owner.get(p) or []
            if not items:
                continue
            print(f"  {p}:")
            for lname, m in items:
                if m["type"] == "naval":
                    pir_s = f" | piracy={m['piracy']}" if m["piracy"] else ""
                    print(f"    {lname:<20} NAVAL  battle={m['battle']}{pir_s}")
                else:
                    print(f"    {lname:<20} ARMY   battle={m['battle']} | command={m['command']}")
    else:
        print(f"ERROR: Unknown table '{args.topic}'. Choose: debaters, dow, chateau, newworld, pregnancy, protestant, powers, leaders.", file=sys.stderr)
        return 2
    return 0


def cmd_flip(args: argparse.Namespace, base_url: str, viewer: str, session: dict, session_path: Optional[str]) -> int:
    map_json = load_map_json()
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    gp = state.get("globalProperties") or {}
    decoded, _ = decode_spaces(live_map, map_json)
    space_idx, _ = build_space_lookup(map_json)

    sp_name, _ = resolve_space_name(args.space, space_idx)
    if not sp_name:
        print(f"ERROR: Unknown space '{args.space}'.", file=sys.stderr)
        return 2
    sp = decoded[sp_name]
    actor = normalize_power(args.actor) or args.actor
    actions_done: List[str] = []

    sl_active = str(gp.get("SLeague") or "no").strip().lower() not in ("", "no", "false", "0", "none")
    want_rel_val: Optional[str] = None
    want_ctrl_val: Optional[str] = None
    want_unrest_val: Optional[bool] = None
    unrest_val: Optional[dict] = None
    cp_summary = ""

    if args.religion:
        want_rel = "Catholic" if norm_key(args.religion).startswith("cat") else (
            "Protestant" if norm_key(args.religion).startswith("prot") else None
        )
        if not want_rel:
            print(f"ERROR: --religion must be Catholic or Protestant (got '{args.religion}').", file=sys.stderr)
            return 2
        want_rel_val = want_rel
        if sp["religion"] == want_rel:
            actions_done.append(f"religion already {want_rel}")
        else:
            marker_id = sp["keyMarkerId"] or sp["hexMarkerId"]
            if not marker_id:
                print(f"ERROR: No religious marker found in {sp_name}.", file=sys.stderr)
                return 1
            cmd_name = f"Convert to {want_rel}"
            http_post_json(base_url, "/api/pieces/command", {"pieceId": marker_id, "command": cmd_name, "actor": actor})
            actions_done.append(f"religion -> {want_rel} (piece {marker_id})")
            if want_rel == "Protestant" and sp.get("electorate") and not getattr(args, "no_electorate_troops", False):
                can_dep, reason = can_deploy_electorate_regulars(sp, sl_active)
                waiting = find_electorate_display_pieces(live_map, sp_name)
                if waiting:
                    if can_dep:
                        http_post_json(
                            base_url,
                            "/api/pieces/move",
                            {
                                "pieceIds": [p["id"] for p in waiting],
                                "map": "Map",
                                "region": sp["vassalRegion"],
                                "actor": "Protestant",
                            },
                        )
                        dep_names = ", ".join(piece_display_name(p) for p in waiting)
                        actions_done.append(f"deployed Electorate troops ({dep_names}) -> {sp_name}")
                    elif reason:
                        actions_done.append(reason)

    if args.controller:
        want_ctrl = normalize_power(args.controller)
        ctrl_cmd = (POWERS.get(want_ctrl) or {}).get("controlCommand") if want_ctrl else None
        if not want_ctrl or not ctrl_cmd:
            print(f"ERROR: Unknown controller '{args.controller}'.", file=sys.stderr)
            return 2
        want_ctrl_val = want_ctrl
        if sp["controller"] == want_ctrl:
            actions_done.append(f"controller already {want_ctrl}")
        elif sp["key"]:
            print(
                f"ERROR: {sp_name} is a Key space — use `./his capture-key {sp_name} --by {want_ctrl}` instead.",
                file=sys.stderr,
            )
            return 2
        else:
            marker_id = sp["hexMarkerId"]
            if not marker_id:
                print(f"ERROR: No control hex marker found in {sp_name}.", file=sys.stderr)
                return 1
            http_post_json(base_url, "/api/pieces/command", {"pieceId": marker_id, "command": ctrl_cmd, "actor": actor})
            actions_done.append(f"controller -> {want_ctrl} (piece {marker_id})")

    if args.unrest:
        unrest_low = args.unrest.strip().lower()
        if unrest_low in ("on", "true", "yes", "1", "add"):
            want_unrest = True
        elif unrest_low in ("off", "false", "no", "0", "clear", "remove"):
            want_unrest = False
        else:
            print(f"ERROR: --unrest must be on, off, or clear (got '{args.unrest}').", file=sys.stderr)
            return 2
        want_unrest_val = want_unrest
        if sp["unrest"] == want_unrest:
            actions_done.append(f"unrest already {'ON' if want_unrest else 'OFF'}")
        else:
            marker_id = sp["keyMarkerId"] or sp["hexMarkerId"]
            if not marker_id:
                print(f"ERROR: No marker found in {sp_name} for unrest toggle.", file=sys.stderr)
                return 1
            detail = http_get_json(base_url, "/api/piece", {"id": marker_id, "viewer": viewer})
            cmds = [c.get("name", "") for c in ((detail.get("piece") or detail).get("commands") or [])]
            cmd_name = next((c for c in cmds if "unrest" in c.lower()), "Unrest")
            http_post_json(base_url, "/api/pieces/command", {"pieceId": marker_id, "command": cmd_name, "actor": actor})
            actions_done.append(f"unrest -> {'ON' if want_unrest else 'OFF'} via '{cmd_name}'")
            if not want_unrest:
                is_free = bool(getattr(args, "free", False))
                unrest_cp = 0 if is_free else 2
                if not is_free:
                    upd_res = update_impulse_runtime(session_path, session, lambda rt: record_impulse_cp(rt, actor, 2))
                    if upd_res:
                        imp, _ = upd_res
                        if imp.get("cpBudget") is not None:
                            cp_summary = f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"
                rt = load_runtime(session_path, session) if (session_path and session) else None
                unrest_val = validate_unrest_posthoc(
                    decoded,
                    sp_name,
                    actor,
                    clear=True,
                    cp_cost=unrest_cp,
                    runtime=rt,
                )

    if not actions_done:
        print("ERROR: Specify at least one of --religion, --controller, or --unrest.", file=sys.stderr)
        return 2
    val = validate_flip_posthoc(
        sp,
        want_rel=want_rel_val,
        want_ctrl=want_ctrl_val,
        want_unrest=want_unrest_val,
        sl_active=sl_active,
    )
    if unrest_val is not None:
        val = make_validation(
            list(val.get("violations") or []) + list(unrest_val.get("violations") or []),
            list(val.get("warnings") or []) + list(unrest_val.get("warnings") or []),
            list(val.get("notes") or []) + list(unrest_val.get("notes") or []),
        )
    if args.json:
        print(json.dumps({"space": sp_name, "actions": actions_done, "validation": val}, indent=2))
        return 0
    print(f"Updated {sp_name}: " + "; ".join(actions_done) + cp_summary)
    for ln in format_validation_lines(val):
        print(ln)
    return 0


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
    space_idx, sea_idx = build_space_lookup(map_json)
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


def cmd_move(args: argparse.Namespace, base_url: str, viewer: str, session: dict, sp: Optional[str]) -> int:
    piece_ids = split_csv_args(args.piece_ids)
    if not piece_ids:
        print("ERROR: Provide one or more piece IDs.", file=sys.stderr)
        return 2

    actor = normalize_power(args.actor) or args.actor
    dest_raw = args.to.strip()
    dest_payload = build_destination_payload(
        dest_raw, args.map, args.zone, is_deck=args.deck, allow_shorthands=True
    )
    payload: Dict[str, Any] = {"pieceIds": piece_ids, "actor": actor, **dest_payload}

    # Snapshot board before moving so we can emit post-hoc rule validation on Map moves
    pre_state: Optional[dict] = None
    dest_space: Optional[str] = None
    dest_sea: Optional[str] = None
    map_json: Optional[dict] = None
    if not args.deck and dest_payload.get("map") == "Map" and actor in POWERS:
        try:
            map_json = load_map_json()
            sp_idx, sea_idx = build_space_lookup(map_json)
            dest_space, dest_sea = resolve_space_name(dest_payload.get("region") or dest_payload.get("zone") or dest_raw, sp_idx, sea_idx)
            if dest_space or dest_sea:
                pre_state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map"})
        except Exception:
            pre_state = None

    resp = http_post_json(base_url, "/api/pieces/move", payload)

    val: Optional[dict] = None
    if pre_state and map_json and (dest_space or dest_sea):
        try:
            pre_map = (pre_state.get("maps") or {}).get("Map") or {}
            gp = pre_state.get("globalProperties") or {}
            sl_active = str(gp.get("SLeague") or "no").strip().lower() not in ("", "no", "false", "0", "none")
            rt = load_runtime(sp, session) if (sp and session) else None
            val = validate_move_posthoc(
                pre_map,
                map_json,
                actor,
                piece_ids,
                dest_space=dest_space,
                dest_sea=dest_sea,
                sl_active=sl_active,
                runtime=rt,
            )
        except Exception:
            val = None

    if args.json:
        out_json = dict(resp)
        if val is not None:
            out_json["validation"] = val
        print(json.dumps(out_json, indent=2))
    else:
        print(f"Moved {len(piece_ids)} piece(s) -> {dest_raw} (logSeq=#{resp.get('logSeq', '?')})")
        if val is not None:
            for ln in format_validation_lines(val):
                print(ln)
    return 0


def cmd_spawn(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    actor = normalize_power(args.actor) or args.actor
    dest_raw = args.to.strip()
    dest_payload = build_destination_payload(dest_raw, args.map, args.zone)
    payload: Dict[str, Any] = {"slot": args.slot, "actor": actor, **dest_payload}

    resp = http_post_json(base_url, "/api/pieces/spawn", payload)
    if args.json:
        print(json.dumps(resp, indent=2))
    else:
        pid = (resp.get("piece") or {}).get("id") or resp.get("pieceId") or "?"
        print(f"Spawned '{args.slot}' -> {payload.get('map', args.map or 'Map')}/{dest_raw} (id={pid})")
    return 0


def cmd_prop(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    actor = normalize_power(args.actor) or args.actor
    resp = http_post_json(base_url, "/api/properties/set", {"name": args.name, "value": args.value, "actor": actor})
    if args.json:
        print(json.dumps(resp, indent=2))
    else:
        print(f"Property {resp.get('name')}: {resp.get('oldValue')} -> {resp.get('newValue')}")
    return 0


def cmd_deal(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    actor = normalize_power(args.actor) or args.actor
    results = []
    for spec in args.specs:
        if ":" not in spec:
            print(f"ERROR: Expected Power:Count (e.g. Ottoman:5), got '{spec}'.", file=sys.stderr)
            return 2
        raw_p, raw_c = spec.split(":", 1)
        power = normalize_power(raw_p)
        if not power or power not in MAJOR_POWERS:
            print(f"ERROR: Unknown major power '{raw_p}'.", file=sys.stderr)
            return 2
        count = int(raw_c)
        if count <= 0:
            continue
        resp = http_post_json(base_url, "/api/decks/draw", {"deck": args.deck, "count": count, "toSide": power, "actor": actor})
        results.append({"power": power, "count": resp.get("drawnCount", 0), "remaining": resp.get("remainingInDeck")})
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        summary = " | ".join(f"{r['power']} +{r['count']}" for r in results)
        rem = results[-1]["remaining"] if results else "?"
        print(f"Dealt from {args.deck}: {summary} (remaining={rem})")
    return 0


def cmd_transfer_random(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    from_p = normalize_power(args.from_power)
    if not from_p or from_p not in MAJOR_POWERS:
        print(f"ERROR: Unknown --from power '{args.from_power}'.", file=sys.stderr)
        return 2
    actor = normalize_power(args.actor) or args.actor
    payload: Dict[str, Any] = {
        "fromSide": from_p,
        "count": int(args.count),
        "excludeHome": not args.allow_home,
        "excludeMandatory": bool(args.exclude_mandatory),
        "actor": actor,
    }
    to_low = norm_key(args.to)
    if to_low in ("discard", "discard pile"):
        payload["toDeck"] = "Discard Pile"
    elif to_low in ("removed", "removed from game"):
        payload["toDeck"] = "Removed From Game"
    else:
        to_p = normalize_power(args.to)
        if not to_p or to_p not in MAJOR_POWERS:
            print(f"ERROR: Unknown --to power or deck '{args.to}'.", file=sys.stderr)
            return 2
        payload["toSide"] = to_p

    resp = http_post_json(base_url, "/api/hands/transfer-random", payload)
    if args.json:
        print(json.dumps(resp, indent=2))
        return 0
    if resp.get("cards"):
        c_str = ", ".join(f"{c['name']} ({c.get('cp', '?')} CP)" for c in resp["cards"])
        print(f"Randomly discarded from {from_p} -> {resp.get('toDeck')}: {c_str} ({from_p} hand now {resp.get('fromRemainingCount')})")
    else:
        print(f"Transferred {resp.get('transferredCount')} random card(s): {from_p} -> {resp.get('toSide')} ({from_p} hand now {resp.get('fromRemainingCount')})")
    return 0


def cmd_purge_diplomacy(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    actor = normalize_power(args.actor) or args.actor
    resp = http_post_json(base_url, "/api/decks/purge-diplomacy", {"deck": args.deck, "actor": actor})
    if args.json:
        print(json.dumps(resp, indent=2))
    else:
        print(
            f"Purged {resp.get('purgedCount', 0)} stray (D) card(s) from {resp.get('deck')} -> Diplomacy Deck "
            f"(Cards={resp.get('remainingCount')}, Diplomacy Deck={resp.get('diplomacyDeckCount', '?')})"
        )
    return 0


def cmd_debate(args: argparse.Namespace, base_url: str, viewer: str, session: dict, sp: Optional[str]) -> int:
    caller_role, _ = detect_caller_role(session)
    human_power = normalize_role(session.get("humanPower"))
    if caller_role and caller_role != "GM":
        if caller_role not in ("Papacy", "Protestant"):
            print(f"ERROR: Only GM, Papacy, or Protestant may invoke `./his debate` (detected role: {caller_role}).", file=sys.stderr)
            return 2
        if human_power in ("Papacy", "Protestant"):
            print(
                f"PAUSE: Human plays {human_power} — pause and notify GM via `./his send --to GM \"[PAUSE] ...\"` to resolve this Theological Debate.",
                file=sys.stderr,
            )
            return 2

    zone_map = {"german": "Lutheran", "lutheran": "Lutheran", "french": "Calvinist", "calvinist": "Calvinist", "english": "Anglican", "anglican": "Anglican"}
    zone_canon_map = {"Lutheran": "German", "Calvinist": "French", "Anglican": "English"}
    prot_rel = zone_map.get(norm_key(args.zone))
    if not prot_rel:
        print(f"ERROR: --zone must be German, French, or English (got '{args.zone}').", file=sys.stderr)
        return 2
    lang_zone = zone_canon_map[prot_rel]
    att_side = normalize_power(args.side) or "Papacy"
    if att_side not in ("Papacy", "Protestant"):
        print(f"ERROR: --side must be Papacy or Protestant (got '{args.side}').", file=sys.stderr)
        return 2

    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Religion,Map"})
    bonus_idx = debater_bonus_map()
    debaters: List[dict] = []
    seen_ids: Set[str] = set()
    for map_name in ("Religion", "Map"):
        for p in (state["maps"].get(map_name) or {}).get("pieces") or []:
            props = p.get("properties") or {}
            dname = str(p.get("basicName") or p.get("name") or "")
            loc = str(p.get("location") or "")
            # Normal debaters live on Religion; excommunicated Luther may sit on Map Turn Track
            is_excomm_luther = (map_name == "Map" and norm_key(dname) == "luther" and "turn" in loc.lower())
            if not is_excomm_luther and ("DebateVal" not in props or loc == "offboard" or map_name != "Religion"):
                continue
            if p["id"] in seen_ids:
                continue
            seen_ids.add(p["id"])
            comm = str(props.get("Commitment") or p.get("name") or ("Committed" if is_excomm_luther else ""))
            val = int(props.get("DebateVal") or (4 if is_excomm_luther else 0))
            rel = str(props.get("Religion") or ("Lutheran" if is_excomm_luther else ""))
            debaters.append({
                "id": p["id"],
                "name": dname,
                "val": val,
                "religion": rel,
                "committed": comm.lower().startswith("comm") or is_excomm_luther,
                "excommunicated": is_excomm_luther,
                "meta": bonus_idx.get(norm_key(dname)) or {},
            })

    excluded = {norm_key(x) for x in split_csv_args(args.exclude)}
    att_rel = "Catholic" if att_side == "Papacy" else prot_rel
    def_rel = prot_rel if att_side == "Papacy" else "Catholic"

    att_pool = [d for d in debaters if d["religion"] == att_rel and not d["committed"] and not d["excommunicated"] and norm_key(d["name"]) not in excluded]
    want_comm = norm_key(args.target).startswith("comm")
    def_pool = [d for d in debaters if d["religion"] == def_rel and (d["committed"] == want_comm) and not d["excommunicated"] and norm_key(d["name"]) not in excluded]

    def pick_debater(pool: List[dict], explicit: Optional[str], role_lbl: str) -> dict:
        if explicit:
            ek = norm_key(explicit)
            matches = [d for d in debaters if d["religion"] == (att_rel if role_lbl == "attacker" else def_rel) and norm_key(d["name"]) == ek]
            if not matches:
                raise RuntimeError(f"Requested {role_lbl} '{explicit}' not found active in {att_rel if role_lbl == 'attacker' else def_rel} pool.")
            return matches[0]
        if not pool:
            raise RuntimeError(f"No eligible {role_lbl} debaters available.")
        return secrets.choice(pool)

    attacker = pick_debater(att_pool, args.attacker, "attacker")
    defender = pick_debater(def_pool, args.defender, "defender")

    att_dice = attacker["val"] + 3
    def_dice = defender["val"] + (1 if defender["committed"] else 2)
    notes: List[str] = []

    att_eff = (attacker["meta"].get("debateEffect") or {}) if not attacker["committed"] else {}
    def_eff = (defender["meta"].get("debateEffect") or {}) if not defender["committed"] else {}
    if att_eff.get("attackDice"):
        zreq = att_eff.get("attackDiceZone")
        if not zreq or norm_key(zreq) == norm_key(lang_zone):
            att_dice += int(att_eff["attackDice"])
            notes.append(f"+{att_eff['attackDice']}d6 {attacker['name']} attack bonus")
    if args.papal_mod:
        if att_side == "Papacy":
            att_dice += int(args.papal_mod)
        else:
            def_dice += int(args.papal_mod)
        notes.append(f"Papal mod {args.papal_mod:+d}d6")
    if args.prot_mod:
        if att_side == "Protestant":
            att_dice += int(args.prot_mod)
        else:
            def_dice += int(args.prot_mod)
        notes.append(f"Protestant mod {args.prot_mod:+d}d6")

    bonus_flip = int(att_eff.get("winnerBonusFlip", 0)) + int(def_eff.get("winnerBonusFlip", 0))
    if bonus_flip:
        notes.append(f"Aleander mandatory +{bonus_flip} extra space flip to winner!")
    if att_eff.get("ignoreLossOn56") or def_eff.get("ignoreLossOn56"):
        notes.append("Campeggio active (roll 1d6 if Papacy loses; 5-6 ignores result!)")
    if defender.get("excommunicated"):
        notes.append(f"{defender['name']} is excommunicated (substituted via Here I Stand -> committed dice)")

    att_dice = max(1, att_dice)
    def_dice = max(1, def_dice)
    def_side = "Protestant" if att_side == "Papacy" else "Papacy"
    campeggio_active = bool(att_eff.get("ignoreLossOn56") or def_eff.get("ignoreLossOn56"))
    is_free = bool(getattr(args, "free", False))
    is_round2 = bool(getattr(args, "round2", False))

    if args.draw or args.dry_run:
        # Check fog-of-war-safe Here I Stand / Wartburg eligibility for German debates
        sub_check: Optional[dict] = None
        if lang_zone == "German" and not args.dry_run:
            code, resp = http_request_status("POST", base_url, "/api/reactions/eligible", payload={"trigger": "debate_german", "actor": att_side})
            if code == 200 and resp.get("ok"):
                sub_check = resp

        eff_cp = 0 if (args.dry_run or is_free or is_round2) else 3
        cp_summary = ""
        if eff_cp > 0:
            def _charge_debate_draw(rt: dict) -> Tuple[dict, Optional[str]]:
                imp = rt.get("impulse") or {}
                pending = rt.get("debateDrawCharged")
                if (
                    isinstance(pending, dict)
                    and pending.get("power") == att_side
                    and pending.get("zone") == lang_zone
                    and imp.get("power") == att_side
                    and int(imp.get("cpSpent") or 0) >= 3
                ):
                    return imp, None
                imp, w = record_impulse_cp(rt, att_side, eff_cp)
                rt["debateDrawCharged"] = {"power": att_side, "zone": lang_zone, "card": imp.get("card")}
                return imp, w

            upd_res = update_impulse_runtime(sp, session, _charge_debate_draw)
            if upd_res:
                imp, _ = upd_res
                if imp.get("cpBudget") is not None:
                    cp_summary = f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"

        post_rt = load_runtime(sp, session) if (sp and session) else None
        val = validate_debate_posthoc(
            lang_zone,
            att_side,
            attacker,
            defender,
            cp_cost=eff_cp,
            runtime=post_rt,
        )
        if args.json:
            print(json.dumps({
                "stage": "draw",
                "zone": lang_zone,
                "attSide": att_side,
                "defSide": def_side,
                "attacker": attacker,
                "defender": defender,
                "attDice": att_dice,
                "defDice": def_dice,
                "notes": notes,
                "reactionEligible": (sub_check or {}).get("eligibleSides"),
                "cpCost": eff_cp,
                "validation": val,
            }, indent=2))
            return 0
        tag = "[DRAW]" if args.draw else "[DRY-RUN]"
        print(f"{tag} {lang_zone} Debate ({att_side} attacks {args.target}){cp_summary}:")
        print(f"  Attacker ({att_side}): {attacker['name']} (val {attacker['val']}, {'comm' if attacker['committed'] else 'uncomm'}) -> {att_dice}d6")
        print(f"  Defender ({def_side}): {defender['name']} (val {defender['val']}, {'comm' if defender['committed'] else 'uncomm'}) -> {def_dice}d6")
        if notes:
            print("  Notes:    " + " | ".join(notes))
        if sub_check is not None:
            elig = sub_check.get("eligibleSides") or []
            if "Protestant" in elig and norm_key(defender["name"]) != "luther":
                print(
                    "  Window:   Protestant holds an eligible German-debate card (Here I Stand) — "
                    "prompt via `./his react --trigger debate_german --to Protestant --announce \"...\"` before resolving!"
                )
            else:
                print("  Window:   [ALL CLEAR] No Protestant German-debate substitution card eligible — proceed to `--resolve`!")
        print(
            f"  Next:     `./his debate --zone {lang_zone} --side {att_side} --target {args.target} "
            f"--attacker \"{attacker['name']}\" --defender \"{defender['name']}\" --resolve --apply`"
        )
        for ln in format_validation_lines(val):
            print(ln)
        return 0

    eff_cp = 0 if (is_free or is_round2) else 3
    cp_summary = ""
    if eff_cp > 0:
        def _charge_debate_resolve(rt: dict) -> Tuple[dict, Optional[str]]:
            imp = rt.get("impulse") or {}
            pending = rt.pop("debateDrawCharged", None)
            if (
                isinstance(pending, dict)
                and pending.get("power") == att_side
                and imp.get("power") == att_side
                and int(imp.get("cpSpent") or 0) >= 3
            ):
                return imp, None
            imp, w = record_impulse_cp(rt, att_side, eff_cp)
            return imp, w

        upd_res = update_impulse_runtime(sp, session, _charge_debate_resolve)
        if upd_res:
            imp, _ = upd_res
            if imp.get("cpBudget") is not None:
                cp_summary = f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"

    lbl = f"{lang_zone} Debate: {attacker['name']} ({att_dice}d6) vs {defender['name']} ({def_dice}d6)"
    r_att = http_post_json(base_url, "/api/dice/roll", {"actor": att_side, "count": att_dice, "label": f"{lbl} — {att_side}"})
    r_def = http_post_json(base_url, "/api/dice/roll", {"actor": def_side, "count": def_dice, "label": f"{lbl} — {def_side}"})
    d_att = parse_dice_results(r_att.get("newLogLines") or [])
    d_def = parse_dice_results(r_def.get("newLogLines") or [])
    h_att = sum(1 for x in d_att if x >= 5)
    h_def = sum(1 for x in d_def if x >= 5)

    for deb, side_owner in ((attacker, att_side), (defender, def_side)):
        if not deb["committed"]:
            http_post_json(base_url, "/api/pieces/command", {"pieceId": deb["id"], "command": "Commit", "actor": side_owner})

    fate_applied = False
    winner = None
    loser_deb = None
    margin = abs(h_att - h_def)
    flips = margin + bonus_flip
    fatal = False
    if h_att != h_def:
        winner = att_side if h_att > h_def else def_side
        loser_deb = defender if h_att > h_def else attacker
        fatal = margin > loser_deb["val"]
        if fatal and getattr(args, "apply", False):
            fate_cmd = "Burned at the Stake!" if winner == "Papacy" else "Disgraced!"
            http_post_json(base_url, "/api/pieces/command", {"pieceId": loser_deb["id"], "command": fate_cmd, "actor": winner})
            fate_applied = True

    campeggio_check = bool(campeggio_active and winner is not None and winner != "Papacy")
    post_rt = load_runtime(sp, session) if (sp and session) else None
    val = validate_debate_posthoc(
        lang_zone,
        att_side,
        attacker,
        defender,
        cp_cost=eff_cp,
        runtime=post_rt,
    )

    if args.json:
        print(json.dumps({
            "zone": lang_zone,
            "attacker": attacker["name"],
            "defender": defender["name"],
            "attDice": att_dice,
            "defDice": def_dice,
            "attRolls": d_att,
            "defRolls": d_def,
            "attHits": h_att,
            "defHits": h_def,
            "winner": winner,
            "margin": margin,
            "flips": flips if winner else 0,
            "fatal": fatal,
            "fateApplied": fate_applied,
            "campeggioCheck": campeggio_check,
            "cpCost": eff_cp,
            "notes": notes,
            "validation": val,
        }, indent=2))
        return 0

    print(f"=== {lbl}{cp_summary} ===")
    print(f"  {att_side:<10} {attacker['name']:<14} ({att_dice}d6): {d_att} -> {h_att} hit(s)")
    print(f"  {def_side:<10} {defender['name']:<14} ({def_dice}d6): {d_def} -> {h_def} hit(s)")
    if notes:
        print("  Notes:     " + " | ".join(notes))

    if h_att == h_def:
        print("  Result:    TIE! Both debaters committed — proceed to Round 2 (unless this was Round 2).")
    else:
        assert winner is not None and loser_deb is not None
        fate = ("BURNED AT THE STAKE!" if winner == "Papacy" else "DISGRACED!") if fatal else f"survives ({margin} <= {loser_deb['val']})"
        app_s = " [APPLIED in VASSAL]" if fate_applied else (" (pass `--apply` or run `./his command` to burn/disgrace)" if fatal else "")
        print(f"  Result:    {winner} WINS by {margin} -> flip {flips} space(s) in {lang_zone} zone! {loser_deb['name']} {fate}{app_s}")
        if campeggio_check:
            print(
                "  *** CAMPEGGIO REMINDER: Papacy lost with Campeggio active — roll 1d6 "
                "(`./his roll Papacy:1 --label 'Campeggio Debate Loss Check'`); 5-6 ignores result! ***"
            )
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_winter_check(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    map_json = load_map_json()
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    gp = state.get("globalProperties") or {}
    sl_active = str(gp.get("SLeague") or "no").strip().lower() not in ("", "no", "false", "0", "none")
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)

    violations: List[str] = []
    for sea_name, pieces in sorted(sea_pieces.items()):
        nav = [piece_display_name(p) for p in pieces if is_naval_piece(p)]
        if nav:
            violations.append(f"SEA ZONE {sea_name}: naval unit(s) still at sea -> {', '.join(nav)}")

    for sp_name, sp in sorted(decoded.items()):
        if not sp["landUnits"]:
            continue
        total = sum(u["count"] for u in sp["landUnits"])
        owners = Counter()
        for u in sp["landUnits"]:
            owners[u["owner"]] += u["count"]
        u_desc = ", ".join(f"{k}:{v}" for k, v in sorted(owners.items()))
        fortified = space_is_fortified(sp)
        if not fortified:
            violations.append(f"UNFORTIFIED {sp_name} [{sp['controller']}]: {total} unit(s) ({u_desc}) must return home")
        else:
            if not sp["capital"] and total > 4:
                violations.append(f"OVERSTACK {sp_name} [{sp['controller']}]: {total} > 4 unit(s) ({u_desc}) in non-capital fort")
            ctrl_allies = diplo.allies_of(sp["controller"])
            non_friendly = []
            for k in owners:
                if k in ctrl_allies or diplo.major_controller(k) in ctrl_allies:
                    continue
                # Rule 21.6: Prior to the Schmalkaldic League, Protestant Electorate regulars
                # legally garrison Protestant-religion Electorates despite Hapsburg political control.
                if (not sl_active) and k == "Protestant" and sp["electorate"] and sp["religion"] == "Protestant":
                    continue
                non_friendly.append(k)
            if non_friendly:
                violations.append(f"HOSTILE OCCUPANTS {sp_name} [ctrl={sp['controller']}]: enemy units ({u_desc}) must withdraw")

    if args.json:
        print(json.dumps({"ok": len(violations) == 0, "sLeagueActive": sl_active, "violations": violations}, indent=2))
        return 0
    if not violations:
        print("Winter 19.3 Check: CLEAN — 0 sea units, 0 unfortified stacks, 0 overstacks, 0 active sieges.")
    else:
        print(f"Winter 19.3 Check: {len(violations)} issue(s) remaining:")
        for v in violations:
            print(f"  - {v}")
    return 0


def cmd_winter_cleanup(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, session_path: Optional[str]) -> int:
    map_json = load_map_json()
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    decoded, _seas = decode_spaces(live_map, map_json)

    major_allies: List[dict] = []
    piracy_markers: List[dict] = []
    for p in live_map.get("pieces") or []:
        if p.get("deck"):
            continue
        zn = str(p.get("zone") or "")
        bn = str(p.get("basicName") or "")
        nm = str(p.get("name") or "")
        if zn == "MajorPowerDiplomacy" and ("Allied" in bn or "Allied" in nm):
            major_allies.append(p)
        elif ("piracy" in bn.lower() or "piracy" in nm.lower()) and zn not in ("Ottoman Piracy",):
            piracy_markers.append(p)

    cap_adds: List[Tuple[str, str, str, Optional[str]]] = []
    cap_skips: List[str] = []
    used_pool: Set[str] = set()

    def find_pool_reg(adj: str, strength: int) -> Optional[str]:
        for pp in pool_pieces:
            if pp["id"] in used_pool:
                continue
            disp = piece_display_name(pp).lower()
            if disp.startswith(f"{strength} {adj} regular"):
                return pp["id"]
        return None

    for power, pmeta in POWERS.items():
        caps = pmeta.get("capitals") or []
        if not caps:
            continue
        adj = str(pmeta["adjective"]).lower()
        for cap in caps:
            cap_sp = decoded.get(cap)
            if not cap_sp or cap_sp["controller"] != power:
                cap_skips.append(f"{cap} (controlled by {cap_sp['controller'] if cap_sp else '?'})")
                continue
            found_id = find_pool_reg(adj, 1)
            if found_id:
                used_pool.add(found_id)
                cap_adds.append((power, cap, found_id, None))
                continue
            cap_1reg = next(
                (u["id"] for u in cap_sp["landUnits"] if u["owner"] == power and "regular" in u["kind"] and u["count"] == 1),
                None,
            )
            pool_2reg = find_pool_reg(adj, 2) if cap_1reg else None
            if cap_1reg and pool_2reg:
                used_pool.add(pool_2reg)
                cap_adds.append((power, cap, pool_2reg, cap_1reg))
            else:
                cap_skips.append(f"{cap} (no 1-{adj} regular free or 1->2 swap available — make change manually)")

    if args.dry_run:
        print("[DRY-RUN] Winter Cleanup (Rules 19.5-19.8):")
        print(f"  Remove Major Alliances ({len(major_allies)}): " + (", ".join(p.get("location", "?") for p in major_allies) or "(none)"))
        print(f"  Remove Piracy Markers  ({len(piracy_markers)}): " + (", ".join(p.get("location", "?") for p in piracy_markers) or "(none)"))
        print(
            f"  Add +1 Capital Regular ({len(cap_adds)}): "
            + (", ".join(f"{c} ({pid}{' swap ' + sw if sw else ''})" for _, c, pid, sw in cap_adds) or "(none)")
        )
        if cap_skips:
            print("  Skipped capitals:      " + "; ".join(cap_skips))
        return 0

    if not getattr(args, "no_checkpoint", False):
        cur_turn = (state.get("turn") or {}).get("turn", "x")
        auto_checkpoint_save(base_url, f"t{cur_turn}-pre-winter-cleanup", session_path)

    del_ids = [p["id"] for p in major_allies + piracy_markers]
    if del_ids:
        http_post_json(base_url, "/api/pieces/delete", {"pieceIds": del_ids, "actor": "GM"})
    for power, cap, pid, swap_out in cap_adds:
        reg = map_json["spaces"][cap].get("vassalRegion") or cap
        if swap_out:
            http_post_json(base_url, "/api/pieces/move", {"pieceId": swap_out, "map": "Land/Naval Units", "x": 200, "y": 200, "actor": power})
        http_post_json(base_url, "/api/pieces/move", {"pieceId": pid, "map": "Map", "region": reg, "actor": power})

    update_impulse_runtime(session_path, _session, lambda rt: transition_runtime_phase(rt, "winter"))

    print("Winter Cleanup Complete:")
    print(f"  Removed {len(major_allies)} major alliance(s) and {len(piracy_markers)} piracy marker(s).")
    print(f"  Placed +1 regular in: {', '.join(c for _, c, _, _ in cap_adds) or '(none)'}.")
    if cap_skips:
        print(f"  Notes/Skipped: {'; '.join(cap_skips)}")
    return 0


# ==================== New Unified Harness Verbs ====================

def _match_hand_card(query: str, pieces: List[dict]) -> dict:
    by_num, by_title = _card_meta_index()
    enriched = [(_extract_hand_card_info(p, by_num, by_title), p) for p in pieces]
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

    # Exact pieceId match
    for info, pc in enriched:
        if str(pc.get("id")) == q:
            return {"info": info, "piece": pc}

    # Exact title match
    exact = [(info, pc) for info, pc in enriched if norm_key(info["title"]) == q_norm]
    if len(exact) == 1:
        return {"info": exact[0][0], "piece": exact[0][1]}

    # Prefix match
    pref = [(info, pc) for info, pc in enriched if norm_key(info["title"]).startswith(q_norm)]
    if len(pref) == 1:
        return {"info": pref[0][0], "piece": pref[0][1]}

    # Substring match
    sub = [(info, pc) for info, pc in enriched if q_norm in norm_key(info["title"])]
    if len(sub) == 1:
        return {"info": sub[0][0], "piece": sub[0][1]}
    if len(sub) > 1:
        names = ", ".join(info["title"] for info, _ in sub)
        raise ValueError(f"Ambiguous card query '{query}' — matches: {names}")
    raise ValueError(f"Card '{query}' not found in hand.")


def cmd_play(args: argparse.Namespace, base_url: str, viewer: str, session: dict, sp: Optional[str]) -> int:
    side = normalize_role(args.actor) if args.actor and args.actor != "GM" else (viewer if viewer in MAJOR_POWERS else None)
    if not side or side not in MAJOR_POWERS:
        print("ERROR: Specify a Major Power via HIS_ROLE or --actor <Power>.", file=sys.stderr)
        return 2

    hand_resp = http_get_json(base_url, "/api/hand", {"side": side, "viewer": viewer})
    pieces = hand_resp.get("pieces") or []
    matched = _match_hand_card(args.card, pieces)
    info = matched["info"]
    pc = matched["piece"]
    cmds = info["commands"]

    if args.give:
        target_p = normalize_role(args.give)
        if not target_p or target_p not in MAJOR_POWERS:
            print(f"ERROR: Unknown --give power '{args.give}'.", file=sys.stderr)
            return 2
        give_cmd = next((c for c in cmds if "give" in c.lower() and target_p.lower()[:4] in c.lower()), None)
        if not give_cmd:
            print(f"ERROR: No 'Give to {target_p}' command enabled on {info['title']} (available: {cmds}).", file=sys.stderr)
            return 2
        if args.dry_run:
            print(f"[DRY-RUN] {side}: {give_cmd} on #{info['number']} {info['title']} ({pc['id']})")
            return 0
        resp = http_post_json(base_url, "/api/pieces/command", {"pieceId": pc["id"], "command": give_cmd, "actor": side})
        rt = load_runtime(sp, session) if (sp and session) else None
        val = validate_play_posthoc(side, info, "give", pieces, runtime=rt)
        if args.json:
            print(json.dumps({**resp, "validation": val}, indent=2))
        else:
            print(f"{side} gave #{info['number']} {info['title']} -> {target_p} via '{give_cmd}'")
            for ln in format_validation_lines(val):
                print(ln)
        return 0

    mode = (args.mode or "").strip().lower()
    if not mode:
        print("ERROR: Specify --as <cp|event|mandatory|combat|response|discard> or --give <Power>.", file=sys.stderr)
        return 2

    if mode == "discard":
        disc_cmd = next((c for c in cmds if "discard" in c.lower()), None)
        if args.dry_run:
            print(f"[DRY-RUN] {side}: discard #{info['number']} {info['title']} ({pc['id']})")
            return 0
        if disc_cmd:
            resp = http_post_json(base_url, "/api/pieces/command", {"pieceId": pc["id"], "command": disc_cmd, "actor": side})
        else:
            resp = http_post_json(base_url, "/api/pieces/move", {"pieceId": pc["id"], "deck": "Discard Pile", "actor": side})
        rt = load_runtime(sp, session) if (sp and session) else None
        val = validate_play_posthoc(side, info, mode, pieces, runtime=rt)
        if args.json:
            print(json.dumps({**resp, "validation": val}, indent=2))
        else:
            print(f"{side} discarded #{info['number']} {info['title']} ({info['cp']} CP)")
            for ln in format_validation_lines(val):
                print(ln)
        return 0

    def find_cmd(needles: Tuple[str, ...]) -> Optional[str]:
        for nd in needles:
            for c in cmds:
                if nd in c.lower():
                    return c
        return None

    chosen_cmd: Optional[str] = None
    if mode == "cp":
        chosen_cmd = find_cmd(("play for cp", "cp"))
    elif mode == "mandatory":
        chosen_cmd = find_cmd(("play mandatory", "mandatory"))
    elif mode == "event":
        chosen_cmd = find_cmd(("play as event", "play mandatory", "event"))
    elif mode == "combat":
        chosen_cmd = find_cmd(("play as combat", "combat"))
    elif mode == "response":
        chosen_cmd = find_cmd(("play as response", "response"))
    else:
        print(f"ERROR: Unknown --as mode '{mode}'. Choose: cp, event, mandatory, combat, response, discard.", file=sys.stderr)
        return 2

    if not chosen_cmd:
        print(
            f"ERROR: Command for --as {mode} not enabled on #{info['number']} {info['title']} (available: {cmds}).",
            file=sys.stderr,
        )
        return 2

    if args.dry_run and not getattr(args, "react", False):
        print(f"[DRY-RUN] {side}: '{chosen_cmd}' on #{info['number']} {info['title']} ({info['cp']} CP, id={pc['id']})")
        return 0

    # Optional pre-play reaction gate for Event / Mandatory plays (prevents Wartburg vs [REMOVE] race)
    if getattr(args, "react", False) and mode in ("event", "mandatory"):
        cards_db = load_cards_json()
        meta = next(
            (c for c in cards_db if (info.get("number") is not None and str(c.get("number")) == str(info.get("number")))
             or norm_key(c.get("title")) == norm_key(info.get("title"))),
            {},
        )
        cat_norm = norm_key(meta.get("category") or info.get("category") or "")
        is_mandatory = (mode == "mandatory") or (cat_norm == "mandatory")
        is_non_papal_home = (cat_norm == "home") and (side != "Papacy")
        announce_txt = getattr(args, "announce", "") or f"{side} plays {info['title']} as {'Mandatory Event' if is_mandatory else 'Event'}."
        react_label = getattr(args, "label", "") or f"{side} {info['title']}"
        react_ns = argparse.Namespace(
            config=getattr(args, "config", None),
            sender=side,
            trigger="event",
            origin=None,
            dest=None,
            route=[],
            to=list(getattr(args, "to", None) or []),
            combat_sides=[],
            leader=False,
            mandatory=is_mandatory,
            non_papal_home=is_non_papal_home,
            include_attacker=False,
            include_halleys=bool(getattr(args, "include_halleys", False)),
            include_human=False,
            no_auto_targets=True,
            board_only=False,
            label=react_label,
            announce=announce_txt,
            interrupt_on_action=False,
            timeout=600.0,
            enter_delay=None,
            dry_run=bool(args.dry_run),
            message=[],
        )
        rc_react, outcome = run_react_check(react_ns)
        if rc_react != 0:
            return rc_react
        if args.dry_run:
            print(
                f"[DRY-RUN] {side}: after reaction gate (mandatory={is_mandatory}, nonPapalHome={is_non_papal_home}), "
                f"would execute '{chosen_cmd}' on #{info['number']} {info['title']} ({info['cp']} CP, id={pc['id']})"
            )
            return 0
        if outcome in ("waiting", "escalated"):
            print(
                f"[HOLD] #{info['number']} '{info['title']}' NOT yet executed in VASSAL while reaction check resolves. "
                f"Once cleared, run: `./his play \"{info['title']}\" --as {mode}` (or `--as discard` if canceled by The Wartburg)."
            )
            return 0
    elif getattr(args, "announce", "") and not args.dry_run:
        ann = str(args.announce).strip()
        chat_msg = ann if ann.upper().startswith(("[ACT]", "[INFO]", "[LOG]")) else f"[ACT] {ann}"
        try:
            http_post_json(base_url, "/api/chat", {"actor": side, "message": chat_msg})
        except Exception as e:
            print(f"WARN: Could not post [ACT] VASSAL chat announcement: {e}", file=sys.stderr)

    resp = http_post_json(base_url, "/api/pieces/command", {"pieceId": pc["id"], "command": chosen_cmd, "actor": side})
    if mode in ("cp", "mandatory"):
        cp_val = int(info["cp"]) if info["cp"] is not None and str(info["cp"]).isdigit() else None
        update_impulse_runtime(sp, session, lambda rt: record_impulse_card(rt, side, info["title"], cp_val))
    elif mode == "event":
        # Some events also grant CP (e.g. Six Wives = 5 CP); record card title without capping CP
        update_impulse_runtime(sp, session, lambda rt: record_impulse_card(rt, side, info["title"], None))
    rt = load_runtime(sp, session) if (sp and session) else None
    val = validate_play_posthoc(side, info, mode, pieces, runtime=rt)
    if args.json:
        print(json.dumps({**resp, "validation": val}, indent=2))
        return 0
    print(f"{side} executed '{chosen_cmd}' on #{info['number']} {info['title']} ({info['cp']} CP, logSeq=#{resp.get('logSeq', '?')})")
    if mode in ("cp", "mandatory") and info["cp"] is not None:
        print(f"  Impulse CP budget initialized: {info['cp']} CP")
    for ln in resp.get("newLogLines") or []:
        print(f"  {ln}")
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_adjust(args: argparse.Namespace, base_url: str, viewer: str, session: dict, sp: Optional[str]) -> int:
    actor = normalize_power(args.actor) or args.actor
    power = normalize_power(args.power) if args.power else (actor if actor in MAJOR_POWERS else (viewer if viewer in MAJOR_POWERS else None))
    if not power:
        print("ERROR: Specify --power <Power> (or run inside a power pane).", file=sys.stderr)
        return 2

    delta = int(args.delta) if getattr(args, "delta", None) is not None else int(getattr(args, "count", 0))
    if delta == 0:
        print("ERROR: Provide non-zero --delta (e.g. +2 or -1) or --count.", file=sys.stderr)
        return 2

    map_json = load_map_json()
    sp_idx, sea_idx = build_space_lookup(map_json)
    sp_name, sea_name = resolve_space_name(args.space, sp_idx, sea_idx)
    if not sp_name and not sea_name:
        print(f"ERROR: Unknown space or sea zone '{args.space}'.", file=sys.stderr)
        return 2

    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Land/Naval Units"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    gp = state.get("globalProperties") or {}
    sl_active = str(gp.get("SLeague") or "no").strip().lower() not in ("", "no", "false", "0", "none")
    pool_pieces = ((state.get("maps") or {}).get("Land/Naval Units") or {}).get("pieces") or []
    decoded, sea_pieces = decode_spaces(live_map, map_json)

    commands_by_id: Dict[str, List[str]] = {}
    if sp_name:
        dest_payload: Dict[str, Any] = {"map": "Map", "region": decoded[sp_name]["vassalRegion"]}
        # Fetch exact right-click commands for pieces in target space so flip commands are never guessed
        try:
            cmd_map = http_get_json(
                base_url,
                "/api/map",
                {"name": "Map", "viewer": viewer, "locations": decoded[sp_name]["vassalRegion"], "includeCommands": "true"},
            )
            for pc in cmd_map.get("pieces") or []:
                commands_by_id[pc["id"]] = [c.get("name", "") for c in (pc.get("commands") or [])]
        except Exception:
            pass
    else:
        dest_payload = sea_zone_move_payload(sea_name, map_json)

    plan = plan_unit_adjustment(
        decoded[sp_name] if sp_name else None,
        sea_pieces.get(sea_name, []) if sea_name else None,
        pool_pieces,
        power,
        args.type,
        delta,
        dest_payload=dest_payload,
        actor=actor,
        eliminated_ships=bool(getattr(args, "eliminated", False)),
        commands_by_id=commands_by_id,
    )

    rt = load_runtime(sp, session) if (sp and session) else None
    val = validate_build_posthoc(
        decoded[sp_name] if sp_name else None,
        power,
        plan["kind"],
        delta,
        diplo=DiplomacyState.from_map(live_map),
        runtime=rt,
        sl_active=sl_active,
    )

    if args.dry_run:
        if args.json:
            print(json.dumps({**plan, "validation": val}, indent=2))
            return 0
        loc_lbl = sp_name or sea_name
        print(f"[DRY-RUN] Adjust {power} {plan['kind']} at {loc_lbl} (delta={delta:+d}):")
        print(f"  Remove: {plan['removed'] or '(none)'}")
        print(f"  Add:    {plan['added'] or '(none)'}")
        print(f"  Batch:  {len(plan['actions'])} step(s)")
        for ln in format_validation_lines(val):
            print(ln)
        return 0

    resp = http_post_json(base_url, "/api/batch", {"actor": actor, "actions": plan["actions"]})
    if args.json:
        print(json.dumps({"plan": plan, "response": resp, "validation": val}, indent=2))
        return 0
    loc_lbl = sp_name or sea_name
    tot_s = f" ({plan['currentTotal']} -> {plan['targetTotal']})" if "currentTotal" in plan else ""
    print(
        f"Adjusted {power} {plan['kind']} at {loc_lbl} ({delta:+d}){tot_s}: "
        f"removed={len(plan['removed'])}, added={len(plan['added'])} (logSeq=#{resp.get('logSeq', '?')})"
    )
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_capture_key(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    actor = normalize_power(args.actor) or args.actor
    target_p = normalize_power(args.by) if args.by else (actor if actor in MAJOR_POWERS else None)
    if not target_p:
        print("ERROR: Specify --by <Power>.", file=sys.stderr)
        return 2

    map_json = load_map_json()
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    pc_map = (state.get("maps") or {}).get("Power Cards") or {}

    decoded, _ = decode_spaces(live_map, map_json)
    plan = plan_key_capture(live_map, pc_map, map_json, args.space, target_p, actor=actor)
    if plan.get("alreadyControlled"):
        print(f"{plan['space']} is already controlled by {target_p}.")
        return 0

    val = validate_capture_key_posthoc(decoded, plan["space"], target_p)
    if args.dry_run:
        if args.json:
            print(json.dumps({**plan, "validation": val}, indent=2))
            return 0
        print(f"[DRY-RUN] Capture Key {plan['space']}: {plan['oldController']} -> {plan['newController']}")
        for n in plan.get("notes") or []:
            print(f"  - {n}")
        for ln in format_validation_lines(val):
            print(ln)
        return 0

    resp = http_post_json(base_url, "/api/batch", {"actor": actor, "actions": plan["actions"]})
    if args.json:
        print(json.dumps({"plan": plan, "response": resp, "validation": val}, indent=2))
        return 0
    print(f"Captured Key {plan['space']}: {plan['oldController']} -> {plan['newController']} (logSeq=#{resp.get('logSeq', '?')})")
    for n in plan.get("notes") or []:
        print(f"  - {n}")
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_deal_turn(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, sp: Optional[str]) -> int:
    map_json = load_map_json()
    tables_json = load_tables_json()
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    pc_map = (state.get("maps") or {}).get("Power Cards") or {}

    calc = compute_turn_draw_counts(live_map, pc_map, map_json, tables_json)
    overrides: Dict[str, int] = {}
    for spec in split_csv_args(args.override):
        if ":" not in spec:
            print(f"ERROR: Expected --override Power:Count (e.g. Ottoman:6), got '{spec}'.", file=sys.stderr)
            return 2
        rp, rc = spec.split(":", 1)
        p = normalize_power(rp)
        if not p or p not in MAJOR_POWERS:
            print(f"ERROR: Unknown power '{rp}' in --override.", file=sys.stderr)
            return 2
        overrides[p] = int(rc)

    for row in calc["draws"]:
        if row["power"] in overrides:
            row["totalDraw"] = overrides[row["power"]]
            row["overridden"] = True

    if args.json and args.dry_run:
        print(json.dumps(calc, indent=2))
        return 0

    print("=== Phase 2 Card Draw Calculation ===")
    for row in calc["draws"]:
        rb = f" +{row['rulerBonus']} ({row['ruler']})" if row["rulerBonus"] else f" ({row['ruler']})"
        mods = f" mods={row['cardModifiers']}" if row["cardModifiers"] else ""
        unr = f" [UNREST skipped: {','.join(row['unrestSkipped'])}]" if row["unrestSkipped"] else ""
        ovr = " [OVERRIDE]" if row.get("overridden") else ""
        print(f"  {row['power']:<11} -> {row['totalDraw']} card(s)  [{row['basis']} -> {row['baseCards']}{rb}{mods}{unr}]{ovr}")

    if calc["unreturnedHomes"]:
        print("WARN: Unreturned played Home Cards on Power Cards: " + ", ".join(calc["unreturnedHomes"]))
        if not args.dry_run and not args.force:
            print("Refusing to deal while Home Cards remain unreturned (pass --force or return them first).", file=sys.stderr)
            return 1

    if args.dry_run:
        print("[DRY-RUN] Re-run without --dry-run to purge stray (D) cards and deal.")
        return 0

    if not getattr(args, "no_checkpoint", False):
        cur_turn = (state.get("turn") or {}).get("turn", "x")
        auto_checkpoint_save(base_url, f"t{cur_turn}-pre-deal", sp)

    actor = normalize_power(args.actor) or args.actor
    purge_resp = http_post_json(base_url, "/api/decks/purge-diplomacy", {"deck": args.deck, "actor": actor})
    if purge_resp.get("purgedCount"):
        print(f"Purged {purge_resp['purgedCount']} stray (D) card(s) back to Diplomacy Deck.")

    dealt = []
    for row in calc["draws"]:
        cnt = int(row["totalDraw"])
        if cnt <= 0:
            continue
        resp = http_post_json(base_url, "/api/decks/draw", {"deck": args.deck, "count": cnt, "toSide": row["power"], "actor": actor})
        dealt.append({"power": row["power"], "count": resp.get("drawnCount", 0), "remaining": resp.get("remainingInDeck")})

    if args.json:
        print(json.dumps({"calc": calc, "dealt": dealt}, indent=2))
        return 0
    rem = dealt[-1]["remaining"] if dealt else "?"
    print("Dealt: " + " | ".join(f"{r['power']} +{r['count']}" for r in dealt) + f" (Cards remaining={rem})")
    return 0


def cmd_command(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    piece_ids = split_csv_args(args.piece_ids)
    if not piece_ids:
        print("ERROR: Provide one or more piece IDs.", file=sys.stderr)
        return 2
    actor = normalize_power(args.actor) or args.actor
    payload: Dict[str, Any] = {"pieceIds": piece_ids, "command": args.cmd_name, "actor": actor}
    resp = http_post_json(base_url, "/api/pieces/command", payload)
    if args.json:
        print(json.dumps(resp, indent=2))
        return 0
    print(f"Executed '{args.cmd_name}' on {len(piece_ids)} piece(s) (logSeq=#{resp.get('logSeq', '?')})")
    for ln in resp.get("newLogLines") or []:
        print(f"  {ln}")
    return 0


def cmd_delete(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    piece_ids = split_csv_args(args.piece_ids)
    if not piece_ids:
        print("ERROR: Provide one or more piece IDs.", file=sys.stderr)
        return 2
    actor = normalize_power(args.actor) or args.actor
    resp = http_post_json(base_url, "/api/pieces/delete", {"pieceIds": piece_ids, "actor": actor})
    if args.json:
        print(json.dumps(resp, indent=2))
        return 0
    print(f"Deleted {len(piece_ids)} piece(s) (logSeq=#{resp.get('logSeq', '?')})")
    return 0


def cmd_deck(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    actor = normalize_power(args.actor) or args.actor
    if args.deck_action == "shuffle":
        resp = http_post_json(base_url, "/api/decks/shuffle", {"deck": args.name, "actor": actor})
        if args.json:
            print(json.dumps(resp, indent=2))
        else:
            print(f"Shuffled deck '{args.name}' (logSeq=#{resp.get('logSeq', '?')})")
        return 0
    payload: Dict[str, Any] = {"deck": args.name, "actor": actor}
    if args.to:
        payload["toDeck"] = args.to
    if args.force:
        payload["force"] = True
    resp = http_post_json(base_url, "/api/decks/send", payload)
    if args.json:
        print(json.dumps(resp, indent=2))
    else:
        print(f"Sent deck '{args.name}' -> '{resp.get('toDeck', args.to or 'target')}' (moved={resp.get('movedCount', '?')})")
    return 0


def cmd_button(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    actor = normalize_power(args.actor) or args.actor
    payload: Dict[str, Any] = {"name": args.name, "actor": actor}
    if args.map:
        payload["map"] = args.map
    resp = http_post_json(base_url, "/api/buttons/trigger", payload)
    if args.json:
        print(json.dumps(resp, indent=2))
        return 0
    print(f"Triggered button '{args.name}' (logSeq=#{resp.get('logSeq', '?')})")
    for ln in resp.get("newLogLines") or []:
        print(f"  {ln}")
    return 0


def cmd_turn(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, sp: Optional[str]) -> int:
    actor = normalize_power(args.actor) or args.actor
    if args.turn_action == "next" and not getattr(args, "no_checkpoint", False):
        auto_checkpoint_save(base_url, "pre-turn-next", sp)
    payload: Dict[str, Any] = {"action": args.turn_action, "actor": actor}
    if args.value is not None:
        payload["value"] = str(args.value)
    resp = http_post_json(base_url, "/api/turn", payload)
    if args.turn_action == "next":
        update_impulse_runtime(sp, _session, lambda rt: transition_runtime_phase(rt, "card_draw"))
    if args.json:
        print(json.dumps(resp, indent=2))
        return 0
    t_info = resp.get("turn") or {}
    print(f"Turn action '{args.turn_action}' complete -> Turn {t_info.get('turn', '?')} (logSeq=#{resp.get('logSeq', '?')})")
    return 0


def cmd_undo(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    resp = http_post_json(base_url, "/api/undo", {"count": int(args.count)})
    if args.json:
        print(json.dumps(resp, indent=2))
        return 0
    print(f"Undid {resp.get('undone', args.count)} VASSAL command(s) (logSeq=#{resp.get('logSeq', '?')})")
    return 0


def cmd_load(args: argparse.Namespace, base_url: str, _viewer: str, session: dict, session_path: Optional[str]) -> int:
    raw = args.name.strip()
    if os.path.isabs(raw) or os.sep in raw:
        in_path = os.path.abspath(raw)
    else:
        saves_dir = session.get("savesDir") or "saves"
        base_dir = os.path.dirname(session_path) if session_path else repo_root()
        fname = raw if raw.endswith(".vsav") else f"{raw}.vsav"
        in_path = os.path.abspath(os.path.join(base_dir, saves_dir, fname))
    payload: Dict[str, Any] = {"path": in_path}
    if args.side:
        payload["side"] = normalize_role(args.side) or args.side
    resp = http_post_json(base_url, "/api/game/load", payload)
    if args.json:
        print(json.dumps(resp, indent=2))
        return 0
    print(f"Loaded checkpoint: {in_path} (logSeq=#{resp.get('logSeq', '?')})")
    return 0


def cmd_dialogs(args: argparse.Namespace, base_url: str, _viewer: str, session: dict, _sp: Optional[str]) -> int:
    if args.dialog_action == "respond":
        caller_role, _ = detect_caller_role(session)
        if caller_role and caller_role != "GM":
            print("ERROR: Only GM can respond to VASSAL dialogs.", file=sys.stderr)
            return 2
        payload: Dict[str, Any] = {}
        if args.title:
            payload["title"] = args.title
        if args.button:
            payload["button"] = args.button
        if args.select:
            payload["select"] = args.select
        if args.text is not None:
            payload["text"] = args.text
        if args.dismiss:
            payload["dismiss"] = True
        resp = http_post_json(base_url, "/api/dialogs/respond", payload)
        if args.json:
            print(json.dumps(resp, indent=2))
        else:
            print(f"Dialog '{resp.get('title', '')}' responded: button={resp.get('clickedButton')} dismissed={resp.get('dismissed', False)}")
        return 0

    data = http_get_json(base_url, "/api/dialogs")
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    dlgs = data.get("dialogs") or []
    if not dlgs:
        print("No showing VASSAL dialogs.")
        return 0
    for i, d in enumerate(dlgs, start=1):
        modal = "MODAL" if d.get("modal") else "non-modal"
        print(f"Dialog #{i} [{modal}] title={d.get('title')!r} buttons={d.get('buttons')}")
        for txt in d.get("texts") or []:
            print(f"  text: {txt}")
        for cb in d.get("combos") or []:
            print(f"  combo (selected={cb.get('selected')!r}): {cb.get('items')}")
    return 0


def cmd_meta(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    data = http_get_json(base_url, "/api/meta", {"includeRegions": "true" if args.regions else "false"})
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    if args.buttons:
        print("=== Buttons ===")
        for b in data.get("buttons") or []:
            print(f"  {b}")
    elif args.slots:
        q = norm_key(args.search or "")
        print("=== Spawnable Palette Slots ===")
        for s in data.get("pieceSlots") or []:
            name = s.get("name") if isinstance(s, dict) else str(s)
            if not q or q in norm_key(name):
                print(f"  {name}")
    else:
        print("Maps:   ", ", ".join(m.get("name", "") for m in (data.get("maps") or [])))
        print("Buttons:", len(data.get("buttons") or []), "(pass --buttons to list)")
        print("Slots:  ", len(data.get("pieceSlots") or []), "(pass --slots [--search ...] to list)")
    return 0


def cmd_screenshot(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    params: Dict[str, Any] = {"map": args.map, "viewer": viewer, "maxSize": args.max_size}
    if args.region:
        params["region"] = args.region
    if args.zone:
        params["zone"] = args.zone
    if args.save_to:
        params["saveTo"] = os.path.abspath(args.save_to)
    else:
        out_dir = os.path.join(repo_root(), "saves")
        os.makedirs(out_dir, exist_ok=True)
        params["saveTo"] = os.path.join(out_dir, f"screenshot-{int(time.time())}.png")
    resp = http_get_json(base_url, "/api/screenshot", params)
    if args.json:
        print(json.dumps(resp, indent=2))
    else:
        print(f"Saved screenshot: {resp.get('path')} ({resp.get('width')}x{resp.get('height')}, {resp.get('bytes')} bytes)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    def make_common_parser(suppress_defaults: bool) -> argparse.ArgumentParser:
        cp = argparse.ArgumentParser(add_help=False)
        d_none = argparse.SUPPRESS if suppress_defaults else None
        d_false = argparse.SUPPRESS if suppress_defaults else False
        cp.add_argument("--url", default=d_none, help="VASSAL bridge URL (default: from .his-session.json or 127.0.0.1:18421)")
        cp.add_argument("--viewer", default=d_none, help="Visibility viewer (auto-detected via HIS_ROLE / TMUX_PANE; default: gm)")
        cp.add_argument("--config", default=d_none, help="Path to .his-session.json")
        cp.add_argument("--json", action="store_true", default=d_false, help="Output raw JSON")
        return cp

    common = make_common_parser(suppress_defaults=False)
    common_sub = make_common_parser(suppress_defaults=True)

    p = argparse.ArgumentParser(
        prog="./his",
        description="Unified Here I Stand multi-agent CLI (sole interface for Power AIs & GM).",
        parents=[common],
    )
    sub = p.add_subparsers(dest="command", required=True)

    def add_sub(name: str, **kwargs: Any) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[common_sub], **kwargs)

    # --- Queries ---
    p_sit = add_sub("sitrep", help="1-call impulse startup: status + alerts + full log delta + own hand + own & rival forces/pool.")
    p_sit.add_argument("--power", default=None, help="Power whose forces to summarize (defaults to own role)")
    p_sit.add_argument("--log-limit", type=int, default=200, help="Max recent log lines to print (default: 200)")
    p_sit.add_argument("--brief-hand", action="store_true", help="Omit verbatim card text in hand section")
    p_sit.add_argument("--compact", action="store_true", help="Compact mode for fast reaction wakeups (brief hand, <=12 log lines without advancing cursor, omits forces)")
    p_sit.add_argument("--turn-start", action="store_true", help="Also append VP audit, active debaters, discards/removed cards, and New World summary in 1 call")
    p_sit.add_argument("--no-advance", action="store_true", help="Do not advance per-viewer log cursor")
    p_sit.set_defaults(func=cmd_sitrep)

    p_frc = add_sub("forces", help="Compact board overview of all on-map armies, leaders, sieges, and port/sea fleets.")
    p_frc.add_argument("--power", default=None, help="Filter to a single power (default: all powers + minors)")
    p_frc.add_argument("--all", action="store_true", help="Show all powers (default)")
    p_frc.set_defaults(func=cmd_forces)

    p_hnd = add_sub("hand", help="Inspect own private hand (card #, CP, category, piece ID, enabled commands, text).")
    p_hnd.add_argument("--side", default=None, help="Power hand to read (defaults to own role)")
    p_hnd.add_argument("--brief", action="store_true", help="Omit verbatim card text")
    p_hnd.set_defaults(func=cmd_hand)

    p_st = add_sub("status", help="Compact Turn, VP, Hands, Keys, Rulers, Tracks, Flags, Decks, Diplomacy & Session overview.")
    p_st.set_defaults(func=cmd_status)

    p_log = add_sub("log", help="Tail new VASSAL log lines (uses per-viewer cursor under .his-cursors/).")
    p_log.add_argument("--since", type=int, default=None, help="Read entries after this sequence number")
    p_log.add_argument("--last", "--tail", dest="last", type=int, default=None, help="Read last N entries without moving cursor")
    p_log.add_argument("--all", action="store_true", help="Read from sequence 0")
    p_log.add_argument("--limit", type=int, default=200, help="Max entries to fetch (default: 200)")
    p_log.add_argument("--no-advance", action="store_true", help="Do not advance stored log cursor")
    p_log.add_argument("--cursor-file", default=None, help="Custom cursor file path")
    p_log.add_argument("--audit", action="store_true", help="GM baton-chain audit: group entries by power, flag violations, show Hands/Turn/VP Audit")
    p_log.set_defaults(func=cmd_log)

    p_sp = add_sub("space", aliases=["spaces"], help="Inspect 1+ named spaces/seas OR filter spaces across the map.")
    p_sp.add_argument("names", nargs="*", help="Space or sea zone name(s), comma- or space-separated (accent-insensitive)")
    p_sp.add_argument("--home", default=None, help="Filter by home power (e.g. Venice, England, Hapsburgs)")
    p_sp.add_argument("--controller", default=None, help="Filter spaces by current political controller")
    p_sp.add_argument("--religion", default=None, help="Filter by religion (Catholic, Protestant, None)")
    p_sp.add_argument("--all-protestant", action="store_true", help="Shorthand for --religion Protestant")
    p_sp.add_argument("--language", default=None, help="Filter spaces by language zone (German, French, English, Italian, Spanish)")
    p_sp.add_argument("--units", default=None, help="Filter to spaces containing units/leaders of this power")
    p_sp.add_argument("--unrest", action="store_true", help="Filter spaces currently in unrest")
    p_sp.add_argument("--forts", action="store_true", help="Filter to fortified spaces only")
    p_sp.add_argument("--keys", action="store_true", help="Filter to Key spaces only")
    p_sp.add_argument("--electorates", action="store_true", help="Filter to Electorate spaces only")
    p_sp.add_argument("--ports", action="store_true", help="Filter to Port spaces only")
    p_sp.add_argument("--commands", action="store_true", help="Also fetch enabled right-click commands")
    p_sp.add_argument("--verbose", action="store_true", help="Print full blocks even when >15 spaces match")
    p_sp.set_defaults(func=cmd_space)

    p_refo = add_sub("refo", help="Compute (and optionally --roll / --apply) Rule 18.3 Reformation or --counter 18.4.")
    p_refo.add_argument("space", nargs="?", default=None, help="Target space name (omit with --zone for ranked scan)")
    p_refo.add_argument("--zone", default=None, help="Scan & rank eligible spaces in a zone (German, French, English, All)")
    p_refo.add_argument("--counter", action="store_true", help="Compute Counter Reformation (Rule 18.4)")
    p_refo.add_argument("--target-zone", default=None, help="Target language zone of the action/event")
    p_refo.add_argument("--limit", type=int, default=20, help="Max ranked targets in --zone scan (default: 20)")
    p_refo.add_argument("--roll", action="store_true", help="Roll native VASSAL dice and determine winner")
    p_refo.add_argument("--apply", action="store_true", help="Roll and automatically flip space religion (and deploy Electorate regulars) if attacker wins")
    p_refo.add_argument("--no-electorate-troops", action="store_true", help="Skip auto-deploying waiting Electorate Display regulars when converting an Electorate")
    p_refo.add_argument("--debater-bonus", default=None, help="Commit named debater for +1d6 (enforces 1 debater bonus/impulse)")
    p_refo.add_argument("--extra-dice", type=int, default=0, help="Extra attacker dice (e.g. +1 for 95 Theses / event bonus)")
    p_refo.add_argument("--cp", type=int, default=0, help="CP spent on this attempt (recorded in impulse ledger unless --free)")
    p_refo.add_argument("--free", action="store_true", help="Do not charge CP to impulse ledger (e.g. free event attempt)")
    p_refo.add_argument("--force", action="store_true", help="Override eligibility or per-impulse space/debater guardrails")
    p_refo.set_defaults(func=cmd_refo)

    p_int = add_sub("interceptors", help="Compute Rule 13.2 legal interceptors, defenders, or sea-zone piracy dice.")
    p_int.add_argument("dest", help="Destination space or sea zone name")
    p_int.add_argument("--mover", default=None, help="Moving power (required for land space check)")
    p_int.add_argument("--origin", default=None, help="Origin space being moved from")
    p_int.add_argument("--target", default=None, help="Target power for piracy check in a sea zone")
    p_int.set_defaults(func=cmd_interceptors)

    p_path = add_sub("path", help="Find shortest land path and optional friendly/LOC path (with sea zones).")
    p_path.add_argument("origin", help="Origin space name")
    p_path.add_argument("dest", help="Destination space name")
    p_path.add_argument("--power", default=None, help="Also trace friendly/LOC path for this power")
    p_path.add_argument("--no-passes", action="store_true", help="Exclude mountain passes from shortest land path")
    p_path.set_defaults(func=cmd_path)

    p_card = add_sub("card", help="Search rules/cards.json by 1+ card #, title, category, deck, or text.")
    p_card.add_argument("query", nargs="*", help="1+ card numbers, IDs, or title substrings (space- or comma-separated)")
    p_card.add_argument("--category", default=None, help="Filter by category (Home, Mandatory, Response, Combat, Event)")
    p_card.add_argument("--deck", default=None, help="Filter by starting deck")
    p_card.add_argument("--text", action="store_true", help="Also match query against verbatim card body text")
    p_card.set_defaults(func=cmd_card)

    p_disc = add_sub("discards", aliases=["played"], help="List public Discard Pile, Removed From Game, and Played Home Cards (fog-of-war safe).")
    p_disc.add_argument("--category", default=None, help="Filter by category (Response, Combat, Mandatory, Event, Home)")
    p_disc.add_argument("--text", action="store_true", help="Include verbatim card body text")
    p_disc.set_defaults(func=cmd_discards)

    p_tbl = add_sub("table", help="Print static HIS reference tables (debaters, dow, chateau, newworld, pregnancy, protestant, powers).")
    p_tbl.add_argument("topic", nargs="?", default="", help="Table name")
    p_tbl.set_defaults(func=cmd_table)

    p_deb = add_sub("debaters", help="List active debaters with values, commitment, IDs, and special bonuses.")
    p_deb.add_argument("--all", action="store_true", help="Include not-yet-entered offboard debaters")
    p_deb.set_defaults(func=cmd_debaters)

    p_pool = add_sub("pool", help="List Land/Naval Units force pool counters and piece IDs.")
    p_pool.add_argument("--power", default=None, help="Filter by power (e.g. Ottoman, Hapsburgs, France)")
    p_pool.add_argument("--search", default=None, help="Substring filter")
    p_pool.set_defaults(func=cmd_pool)

    p_pc = add_sub("piece", help="Inspect 1+ piece IDs with properties, cardText, and enabled right-click commands.")
    p_pc.add_argument("ids", nargs="+", help="Piece ID(s), space- or comma-separated")
    p_pc.set_defaults(func=cmd_piece)

    p_dlg = add_sub("dialogs", help="Inspect showing VASSAL dialogs (or [GM] `dialogs respond --button OK`).")
    p_dlg.add_argument("dialog_action", nargs="?", default="list", choices=["list", "respond"], help="list (default) or respond (GM)")
    p_dlg.add_argument("--title", default=None, help="Filter dialog by title substring")
    p_dlg.add_argument("--button", default=None, help="Button text to click (e.g. OK, Yes, No)")
    p_dlg.add_argument("--select", default=None, help="ComboBox option to select")
    p_dlg.add_argument("--text", default=None, help="Text to type into dialog input")
    p_dlg.add_argument("--dismiss", action="store_true", help="Dismiss/close the dialog")
    p_dlg.set_defaults(func=cmd_dialogs)

    p_meta = add_sub("meta", help="Inspect VASSAL module catalog (maps, buttons, spawnable palette slots).")
    p_meta.add_argument("--buttons", action="store_true", help="List GlobalKeyCommand / MultiAction buttons")
    p_meta.add_argument("--slots", action="store_true", help="List spawnable PieceWindow palette slots")
    p_meta.add_argument("--search", default=None, help="Substring filter for --slots")
    p_meta.add_argument("--regions", action="store_true", help="Include all named regions in --json output")
    p_meta.set_defaults(func=cmd_meta)

    p_ss = add_sub("screenshot", help="Render a VASSAL map PNG screenshot.")
    p_ss.add_argument("--map", default="Map", help="Map name (default: Map)")
    p_ss.add_argument("--region", default=None, help="Focus around a named region")
    p_ss.add_argument("--zone", default=None, help="Focus around a named zone")
    p_ss.add_argument("--max-size", type=int, default=1600, help="Max image dimension in px (default: 1600)")
    p_ss.add_argument("--save-to", default=None, help="Output PNG path (default: saves/screenshot-<ts>.png)")
    p_ss.set_defaults(func=cmd_screenshot)

    # --- Board Actions ---
    p_play = add_sub("play", help="Play/discard/give a card from your hand by title or number (supports --react pre-check on events).")
    p_play.add_argument("card", help="Card title, unique substring, card #, or piece ID")
    p_play.add_argument("--as", dest="mode", default=None, choices=["cp", "event", "mandatory", "combat", "response", "discard"], help="How to play the card")
    p_play.add_argument("--give", default=None, help="Give card to another major power (e.g. --give France)")
    p_play.add_argument("--react", action="store_true", help="Run zero-leak event reaction check (auto-setting mandatory/non-papal-home) BEFORE executing Play as Event")
    p_play.add_argument("--announce", default="", help="Silent [ACT] narration posted to VASSAL chat (forwarded to --react if set)")
    p_play.add_argument("--to", action="append", default=[], help="Explicit board/intervention target power(s) for --react (e.g. --to France)")
    p_play.add_argument("--label", default="", help="Custom label for --react barrier")
    p_play.add_argument("--include-halleys", action="store_true", help="Also gate Halley's Comet during --react")
    p_play.add_argument("--actor", default=None, help="Power playing the card (auto-detected via HIS_ROLE)")
    p_play.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL")
    p_play.set_defaults(func=cmd_play)

    p_adj = add_sub("adjust", aliases=["recruit"], help="Add/remove units at a space with automatic 1/2/4/6 denomination making-change.")
    p_adj.add_argument("space", help="Target space (or sea zone for naval units)")
    p_adj.add_argument("--type", required=True, help="Unit type: regular, merc, cavalry, squadron, corsair")
    p_adj.add_argument("--delta", type=int, default=None, help="Signed change (e.g. +2 to recruit, -1 for casualty)")
    p_adj.add_argument("--count", type=int, default=None, help="Positive count to recruit (alias for --delta +N)")
    p_adj.add_argument("--power", default=None, help="Unit owner power (defaults to own role)")
    p_adj.add_argument("--eliminated", action="store_true", help="For removed ships, send to next Turn Track via 'Eliminated'")
    p_adj.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_adj.add_argument("--dry-run", action="store_true", help="Preview counter swap plan without mutating")
    p_adj.set_defaults(func=cmd_adjust)

    p_ck = add_sub("capture-key", help="Transfer a Key space cleanly (swaps Map <-> Power Cards keys, preserves religion/unrest).")
    p_ck.add_argument("space", help="Key space name (accent-insensitive)")
    p_ck.add_argument("--by", required=True, help="Capturing power (e.g. France, Hapsburgs, Ottoman, England, Papacy, Protestant)")
    p_ck.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_ck.add_argument("--dry-run", action="store_true", help="Preview Key swap without mutating")
    p_ck.set_defaults(func=cmd_capture_key)

    p_cmd = add_sub("command", help="Invoke a right-click command on 1+ piece IDs (e.g. `./his command <id> Commit`).")
    p_cmd.add_argument("piece_ids", nargs="+", help="Piece ID(s) followed by the command name as the last argument — OR pass --cmd")
    p_cmd.add_argument("--cmd", dest="cmd_name", default=None, help="Exact right-click command name (if omitted, last positional arg is used)")
    p_cmd.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_cmd.set_defaults(func=cmd_command)

    p_flip = add_sub("flip", help="Flip space religion (auto-deploying waiting Electorate regulars), non-key control, or unrest cleanly.")
    p_flip.add_argument("space", help="Space name (accent-insensitive)")
    p_flip.add_argument("--religion", default=None, help="Catholic or Protestant")
    p_flip.add_argument("--controller", "--control", dest="controller", default=None, help="New controller for non-Key space")
    p_flip.add_argument("--unrest", default=None, help="on, off, or clear")
    p_flip.add_argument("--no-electorate-troops", action="store_true", help="Skip auto-deploying waiting Electorate Display regulars when converting an Electorate to Protestant")
    p_flip.add_argument("--free", action="store_true", help="Do not charge 2 CP to impulse ledger when clearing unrest")
    p_flip.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_flip.set_defaults(func=cmd_flip)

    p_mv = add_sub("move", help="Move one or more piece IDs to a space, sea zone, pool, or deck.")
    p_mv.add_argument("piece_ids", nargs="+", help="Piece ID(s), space- or comma-separated")
    p_mv.add_argument("--to", required=True, help="Destination space, sea zone, 'pool', 'discard', or deck name")
    p_mv.add_argument("--map", default=None, help="Target map (default: Map)")
    p_mv.add_argument("--zone", action="store_true", help="Treat --to as a VASSAL zone name")
    p_mv.add_argument("--deck", action="store_true", help="Treat --to as a VASSAL deck name")
    p_mv.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_mv.set_defaults(func=cmd_move)

    p_spn = add_sub("spawn", help="Spawn a palette piece (Jesuit University, Allied, At War, Fortress, etc.).")
    p_spn.add_argument("slot", help="Palette slot name")
    p_spn.add_argument("--to", required=True, help="Destination space, zone, or region")
    p_spn.add_argument("--map", default="Map", help="Target map (default: Map)")
    p_spn.add_argument("--zone", action="store_true", help="Treat --to as a zone name")
    p_spn.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_spn.set_defaults(func=cmd_spawn)

    p_del = add_sub("delete", help="Delete 1+ piece IDs (e.g. temporary markers).")
    p_del.add_argument("piece_ids", nargs="+", help="Piece ID(s), space- or comma-separated")
    p_del.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_del.set_defaults(func=cmd_delete)

    p_pr = add_sub("prop", help="Set a GlobalProperty (e.g. `./his prop StPetersCP 3`).")
    p_pr.add_argument("name", help="GlobalProperty name")
    p_pr.add_argument("value", help="New value")
    p_pr.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_pr.set_defaults(func=cmd_prop)

    p_roll = add_sub("roll", help="Roll native VASSAL dice (e.g. `./his roll England:5 GM:4 --label 'Edinburgh'`).")
    p_roll.add_argument("specs", nargs="+", help="One or more `Actor:Count` specs (or bare `Count` with --actor)")
    p_roll.add_argument("--actor", default=None, help="Default actor when bare count is passed")
    p_roll.add_argument("--label", default="", help="Label included in VASSAL roll report")
    p_roll.add_argument("--siege-artillery", action="store_true", help="Also report 3-6 hit count")
    p_roll.set_defaults(func=cmd_roll)

    p_chat = add_sub("chat", help="Post a public message to VASSAL Chatter.")
    p_chat.add_argument("--actor", default=None, help="Sender attribution (auto-detected via HIS_ROLE)")
    p_chat.add_argument("message", nargs="+", help="Chat message text")
    p_chat.set_defaults(func=cmd_chat)

    p_btn = add_sub("button", help="Trigger a VASSAL GlobalKeyCommand / MultiAction button.")
    p_btn.add_argument("name", help="Button name (discover via `./his meta --buttons`)")
    p_btn.add_argument("--map", default=None, help="Map name if button lives on a specific map")
    p_btn.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_btn.set_defaults(func=cmd_button)

    # --- GM Bookkeeping & Game Lifecycle ---
    p_aud = add_sub("audit-cards", help="[GM] Reconcile hands, decks, played Home Cards, and loose Map cards.")
    p_aud.set_defaults(func=cmd_audit_cards)

    p_dl = add_sub("deal", help="[GM] Deal cards to 1+ powers (e.g. `./his deal Ottoman:5 Hapsburgs:7`).")
    p_dl.add_argument("specs", nargs="+", help="Power:Count specs")
    p_dl.add_argument("--deck", default="Cards", help="Source deck (default: Cards)")
    p_dl.add_argument("--actor", default=None, help="Actor attribution (default: GM)")
    p_dl.set_defaults(func=cmd_deal)

    p_dlt = add_sub("deal-turn", help="[GM] Auto-calculate Phase 2 Card Draw counts (keys+rulers+mods), purge (D), and deal.")
    p_dlt.add_argument("--deck", default="Cards", help="Source deck (default: Cards)")
    p_dlt.add_argument("--override", action="append", default=[], help="Override Power:Count (e.g. --override France:5)")
    p_dlt.add_argument("--force", action="store_true", help="Deal even if played Home Cards are still on Power Cards")
    p_dlt.add_argument("--no-checkpoint", action="store_true", help="Skip rolling auto-checkpoint before dealing")
    p_dlt.add_argument("--dry-run", action="store_true", help="Preview calculation without mutating VASSAL")
    p_dlt.add_argument("--actor", default=None, help="Actor attribution (default: GM)")
    p_dlt.set_defaults(func=cmd_deal_turn)

    p_tr = add_sub("transfer-random", help="[GM] Transfer/discard random non-Home card(s) cleanly.")
    p_tr.add_argument("--from", dest="from_power", required=True, help="Source major power")
    p_tr.add_argument("--to", required=True, help="Destination major power or 'Discard Pile'")
    p_tr.add_argument("--count", type=int, default=1, help="Number of cards (default: 1)")
    p_tr.add_argument("--allow-home", action="store_true", help="Allow Home Cards to be picked")
    p_tr.add_argument("--exclude-mandatory", action="store_true", help="Exclude Mandatory Events from pool")
    p_tr.add_argument("--actor", default=None, help="Actor attribution (default: GM)")
    p_tr.set_defaults(func=cmd_transfer_random)

    p_pg = add_sub("purge-diplomacy", help="[GM] Purge stray 2-player (D) cards from Cards back to Diplomacy Deck.")
    p_pg.add_argument("--deck", default="Cards", help="Deck to purge (default: Cards)")
    p_pg.add_argument("--actor", default=None, help="Actor attribution (default: GM)")
    p_pg.set_defaults(func=cmd_purge_diplomacy)

    p_dk = add_sub("deck", help="[GM] Shuffle a deck (`deck shuffle Cards`) or bulk-send (`deck send 'Turn 3'`).")
    p_dk.add_argument("deck_action", choices=["shuffle", "send"], help="shuffle or send")
    p_dk.add_argument("name", help="Source deck name")
    p_dk.add_argument("--to", default=None, help="Explicit target deck for `send`")
    p_dk.add_argument("--force", action="store_true", help="Allow sending 2P Diplomacy decks")
    p_dk.add_argument("--actor", default=None, help="Actor attribution (default: GM)")
    p_dk.set_defaults(func=cmd_deck)

    p_dbt = add_sub("debate", help="Draw (`--draw`) or resolve (`--resolve --apply`) a Theological Debate (GM or AI-vs-AI Papacy/Protestant).")
    p_dbt.add_argument("--zone", required=True, help="Language zone (German, French, English)")
    p_dbt.add_argument("--target", default="uncommitted", choices=["uncommitted", "committed"], help="Defender commitment pool")
    p_dbt.add_argument("--side", default="Papacy", help="Attacking power (Papacy or Protestant)")
    p_dbt.add_argument("--attacker", default=None, help="Named attacker debater (e.g. Eck)")
    p_dbt.add_argument("--defender", default=None, help="Named defender debater (e.g. Luther)")
    p_dbt.add_argument("--exclude", action="append", default=[], help="Excluded debater name(s)")
    p_dbt.add_argument("--papal-mod", type=int, default=0, help="Modifier to Papal dice")
    p_dbt.add_argument("--prot-mod", type=int, default=0, help="Modifier to Protestant dice")
    p_dbt.add_argument("--draw", action="store_true", help="Stage 1: draw debaters & check Here I Stand / Wartburg eligibility without rolling")
    p_dbt.add_argument("--resolve", action="store_true", help="Stage 2: roll dice and commit debaters (default when --draw omitted)")
    p_dbt.add_argument("--apply", action="store_true", help="Also execute 'Burned at the Stake!' / 'Disgraced!' if margin > loser value")
    p_dbt.add_argument("--free", action="store_true", help="Do not charge 3 CP to attacker's impulse ledger (e.g. event-triggered debate)")
    p_dbt.add_argument("--round2", action="store_true", help="Round 2 tiebreaker debate (skip 3 CP charge)")
    p_dbt.add_argument("--dry-run", action="store_true", help="Preview without rolling or committing")
    p_dbt.set_defaults(func=cmd_debate)

    p_wc = add_sub("winter-check", help="Audit board for Rule 19.3 Winter violations (sea units, unfortified, overstacks).")
    p_wc.set_defaults(func=cmd_winter_check)

    p_wcl = add_sub("winter-cleanup", help="[GM] Execute Rules 19.5-19.8 Winter cleanup (clear alliances/piracy, +1 capital regulars).")
    p_wcl.add_argument("--no-checkpoint", action="store_true", help="Skip rolling auto-checkpoint before cleanup")
    p_wcl.add_argument("--dry-run", action="store_true", help="Preview cleanup actions without mutating VASSAL")
    p_wcl.set_defaults(func=cmd_winter_cleanup)

    p_trn = add_sub("turn", help="[GM] Advance/retreat/set VASSAL TurnTracker (note: `next` fires End Turn automatically!).")
    p_trn.add_argument("turn_action", choices=["next", "prev", "set"], help="next, prev, or set")
    p_trn.add_argument("--value", default=None, help="Target turn number when using `set`")
    p_trn.add_argument("--no-checkpoint", action="store_true", help="Skip rolling auto-checkpoint before `turn next`")
    p_trn.add_argument("--actor", default=None, help="Actor attribution (default: GM)")
    p_trn.set_defaults(func=cmd_turn)

    p_und = add_sub("undo", help="[GM] Undo the last 1..20 VASSAL commands.")
    p_und.add_argument("count", nargs="?", type=int, default=1, help="Number of commands to undo (default: 1)")
    p_und.set_defaults(func=cmd_undo)

    p_save = add_sub("save", help="[GM] Save a .vsav checkpoint into savesDir (e.g. `./his save t3-action`).")
    p_save.add_argument("name", help="Checkpoint name (saved to <savesDir>/<name>.vsav) or explicit path")
    p_save.set_defaults(func=cmd_save)

    p_load = add_sub("load", help="[GM] Load a .vsav checkpoint from savesDir (e.g. `./his load t3-action`).")
    p_load.add_argument("name", help="Checkpoint name or explicit path")
    p_load.add_argument("--side", default=None, help="Seated side to assume on load")
    p_load.set_defaults(func=cmd_load)

    # --- High-Level Gameplay & End-of-Turn Verbs (diplo-mark, activate-minor, draw, spaces, reach, spring-targets, march, sail, battle, assault, piracy, track, vp-audit, new-world, turn-advance) ---
    _gp_parsers: Dict[str, argparse.ArgumentParser] = {}

    class _SubAdapter:
        def add_parser(self, name: str, **kwargs: Any) -> argparse.ArgumentParser:
            sp_p = add_sub(name, **kwargs)
            _gp_parsers[name] = sp_p
            return sp_p

    def _register_gp(name: str, fn: Any) -> None:
        _gp_parsers[name].set_defaults(func=fn)

    register_gameplay_subcommands(_SubAdapter(), _register_gp)

    # --- Multi-Agent Orchestration (session, init, tag, bootstrap, send, diplomacy, poll, react, watch, next, ...) ---
    register_orchestrator_subcommands(add_sub)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    session, session_path = load_session_optional(args.config)
    base_url = resolve_base_url(args, session)
    caller_role, _ = detect_caller_role(session)

    # Convenience for `./his command <id1> [id2...] "<Cmd Name>"` when --cmd is omitted
    if args.command == "command" and not args.cmd_name:
        if len(args.piece_ids) < 2:
            print("ERROR: Usage: `./his command <pieceId...> \"<Command Name>\"` (or pass --cmd).", file=sys.stderr)
            return 2
        args.cmd_name = args.piece_ids[-1]
        args.piece_ids = args.piece_ids[:-1]

    try:
        explicit_viewer = getattr(args, "viewer", None)
        explicit_actor = getattr(args, "actor", None)
        explicit_sender = getattr(args, "sender", None)
        enforce_role_guardrails(
            args.command,
            caller_role,
            viewer=explicit_viewer,
            sender=explicit_sender,
            actor=explicit_actor,
            strict_actor=(args.command in {"play", "chat"}),
        )
        viewer = resolve_viewer(args, caller_role)
        if hasattr(args, "actor") and not args.actor:
            args.actor = caller_role or "GM"
        return args.func(args, base_url, viewer, session, session_path)
    except PermissionError as e:
        print(f"FORBIDDEN: {e}", file=sys.stderr)
        return 3
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
