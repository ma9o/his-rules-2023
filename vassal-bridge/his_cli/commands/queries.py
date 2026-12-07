"""Read-only queries and reformation/audit/inspection subcommands for `./his`."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import os
import re
import sys
import time
from typing import Any, Dict, List, Optional, Set

from his_cli.domain import (
    LEADER_OWNERS,
    LEADER_RATINGS,
    POWERS,
    DiplomacyState,
    analyze_refo_space,
    build_sitrep_snapshot,
    card_meta_index,
    check_winter_violations,
    compute_all_forces,
    compute_move_reactors,
    compute_new_world_plan,
    compute_piracy_info,
    compute_power_forces,
    compute_public_card_intel,
    compute_reach,
    compute_sitrep_alerts,
    compute_spring_targets,
    compute_vp_audit,
    compute_win_clock_and_threats,
    decode_spaces,
    diff_sitrep_snapshots,
    evaluate_refo_debater_bonus,
    exact_refo_win_prob,
    extract_active_debaters,
    extract_diplomacy,
    extract_foreign_wars,
    extract_rulers,
    filter_spaces,
    find_shortest_land_path,
    format_all_forces_lines,
    format_leader_badge,
    format_validation_lines,
    get_space_lookup,
    infer_piece_owner,
    is_schmalkaldic_active,
    load_cards_json,
    load_map_json,
    load_tables_json,
    piece_display_name,
    resolve_space_name,
    space_has_jesuit,
    trace_friendly_path,
    validate_refo_posthoc,
)
from his_cli.infra import (
    DEFAULT_BATON_RECAP_LIMIT,
    MAJOR_POWERS,
    clear_seen_card_ids,
    clear_sitrep_snapshot,
    cursor_path_for,
    default_impulse_ledger,
    format_baton_recap,
    get_impulse_ledger,
    get_recent_baton_history,
    http_get_json,
    http_post_json,
    load_runtime,
    load_seen_card_ids,
    load_sitrep_snapshot,
    norm_key,
    normalize_power,
    normalize_role,
    record_impulse_cp,
    repo_root,
    roll_vassal_dice,
    save_impulse_ledger,
    save_seen_card_ids,
    save_sitrep_snapshot,
    split_csv_args,
    update_impulse_runtime,
)

from .context import (
    CliContext,
    SubparserAdder,
    check_cp_precondition,
    check_phase_and_turn_block,
    deploy_electorate_if_needed,
    emit_override_audit,
    emit_rule_warnings,
    enforce_power_ownership,
    extract_hand_card_info,
    extract_meta_slots,
    filter_noop_free_audit,
    format_runtime_status_lines,
    is_gm_caller,
    load_runtime_optional,
    print_blockers_and_fail,
    print_hand_cards,
    resolve_actor,
    resolve_override,
)


# ==================== Status, Log & Sitrep Helpers ====================

def _print_status_from_state(
    state: dict,
    ctx: CliContext,
    *,
    decoded: Optional[Dict[str, dict]] = None,
    rulers: Optional[Dict[str, str]] = None,
    wars: Optional[List[str]] = None,
    allies: Optional[List[str]] = None,
    foreign_wars: Optional[List[dict]] = None,
    rt: Optional[dict] = None,
) -> None:
    turn = (state.get("turn") or {}).get("turn", "?")
    seated = state.get("seatedSide") or "?"
    log_seq = state.get("logSeq", 0)
    gp = state.get("globalProperties") or {}
    hands = state.get("hands") or {}
    decks = state.get("decks") or []
    maps = state.get("maps") or {}
    live_map = maps.get("Map") or {}
    pc_map = maps.get("Power Cards") or {}

    if rulers is None:
        rulers = extract_rulers(pc_map)
    if wars is None or allies is None:
        wars, allies = extract_diplomacy(live_map)

    print(f"=== HIS Turn {turn} | Human: {seated} | LogSeq: #{log_seq} ===")
    vp_pairs = [(p, gp.get(POWERS[p]["vpProp"])) for p in MAJOR_POWERS]
    vp_sorted = sorted(vp_pairs, key=lambda kv: -(int(kv[1]) if str(kv[1]).lstrip("-").isdigit() else -999))
    print("VPs:       " + " | ".join(f"{p} {v}" for p, v in vp_sorted))

    hand_parts = [f"{p} {(hands.get(p) or {}).get('count', '?')}" for p in MAJOR_POWERS]
    print("Hands:     " + " | ".join(hand_parts))

    if decoded is None:
        try:
            map_json = load_map_json()
            decoded, _ = decode_spaces(live_map, map_json)
        except Exception:
            decoded = {}

    jesuits: List[str] = []
    if decoded:
        key_counts: Counter = Counter()
        elec_prot_pol = 0
        elec_prot_rel = 0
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
    bonus_zone_owners = {
        "Ottoman Bonus VP": "Ottoman",
        "Hapsburg Bonus VP": "Hapsburgs",
        "English Bonus VP": "England",
        "French Bonus VP": "France",
        "Papacy Bonus VP": "Papacy",
        "Protestant Bonus VP": "Protestant",
    }
    for p in pc_map.get("pieces") or []:
        bn = str(p.get("basicName") or "")
        nm = str(p.get("name") or "")
        props = p.get("properties") or {}
        loc = str(p.get("location") or p.get("zone") or "")
        zn = str(p.get("zone") or "")
        cap_prop = str(props.get("Captured") or "").strip().lower()
        if cap_prop == "true":
            captives.append(f"{bn or nm} (@ {loc})")
        elif bn in LEADER_OWNERS and cap_prop != "false":
            box_owner = bonus_zone_owners.get(zn)
            if box_owner and box_owner != LEADER_OWNERS.get(bn):
                captives.append(f"{bn or nm} (@ {loc})")
        elif "-1 Card" in bn or "-1 Card" in nm or "Fugger" in bn:
            minus_cards.append(f"{bn or nm} (@ {loc})")

    if foreign_wars is None:
        foreign_wars = extract_foreign_wars(live_map, pc_map)

    special_markers: List[str] = []
    for p in live_map.get("pieces") or []:
        if p.get("deck"):
            continue
        bn = str(p.get("basicName") or "")
        nm = str(p.get("name") or "")
        zn = str(p.get("zone") or "")
        loc = str(p.get("location") or zn)
        low = f"{bn} {nm}".lower()
        if "printing press" in low or "augsburg confession" in low:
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
    if foreign_wars:
        fw_strs = []
        for fw in foreign_wars:
            ldrs = f"+{','.join(l['name'] for l in fw['leaders'])}" if fw.get("leaders") else ""
            reb = " [REBUILD]" if fw.get("mandatoryRebuild") else ""
            fw_strs.append(
                f"{fw['title']}({fw['targetPower']} {fw['friendlyTotal']}/{fw['requiredFriendly']}{ldrs} vs {fw['enemyTotal']} {fw['enemyLabel']}){reb}"
            )
        flags.append("ForeignWars=" + "; ".join(fw_strs))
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

    if rt is None and ctx.session_path and ctx.session:
        try:
            rt = load_runtime(ctx.session_path, ctx.session)
        except Exception:
            rt = None
    if rt is not None:
        for line in format_runtime_status_lines(rt, compact=True):
            print(line)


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
) -> tuple[int, int, List[dict], dict]:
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
_AUDIT_DEFENSE_HEADER_RE = re.compile(
    r"^\*\s*\[([^\]]+)\]\s+(?:Reformation|Counter-Refo|.*Debate|.*Battle|Naval|Piracy)\b.*—\s*\w+",
    re.IGNORECASE,
)
_AUDIT_OVERRIDE_RE = re.compile(r"\[OVERRIDE\s+([^\]]+)\]", re.IGNORECASE)


def _classify_log_entry(text: str) -> tuple:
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
    if _AUDIT_OVERRIDE_RE.search(text):
        tags.append("override")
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
    overrides: List[dict] = []
    current_group: Optional[dict] = None
    in_defense_roll = False

    for e in entries:
        seq = int(e.get("seq", 0))
        text = str(e.get("text") or "")
        explicit_actor, tags, suspicious = _classify_log_entry(text)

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
        if "override" in tags:
            overrides.append({"seq": seq, "actor": eff_actor, "text": text})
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
        "overrides": overrides,
        "flagged": flagged,
        "vpAudit": audit,
        "vpStatus": "DRIFT" if drifts else "OK",
        "entries": entries,
    }


def _print_log_audit(report: dict) -> None:
    entries = report["entries"]
    span = f"#{entries[0].get('seq')}..#{entries[-1].get('seq')}" if entries else f"after #{report['since']}"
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
                ("override", "OVR"),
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

    overrides = report.get("overrides") or []
    if overrides:
        print(f"\n--- Overrides ({len(overrides)}) ---")
        for ov in overrides:
            print(f"  * [OVERRIDE] #{ov['seq']} ({ov['actor']}): {ov['text']}")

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


# ==================== Subcommand Handlers ====================

def cmd_status(args: argparse.Namespace, ctx: CliContext) -> int:
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
    if ctx.as_json:
        print(json.dumps(state, indent=2))
        return 0
    _print_status_from_state(state, ctx)
    return 0


def cmd_log(args: argparse.Namespace, ctx: CliContext) -> int:
    since, latest_seq, entries, data = _fetch_log_delta(
        ctx.base_url,
        ctx.viewer,
        ctx.session_path,
        since=args.since,
        last=args.last,
        read_all=bool(args.all),
        limit=args.limit,
        advance=not args.no_advance,
        cursor_file=args.cursor_file,
    )
    if getattr(args, "audit", False):
        map_json = load_map_json()
        state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards,Religion"})
        report = _build_log_audit(entries, state, map_json, since=since, latest_seq=latest_seq, viewer=ctx.viewer)
        if ctx.as_json:
            print(json.dumps(report, indent=2))
            return 0
        _print_log_audit(report)
        return 0
    if ctx.as_json:
        print(json.dumps(data, indent=2))
        return 0
    if not entries:
        print(f"(no new log entries for {ctx.viewer} after #{since}; latestSeq=#{latest_seq})")
    else:
        for e in entries:
            print(f"#{e.get('seq')}: {e.get('text', '')}")
    return 0


def cmd_hand(args: argparse.Namespace, ctx: CliContext) -> int:
    side = normalize_role(args.side) if args.side else (ctx.viewer if ctx.viewer in MAJOR_POWERS else None)
    if not side or side not in MAJOR_POWERS:
        print("ERROR: Specify --side <MajorPower> (or run inside a power pane / pass --viewer <Power>).", file=sys.stderr)
        return 2
    data = http_get_json(ctx.base_url, "/api/hand", {"side": side, "viewer": ctx.viewer})
    if ctx.as_json:
        print(json.dumps(data, indent=2))
        return 0
    show_ids = is_gm_caller(ctx) or bool(getattr(args, "ids", False))
    brief = bool(args.brief) and not bool(getattr(args, "full_hand", False))
    print_hand_cards(side, data.get("pieces") or [], brief=brief, show_ids=show_ids)
    return 0


def _print_win_clock_lines(win_clock: dict) -> None:
    clocks = win_clock.get("clocks") or []
    threats = win_clock.get("keyThreats") or []
    targets = win_clock.get("targetsInReach") or []
    if clocks:
        print("Win-Clock: " + " | ".join(clocks))
    if threats:
        print("Threats:   " + " | ".join(t["text"] for t in threats))
    if targets:
        print("In Reach:  " + " | ".join(t["text"] for t in targets))


def _print_card_intel_lines(intel: dict) -> None:
    print(
        f"\n=== Card & Deck Intel (Turn {intel['turn']} — Rule 6.2: ALL non-removed discards reshuffle each turn) ==="
    )
    print(
        f"  Live Pool:  {intel['drawDeckCount']} in Cards deck | {intel['rivalMainCards']} main-deck card(s) in rivals' hands "
        f"| P(unseen live card held by rival) ≈ {intel['probRivalHeldPct']}%"
    )
    spent = intel.get("spentNotable") or []
    if spent:
        print(f"  Spent T{intel['turn']} (Discard={intel['discardCount']}): {', '.join(spent)}")
    else:
        print(f"  Discard:    {intel['discardCount']} card(s) | Removed forever: {intel['removedCount']} card(s)")
    if spent and intel.get("removedCount"):
        print(f"  Removed:    {intel['removedCount']} card(s) permanently out of play")
    unseen_r = intel.get("unseenResponses") or []
    unseen_c = intel.get("unseenCombats") or []
    unseen_m = intel.get("unseenMandatories") or []
    if unseen_r:
        print(f"  Unseen Responses ({len(unseen_r)}): {', '.join(unseen_r)}")
    if unseen_c:
        print(f"  Unseen Combats ({len(unseen_c)}):   {', '.join(unseen_c)}")
    if unseen_m:
        print(f"  Unseen Mandatories ({len(unseen_m)}): {', '.join(unseen_m)}")


def cmd_sitrep(args: argparse.Namespace, ctx: CliContext) -> int:
    """
    One-call impulse startup digest:
      1. Compact status (VP, hands, keys, rulers, tracks, flags, decks, wars/allies, session)
      2. Actionable Alerts + Live Win-Clock & Tactical Strike Radar
      3. Recent VASSAL log delta since this viewer's last check (advances per-viewer cursor)
      4. Own private hand + Fog-of-war-safe Public Card & Deck Probability Intel
      5. Own & rival forces + per-power board screenshot (`saves/board-<power>.png`)
      - `--delta`: fast baton-arrival diff against the last saved sitrep snapshot (no full dump/PNG)
    """
    compact = bool(getattr(args, "compact", False))
    delta_mode = bool(getattr(args, "delta", False))
    no_screenshot = bool(getattr(args, "no_screenshot", False))
    turn_start = bool(getattr(args, "turn_start", False))
    target_power = normalize_role(args.power) if args.power else (ctx.viewer if ctx.viewer in MAJOR_POWERS else None)
    snap_role = target_power or ctx.viewer or "gm"
    need_rel = (target_power in ("Papacy", "Protestant")) or turn_start
    maps_arg = "Map,Power Cards" + (",Religion" if need_rel else "") + ("" if (compact or delta_mode) else ",Land/Naval Units")
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": maps_arg})

    eff_log_limit = min(args.log_limit, 12) if compact else args.log_limit
    fetch_limit = max(eff_log_limit + 50, 500)
    should_advance = (not args.no_advance) and (not compact)
    since, latest_seq, entries, _log_raw = _fetch_log_delta(
        ctx.base_url,
        ctx.viewer,
        ctx.session_path,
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
    if ctx.session_path and ctx.session:
        try:
            rt = load_runtime(ctx.session_path, ctx.session)
        except Exception:
            rt = None

    # Compute map decode, diplomacy, forces, alerts, win-clock, and card intel ONCE before branching
    map_json = load_map_json()
    maps = state.get("maps") or {}
    live_map = maps.get("Map") or {}
    pc_map = maps.get("Power Cards") or {}
    rel_map = maps.get("Religion") or {}
    pool_map = maps.get("Land/Naval Units") or {}

    decoded, sea_pieces = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    rulers = extract_rulers(pc_map)
    foreign_wars = extract_foreign_wars(live_map, pc_map)

    forces: Optional[dict] = None
    alerts: List[str] = []
    hand_pieces: List[dict] = []
    hand_accessible = False
    if target_power and target_power in MAJOR_POWERS:
        hdata = (state.get("hands") or {}).get(target_power) or {}
        hand_accessible = bool(hdata.get("accessible") and "pieces" in hdata)
        hand_pieces = hdata.get("pieces") or []
        forces = compute_power_forces(decoded, sea_pieces, target_power, diplo, pool_map.get("pieces") or [])
        alerts = compute_sitrep_alerts(
            target_power, hand_pieces, forces, rulers, runtime=rt, religion_map=rel_map, foreign_wars=foreign_wars
        )

    win_clock = compute_win_clock_and_threats(
        state, decoded, sea_pieces, diplo, map_json, target_power=target_power
    )
    card_intel = compute_public_card_intel(
        state,
        target_power=target_power,
        own_hand_pieces=hand_pieces if hand_accessible else None,
    )
    curr_snap = build_sitrep_snapshot(
        state,
        decoded,
        sea_pieces,
        diplo,
        foreign_wars,
        latest_seq=latest_seq,
        target_power=target_power,
        own_hand_pieces=hand_pieces if hand_accessible else None,
    )

    # Fast `--delta` path (typically invoked on baton arrival after `[ON-DECK]` prep)
    if delta_mode:
        prev_snap = load_sitrep_snapshot(snap_role, ctx.session_path)
        if prev_snap is not None and prev_snap.get("turn") == curr_snap.get("turn"):
            diff = diff_sitrep_snapshots(prev_snap, curr_snap)
            if should_advance:
                save_sitrep_snapshot(snap_role, ctx.session_path, curr_snap)
            if ctx.as_json:
                print(json.dumps({
                    "delta": diff,
                    "winClock": win_clock,
                    "alerts": alerts,
                    "logSince": since,
                    "latestSeq": latest_seq,
                    "logEntries": shown_entries,
                }, indent=2))
                return 0
            print(
                f"=== HIS Delta Sitrep (Turn {curr_snap['turn']} | "
                f"#{diff.get('fromSeq', '?')} -> #{latest_seq} | {target_power or ctx.viewer}) ==="
            )
            if alerts:
                print("Alerts:    " + " | ".join(alerts))
            _print_win_clock_lines(win_clock)
            print("\n=== Changes Since Your Last Sitrep ===")
            if not diff["hasChanges"]:
                print("  (no board changes since your last sitrep — prepared plan still valid!)")
            else:
                if diff["vpChanges"]:
                    print("  VPs:       " + " | ".join(diff["vpChanges"]))
                if diff["keyChanges"]:
                    print("  Keys:      " + " | ".join(diff["keyChanges"]))
                if diff["protSpacesDelta"]:
                    print(f"  Religion:  ProtSpaces {diff['protSpacesNow']} ({diff['protSpacesDelta']:+d})")
                if diff["handChanges"]:
                    print("  Hands:     " + " | ".join(diff["handChanges"]))
                if diff["diploChanges"]:
                    print("  Diplomacy: " + ", ".join(diff["diploChanges"]))
                if diff["foreignWarChanges"]:
                    print("  ForeignW:  " + " | ".join(diff["foreignWarChanges"]))
                if diff["ownHandAdded"] or diff["ownHandRemoved"]:
                    h_bits = [f"+{x}" for x in diff["ownHandAdded"]] + [f"-{x}" for x in diff["ownHandRemoved"]]
                    print("  Own Hand:  " + ", ".join(h_bits))
                for ln in diff["changedSpaces"]:
                    print(f"  Map:       {ln}")
                for ln in diff["changedSeas"]:
                    print(f"  Sea:       {ln}")
            print(f"\n=== Recent Log (#{since + 1}..#{latest_seq}, {len(shown_entries)} line(s)) ===")
            if not shown_entries:
                print("  (no new entries since last check)")
            else:
                for e in shown_entries:
                    print(f"  #{e.get('seq')}: {e.get('text', '')}")
            return 0
        # No matching prior snapshot -> fall back cleanly to full sitrep (fetch pool if needed)
        if not pool_map:
            try:
                pool_map = http_get_json(ctx.base_url, "/api/map", {"name": "Land/Naval Units", "viewer": ctx.viewer})
                if target_power and target_power in MAJOR_POWERS:
                    forces = compute_power_forces(decoded, sea_pieces, target_power, diplo, pool_map.get("pieces") or [])
            except Exception:
                pass

    all_forces = compute_all_forces(decoded, sea_pieces, diplo) if not compact else None

    turn_start_bundle: Optional[dict] = None
    if turn_start:
        audit = compute_vp_audit(state, map_json)
        active_debaters = extract_active_debaters(maps, include_offboard=False, include_excomm_luther=True)
        nw = compute_new_world_plan(state)
        turn_start_bundle = {
            "turn": audit["turn"],
            "vpAudit": audit,
            "debaters": active_debaters,
            "discards": card_intel["discardTitles"],
            "removed": card_intel["removedTitles"],
            "newWorld": nw,
        }

    if should_advance and not compact:
        save_sitrep_snapshot(snap_role, ctx.session_path, curr_snap)

    recent_impulses = (
        get_recent_baton_history(rt, for_power=target_power, limit=DEFAULT_BATON_RECAP_LIMIT)
        if rt is not None
        else []
    )

    if ctx.as_json:
        out: Dict[str, Any] = {
            "state": state,
            "logSince": since,
            "latestSeq": latest_seq,
            "logTotalNew": total_new,
            "logOmitted": omitted_local,
            "logEntries": shown_entries,
            "recentImpulses": recent_impulses,
            "foreignWars": foreign_wars,
            "winClock": win_clock,
            "cardIntel": card_intel,
        }
        if all_forces is not None:
            out["allForces"] = all_forces
        if target_power and target_power in MAJOR_POWERS:
            out["forces"] = forces
            out["alerts"] = alerts
        if turn_start_bundle is not None:
            out["turnStart"] = turn_start_bundle
        print(json.dumps(out, indent=2))
        return 0

    _print_status_from_state(
        state,
        ctx,
        decoded=decoded,
        rulers=rulers,
        wars=diplo.wars,
        allies=diplo.allies,
        foreign_wars=foreign_wars,
        rt=rt,
    )

    if alerts:
        print("Alerts:    " + " | ".join(alerts))
    _print_win_clock_lines(win_clock)

    if not compact and recent_impulses:
        cur_phase = rt.get("phase") if isinstance(rt, dict) else None
        print(f"\n=== Recent Impulses ({len(recent_impulses)}) ===")
        print(format_baton_recap(recent_impulses, current_phase=cur_phase, inline=False))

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
        if hand_accessible:
            print()
            show_ids = is_gm_caller(ctx) or bool(getattr(args, "ids", False))
            brief_hand = bool(args.brief_hand or compact)
            full_hand = bool(getattr(args, "full_hand", False))
            seen_ids: Optional[Set[str]] = None
            if turn_start:
                clear_seen_card_ids(target_power, ctx.session_path)
            elif not brief_hand and not full_hand and not is_gm_caller(ctx):
                seen_ids = load_seen_card_ids(target_power, ctx.session_path)
            print_hand_cards(
                target_power,
                hand_pieces,
                brief=brief_hand,
                show_ids=show_ids,
                seen_ids=seen_ids,
            )
            if should_advance and not brief_hand and not is_gm_caller(ctx):
                cur_ids = [str(p.get("id")) for p in hand_pieces if p.get("id")]
                prev_seen = seen_ids if seen_ids is not None else set()
                save_seen_card_ids(target_power, ctx.session_path, prev_seen.union(cur_ids))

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
            own_fws = [fw for fw in foreign_wars if fw.get("targetPower") == target_power]
            for fw in own_fws:
                f_bits = ", ".join(f"{v} {k}" for k, v in sorted((fw.get("friendlyCounts") or {}).items())) or "0 units"
                ldr_s = f" + {', '.join(format_leader_badge(l['name']) for l in fw['leaders'])}" if fw.get("leaders") else ""
                reb_s = f" [MANDATORY REBUILD -{fw['deficit']}]" if fw.get("mandatoryRebuild") else ""
                print(
                    f"  Foreign: {fw['title']} ({fw['friendlyTotal']}/{fw['requiredFriendly']}: {f_bits}{ldr_s}; "
                    f"{fw['friendlyDice']}d6 vs {fw['enemyTotal']} {fw['enemyLabel']}){reb_s}"
                )
            pool_s = forces.get("pool") or {}
            if pool_s:
                denoms = ", ".join(f"{v}x{k}" for k, v in pool_s.get("landCounters", {}).items()) or "none"
                print(f"  Pool:   {pool_s.get('landStrength', 0)} land ({denoms}) | {pool_s.get('squadrons', 0)} ship(s)")

    if all_forces is not None:
        other_lines = format_all_forces_lines(all_forces, exclude_power=target_power)
        if other_lines:
            hdr = "=== Other Forces on Map ===" if target_power else "=== All Forces on Map ==="
            print(f"\n{hdr}")
            for ln in other_lines:
                print(ln)

    if not compact:
        _print_card_intel_lines(card_intel)

    if turn_start_bundle is not None:
        audit = turn_start_bundle["vpAudit"]
        ranked = sorted(MAJOR_POWERS, key=lambda p: (-audit["breakdown"][p]["computed"], p))
        vp_bits = [
            f"{p}:{audit['breakdown'][p]['computed']}" + (f"(drift{audit['breakdown'][p]['diff']:+d})" if audit["breakdown"][p]["diff"] else "")
            for p in ranked
        ]
        print(f"\n=== Turn-Start Bundle (Turn {audit['turn']}) ===")
        print("  VP Audit:    " + " | ".join(vp_bits))
        by_rel: Dict[str, List[str]] = defaultdict(list)
        for d in turn_start_bundle["debaters"]:
            tag = "*" if d.get("committed") else ""
            by_rel[str(d.get("religion") or "Other")].append(f"{d['name']}({d['val']}){tag}")
        if by_rel:
            deb_s = " | ".join(f"{rel}: {', '.join(items)}" for rel, items in by_rel.items())
            print(f"  Debaters:    {deb_s}")
        disc_names = turn_start_bundle["discards"]
        rem_names = turn_start_bundle["removed"]
        print(f"  Discards({len(disc_names)}): {', '.join(disc_names) or '(none)'}")
        print(f"  Removed({len(rem_names)}):  {', '.join(rem_names) or '(none)'}")
        nw = turn_start_bundle["newWorld"]
        exp_s = ", ".join(f"{e['power']}:{e['name']}" for e in nw["explorations"]) or "none"
        conq_s = ", ".join(f"{c['power']}:{c['name']}" for c in nw["conquests"]) or "none"
        clm_d = ", ".join(f"{k}={v}" for k, v in nw["claimedDiscoveries"].items()) or "none"
        clm_c = ", ".join(f"{k}={v}" for k, v in nw["claimedConquests"].items()) or "none"
        print(f"  New World:   underway exp=[{exp_s}] conq=[{conq_s}] | claimed disc=[{clm_d}] conq=[{clm_c}]")

    if not compact and not no_screenshot:
        try:
            saves_dir = os.path.join(repo_root(), "saves")
            os.makedirs(saves_dir, exist_ok=True)
            shot_name = f"board-{target_power.lower()}.png" if (target_power and target_power in MAJOR_POWERS) else "board-latest.png"
            shot_path = os.path.join(saves_dir, shot_name)
            shot = http_get_json(
                ctx.base_url,
                "/api/screenshot",
                {"map": "Map", "viewer": ctx.viewer, "maxSize": 1600, "saveTo": shot_path},
            )
            if shot.get("path"):
                print(
                    f"\n=== Board Screenshot (MANDATORY — inspect this image before choosing actions!) ===\n"
                    f"  {shot.get('path')} ({shot.get('width')}x{shot.get('height')})"
                )
        except Exception:
            pass

    return 0


def cmd_forces(args: argparse.Namespace, ctx: CliContext) -> int:
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
    maps = state.get("maps") or {}
    live_map = maps.get("Map") or {}
    pc_map = maps.get("Power Cards") or {}
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    all_forces = compute_all_forces(decoded, sea_pieces, diplo)
    foreign_wars = extract_foreign_wars(live_map, pc_map)

    raw_power = args.power or getattr(args, "power_pos", None)
    filter_power = normalize_power(raw_power) if raw_power else None
    if raw_power and not filter_power:
        print(f"ERROR: Unknown power '{raw_power}'.", file=sys.stderr)
        return 2

    if filter_power:
        filtered = {
            filter_power: all_forces.get(filter_power)
            or {"power": filter_power, "armies": [], "navalPorts": [], "navalSeas": [], "sieges": []}
        }
        shown_fws = [fw for fw in foreign_wars if fw.get("targetPower") == filter_power]
    else:
        filtered = all_forces
        shown_fws = foreign_wars

    for fw in shown_fws:
        tp = fw.get("targetPower")
        if tp in filtered:
            filtered[tp].setdefault("foreignWars", []).append(fw)

    if ctx.as_json:
        print(json.dumps(filtered, indent=2))
        return 0

    lines = format_all_forces_lines(filtered)
    title = f"=== {filter_power} Forces ===" if filter_power else "=== All Forces on Map ==="
    print(title)
    if not lines and not shown_fws:
        print("  (no units on map)")
    else:
        for ln in lines:
            print(ln)
    if shown_fws:
        print("\n=== Active Foreign Wars ===")
        for fw in shown_fws:
            f_bits = ", ".join(f"{v} {k}" for k, v in sorted((fw.get("friendlyCounts") or {}).items())) or "0 units"
            ldr_s = f" + {', '.join(format_leader_badge(l['name']) for l in fw['leaders'])}" if fw.get("leaders") else ""
            reb_s = f" [MANDATORY REBUILD -{fw['deficit']}]" if fw.get("mandatoryRebuild") else ""
            print(
                f"  {fw['title']} [{fw['targetPower']} @ {fw['map']}]: "
                f"{fw['friendlyTotal']}/{fw['requiredFriendly']} ({f_bits}{ldr_s}; {fw['friendlyDice']}d6) "
                f"vs {fw['enemyTotal']} {fw['enemyLabel']} ({fw['enemyDice']}d6){reb_s}"
            )
    return 0


def format_space_block(
    sp: dict,
    commands_by_id: Optional[Dict[str, List[str]]] = None,
    *,
    show_ids: bool = True,
) -> str:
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

    if show_ids or commands_by_id:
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
        if show_ids:
            lines.append("  Leaders:  " + ", ".join(f"{format_leader_badge(x['name'])} ({x['id']})" for x in sp["leaders"]))
        else:
            lines.append("  Leaders:  " + ", ".join(format_leader_badge(x["name"]) for x in sp["leaders"]))
    if sp["reformers"]:
        if show_ids:
            lines.append("  Reformer: " + ", ".join(f"{x['name']} ({x['id']})" for x in sp["reformers"]))
        else:
            lines.append("  Reformer: " + ", ".join(x["name"] for x in sp["reformers"]))
    if sp["landUnits"]:
        by_owner: Dict[str, int] = Counter()
        for u in sp["landUnits"]:
            by_owner[u["owner"]] += u["count"]
        totals = ", ".join(f"{k}:{v}" for k, v in sorted(by_owner.items()))
        parts = []
        for u in sp["landUnits"]:
            s = f"{u['label']} ({u['id']})" if show_ids else u["label"]
            if commands_by_id and u["id"] in commands_by_id:
                s += f" cmds={commands_by_id[u['id']]}"
            parts.append(s)
        lines.append(f"  Land [{totals}]: " + ", ".join(parts))
    if sp["navalUnits"]:
        parts = []
        for u in sp["navalUnits"]:
            s = f"{u['label']} ({u['id']})" if show_ids else u["label"]
            if commands_by_id and u["id"] in commands_by_id:
                s += f" cmds={commands_by_id[u['id']]}"
            parts.append(s)
        lines.append("  Naval:    " + ", ".join(parts))
    if sp["markers"]:
        detail = ", ".join(f"{m['label']} ({m['id']})" if show_ids else m["label"] for m in sp["markers"])
        lines.append(f"  Other:    {detail}")
    return "\n".join(lines)


def cmd_space(args: argparse.Namespace, ctx: CliContext) -> int:
    map_json = load_map_json()
    live_map = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer})
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    space_idx, sea_idx = get_space_lookup()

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
            ctx.base_url,
            "/api/map",
            {"name": "Map", "viewer": ctx.viewer, "locations": ",".join(vassal_regions), "includeCommands": "true"},
        )
        for p in cmd_map.get("pieces") or []:
            commands_by_id[p["id"]] = [c.get("name", "") for c in (p.get("commands") or [])]

    if ctx.as_json:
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

    show_ids = is_gm_caller(ctx) or bool(getattr(args, "ids", False)) or bool(args.commands)
    for i, name in enumerate(selected_spaces):
        if i > 0:
            print()
        print(format_space_block(decoded[name], commands_by_id if args.commands else None, show_ids=show_ids))

    for sea in selected_seas:
        sz = map_json["seaZones"][sea]
        ps = sea_pieces.get(sea, [])
        print(f"\nSea Zone: {sea}")
        print(f"  Adjacent seas: {', '.join(sz.get('adjacent') or [])}")
        print(f"  Ports:         {', '.join(sz.get('ports') or [])}")
        if ps:
            if show_ids:
                print("  Pieces:        " + ", ".join(f"{piece_display_name(p)} ({p['id']})" for p in ps))
            else:
                print("  Pieces:        " + ", ".join(piece_display_name(p) for p in ps))
        else:
            print("  Pieces:        (empty)")
    return 0


def cmd_refo(args: argparse.Namespace, ctx: CliContext) -> int:
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
    live_map = state["maps"]["Map"]
    decoded, _ = decode_spaces(live_map, map_json)
    space_idx, _ = get_space_lookup()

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
    augsburg_confession = any(
        "augsburg confession" in f"{p.get('basicName') or ''} {p.get('name') or ''}".lower()
        for p in (live_map.get("pieces") or [])
        if not p.get("deck")
    )
    is_counter = bool(args.counter)
    attempt_name = "Counter Reformation (Rule 18.4)" if is_counter else "Reformation (Rule 18.3)"

    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    imp_pre = get_impulse_ledger(rt_pre, "Papacy" if is_counter else "Protestant") if rt_pre else {}
    has_active_bundle_pre = int(imp_pre.get("refoAttemptsRemaining") or 0) > 0
    preview_bonus = (
        int(imp_pre.get("refoBonusDice") or 0)
        if (not is_counter and has_active_bundle_pre)
        else 0
    )
    preview_die_mod = (
        int(imp_pre.get("refoDieMod") or 0)
        if (not is_counter and has_active_bundle_pre)
        else 0
    )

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
                sp_name,
                decoded,
                map_json,
                is_counter,
                english_ruler,
                papal_ruler,
                scot_eng_ally,
                printing_press,
                tzone,
                augsburg_confession=augsburg_confession,
                att_die_mod=preview_die_mod,
            )
            if not info["eligible"]:
                continue
            att = info["catholicDice"] if is_counter else (info["protestantTotalDice"] + preview_bonus)
            dfn = info["protestantTotalDice"] if is_counter else info["catholicDice"]
            eff_mod = int(info.get("attDieMod") or 0)
            prob = exact_refo_win_prob(att, dfn, info["attackerWinsTies"], att_die_mod=eff_mod)
            info["attDice"] = att
            info["defDice"] = dfn
            info["eventBonusDice"] = preview_bonus
            info["eventDieMod"] = eff_mod
            info["winProb"] = round(prob * 100.0, 1)
            rows.append(info)

        rows.sort(key=lambda r: (-r["winProb"], -(r["attDice"] - r["defDice"]), r["space"]))
        if ctx.as_json:
            print(json.dumps(rows, indent=2))
            return 0
        eb_parts: List[str] = []
        if preview_bonus:
            eb_parts.append(f"Event=+{preview_bonus}d6")
        if preview_die_mod and not is_counter:
            eb_parts.append(f"Bible/Institutes={preview_die_mod:+d} DRM")
        if augsburg_confession and is_counter:
            eb_parts.append("AugsburgConfession=-1 DRM")
        eb_s = (" | " + " | ".join(eb_parts)) if eb_parts else ""
        print(f"=== {attempt_name} Scan | Zone={scan_zone} | Papal={papal_ruler} | Eng={english_ruler}{eb_s} ({len(rows)} eligible) ===")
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
            mod_s = f" {r['attDieMod']:+d}/die" if r.get("attDieMod") else ""
            print(
                f"  {r['space']:<15} {r['language'] or '-':<8} {att_lbl} {r['attDice']}d6{mod_s} vs {def_lbl} {r['defDice']}d6 "
                f"({r['winProb']:5.1f}%, {tie_s}){tag_s}"
            )
        return 0

    sp_name, _ = resolve_space_name(args.space, space_idx)
    if not sp_name:
        print(f"ERROR: Unknown space '{args.space}'.", file=sys.stderr)
        return 2

    preview_tzone = args.target_zone or (imp_pre.get("refoTargetZone") if has_active_bundle_pre else None)
    info = analyze_refo_space(
        sp_name,
        decoded,
        map_json,
        is_counter,
        english_ruler,
        papal_ruler,
        scot_eng_ally,
        printing_press,
        preview_tzone,
        augsburg_confession=augsburg_confession,
        att_die_mod=preview_die_mod,
    )

    want_roll = bool(getattr(args, "roll", False) or getattr(args, "apply", False))
    do_apply = want_roll and not bool(getattr(args, "no_apply", False))
    deb_bonus = getattr(args, "debater_bonus", None)
    extra_dice = int(getattr(args, "extra_dice", 0) or 0)
    force, is_free, override_reason = resolve_override(args, ctx)

    if not want_roll:
        prot_total = info["protestantTotalDice"] + preview_bonus
        prot_base = info["protestantBaseDice"]
        prot_bonus = info["protestantBonusDice"] + preview_bonus
        if ctx.as_json:
            out_info = dict(info)
            out_info["eventBonusDice"] = preview_bonus
            out_info["eventDieMod"] = int(info.get("attDieMod") or 0)
            out_info["protestantBonusDice"] = prot_bonus
            out_info["protestantTotalDice"] = prot_total
            print(json.dumps(out_info, indent=2))
            return 0

        print(f"=== {attempt_name}: {sp_name} [{info['controller']} | {info['religion']} | lang={info['language'] or 'None'}] ===")
        if info["eligibilityError"]:
            print(f"Eligibility: INELIGIBLE — {info['eligibilityError']}")
        elif info["eligibilityReasons"]:
            print(f"Eligibility: ELIGIBLE ({'; '.join(info['eligibilityReasons'][:4])})")
        else:
            print("Eligibility: INELIGIBLE (not adjacent to opposing religion / reformer / Jesuit / shared sea port)")

        print(f"Protestant:  {prot_total}d6" + (f" (base {prot_base} + bonus {prot_bonus})" if prot_bonus else ""))
        for s in info["protestantSources"]:
            print(f"  {s}")
        if preview_bonus:
            print(f"  +{preview_bonus} active Event bonus die")
        print(f"Papacy:      {info['catholicDice']}d6")
        for s in info["catholicSources"]:
            print(f"  {s}")
        print(f"Ties/Auto:   {info['tieRule']}")
        print(f"Context:     English ruler={english_ruler} | Papal ruler={papal_ruler} | PrintingPress={printing_press} | AugsburgConfession={augsburg_confession}")
        if info["ignoredAdjacent"]:
            print("Ignored adj: " + ", ".join(info["ignoredAdjacent"]))
        print("Tip:         Run with `--roll` (and optional `--debater-bonus <Name>`) to roll & flip automatically (use `--no-apply` to roll only).")
        return 0

    cp_arg = int(getattr(args, "cp", 0) or 0)
    if cp_arg < 0:
        print("ERROR: --cp must be non-negative.", file=sys.stderr)
        return 2

    explicit_actor = getattr(args, "actor", None)
    if is_counter:
        enforce_power_ownership(
            ctx, "Papacy", what="Counter-Reformation", allowed_powers=("Papacy",),
            force=force, explicit_actor=explicit_actor,
        )
        att_side = "Papacy"
        def_side = "Protestant"
    else:
        raw_side = normalize_power(args.side) if getattr(args, "side", None) else None
        att_side = raw_side if raw_side in ("Protestant", "England") else ("England" if ctx.caller_role == "England" else "Protestant")
        if not is_gm_caller(ctx):
            enforce_power_ownership(
                ctx,
                att_side,
                what="Reformation",
                allowed_powers=("Protestant", "England"),
                force=force,
                explicit_actor=explicit_actor,
            )
        def_side = "Papacy"

    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    imp_pre = get_impulse_ledger(rt_pre, att_side) if rt_pre else {}

    def _bundle_matches_side(imp_obj: dict) -> bool:
        if int(imp_obj.get("refoAttemptsRemaining") or 0) <= 0:
            return False
        b_side = imp_obj.get("refoBundleSide")
        if b_side:
            return b_side == att_side
        if imp_obj.get("power") == att_side:
            return True
        return (is_counter and att_side == "Papacy") or (not is_counter and att_side == "Protestant")

    bundle_matches = _bundle_matches_side(imp_pre)
    rem_attempts = int(imp_pre.get("refoAttemptsRemaining") or 0) if bundle_matches else 0
    is_cross_power_bundle = bool(rem_attempts > 0 and imp_pre.get("power") and imp_pre.get("power") != att_side)
    imp_bonus_dice = int(imp_pre.get("refoBonusDice") or 0) if (not is_counter and rem_attempts > 0) else 0
    imp_die_mod = int(imp_pre.get("refoDieMod") or 0) if (not is_counter and rem_attempts > 0) else 0
    bundle_deb_name = str(imp_pre.get("refoDebater") or "").strip() if rem_attempts > 0 else ""

    if att_side == "England":
        eff_tzone = "English"
    elif args.target_zone:
        eff_tzone = args.target_zone
    elif rem_attempts > 0 and imp_pre.get("refoTargetZone"):
        eff_tzone = imp_pre.get("refoTargetZone")
    else:
        # Rule 18.1: Publish Treatise / Burn Books targets a single language zone; default to target space's zone.
        eff_tzone = decoded[sp_name].get("language") or None

    pre_blockers: List[str] = []
    ph_blk = check_phase_and_turn_block(
        ctx,
        rt_pre,
        allowed_phases=("action",),
        require_active=(not is_cross_power_bundle),
        what=("Counter-Reformation" if is_counter else "Reformation"),
        force=force,
    )
    if ph_blk:
        pre_blockers.append(ph_blk)

    if att_side == "England" and not is_gm_caller(ctx) and not force:
        cranmer_on_map = any(
            norm_key(r.get("name")) == "cranmer"
            for sp_o in decoded.values()
            for r in (sp_o.get("reformers") or [])
        )
        if not cranmer_on_map:
            pre_blockers.append("Rule 18.1: England may only Publish Treatise when Cranmer is on the Map (pass --override to force).")

    if rt_pre is not None and not force:
        if imp_pre.get("power") == att_side and sp_name in (imp_pre.get("refoSpaces") or []):
            emit_rule_warnings([f"Rule 18.3 check: {sp_name} was already targeted by a Reformation/CR attempt this impulse."])

    deb_dice = 0
    deb_extra_attempts = 0
    deb_unrest_on_fail = False
    deb_st_peters_cp = False
    deb_match: Optional[dict] = None
    deb_notes: List[str] = []
    active_bundle_deb: Optional[str] = bundle_deb_name or None

    if deb_bonus:
        if bundle_deb_name and norm_key(bundle_deb_name) != norm_key(deb_bonus) and not force:
            pre_blockers.append(
                f"Rule 18.2: Only one debater bonus may be used per religious action/event (already using {bundle_deb_name}; pass --override to force)."
            )
        elif att_side == "England" and not force and norm_key(deb_bonus) not in ("cranmer", "latimer", "wishart", "knox"):
            pre_blockers.append(
                f"Rule 18.2: England may only allocate Cranmer, Latimer, Wishart, or Knox for Publish Treatise (got '{deb_bonus}'; pass --override to force)."
            )
        else:
            rel_state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Religion"})
            debs = extract_active_debaters(
                rel_state.get("maps") or {},
                include_offboard=False,
                include_excomm_luther=False,
            )
            same_bundle_deb = bool(bundle_deb_name and norm_key(bundle_deb_name) == norm_key(deb_bonus))
            ev_deb = evaluate_refo_debater_bonus(
                deb_bonus, sp_name, is_counter, decoded, debs, allow_committed=same_bundle_deb
            )
            if not ev_deb["ok"]:
                if not force:
                    pre_blockers.append(str(ev_deb["error"]))
            else:
                if int(ev_deb["extraAttempts"]) > 0 and rem_attempts > 0 and not force:
                    pre_blockers.append(
                        f"Rule 18.2: {ev_deb['debater']['name']} (+1 attempt) must be committed when starting a Publish Treatise / Burn Books action (not mid-bundle or during Events/Translations)."
                    )
                else:
                    deb_dice = int(ev_deb["dice"])
                    deb_extra_attempts = int(ev_deb["extraAttempts"])
                    deb_unrest_on_fail = bool(ev_deb.get("unrestOnFail"))
                    deb_st_peters_cp = bool(ev_deb.get("stPetersCp"))
                    deb_match = ev_deb["debater"]
                    deb_notes = list(ev_deb["notes"])
                    active_bundle_deb = deb_match["name"]
                    if ev_deb.get("targetZone") and not args.target_zone:
                        eff_tzone = ev_deb["targetZone"]
    elif bundle_deb_name:
        rel_state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Religion"})
        debs = extract_active_debaters(
            rel_state.get("maps") or {},
            include_offboard=False,
            include_excomm_luther=False,
        )
        ev_deb = evaluate_refo_debater_bonus(
            bundle_deb_name, sp_name, is_counter, decoded, debs, allow_committed=True
        )
        if ev_deb["ok"] and int(ev_deb["dice"]) > 0:
            deb_dice = int(ev_deb["dice"])
            deb_notes = [f"Carried over {bundle_deb_name}: " + "; ".join(ev_deb["notes"])]

    info = analyze_refo_space(
        sp_name,
        decoded,
        map_json,
        is_counter,
        english_ruler,
        papal_ruler,
        scot_eng_ally,
        printing_press,
        eff_tzone,
        augsburg_confession=augsburg_confession,
        att_die_mod=imp_die_mod,
    )

    if not info["eligible"] and not force:
        err_msg = info["eligibilityError"] or "space is not eligible for Reformation/Counter-Reformation"
        pre_blockers.append(f"{sp_name} is INELIGIBLE — {err_msg}")

    # Determine bundle CP & remaining attempt count
    carlstadt_active = bool(deb_unrest_on_fail or (rem_attempts > 0 and imp_pre.get("carlstadtActive")))
    tetzel_active = bool(deb_st_peters_cp or (rem_attempts > 0 and imp_pre.get("tetzelActive")))

    started_bundle = False
    base_action_cp = 3 if att_side == "England" else 2
    if cp_arg > 0:
        base_eff_cp = cp_arg
    elif is_gm_caller(ctx) or rem_attempts > 0:
        base_eff_cp = 0
    else:
        base_eff_cp = base_action_cp

    if is_free:
        eff_cp = 0
    elif cp_arg > 0:
        eff_cp = cp_arg
        if rem_attempts == 0 and cp_arg == base_action_cp:
            started_bundle = True
    elif is_gm_caller(ctx):
        eff_cp = 0
    elif rem_attempts > 0:
        eff_cp = 0
    else:
        eff_cp = base_action_cp
        started_bundle = True

    cp_blk = check_cp_precondition(ctx, rt_pre, att_side, eff_cp, free=is_free, force=force)
    if cp_blk:
        pre_blockers.append(cp_blk)

    if pre_blockers:
        return print_blockers_and_fail(pre_blockers)

    att_dice = (info["catholicDice"] if is_counter else info["protestantTotalDice"]) + extra_dice + deb_dice + imp_bonus_dice
    def_dice = info["protestantTotalDice"] if is_counter else info["catholicDice"]
    eff_die_mod = int(info.get("attDieMod") or 0)

    committed_deb: Optional[str] = None
    if deb_match is not None and not deb_match.get("committed"):
        http_post_json(
            ctx.base_url,
            "/api/pieces/command",
            {"pieceId": deb_match["id"], "command": "Commit", "actor": att_side, "viewer": ctx.viewer},
        )
        committed_deb = deb_match["name"]

    lbl = f"{'Counter-Refo' if is_counter else 'Reformation'} at {sp_name}"
    d_att: List[int] = []
    d_def: List[int] = []
    if att_dice > 0:
        d_att = roll_vassal_dice(ctx.base_url, count=att_dice, actor=att_side, label=f"{lbl} — {att_side}")["dice"]
    if def_dice > 0:
        d_def = roll_vassal_dice(ctx.base_url, count=def_dice, actor=def_side, label=f"{lbl} — {def_side}")["dice"]

    hi_att_raw = max(d_att) if d_att else 0
    hi_att = (hi_att_raw + eff_die_mod) if d_att else 0
    hi_def = max(d_def) if d_def else 0
    att_wins = (def_dice == 0 and att_dice > 0) or (hi_att > hi_def) or (hi_att == hi_def and info["attackerWinsTies"] and att_dice > 0)

    cp_summary = ""
    attempts_left_after = 0

    def _rec_refo(rt: dict) -> tuple:
        nonlocal attempts_left_after
        w: Optional[str] = None
        ledger_owner = None if is_cross_power_bundle else att_side
        if eff_cp > 0:
            imp, w = record_impulse_cp(rt, att_side, eff_cp)
        else:
            imp = get_impulse_ledger(rt, ledger_owner)
            if is_cross_power_bundle and isinstance(imp, dict):
                # Preserve active power's impulse card/CP budget during cross-power event attempts
                pass
            else:
                if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != att_side):
                    imp = default_impulse_ledger(att_side)
                imp["power"] = att_side
        if not is_cross_power_bundle:
            if sp_name not in imp.setdefault("refoSpaces", []):
                imp["refoSpaces"].append(sp_name)
        cur_rem = int(imp.get("refoAttemptsRemaining") or 0)
        if cur_rem > 0:
            new_rem = max(0, cur_rem - 1) + deb_extra_attempts
        elif started_bundle:
            new_rem = max(0, (2 + deb_extra_attempts) - 1)
        else:
            new_rem = deb_extra_attempts
        imp["refoAttemptsRemaining"] = new_rem
        if deb_unrest_on_fail:
            imp["carlstadtActive"] = True
        if deb_st_peters_cp:
            imp["tetzelActive"] = True
        if active_bundle_deb:
            imp["refoDebater"] = active_bundle_deb
        if new_rem == 0:
            imp["refoBonusDice"] = 0
            imp["refoDieMod"] = 0
            imp["refoTargetZone"] = None
            imp["refoBundleSide"] = None
            imp["refoBundleSource"] = None
            imp["refoDebater"] = None
            imp["carlstadtActive"] = False
            imp["tetzelActive"] = False
        else:
            if eff_tzone and not imp.get("refoTargetZone"):
                imp["refoTargetZone"] = eff_tzone
            if not imp.get("refoBundleSide"):
                imp["refoBundleSide"] = att_side
            if not imp.get("refoBundleSource"):
                imp["refoBundleSource"] = "action" if started_bundle else "event"
        attempts_left_after = new_rem
        save_impulse_ledger(rt, ledger_owner, imp)
        return imp, w

    upd_res = update_impulse_runtime(ctx.session_path, ctx.session, _rec_refo)
    if upd_res:
        imp, _ = upd_res
        if imp.get("power") == att_side and imp.get("cpBudget") is not None:
            cp_summary = f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"

    applied = False
    deployed_elec: List[str] = []
    elec_note: Optional[str] = None
    carlstadt_unrest_placed = False
    tetzel_stp_plan: Optional[dict] = None
    target_rel = "Catholic" if is_counter else "Protestant"
    sp_obj = decoded[sp_name]
    pid = sp_obj.get("keyMarkerId") or sp_obj.get("hexMarkerId")

    if att_wins and do_apply and pid:
        cmd_flip_name = "Convert to Catholic" if is_counter else "Convert to Protestant"
        http_post_json(
            ctx.base_url,
            "/api/pieces/command",
            {"pieceId": pid, "command": cmd_flip_name, "actor": att_side, "viewer": ctx.viewer},
        )
        applied = True
        sp_obj["religion"] = target_rel
        if not is_counter and sp_obj.get("electorate"):
            gp = state.get("globalProperties") or {}
            sl_active = is_schmalkaldic_active(gp, diplo)
            deployed_elec, elec_note = deploy_electorate_if_needed(ctx.base_url, live_map, sp_obj, sl_active)
    elif (not att_wins) and carlstadt_active and do_apply and pid and not sp_obj.get("unrest") and norm_key(sp_obj.get("language") or "") == "german":
        unrest_cmd = "Unrest"
        try:
            detail = http_get_json(ctx.base_url, "/api/piece", {"id": pid, "viewer": ctx.viewer})
            cmds = [c.get("name", "") for c in ((detail.get("piece") or detail).get("commands") or [])]
            unrest_cmd = next((c for c in cmds if "unrest" in c.lower()), "Unrest")
        except Exception:
            unrest_cmd = "Unrest"
        http_post_json(
            ctx.base_url,
            "/api/pieces/command",
            {"pieceId": pid, "command": unrest_cmd, "actor": att_side, "viewer": ctx.viewer},
        )
        sp_obj["unrest"] = True
        carlstadt_unrest_placed = True

    if tetzel_active and do_apply:
        from .actions import advance_st_peters_cp

        tetzel_stp_plan = advance_st_peters_cp(ctx, state, 1, actor="Papacy")

    refo_audit = filter_noop_free_audit(args, override_reason, cp_would_charge=base_eff_cp)
    emit_override_audit(ctx, "refo", refo_audit, power=att_side)

    post_rt = load_runtime(ctx.session_path, ctx.session) if (ctx.session_path and ctx.session) else None
    val = validate_refo_posthoc(
        info,
        att_side,
        sp_name,
        is_counter=is_counter,
        debater_bonus=deb_bonus,
        cp_cost=eff_cp,
        runtime=post_rt,
    )

    next_eligible: List[dict] = []
    if attempts_left_after > 0:
        scan_zone = eff_tzone or info.get("language") or "All"
        post_imp = get_impulse_ledger(post_rt, att_side) if post_rt else {}
        targeted_set = set(post_imp.get("refoSpaces") or []) | {sp_name}
        next_bonus_dice = int(post_imp.get("refoBonusDice") or 0) if not is_counter else 0
        next_die_mod = int(post_imp.get("refoDieMod") or 0) if not is_counter else 0
        for cand_name, cand_obj in sorted(decoded.items()):
            if cand_name in targeted_set or not cand_obj["christian"]:
                continue
            if norm_key(scan_zone) != "all" and norm_key(cand_obj["language"]) != norm_key(scan_zone):
                continue
            cinfo = analyze_refo_space(
                cand_name,
                decoded,
                map_json,
                is_counter,
                english_ruler,
                papal_ruler,
                scot_eng_ally,
                printing_press,
                scan_zone,
                augsburg_confession=augsburg_confession,
                att_die_mod=next_die_mod,
            )
            if not cinfo["eligible"]:
                continue
            catt = cinfo["catholicDice"] if is_counter else (cinfo["protestantTotalDice"] + next_bonus_dice)
            cdef = cinfo["protestantTotalDice"] if is_counter else cinfo["catholicDice"]
            cprob = round(exact_refo_win_prob(catt, cdef, cinfo["attackerWinsTies"], att_die_mod=int(cinfo.get("attDieMod") or 0)) * 100.0, 1)
            next_eligible.append({"space": cand_name, "winProb": cprob, "attDice": catt, "defDice": cdef})
        next_eligible.sort(key=lambda r: (-r["winProb"], -(r["attDice"] - r["defDice"]), r["space"]))
        next_eligible = next_eligible[:5]

    result_obj = {
        "space": sp_name,
        "counter": is_counter,
        "targetZone": eff_tzone,
        "attSide": att_side,
        "defSide": def_side,
        "attDice": att_dice,
        "defDice": def_dice,
        "attDieMod": eff_die_mod,
        "attRolls": d_att,
        "defRolls": d_def,
        "attHighRaw": hi_att_raw,
        "attHigh": hi_att,
        "defHigh": hi_def,
        "attackerWinsTies": info["attackerWinsTies"],
        "attackerWins": att_wins,
        "committedDebater": committed_deb,
        "activeBundleDebater": active_bundle_deb,
        "debaterNotes": deb_notes,
        "attemptsRemaining": attempts_left_after,
        "applied": applied,
        "carlstadtUnrestPlaced": carlstadt_unrest_placed,
        "tetzelStPeters": tetzel_stp_plan,
        "nextEligible": next_eligible,
        "deployedElectorateTroops": deployed_elec,
        "electorateNote": elec_note,
        "cpCost": eff_cp,
        "validation": val,
    }
    if ctx.as_json:
        print(json.dumps(result_obj, indent=2))
        return 0

    rem_s = f" | {attempts_left_after} attempt(s) left in bundle" if attempts_left_after > 0 else ""
    mod_hdr = f" [{eff_die_mod:+d}/die]" if eff_die_mod else ""
    print(f"=== {lbl} ({att_side} {att_dice}d6{mod_hdr} vs {def_side} {def_dice}d6){cp_summary}{rem_s} ===")
    if committed_deb:
        note_str = "; ".join(deb_notes) if deb_notes else f"+{deb_dice}d6"
        print(f"  Committed {committed_deb} ({note_str})")
    elif deb_notes:
        print(f"  Debater:    {'; '.join(deb_notes)}")
    if imp_bonus_dice:
        print(f"  Event bonus: +{imp_bonus_dice}d6")
    if eff_die_mod:
        src_lbl = "Augsburg Confession" if (is_counter and augsburg_confession) else "Full Bible / Calvin's Institutes"
        print(f"  Die Mod:    {eff_die_mod:+d} to each {att_side} die ({src_lbl})")
    hi_s = f"high={hi_att_raw}{eff_die_mod:+d}={hi_att}" if eff_die_mod else f"high={hi_att}"
    print(f"  {att_side:<10}: {d_att} ({hi_s})")
    print(f"  {def_side:<10}: {d_def} (high={hi_def})" if def_dice > 0 else f"  {def_side:<10}: 0d6 (automatic win!)")
    if att_wins:
        verb = f"CONVERTED to {target_rel}!" if applied else f"SUCCEEDS! Run `./his flip {sp_name} --religion {target_rel}` (--no-apply skipped flip)."
        print(f"  Result:     {att_side} WINS ({hi_att} vs {hi_def}) -> {sp_name} {verb}")
        if deployed_elec:
            print(f"  Electorate: Deployed {', '.join(deployed_elec)} from Electorate Display -> {sp_name} (Rule 18.2/21.6).")
        elif elec_note:
            print(f"  Electorate: {elec_note}")
    else:
        print(f"  Result:     {def_side} HOLDS ({hi_def} vs {hi_att}) -> {sp_name} remains {info['religion']}.")
        if carlstadt_unrest_placed:
            print(f"  Carlstadt:  Placed Unrest on {sp_name} (failed attempt).")
    if tetzel_stp_plan is not None:
        vp_s = f" (+{tetzel_stp_plan['vpGain']} StPetersVP -> {tetzel_stp_plan['newVP']}/5!)" if tetzel_stp_plan["vpGain"] > 0 else ""
        print(f"  Tetzel:     +1 StPetersCP ({tetzel_stp_plan['curVal']} -> {tetzel_stp_plan['newVal']}){vp_s}")
    if next_eligible:
        scan_zone = eff_tzone or info.get("language") or "All"
        elig_s = ", ".join(f"{r['space']} ({r['winProb']:.0f}%)" for r in next_eligible)
        print(f"  Next eligible ({scan_zone}): {elig_s}")
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_interceptors(args: argparse.Namespace, ctx: CliContext) -> int:
    map_json = load_map_json()
    live_map = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer})
    space_idx, sea_idx = get_space_lookup()
    sp_name, sea_name = resolve_space_name(args.dest, space_idx, sea_idx)

    if sea_name:
        info = compute_piracy_info(live_map, map_json, sea_name, target_power=args.target)
        if ctx.as_json:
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
    if ctx.as_json:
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


def cmd_path(args: argparse.Namespace, ctx: CliContext) -> int:
    raw_origin = args.origin or getattr(args, "from_space", None)
    raw_dest = args.dest or getattr(args, "to_space", None)
    if not raw_origin or not raw_dest:
        print("ERROR: Specify origin and destination spaces (`./his path <origin> <dest>` or `--from <origin> --to <dest>`).", file=sys.stderr)
        return 2
    map_json = load_map_json()
    live_map = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer})
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    space_idx, _sea_idx = get_space_lookup()

    src, _ = resolve_space_name(raw_origin, space_idx)
    dst, _ = resolve_space_name(raw_dest, space_idx)
    if not src:
        print(f"ERROR: Unknown origin space '{raw_origin}'.", file=sys.stderr)
        return 2
    if not dst:
        print(f"ERROR: Unknown destination space '{raw_dest}'.", file=sys.stderr)
        return 2

    land_path, land_edges = find_shortest_land_path(decoded, src, dst, allow_passes=not args.no_passes)

    print(f"=== Path: {src} -> {dst} ===")
    if land_path and land_edges is not None:
        segs = [land_path[0]]
        for edge, node in zip(land_edges, land_path[1:]):
            segs.append(f"--({edge})--> {node}")
        print(f"Shortest land ({len(land_edges)} steps): " + " ".join(segs))
        for node in land_path:
            sp = decoded[node]
            u_by_owner: Counter = Counter()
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
        friendly_path = trace_friendly_path(decoded, sea_pieces, map_json, power, src, dst, diplo)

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


def cmd_reach(args: argparse.Namespace, ctx: CliContext) -> int:
    map_json = load_map_json()
    live_map = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer})
    decoded, _ = decode_spaces(live_map, map_json)
    sp_idx, _ = get_space_lookup()
    origin, _ = resolve_space_name(args.space, sp_idx)
    if not origin:
        print(f"ERROR: Unknown space '{args.space}'.", file=sys.stderr)
        return 2
    by_steps = compute_reach(decoded, origin, max_steps=max(1, int(args.steps)), allow_passes=not args.no_passes)
    if ctx.as_json:
        print(json.dumps({"origin": origin, "bySteps": by_steps}, indent=2))
        return 0
    print(f"=== Reach from {origin} (up to {args.steps} step(s){', roads only' if args.no_passes else ''}) ===")
    for step, items in sorted(by_steps.items()):
        print(f"  Step {step} ({len(items)} space(s)):")
        for it in items:
            tags = []
            if it["key"]:
                tags.append("Key")
            elif it["fortified"]:
                tags.append("Fort")
            if it["unrest"]:
                tags.append("UNREST")
            ts = f" [{','.join(tags)}]" if tags else ""
            print(f"    {it['space']:<16} {it['minCp']} CP | {it['controller']:<11}{ts} | {' -> '.join(it['path'])}")
    return 0


def cmd_spring_targets(args: argparse.Namespace, ctx: CliContext) -> int:
    power = normalize_role(args.power) if args.power else resolve_actor(args, ctx)
    if power not in MAJOR_POWERS:
        print("ERROR: Specify --power <MajorPower> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    map_json = load_map_json()
    live_map = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer})
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    res = compute_spring_targets(decoded, sea_pieces, map_json, power, diplo)
    if ctx.as_json:
        print(json.dumps(res, indent=2))
        return 0
    print(f"=== Spring Deployment Legal Targets: {power} ===")
    if res.get("note"):
        print(f"  {res['note']}")
        return 0
    for cap in res["capitals"]:
        if not cap["eligible"]:
            print(f"  Capital {cap['capital']}: INELIGIBLE ({cap['reason']})")
            continue
        ldrs = f" + {', '.join(cap['leadersInCapital'])}" if cap["leadersInCapital"] else ""
        print(f"  Capital {cap['capital']} ({cap['unitsInCapital']} unit(s){ldrs}):")
        print(f"    Road targets ({len(cap['landTargets'])}): {', '.join(cap['landTargets']) or '(none)'}")
        if cap["seaTargets"]:
            sea_s = ", ".join(f"{x['space']} via [{x['sea']}]" for x in cap["seaTargets"])
            print(f"    1-Sea targets (max 5 units, {len(cap['seaTargets'])}): {sea_s}")
        if cap["blockedSeas"]:
            b_s = "; ".join(f"{sz} blocked by {', '.join(bl)}" for sz, bl in sorted(cap["blockedSeas"].items()))
            print(f"    Blocked seas (Rule 10): {b_s}")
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
        if c.get("variant2P"):
            continue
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


def cmd_card(args: argparse.Namespace, ctx: CliContext) -> int:
    cards = load_cards_json()
    cat_filter = norm_key(args.category) if args.category else None
    deck_filter = norm_key(args.deck) if args.deck else None
    raw_terms = [q.strip() for q in (args.query or []) if q.strip()]
    joined = " ".join(raw_terms).strip()

    matches: List[dict] = _match_cards_for_query(cards, joined, cat_filter, deck_filter, bool(args.text))
    unmatched_terms: List[str] = []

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

    if ctx.as_json:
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


def cmd_discards(args: argparse.Namespace, ctx: CliContext) -> int:
    """List public cards in Discard Pile, Removed From Game, and Played Home Cards on Power Cards."""
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Power Cards"})
    _by_num, by_title = card_meta_index()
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
    if ctx.as_json:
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


def _print_powers_table(tables: dict) -> None:
    for p, pdata in (tables.get("powers") or {}).items():
        print(f"=== {p} ===")
        if pdata.get("keysChart"):
            print("  Keys:   " + " | ".join(f"{k['keys']}k={k['cards']}c/{k['vp']}VP" for k in pdata["keysChart"]))
        elif pdata.get("cardsRule"):
            print(f"  Cards:  {pdata['cardsRule']}")
        for r in pdata.get("rulers") or []:
            note = f" ({r['note']})" if r.get("note") else ""
            print(f"  Ruler:  {r['name']} — Admin {r['admin']}, CardBonus +{r['cardBonus']}{note}")


def _print_protestant_track_table(tables: dict) -> None:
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


def cmd_table(args: argparse.Namespace, ctx: CliContext) -> int:
    tables = load_tables_json()
    if not tables:
        print("ERROR: rules/tables.json not found.", file=sys.stderr)
        return 1
    topic = norm_key(args.topic or "")
    if not topic:
        print("Available tables: debaters, dow, chateau, newworld, pregnancy, protestant, powers, leaders")
        return 0
    if ctx.as_json:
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
    elif topic in ("newworld", "nw", "riches", "explore", "exploration", "explorations", "conquest", "conquests", "colony", "colonies"):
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
        _print_protestant_track_table(tables)
    elif topic in ("vp", "victory", "cards", "hand", "draw"):
        _print_powers_table(tables)
        print()
        _print_protestant_track_table(tables)
    elif topic.startswith("pow") or topic.startswith("key") or topic.startswith("rul"):
        _print_powers_table(tables)
    elif topic.startswith("lead"):
        print("=== Army & Naval Leaders (Battle / Command / Piracy) ===")
        by_owner: Dict[str, List[tuple]] = defaultdict(list)
        seen_l: Set[str] = set()
        for lname, meta in LEADER_RATINGS.items():
            if lname == "Doria" or lname in seen_l:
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


def cmd_debaters(args: argparse.Namespace, ctx: CliContext) -> int:
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Religion,Power Cards,Map"})
    debaters = extract_active_debaters(
        state.get("maps") or {},
        include_offboard=bool(args.all),
        include_excomm_luther=True,
    )
    groups: Dict[str, List[dict]] = defaultdict(list)
    for d in debaters:
        groups[d["religion"]].append({
            "id": d["id"],
            "name": d["name"],
            "val": d["val"],
            "commitment": d["commitment"],
            "map": d["map"],
            "location": d["location"],
            "entryTurn": d["entryTurn"],
            "bonus": d["bonus"],
        })

    if ctx.as_json:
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


def cmd_pool(args: argparse.Namespace, ctx: CliContext) -> int:
    data = http_get_json(ctx.base_url, "/api/map", {"name": "Land/Naval Units", "viewer": ctx.viewer, "search": args.search or ""})
    raw_pool_power = args.power or getattr(args, "power_pos", None)
    power_filter = normalize_power(raw_pool_power) if raw_pool_power else None
    pieces = data.get("pieces") or []

    p_variants: Set[str] = set()
    if power_filter:
        pmeta = POWERS.get(power_filter) or {}
        p_variants = (
            {norm_key(power_filter), norm_key(pmeta.get("adjective"))}
            | {norm_key(v) for v in (pmeta.get("variants") or ())}
        )
        p_variants.discard("")

    grouped: Dict[str, List[dict]] = defaultdict(list)
    for p in pieces:
        disp = piece_display_name(p)
        if power_filter:
            owner = infer_piece_owner(p)
            hay = norm_key(f"{disp} {p.get('basicName', '')} {p.get('location', '')} {p.get('zone', '')}")
            if owner != power_filter and not any(v in hay for v in p_variants):
                continue
        grouped[disp].append(p)

    if ctx.as_json:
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


def cmd_piece(args: argparse.Namespace, ctx: CliContext) -> int:
    results = []
    for pid in split_csv_args(args.ids):
        try:
            d = http_get_json(ctx.base_url, "/api/piece", {"id": pid, "viewer": ctx.viewer})
        except Exception as e:
            if not str(pid).isdigit():
                raise ValueError(
                    f"{e} (Tip: `./his piece` expects numeric VASSAL piece IDs — run `./his space <Space> --ids` to inspect pieces in a space.)"
                ) from e
            raise
        results.append(d.get("piece") or d)

    if ctx.as_json:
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


def cmd_dialogs(args: argparse.Namespace, ctx: CliContext) -> int:
    if args.dialog_action == "respond":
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
        resp = http_post_json(ctx.base_url, "/api/dialogs/respond", payload)
        if ctx.as_json:
            print(json.dumps(resp, indent=2))
        else:
            print(f"Dialog '{resp.get('title', '')}' responded: button={resp.get('clickedButton')} dismissed={resp.get('dismissed', False)}")
        return 0

    data = http_get_json(ctx.base_url, "/api/dialogs")
    if ctx.as_json:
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


def cmd_meta(args: argparse.Namespace, ctx: CliContext) -> int:
    data = http_get_json(ctx.base_url, "/api/meta", {"includeRegions": "true" if args.regions else "false"})
    if ctx.as_json:
        print(json.dumps(data, indent=2))
        return 0
    slots = extract_meta_slots(data)
    if args.buttons:
        print("=== Buttons ===")
        for b in data.get("buttons") or []:
            print(f"  {b}")
    elif args.slots:
        q = norm_key(args.search or "")
        matched = [(pname, sname) for pname, sname in slots if not q or q in norm_key(sname)]
        multi_pal = len({p for p, _ in matched}) > 1
        print(f"=== Spawnable Palette Slots ({len(matched)}) ===")
        if not matched:
            print("  (no matching slots)")
        else:
            for pname, sname in matched:
                prefix = f"[{pname}] " if multi_pal else ""
                print(f"  {prefix}{sname}")
    else:
        print("Maps:   ", ", ".join(m.get("name", "") for m in (data.get("maps") or [])))
        print("Buttons:", len(data.get("buttons") or []), "(pass --buttons to list)")
        print("Slots:  ", len(slots), "(pass --slots [--search ...] to list)")
    return 0


def cmd_screenshot(args: argparse.Namespace, ctx: CliContext) -> int:
    params: Dict[str, Any] = {"map": args.map, "viewer": ctx.viewer, "maxSize": args.max_size}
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
    resp = http_get_json(ctx.base_url, "/api/screenshot", params)
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
    else:
        print(f"Saved screenshot: {resp.get('path')} ({resp.get('width')}x{resp.get('height')}, {resp.get('bytes')} bytes)")
    return 0


def cmd_vp_audit(args: argparse.Namespace, ctx: CliContext) -> int:
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards,Religion"})
    audit = compute_vp_audit(state, map_json)
    if ctx.as_json:
        print(json.dumps(audit, indent=2))
        return 0

    sl_s = f" | HapsElec={audit['hapsElectoratesClean']}/6 (SL)" if audit.get("sLeagueActive") else ""
    print(f"=== VP Audit (Turn {audit['turn']} | ProtSpaces={audit['protSpacesClean']} clean, {audit['protSpacesUnrest']} unrest | ProtElec={audit['protElectoratesClean']}/6{sl_s}) ===")
    ranked = sorted(MAJOR_POWERS, key=lambda p: (-audit["breakdown"][p]["computed"], p))
    for p in ranked:
        row = audit["breakdown"][p]
        parts_s = ", ".join(f"{k}={v}" for k, v in row["parts"].items() if v != 0) or "none"
        diff_s = f" [DRIFT {row['diff']:+d}!]" if row["diff"] != 0 else " [OK]"
        unr_s = f" ({row['keysUnrest']} key unrest!)" if row["keysUnrest"] else ""
        print(f"  {p:<11} calc={row['computed']:>2} | VASSAL={row['vassal']:>2}{diff_s:<14} | keys={row['keysClean']}{unr_s} | {parts_s}")
        if row["bonusItems"]:
            print(f"              bonus markers: {', '.join(row['bonusItems'])}")
    if audit["drifts"]:
        print("\nDrifts Detected (verify against HIS 3.5.0 VASSAL VP quirks / Unrest):")
        for d in audit["drifts"]:
            print(f"  ! {d}")
    else:
        print("\nAll VASSAL VP counters match board calculation.")
    if audit["victoryAlerts"]:
        print("\nVICTORY ALERTS:")
        for v in audit["victoryAlerts"]:
            print(f"  *** {v}")
    return 0


def cmd_winter_check(args: argparse.Namespace, ctx: CliContext) -> int:
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    gp = state.get("globalProperties") or {}
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    sl_active = is_schmalkaldic_active(gp, diplo)
    violations = check_winter_violations(decoded, sea_pieces, diplo, sl_active=sl_active)

    if ctx.as_json:
        print(json.dumps({"ok": len(violations) == 0, "sLeagueActive": sl_active, "violations": violations}, indent=2))
        return 0
    if not violations:
        print("Winter 19.3 Check: CLEAN — 0 sea units, 0 unfortified stacks, 0 overstacks, 0 active sieges.")
    else:
        print(f"Winter 19.3 Check: {len(violations)} issue(s) remaining:")
        for v in violations:
            print(f"  - {v}")
    return 0


def cmd_audit_cards(args: argparse.Namespace, ctx: CliContext) -> int:
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
    hands = state.get("hands") or {}
    decks = state.get("decks") or []
    maps = state.get("maps") or {}

    hand_total = sum(int((hands.get(p) or {}).get("count", 0)) for p in MAJOR_POWERS)
    by_deck = {d["name"]: d for d in decks}

    active_fws = extract_foreign_wars(maps.get("Map"), maps.get("Power Cards"))
    fw_card_ids = {fw["cardId"] for fw in active_fws if fw.get("cardId")}

    played_homes = []
    for p in (maps.get("Power Cards") or {}).get("pieces") or []:
        props = p.get("properties") or {}
        if str(props.get("Home")) == "1":
            played_homes.append((p.get("location"), p.get("name"), p.get("id")))

    loose_map_cards = []
    for p in (maps.get("Map") or {}).get("pieces") or []:
        if p.get("id") in fw_card_ids:
            continue
        props = p.get("properties") or {}
        if not p.get("deck") and (str(props.get("Card")) == "1" or str(props.get("Home")) == "1"):
            loose_map_cards.append((p.get("name"), p.get("location"), (p.get("x"), p.get("y")), p.get("id")))

    in_play_main = (
        hand_total
        + len(played_homes)
        + len(active_fws)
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

    if ctx.as_json:
        print(json.dumps({
            "handCounts": {p: int((hands.get(p) or {}).get("count", 0)) for p in MAJOR_POWERS},
            "handTotal": hand_total,
            "playedHomeCards": [{"location": loc, "name": nm, "id": pid} for loc, nm, pid in played_homes],
            "activeForeignWars": [
                {"title": fw["title"], "targetPower": fw["targetPower"], "map": fw["map"], "zone": fw.get("zone"), "pos": fw["coords"], "id": fw["cardId"]}
                for fw in active_fws
            ],
            "looseMapCards": [{"name": nm, "location": loc, "pos": list(pos), "id": pid} for nm, loc, pos, pid in loose_map_cards],
            "inPlayMain": in_play_main,
            "futureMain": future_main,
            "decks": decks,
        }, indent=2))
        return 0

    print("=== Card Lifecycle & Reconciliation Audit ===")
    print(f"Hands ({hand_total} total): " + " | ".join(f"{p}={(hands.get(p) or {}).get('count', 0)}" for p in MAJOR_POWERS))
    print(f"Played Home Cards on Power Cards ({len(played_homes)}):")
    for loc, nm, pid in played_homes:
        print(f"  {nm} @ {loc} (id={pid})")
    if active_fws:
        print(f"Active Foreign War Cards ({len(active_fws)}):")
        for fw in active_fws:
            loc_s = f"{fw['map']}/{fw['zone']}" if fw.get("zone") else fw["map"]
            print(f"  {fw['title']} [{fw['targetPower']}] @ {loc_s} {tuple(fw['coords'])} (id={fw['cardId']})")
    if loose_map_cards:
        print(f"Loose Cards on Map outside decks ({len(loose_map_cards)}):")
        for nm, loc, pos, pid in loose_map_cards:
            print(f"  {nm} @ {loc} {pos} (id={pid})")

    print("Decks:")
    for d in decks:
        if d.get("count", 0) > 0 or d.get("name") in ("Cards", "Discard Pile", "Removed From Game", "Diplomacy Deck"):
            print(f"  {d['map']}/{d['name']:<26} count={d['count']}")

    print(f"Main deck + hands + played homes + active foreign wars + discard + removed = {in_play_main} | future/variable decks = {future_main}")
    return 0


# ==================== Subparser Registration ====================

def register_query_subcommands(add_sub: SubparserAdder) -> None:
    """Register all read-only query, reformation, and audit subcommands."""
    p_sit = add_sub("sitrep", help="1-call impulse startup: status + alerts + full log delta + own hand + own & rival forces/pool.")
    p_sit.add_argument("--power", default=None, help="Power whose forces to summarize (defaults to own role)")
    p_sit.add_argument("--log-limit", type=int, default=200, help="Max recent log lines to print (default: 200)")
    p_sit.add_argument("--brief-hand", action="store_true", help="Omit verbatim card text in hand section")
    p_sit.add_argument("--full-hand", action="store_true", help="Expand verbatim card text even for previously seen cards")
    p_sit.add_argument("--ids", action="store_true", help="Include internal VASSAL piece IDs & right-click command menus in hand output")
    p_sit.add_argument("--compact", action="store_true", help="Compact mode for fast reaction wakeups (brief hand, <=12 log lines without advancing cursor, omits forces)")
    p_sit.add_argument("--delta", action="store_true", help="Fast baton-arrival diff against your last saved sitrep snapshot (skips unchanged forces and map PNG)")
    p_sit.add_argument("--no-screenshot", action="store_true", help="Skip saving a fresh board PNG screenshot")
    p_sit.add_argument("--turn-start", action="store_true", help="Also append VP audit, active debaters, discards/removed cards, and New World summary in 1 call")
    p_sit.add_argument("--no-advance", action="store_true", help="Do not advance per-viewer log cursor")
    p_sit.set_defaults(func=cmd_sitrep)

    p_frc = add_sub("forces", help="Compact board overview of all on-map armies, leaders, sieges, and port/sea fleets.")
    p_frc.add_argument("power_pos", nargs="?", default=None, help="Optional power name to filter (same as --power/--side)")
    p_frc.add_argument("--power", "--side", dest="power", default=None, help="Filter to a single power (default: all powers + minors)")
    p_frc.add_argument("--all", action="store_true", help="Show all powers (default)")
    p_frc.set_defaults(func=cmd_forces)

    p_hnd = add_sub("hand", help="Inspect own private hand (card #, CP, category, text; pass --ids for VASSAL piece IDs).")
    p_hnd.add_argument("--side", default=None, help="Power hand to read (defaults to own role)")
    p_hnd.add_argument("--brief", action="store_true", help="Omit verbatim card text")
    p_hnd.add_argument("--full-hand", action="store_true", help="Show full verbatim card text (default for `hand`; alias matching `sitrep --full-hand`)")
    p_hnd.add_argument("--ids", action="store_true", help="Include internal VASSAL piece IDs & right-click command menus")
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
    p_log.add_argument("--audit", action="store_true", help="GM baton-chain audit: group entries by power, flag violations & overrides, show Hands/Turn/VP Audit")
    p_log.set_defaults(func=cmd_log)

    p_sp = add_sub("space", aliases=["spaces"], help="Inspect 1+ named spaces/seas OR filter spaces across the map.")
    p_sp.add_argument("names", nargs="*", help="Space or sea zone name(s), comma- or space-separated (accent-insensitive)")
    p_sp.add_argument("--home", default=None, help="Filter by home power (e.g. Venice, England, Hapsburgs)")
    p_sp.add_argument("--controller", "--owner", "--power", dest="controller", default=None, help="Filter spaces by current political controller")
    p_sp.add_argument("--religion", default=None, help="Filter by religion (Catholic, Protestant, None)")
    p_sp.add_argument("--all-protestant", action="store_true", help="Shorthand for --religion Protestant")
    p_sp.add_argument("--language", "--zone", dest="language", default=None, help="Filter spaces by language zone (German, French, English, Italian, Spanish, Other/None)")
    p_sp.add_argument("--units", default=None, help="Filter to spaces containing units/leaders of this power")
    p_sp.add_argument("--unrest", action="store_true", help="Filter spaces currently in unrest")
    p_sp.add_argument("--forts", action="store_true", help="Filter to fortified spaces only")
    p_sp.add_argument("--keys", action="store_true", help="Filter to Key spaces only")
    p_sp.add_argument("--electorates", action="store_true", help="Filter to Electorate spaces only")
    p_sp.add_argument("--ports", action="store_true", help="Filter to Port spaces only")
    p_sp.add_argument("--commands", action="store_true", help="Also fetch enabled right-click commands (implies --ids)")
    p_sp.add_argument("--ids", action="store_true", help="Include internal VASSAL piece IDs & marker IDs")
    p_sp.add_argument("--verbose", action="store_true", help="Print full blocks even when >15 spaces match")
    p_sp.set_defaults(func=cmd_space)

    p_refo = add_sub("refo", help="Compute (and `--roll` to auto-apply flip/Carlstadt/Tetzel) Rule 18.3 Reformation or --counter 18.4.")
    p_refo.add_argument("space", nargs="?", default=None, help="Target space name (omit with --zone for ranked scan)")
    p_refo.add_argument("--zone", default=None, help="Scan & rank eligible spaces in a zone (German, French, English, All)")
    p_refo.add_argument("--counter", action="store_true", help="Compute Counter Reformation (Rule 18.4)")
    p_refo.add_argument("--target-zone", default=None, help="Target language zone of the action/event")
    p_refo.add_argument("--limit", type=int, default=20, help="Max ranked targets in --zone scan (default: 20)")
    p_refo.add_argument("--roll", action="store_true", help="Roll native VASSAL dice and auto-apply flip (and Electorate/Carlstadt/Tetzel effects)")
    p_refo.add_argument("--apply", action="store_true", help="(Default on --roll; retained for compatibility)")
    p_refo.add_argument("--no-apply", action="store_true", help="Roll only without mutating religion/unrest/StPetersCP")
    p_refo.add_argument("--debater-bonus", default=None, help="Commit eligible debater for validated Rule 18.2 bonus (1 debater bonus/impulse)")
    p_refo.add_argument("--side", default=None, help="Reformation attacker side (Protestant or England; auto-detected)")
    p_refo.add_argument("--actor", default=None, help="Actor attribution / override")
    p_refo.add_argument("--extra-dice", type=int, default=0, help="Extra attacker dice override")
    p_refo.add_argument("--cp", type=int, default=0, help="Manual CP cost override (auto-charges Publish Treatise / Burn Books bundles when omitted)")
    p_refo.add_argument("--free", action="store_true", help="Do not charge CP to impulse ledger (2nd+ bundle attempts & event/translation bundles are already 0 CP)")
    p_refo.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force; add --free if 0 CP)")
    p_refo.add_argument("--force", action="store_true", help="Override eligibility, ownership, or per-impulse space/debater guardrails")
    p_refo.set_defaults(func=cmd_refo)

    p_int = add_sub("interceptors", help="Compute Rule 13.2 legal interceptors, defenders, or sea-zone piracy dice.")
    p_int.add_argument("dest", help="Destination space or sea zone name")
    p_int.add_argument("--mover", default=None, help="Moving power (required for land space check)")
    p_int.add_argument("--origin", default=None, help="Origin space being moved from")
    p_int.add_argument("--target", default=None, help="Target power for piracy check in a sea zone")
    p_int.set_defaults(func=cmd_interceptors)

    p_path = add_sub("path", help="Find shortest land path and optional friendly/LOC path (with sea zones).")
    p_path.add_argument("origin", nargs="?", default=None, help="Origin space name (or use --from)")
    p_path.add_argument("dest", nargs="?", default=None, help="Destination space name (or use --to)")
    p_path.add_argument("--from", dest="from_space", default=None, help="Origin space name alias")
    p_path.add_argument("--to", dest="to_space", default=None, help="Destination space name alias")
    p_path.add_argument("--power", default=None, help="Also trace friendly/LOC path for this power")
    p_path.add_argument("--no-passes", action="store_true", help="Exclude mountain passes from shortest land path")
    p_path.set_defaults(func=cmd_path)

    p_rc = add_sub("reach", help="List all spaces reachable from <space> within N steps with minimum CP cost.")
    p_rc.add_argument("space", help="Origin space name.")
    p_rc.add_argument("--steps", type=int, default=3, help="Maximum hop count (default: 3).")
    p_rc.add_argument("--no-passes", action="store_true", help="Exclude mountain passes (roads only).")
    p_rc.set_defaults(func=cmd_reach)

    p_st_sp = add_sub("spring-targets", help="Compute Rule 10 legal Spring Deployment destinations from friendly capital(s).")
    p_st_sp.add_argument("--power", default=None, help="Major Power (auto-detected from pane).")
    p_st_sp.set_defaults(func=cmd_spring_targets)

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
    p_pool.add_argument("power_pos", nargs="?", default=None, help="Optional power name to filter (same as --power/--side)")
    p_pool.add_argument("--power", "--side", dest="power", default=None, help="Filter by power (e.g. Ottoman, Hapsburgs, France)")
    p_pool.add_argument("--search", default=None, help="Substring filter")
    p_pool.set_defaults(func=cmd_pool)

    p_pc = add_sub("piece", help="Inspect 1+ piece IDs with properties, cardText, and enabled right-click commands.")
    p_pc.add_argument("ids", nargs="+", help="Piece ID(s), space- or comma-separated")
    p_pc.set_defaults(func=cmd_piece)

    p_dlg = add_sub("dialogs", help="Inspect or respond to showing VASSAL dialogs (`dialogs respond --button OK`).")
    p_dlg.add_argument("dialog_action", nargs="?", default="list", choices=["list", "respond"], help="list (default) or respond")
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
    p_ss.add_argument("--save-to", "--out", dest="save_to", default=None, help="Output PNG path (default: saves/screenshot-<ts>.png)")
    p_ss.set_defaults(func=cmd_screenshot)

    p_vp = add_sub("vp-audit", help="Recompute exact per-power VP from live board, diff VASSAL counters & check victory triggers.")
    p_vp.set_defaults(func=cmd_vp_audit)

    p_wc = add_sub("winter-check", help="Audit board for Rule 19.3 Winter violations (sea units, unfortified, overstacks).")
    p_wc.set_defaults(func=cmd_winter_check)

    p_aud = add_sub("audit-cards", help="Reconcile hands, decks, played Home Cards, and loose Map cards (fog-of-war safe).")
    p_aud.set_defaults(func=cmd_audit_cards)
