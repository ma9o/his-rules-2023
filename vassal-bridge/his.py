#!/usr/bin/env python3
"""
Concise CLI helper over the VASSAL HTTP JSON Bridge + rules/map.json + rules/cards.json.

Replaces repetitive inline Python/curl one-liners for the Game Master and Power AIs:
  - Stateful VASSAL log tailing (`his.py log`)
  - Compact board/VP/hand/deck/diplomacy summary (`his.py status`)
  - Accent-insensitive space inspection with decoded control/religion/unrest (`his.py space Basel Zurich`)
  - Rule 18.3/18.4 Reformation & Counter-Reformation dice breakdown (`his.py refo Basel`)
  - Shortest land / LOC / sea path checking (`his.py path Vienna Belgrade --power Hapsburgs --loc`)
  - Card reference search (`his.py card "Papal Bull"`, `his.py card --category Response`)
  - Debaters, Force Pool, Piece commands, and Card Reconciliation audits
  - Shorthand dice rolling, chat, and .vsav checkpoint saving

Respects fog-of-war: defaults to `--viewer gm` (never uses `viewer=omni`).
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
import json
import os
import re
import secrets
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bridge_common import (
    DEFAULT_CURSOR_NAME,
    DEFAULT_SESSION_NAME,
    DEFAULT_URL,
    MAJOR_POWERS,
    http_get_json,
    http_post_json,
    load_session_optional,
    norm_key,
    normalize_power,
    repo_root,
    split_csv_args,
)
from board import (
    LEADER_OWNERS,
    POWERS,
    DiplomacyState,
    analyze_refo_space,
    build_space_lookup,
    compute_move_reactors,
    compute_piracy_info,
    debater_bonus_map,
    decode_spaces,
    exact_refo_win_prob,
    extract_diplomacy,
    extract_rulers,
    is_naval_piece,
    load_cards_json,
    load_map_json,
    load_tables_json,
    piece_display_name,
    resolve_space_name,
    space_has_jesuit,
    space_is_fortified,
)


def resolve_base_url(args: argparse.Namespace, session: dict) -> str:
    if getattr(args, "url", None):
        return str(args.url).rstrip("/")
    if session.get("url"):
        return str(session["url"]).rstrip("/")
    return DEFAULT_URL


def resolve_viewer(args: argparse.Namespace) -> str:
    v = getattr(args, "viewer", None) or "gm"
    if norm_key(v) == "omni":
        raise ValueError("Refusing to use viewer=omni from his.py (respect fog-of-war).")
    return v


# ==================== Subcommand Handlers ====================

def cmd_status(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards"})
    if args.json:
        print(json.dumps(state, indent=2))
        return 0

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

    print(f"=== HIS Turn {turn} | Human: {seated} | LogSeq: #{log_seq} ===")
    vp_pairs = [(p, gp.get(POWERS[p]["vpProp"])) for p in MAJOR_POWERS]
    vp_sorted = sorted(vp_pairs, key=lambda kv: -(int(kv[1]) if str(kv[1]).lstrip("-").isdigit() else -999))
    print("VPs:       " + " | ".join(f"{p} {v}" for p, v in vp_sorted))

    hand_parts = [f"{p} {(hands.get(p) or {}).get('count', '?')}" for p in MAJOR_POWERS]
    print("Hands:     " + " | ".join(hand_parts))

    # Key counts & Jesuit Universities / active markers from decoded Map
    try:
        map_json = load_map_json()
        decoded, _seas = decode_spaces(live_map, map_json)
        key_counts: Counter = Counter()
        elec_prot = 0
        jesuits: List[str] = []
        for sp in decoded.values():
            if sp["key"]:
                key_counts[sp["controller"]] += 1
            if sp["electorate"] and sp["controller"] == "Protestant":
                elec_prot += 1
            if space_has_jesuit(sp):
                jesuits.append(sp["name"])
        key_parts = [f"{p} {key_counts[p]}" for p in ("Ottoman", "Hapsburgs", "England", "France", "Papacy")]
        key_parts.append(f"ProtElec {elec_prot}/6")
        print("Keys:      " + " | ".join(key_parts))
    except Exception:
        jesuits = []

    if rulers:
        print("Rulers:    " + " | ".join(f"{k}: {v}" for k, v in rulers.items()))

    rel_bits = [
        f"ProtSpaces={gp.get('ProtestantSpaces', '?')}",
        f"ProtEng={gp.get('ProtEngSpaces', '?')}",
        f"StPeters={gp.get('StPetersCP', '?')}CP/{gp.get('StPetersVP', '?')}VP",
        f"Bibles(G/E/F)={gp.get('GermanBibleCP', 0)}/{gp.get('EnglishBibleCP', 0)}/{gp.get('FrenchBibleCP', 0)}",
        f"Chateaux={gp.get('ChateauxVP', 0)}VP",
        f"Piracy={gp.get('PiracyVP', 0)}VP",
    ]
    print("Tracks:    " + " | ".join(rel_bits))

    # Captives & special markers on Power Cards and Map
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
    return 0


def resolve_cursor_path(args: argparse.Namespace, session_path: Optional[str]) -> str:
    if args.cursor_file:
        return os.path.abspath(args.cursor_file)
    base_dir = os.path.dirname(session_path) if session_path else repo_root()
    return os.path.join(base_dir, DEFAULT_CURSOR_NAME)


def cmd_log(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, session_path: Optional[str]) -> int:
    cursor_path = resolve_cursor_path(args, session_path)
    stored_since = 0
    if os.path.isfile(cursor_path):
        try:
            with open(cursor_path, "r", encoding="utf-8") as f:
                stored_since = int(f.read().strip() or "0")
        except Exception:
            stored_since = 0

    if args.all:
        since = 0
    elif args.since is not None:
        since = max(0, int(args.since))
    elif args.last is not None:
        health = http_get_json(base_url, "/api/health")
        latest = int(health.get("logSeq", 0))
        since = max(0, latest - int(args.last))
    else:
        since = stored_since

    data = http_get_json(base_url, "/api/log", {"since": since, "limit": args.limit})
    latest_seq = int(data.get("latestSeq", since))

    # Handle VASSAL restart where latestSeq dropped below stored cursor
    if not args.all and args.since is None and args.last is None and latest_seq < since:
        since = 0
        data = http_get_json(base_url, "/api/log", {"since": 0, "limit": args.limit})
        latest_seq = int(data.get("latestSeq", 0))

    entries = data.get("entries") or []
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        if not entries:
            print(f"(no new log entries after #{since}; latestSeq=#{latest_seq})")
        else:
            for e in entries:
                print(f"#{e.get('seq')}: {e.get('text', '')}")

    if not args.no_advance and args.last is None and args.since is None:
        new_cursor = max(latest_seq, max((int(e.get("seq", 0)) for e in entries), default=latest_seq))
        try:
            with open(cursor_path, "w", encoding="utf-8") as f:
                f.write(f"{new_cursor}\n")
        except OSError:
            pass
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
        lines.append("  Leaders:  " + ", ".join(f"{x['name']} ({x['id']})" for x in sp["leaders"]))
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
        ctrl_filter = normalize_power(args.controller) if args.controller else None
        lang_filter = norm_key(args.language) if args.language else None
        for name, sp in sorted(decoded.items()):
            if args.all_protestant and sp["religion"] != "Protestant":
                continue
            if ctrl_filter and normalize_power(sp["controller"]) != ctrl_filter:
                continue
            if lang_filter and norm_key(sp["language"]) != lang_filter:
                continue
            if args.unrest and not sp["unrest"]:
                continue
            if args.keys and not sp["key"]:
                continue
            selected_spaces.append(name)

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


def cmd_refo(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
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
        for sp_name, sp in sorted(decoded.items()):
            if not sp["christian"]:
                continue
            if norm_key(scan_zone) != "all" and norm_key(sp["language"]) != norm_key(scan_zone):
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
    print("Reminder:    Add +1d if committing an applicable debater (e.g., Bucer, Tetzel) or 95 Theses / event bonus.")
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


def cmd_card(args: argparse.Namespace, _base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
    cards = load_cards_json()
    query = " ".join(args.query).strip()
    q_norm = norm_key(query)
    cat_filter = norm_key(args.category) if args.category else None
    deck_filter = norm_key(args.deck) if args.deck else None

    matches: List[dict] = []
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
                if args.text:
                    hay += " " + norm_key(c.get("text", ""))
                if q_norm not in hay:
                    continue
        matches.append(c)

    if args.json:
        print(json.dumps(matches, indent=2))
        return 0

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
        print("Available tables: debaters, dow, chateau, newworld, pregnancy, protestant, powers")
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
    else:
        print(f"ERROR: Unknown table '{args.topic}'. Choose: debaters, dow, chateau, newworld, pregnancy, protestant, powers.", file=sys.stderr)
        return 2
    return 0


def cmd_flip(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    map_json = load_map_json()
    live_map = http_get_json(base_url, "/api/map", {"name": "Map", "viewer": viewer})
    decoded, _ = decode_spaces(live_map, map_json)
    space_idx, _ = build_space_lookup(map_json)

    sp_name, _ = resolve_space_name(args.space, space_idx)
    if not sp_name:
        print(f"ERROR: Unknown space '{args.space}'.", file=sys.stderr)
        return 2
    sp = decoded[sp_name]
    actor = normalize_power(args.actor) or args.actor
    actions_done: List[str] = []

    if args.religion:
        want_rel = "Catholic" if norm_key(args.religion).startswith("cat") else (
            "Protestant" if norm_key(args.religion).startswith("prot") else None
        )
        if not want_rel:
            print(f"ERROR: --religion must be Catholic or Protestant (got '{args.religion}').", file=sys.stderr)
            return 2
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

    if args.controller:
        want_ctrl = normalize_power(args.controller)
        ctrl_cmd = (POWERS.get(want_ctrl) or {}).get("controlCommand") if want_ctrl else None
        if not want_ctrl or not ctrl_cmd:
            print(f"ERROR: Unknown controller '{args.controller}'.", file=sys.stderr)
            return 2
        if sp["controller"] == want_ctrl:
            actions_done.append(f"controller already {want_ctrl}")
        elif sp["key"]:
            print(
                f"ERROR: {sp_name} is a Key space — key control swaps require moving Key markers between Map and Power Cards. "
                "Inspect markers with `his.py space` and move the appropriate Key counter.",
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
        want_unrest = args.unrest.lower() in ("on", "true", "yes", "1", "add")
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

    if not actions_done:
        print("ERROR: Specify at least one of --religion, --controller, or --unrest.", file=sys.stderr)
        return 2
    print(f"Updated {sp_name}: " + "; ".join(actions_done))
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
    Lets the bridge's resolveDestination handle exact/accent-insensitive regions & sea zones
    natively; only consults map.json for prefix/substring disambiguation (or shorthands).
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
            return {"map": "Map", "zone": dest}
        _, sea_name = resolve_space_name(dest, {}, sea_idx)
        return {"map": "Map", "zone": sea_name or dest}

    if dest_low in space_idx or dest_low in sea_idx:
        return {"map": "Map", "region": dest}
    sp_name, sea_name = resolve_space_name(dest, space_idx, sea_idx)
    if sp_name:
        return {"map": "Map", "region": sp_name}
    if sea_name:
        return {"map": "Map", "zone": sea_name}
    return {"map": "Map", "region": dest}


def cmd_move(args: argparse.Namespace, base_url: str, _viewer: str, _session: dict, _sp: Optional[str]) -> int:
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

    resp = http_post_json(base_url, "/api/pieces/move", payload)
    if args.json:
        print(json.dumps(resp, indent=2))
    else:
        print(f"Moved {len(piece_ids)} piece(s) -> {dest_raw} (logSeq=#{resp.get('logSeq', '?')})")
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


def cmd_debate(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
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

    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Religion"})
    bonus_idx = debater_bonus_map()
    debaters: List[dict] = []
    for p in (state["maps"].get("Religion") or {}).get("pieces") or []:
        props = p.get("properties") or {}
        if "DebateVal" not in props:
            continue
        loc = str(p.get("location") or "")
        if loc == "offboard":
            continue
        dname = str(p.get("basicName") or p.get("name"))
        comm = str(props.get("Commitment") or p.get("name") or "")
        debaters.append({
            "id": p["id"],
            "name": dname,
            "val": int(props.get("DebateVal") or 0),
            "religion": str(props.get("Religion") or ""),
            "committed": comm.lower().startswith("comm"),
            "meta": bonus_idx.get(norm_key(dname)) or {},
        })

    excluded = {norm_key(x) for x in split_csv_args(args.exclude)}
    att_rel = "Catholic" if att_side == "Papacy" else prot_rel
    def_rel = prot_rel if att_side == "Papacy" else "Catholic"

    att_pool = [d for d in debaters if d["religion"] == att_rel and not d["committed"] and norm_key(d["name"]) not in excluded]
    want_comm = norm_key(args.target).startswith("comm")
    def_pool = [d for d in debaters if d["religion"] == def_rel and (d["committed"] == want_comm) and norm_key(d["name"]) not in excluded]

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

    att_dice = max(1, att_dice)
    def_dice = max(1, def_dice)
    def_side = "Protestant" if att_side == "Papacy" else "Papacy"

    if args.dry_run:
        print(f"[DRY-RUN] {lang_zone} Debate ({att_side} attacks {args.target}):")
        print(f"  Attacker: {attacker['name']} (val {attacker['val']}, {'comm' if attacker['committed'] else 'uncomm'}) -> {att_dice}d6")
        print(f"  Defender: {defender['name']} (val {defender['val']}, {'comm' if defender['committed'] else 'uncomm'}) -> {def_dice}d6")
        if notes:
            print("  Notes:    " + " | ".join(notes))
        return 0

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

    print(f"=== {lbl} ===")
    print(f"  {att_side:<10} {attacker['name']:<14} ({att_dice}d6): {d_att} -> {h_att} hit(s)")
    print(f"  {def_side:<10} {defender['name']:<14} ({def_dice}d6): {d_def} -> {h_def} hit(s)")
    if notes:
        print("  Notes:     " + " | ".join(notes))

    if h_att == h_def:
        print("  Result:    TIE! Both debaters committed — proceed to Round 2 (unless this was Round 2).")
    else:
        winner = att_side if h_att > h_def else def_side
        loser_deb = defender if h_att > h_def else attacker
        margin = abs(h_att - h_def)
        flips = margin + bonus_flip
        fatal = margin > loser_deb["val"]
        fate = ("BURNED AT THE STAKE!" if winner == "Papacy" else "DISGRACED!") if fatal else f"survives ({margin} <= {loser_deb['val']})"
        print(f"  Result:    {winner} WINS by {margin} -> flip {flips} space(s) in {lang_zone} zone! {loser_deb['name']} {fate}")
    return 0


def cmd_winter_check(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    map_json = load_map_json()
    live_map = http_get_json(base_url, "/api/map", {"name": "Map", "viewer": viewer})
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
            non_friendly = [k for k in owners if k not in ctrl_allies and diplo.major_controller(k) not in ctrl_allies]
            if non_friendly:
                violations.append(f"HOSTILE OCCUPANTS {sp_name} [ctrl={sp['controller']}]: enemy units ({u_desc}) must withdraw")

    if args.json:
        print(json.dumps({"ok": len(violations) == 0, "violations": violations}, indent=2))
        return 0
    if not violations:
        print("Winter 19.3 Check: CLEAN — 0 sea units, 0 unfortified stacks, 0 overstacks, 0 active sieges.")
    else:
        print(f"Winter 19.3 Check: {len(violations)} issue(s) remaining:")
        for v in violations:
            print(f"  - {v}")
    return 0


def cmd_winter_cleanup(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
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
            sp = decoded.get(cap)
            if not sp or sp["controller"] != power:
                cap_skips.append(f"{cap} (controlled by {sp['controller'] if sp else '?'})")
                continue
            found_id = find_pool_reg(adj, 1)
            if found_id:
                used_pool.add(found_id)
                cap_adds.append((power, cap, found_id, None))
                continue
            cap_1reg = next(
                (u["id"] for u in sp["landUnits"] if u["owner"] == power and "regular" in u["kind"] and u["count"] == 1),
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

    del_ids = [p["id"] for p in major_allies + piracy_markers]
    if del_ids:
        http_post_json(base_url, "/api/pieces/delete", {"pieceIds": del_ids, "actor": "GM"})
    for power, cap, pid, swap_out in cap_adds:
        reg = map_json["spaces"][cap].get("vassalRegion") or cap
        if swap_out:
            http_post_json(base_url, "/api/pieces/move", {"pieceId": swap_out, "map": "Land/Naval Units", "x": 200, "y": 200, "actor": power})
        http_post_json(base_url, "/api/pieces/move", {"pieceId": pid, "map": "Map", "region": reg, "actor": power})

    print("Winter Cleanup Complete:")
    print(f"  Removed {len(major_allies)} major alliance(s) and {len(piracy_markers)} piracy marker(s).")
    print(f"  Placed +1 regular in: {', '.join(c for _, c, _, _ in cap_adds) or '(none)'}.")
    if cap_skips:
        print(f"  Notes/Skipped: {'; '.join(cap_skips)}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    def make_common_parser(suppress_defaults: bool) -> argparse.ArgumentParser:
        cp = argparse.ArgumentParser(add_help=False)
        d_none = argparse.SUPPRESS if suppress_defaults else None
        d_gm = argparse.SUPPRESS if suppress_defaults else "gm"
        d_false = argparse.SUPPRESS if suppress_defaults else False
        cp.add_argument("--url", default=d_none, help="VASSAL bridge URL (default: from .his-session.json or 127.0.0.1:18421)")
        cp.add_argument("--viewer", default=d_gm, help="Visibility viewer (default: gm; Power AIs pass their own power)")
        cp.add_argument("--config", default=d_none, help="Path to .his-session.json")
        cp.add_argument("--json", action="store_true", default=d_false, help="Output raw JSON")
        return cp

    common = make_common_parser(suppress_defaults=False)
    common_sub = make_common_parser(suppress_defaults=True)

    p = argparse.ArgumentParser(
        description="Concise CLI helper for Here I Stand VASSAL bridge + map/card/table references.",
        parents=[common],
    )
    sub = p.add_subparsers(dest="command", required=True)

    def add_sub(name: str, **kwargs: Any) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[common_sub], **kwargs)

    p_st = add_sub("status", help="Compact Turn, VP, Hands, Keys, Rulers, Tracks, Flags, Decks, and Diplomacy overview.")
    p_st.set_defaults(func=cmd_status)

    p_log = add_sub("log", help="Tail new VASSAL log lines (auto-advances persistent cursor).")
    p_log.add_argument("--since", type=int, default=None, help="Read entries after this sequence number")
    p_log.add_argument("--last", "--tail", dest="last", type=int, default=None, help="Read the last N entries without moving stored cursor")
    p_log.add_argument("--all", action="store_true", help="Read from sequence 0")
    p_log.add_argument("--limit", type=int, default=200, help="Max entries to fetch (default: 200)")
    p_log.add_argument("--no-advance", action="store_true", help="Do not update the stored log cursor")
    p_log.add_argument("--cursor-file", default=None, help="Custom cursor file path")
    p_log.set_defaults(func=cmd_log)

    p_sp = add_sub("space", help="Inspect 1+ spaces or sea zones with decoded control/religion/unrest and piece IDs.")
    p_sp.add_argument("names", nargs="*", help="Space or sea zone name(s), comma- or space-separated (accent-insensitive)")
    p_sp.add_argument("--all-protestant", action="store_true", help="List all spaces currently under Protestant religion")
    p_sp.add_argument("--controller", default=None, help="Filter spaces by current political controller")
    p_sp.add_argument("--language", default=None, help="Filter spaces by language zone (German, French, English, Italian, Spanish)")
    p_sp.add_argument("--unrest", action="store_true", help="Filter spaces currently in unrest")
    p_sp.add_argument("--keys", action="store_true", help="Filter to Key spaces only")
    p_sp.add_argument("--commands", action="store_true", help="Also fetch enabled right-click commands for markers/units in listed spaces")
    p_sp.add_argument("--verbose", action="store_true", help="Print full multi-line blocks even when >15 spaces match")
    p_sp.set_defaults(func=cmd_space)

    p_refo = add_sub("refo", help="Compute Rule 18.3 Reformation (or --counter 18.4) for one space or ranked --zone scan.")
    p_refo.add_argument("space", nargs="?", default=None, help="Target space name (omit with --zone to scan & rank all eligible spaces)")
    p_refo.add_argument("--zone", default=None, help="Scan & rank all eligible spaces in a zone (German, French, English, All)")
    p_refo.add_argument("--counter", action="store_true", help="Compute Counter Reformation (Rule 18.4) instead of Reformation")
    p_refo.add_argument("--target-zone", default=None, help="Target language zone of the action/event (German, French, English, All)")
    p_refo.add_argument("--limit", type=int, default=20, help="Max ranked targets in --zone scan (default: 20)")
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
    p_path.add_argument("--power", default=None, help="Also trace friendly/LOC path (including friendly naval sea zones) for this power")
    p_path.add_argument("--no-passes", action="store_true", help="Exclude mountain passes from shortest land path")
    p_path.set_defaults(func=cmd_path)

    p_card = add_sub("card", help="Search rules/cards.json by card #, title, category, deck, or text.")
    p_card.add_argument("query", nargs="*", help="Card number, ID, or title substring")
    p_card.add_argument("--category", default=None, help="Filter by category (Home, Mandatory, Response, Combat, Event)")
    p_card.add_argument("--deck", default=None, help="Filter by starting deck")
    p_card.add_argument("--text", action="store_true", help="Also match query against verbatim card body text")
    p_card.set_defaults(func=cmd_card)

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

    p_aud = add_sub("audit-cards", help="Reconcile hands, draw/discard/removed/future decks, played Home Cards, and loose Map cards.")
    p_aud.set_defaults(func=cmd_audit_cards)

    p_roll = add_sub("roll", help="Roll native VASSAL dice (e.g. `his.py roll England:5 GM:4 --label 'Edinburgh'`).")
    p_roll.add_argument("specs", nargs="+", help="One or more `Actor:Count` specs (or bare `Count` with --actor)")
    p_roll.add_argument("--actor", default="GM", help="Default actor when bare count is passed (default: GM)")
    p_roll.add_argument("--label", default="", help="Label included in VASSAL roll report")
    p_roll.add_argument("--siege-artillery", action="store_true", help="Also report 3-6 hit count")
    p_roll.set_defaults(func=cmd_roll)

    p_chat = add_sub("chat", help="Post a message to VASSAL Chatter.")
    p_chat.add_argument("--actor", default="GM", help="Sender attribution (default: GM)")
    p_chat.add_argument("message", nargs="+", help="Chat message text")
    p_chat.set_defaults(func=cmd_chat)

    p_save = add_sub("save", help="Save a .vsav checkpoint into savesDir (e.g. `his.py save t3-action`).")
    p_save.add_argument("name", help="Checkpoint name (saved to <savesDir>/<name>.vsav) or explicit path")
    p_save.set_defaults(func=cmd_save)

    p_flip = add_sub("flip", help="Flip space religion, non-key control, or unrest cleanly.")
    p_flip.add_argument("space", help="Space name (accent-insensitive)")
    p_flip.add_argument("--religion", default=None, help="Catholic or Protestant")
    p_flip.add_argument("--controller", default=None, help="New controller for non-Key space")
    p_flip.add_argument("--unrest", default=None, help="on or off")
    p_flip.add_argument("--actor", default="GM", help="Actor attribution")
    p_flip.set_defaults(func=cmd_flip)

    p_mv = add_sub("move", help="Move one or more piece IDs to a space, sea zone, pool, or deck.")
    p_mv.add_argument("piece_ids", nargs="+", help="Piece ID(s), space- or comma-separated")
    p_mv.add_argument("--to", required=True, help="Destination space, sea zone, 'pool', 'discard', or deck name")
    p_mv.add_argument("--map", default=None, help="Target map (default: Map)")
    p_mv.add_argument("--zone", action="store_true", help="Treat --to as a VASSAL zone name")
    p_mv.add_argument("--deck", action="store_true", help="Treat --to as a VASSAL deck name")
    p_mv.add_argument("--actor", default="GM", help="Actor attribution")
    p_mv.set_defaults(func=cmd_move)

    p_spn = add_sub("spawn", help="Spawn a palette piece (Jesuit University, Allied, At War, Fortress, etc.).")
    p_spn.add_argument("slot", help="Palette slot name")
    p_spn.add_argument("--to", required=True, help="Destination space, zone, or region")
    p_spn.add_argument("--map", default="Map", help="Target map (default: Map)")
    p_spn.add_argument("--zone", action="store_true", help="Treat --to as a zone name")
    p_spn.add_argument("--actor", default="GM", help="Actor attribution")
    p_spn.set_defaults(func=cmd_spawn)

    p_pr = add_sub("prop", help="Set a GlobalProperty (e.g. `his.py prop StPetersCP 3`).")
    p_pr.add_argument("name", help="GlobalProperty name")
    p_pr.add_argument("value", help="New value")
    p_pr.add_argument("--actor", default="GM", help="Actor attribution")
    p_pr.set_defaults(func=cmd_prop)

    p_dl = add_sub("deal", help="Deal cards to 1+ powers (e.g. `his.py deal Ottoman:5 Hapsburgs:7`).")
    p_dl.add_argument("specs", nargs="+", help="Power:Count specs")
    p_dl.add_argument("--deck", default="Cards", help="Source deck (default: Cards)")
    p_dl.add_argument("--actor", default="GM", help="Actor attribution")
    p_dl.set_defaults(func=cmd_deal)

    p_tr = add_sub("transfer-random", help="Transfer/discard random non-Home card(s) via bridge v1.1+.")
    p_tr.add_argument("--from", dest="from_power", required=True, help="Source major power")
    p_tr.add_argument("--to", required=True, help="Destination major power or 'Discard Pile'")
    p_tr.add_argument("--count", type=int, default=1, help="Number of cards (default: 1)")
    p_tr.add_argument("--allow-home", action="store_true", help="Allow Home Cards to be picked")
    p_tr.add_argument("--exclude-mandatory", action="store_true", help="Exclude Mandatory Events from pool")
    p_tr.add_argument("--actor", default="GM", help="Actor attribution")
    p_tr.set_defaults(func=cmd_transfer_random)

    p_pg = add_sub("purge-diplomacy", help="Purge stray 2-player (D) cards from Cards back to Diplomacy Deck (bridge v1.1+).")
    p_pg.add_argument("--deck", default="Cards", help="Deck to purge (default: Cards)")
    p_pg.add_argument("--actor", default="GM", help="Actor attribution")
    p_pg.set_defaults(func=cmd_purge_diplomacy)

    p_dbt = add_sub("debate", help="Resolve a Theological Debate round (random/named debaters, bonuses, dice, commit).")
    p_dbt.add_argument("--zone", required=True, help="Language zone (German, French, English)")
    p_dbt.add_argument("--target", default="uncommitted", choices=["uncommitted", "committed"], help="Target defender commitment pool")
    p_dbt.add_argument("--side", default="Papacy", help="Attacking power (Papacy or Protestant; default: Papacy)")
    p_dbt.add_argument("--attacker", default=None, help="Named attacker debater (e.g. Eck for Leipzig Debate)")
    p_dbt.add_argument("--defender", default=None, help="Named defender debater")
    p_dbt.add_argument("--exclude", action="append", default=[], help="Debater name(s) excluded from draw (comma-separated or repeatable)")
    p_dbt.add_argument("--papal-mod", type=int, default=0, help="Modifier to Papal dice (e.g. -1 Augsburg Confession, +2 Papal Inquisition)")
    p_dbt.add_argument("--prot-mod", type=int, default=0, help="Modifier to Protestant dice")
    p_dbt.add_argument("--dry-run", action="store_true", help="Preview selected debaters and dice without rolling or committing")
    p_dbt.set_defaults(func=cmd_debate)

    p_wc = add_sub("winter-check", help="Audit board for Rule 19.3 Winter violations (sea units, unfortified stacks, overstacks).")
    p_wc.set_defaults(func=cmd_winter_check)

    p_wcl = add_sub("winter-cleanup", help="Execute Rules 19.5-19.8 Winter cleanup (clear major alliances/piracy, +1 capital regulars).")
    p_wcl.add_argument("--dry-run", action="store_true", help="Preview cleanup actions without mutating VASSAL")
    p_wcl.set_defaults(func=cmd_winter_cleanup)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    session, session_path = load_session_optional(args.config)
    base_url = resolve_base_url(args, session)
    try:
        viewer = resolve_viewer(args)
        return args.func(args, base_url, viewer, session, session_path)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
