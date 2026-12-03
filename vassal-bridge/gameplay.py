#!/usr/bin/env python3
"""
High-level rules-aware gameplay subcommands for `./his`.

Registered onto the main argparse subparsers by `his.py`:
  - Diplomacy & minor powers: `diplo-mark`, `activate-minor`
  - Self-draw events: `draw`
  - Map queries: `spaces`, `reach`, `spring-targets`
  - Tactical movement & combat: `march`, `sail`, `battle`, `assault`, `piracy`
  - Tracks & end-of-turn: `track`, `vp-audit`, `new-world`, `turn-advance`
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bridge_common import (
    MAJOR_POWERS,
    auto_checkpoint_save,
    detect_caller_role,
    http_get_json,
    http_post_json,
    http_request_status,
    load_runtime,
    norm_key,
    normalize_power,
    normalize_role,
    record_impulse_cp,
    split_csv_args,
    transition_runtime_phase,
    update_impulse_runtime,
)
from board import (
    MINOR_POWERS,
    POWERS,
    DiplomacyState,
    build_space_lookup,
    compute_assault,
    compute_field_battle,
    compute_new_world_plan,
    compute_piracy_combat,
    compute_reach,
    compute_spring_targets,
    compute_turn_draw_counts,
    compute_vp_audit,
    decode_spaces,
    diplomacy_region_name,
    load_map_json,
    load_tables_json,
    lookup_dow_cost,
    minor_power_spaces,
    plan_key_capture,
    plan_march,
    plan_sail,
    resolve_new_world_outcome,
    resolve_space_name,
)


def _parse_dice_results(lines: List[str]) -> List[int]:
    results: List[int] = []
    for ln in lines:
        m = re.search(r"rolls?\s+\d+\s*d\d+[^:]*:\s*([0-9,\s]+)", ln, re.IGNORECASE)
        if not m:
            m = re.search(r"=\s*([0-9,\s]+)", ln)
        if m:
            nums = [int(x) for x in re.findall(r"\d+", m.group(1))]
            if nums:
                results.extend(nums)
    return results


def _resolve_actor(args: argparse.Namespace, viewer: str, session: dict) -> str:
    explicit = getattr(args, "actor", None) or getattr(args, "power", None)
    if explicit:
        canon = normalize_role(explicit) or normalize_power(explicit) or explicit
        return canon
    caller, _ = detect_caller_role(session)
    if caller:
        return caller
    if viewer and norm_key(viewer) not in ("gm", "omni"):
        return normalize_role(viewer) or viewer
    return "GM"


def _post_act_silent(base_url: str, actor: str, msg: str) -> None:
    try:
        clean = msg if msg.upper().startswith(("[ACT]", "[INFO]", "[LOG]")) else f"[ACT] {msg}"
        http_request_status("POST", base_url, "/api/chat", payload={"actor": actor, "message": clean})
    except Exception:
        pass


# ==================== Diplomacy & Minor Power Commands ====================

def cmd_diplo_mark(args: argparse.Namespace, base_url: str, viewer: str, session: dict, _sp: Optional[str]) -> int:
    a = normalize_power(args.power_a)
    b = normalize_power(args.power_b)
    if not a:
        print(f"ERROR: Unknown power '{args.power_a}'.", file=sys.stderr)
        return 2
    if not b:
        print(f"ERROR: Unknown power '{args.power_b}'.", file=sys.stderr)
        return 2
    region, zone = diplomacy_region_name(a, b)
    if not region:
        print(f"ERROR: No Diplomacy grid box exists for '{a}' and '{b}'.", file=sys.stderr)
        return 2

    mode = "war" if args.war else ("ally" if args.ally else "clear")
    actor = _resolve_actor(args, viewer, session)
    live_map = http_get_json(base_url, "/api/map", {"name": "Map", "viewer": viewer})

    existing: List[dict] = []
    for p in live_map.get("pieces") or []:
        if str(p.get("location") or "") == region:
            bn = str(p.get("basicName") or p.get("name") or "")
            if bn in ("At War", "Allied") or (args.force and bn in ("HapsProtWar", "PapacyProtWar")):
                existing.append(p)

    actions: List[dict] = []
    for p in existing:
        actions.append({"op": "delete", "pieceId": p["id"], "actor": actor})
    if mode == "war":
        actions.append({"op": "spawn", "slot": "At War", "map": "Map", "region": region, "actor": actor})
    elif mode == "ally":
        actions.append({"op": "spawn", "slot": "Allied", "map": "Map", "region": region, "actor": actor})

    dow_info = lookup_dow_cost(a, b) if mode == "war" else None

    if args.dry_run:
        out = {"pair": [a, b], "region": region, "zone": zone, "mode": mode, "actions": actions, "dow": dow_info}
        if args.json:
            print(json.dumps(out, indent=2))
        else:
            print(f"[DRY-RUN] diplo-mark {a} <-> {b} ({region}): mode={mode} ({len(actions)} action(s))")
            if dow_info:
                print(f"  DOW Cost ({a} -> {b}): {dow_info['cost']}")
                for w in dow_info["warnings"]:
                    print(f"  WARN: {w}")
        return 0

    if actions:
        res = http_post_json(base_url, "/api/batch", {"actions": actions})
        if args.json:
            print(json.dumps({"region": region, "mode": mode, "dow": dow_info, "result": res}, indent=2))
            return 0
    elif args.json:
        print(json.dumps({"region": region, "mode": mode, "noop": True}, indent=2))
        return 0

    lbl = "AT WAR" if mode == "war" else ("ALLIED" if mode == "ally" else "CLEARED")
    print(f"Diplomacy box '{region}' ({zone}) -> {lbl} ({len(actions)} op(s)).")
    if dow_info:
        print(f"  Rule 9.6 DOW cost ({a} -> {b}): {dow_info['cost']}")
        for w in dow_info["warnings"]:
            print(f"  WARN: {w}")
    return 0


def cmd_activate_minor(args: argparse.Namespace, base_url: str, viewer: str, session: dict, _sp: Optional[str]) -> int:
    minor = normalize_power(args.minor)
    if not minor or minor not in MINOR_POWERS:
        print(f"ERROR: Minor power must be one of {', '.join(sorted(MINOR_POWERS))} (got '{args.minor}').", file=sys.stderr)
        return 2
    by_power = normalize_power(args.by)
    if not by_power or by_power not in MAJOR_POWERS:
        print(f"ERROR: --by must be a Major Power (got '{args.by}').", file=sys.stderr)
        return 2

    region, _zone = diplomacy_region_name(by_power, minor)
    if not region:
        print(f"ERROR: {by_power} cannot ally with {minor} on the Diplomacy grid.", file=sys.stderr)
        return 2

    actor = _resolve_actor(args, viewer, session)
    map_json = load_map_json()
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards"})
    live_map = state["maps"]["Map"]
    pc_map = state["maps"]["Power Cards"]
    decoded, _ = decode_spaces(live_map, map_json)
    key_spaces, non_key_spaces = minor_power_spaces(minor, map_json)

    actions: List[dict] = []
    notes: List[str] = []

    # 1. Diplomacy box marker
    for p in live_map.get("pieces") or []:
        if str(p.get("location") or "") == region and str(p.get("basicName") or "") in ("At War", "Allied"):
            actions.append({"op": "delete", "pieceId": p["id"], "actor": actor})
            notes.append(f"Removed {p.get('basicName')} in '{region}'")
    if not args.deactivate:
        actions.append({"op": "spawn", "slot": "Allied", "map": "Map", "region": region, "actor": actor})
        notes.append(f"Placed Allied marker in '{region}'")

    # 2. Key spaces & non-key spaces
    if not args.deactivate:
        ctrl_cmd = (POWERS.get(by_power) or {}).get("controlCommand")
        # Track key captures sequentially against a working copy of Power Cards slots if multiple keys (e.g. Hungary)
        used_key_ids = set()
        for ksp in key_spaces:
            if decoded[ksp]["controller"] == minor:
                # Filter out already-claimed key markers on Power Cards for multi-key minors (Hungary)
                pc_filtered = {
                    **pc_map,
                    "pieces": [p for p in (pc_map.get("pieces") or []) if p.get("id") not in used_key_ids],
                }
                plan = plan_key_capture(live_map, pc_filtered, map_json, ksp, by_power, actor=actor)
                for act in plan["actions"]:
                    if act.get("op") == "move" and act.get("map") == "Map":
                        used_key_ids.add(act["pieceId"])
                actions.extend(plan["actions"])
                notes.extend(plan.get("notes") or [f"Captured Key {ksp} -> {by_power}"])
        for nsp in non_key_spaces:
            sp = decoded[nsp]
            if sp["controller"] == minor and sp.get("hexMarkerId") and ctrl_cmd:
                actions.append({"op": "command", "pieceId": sp["hexMarkerId"], "command": ctrl_cmd, "actor": actor})
                notes.append(f"Flipped {nsp} -> {by_power}")
    else:
        # Deactivate: return minor-home spaces currently controlled by `by_power` back to Independent/minor
        for ksp in key_spaces:
            if decoded[ksp]["controller"] == by_power:
                plan = plan_key_capture(live_map, pc_map, map_json, ksp, minor, actor=actor)
                actions.extend(plan["actions"])
                notes.extend(plan.get("notes") or [f"Returned Key {ksp} -> {minor}"])
        for nsp in non_key_spaces:
            sp = decoded[nsp]
            if sp["controller"] == by_power and sp.get("hexMarkerId"):
                actions.append({"op": "command", "pieceId": sp["hexMarkerId"], "command": "Independent", "actor": actor})
                notes.append(f"Returned {nsp} -> {minor} (Independent hex)")

    if args.dry_run:
        if args.json:
            print(json.dumps({"minor": minor, "by": by_power, "deactivate": bool(args.deactivate), "notes": notes, "actions": actions}, indent=2))
        else:
            verb = "Deactivate" if args.deactivate else "Activate"
            print(f"[DRY-RUN] {verb} {minor} ({by_power}) — {len(actions)} op(s):")
            for n in notes:
                print(f"  - {n}")
        return 0

    if actions:
        http_post_json(base_url, "/api/batch", {"actions": actions})
    verb = "Deactivated" if args.deactivate else "Activated"
    print(f"{verb} {minor} for {by_power} ({len(actions)} op(s)):")
    for n in notes:
        print(f"  - {n}")
    if not args.quiet:
        _post_act_silent(base_url, actor, f"{verb} {minor} as {by_power} ally ({', '.join(key_spaces + non_key_spaces)}).")
    return 0


# ==================== Self-Only Event Card Draw ====================

def cmd_draw(args: argparse.Namespace, base_url: str, viewer: str, session: dict, _sp: Optional[str]) -> int:
    caller, _ = detect_caller_role(session)
    is_gm = (caller == "GM") or (caller is None and norm_key(viewer) in ("gm", "omni"))

    target = normalize_role(args.to) if args.to else (caller if caller in MAJOR_POWERS else (viewer if viewer in MAJOR_POWERS else None))
    if not target or target not in MAJOR_POWERS:
        print("ERROR: Specify --to <MajorPower> (or run inside a Power AI pane).", file=sys.stderr)
        return 2

    if not is_gm:
        if caller and target != caller:
            print(f"ERROR: Fog-of-war / guardrail block: {caller} may only draw cards into its own hand.", file=sys.stderr)
            return 2
        if args.count < 1 or args.count > 2:
            print("ERROR: Power AIs may only self-draw 1–2 cards for Event effects (ask GM for larger draws).", file=sys.stderr)
            return 2
        if norm_key(args.deck) != "cards":
            print("ERROR: Power AIs may only self-draw from the main 'Cards' deck.", file=sys.stderr)
            return 2

    res = http_post_json(
        base_url,
        "/api/decks/draw",
        {"deck": args.deck, "count": int(args.count), "toSide": target, "actor": caller or target},
    )
    if args.json:
        print(json.dumps(res, indent=2))
        return 0

    print(f"Drew {args.count} card(s) from '{args.deck}' -> {target} hand.")
    _post_act_silent(base_url, caller or target, f"{target} drew {args.count} card(s) from {args.deck}.")

    # Show newly updated own hand when caller owns the hand
    if target == caller or (not is_gm and target == viewer):
        hdata = http_get_json(base_url, "/api/hand", {"side": target, "viewer": target})
        pieces = hdata.get("pieces") or []
        print(f"  {target} hand now has {len(pieces)} card(s): " + ", ".join(str(p.get("name") or p.get("basicName")) for p in pieces))
    return 0


# ==================== Reach & Spring Targets ====================

def cmd_reach(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    map_json = load_map_json()
    live_map = http_get_json(base_url, "/api/map", {"name": "Map", "viewer": viewer})
    decoded, _ = decode_spaces(live_map, map_json)
    sp_idx, _ = build_space_lookup(map_json)
    origin, _ = resolve_space_name(args.space, sp_idx)
    if not origin:
        print(f"ERROR: Unknown space '{args.space}'.", file=sys.stderr)
        return 2
    by_steps = compute_reach(decoded, origin, max_steps=max(1, int(args.steps)), allow_passes=not args.no_passes)
    if args.json:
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


def cmd_spring_targets(args: argparse.Namespace, base_url: str, viewer: str, session: dict, _sp: Optional[str]) -> int:
    power = normalize_role(args.power) if args.power else _resolve_actor(args, viewer, session)
    if power not in MAJOR_POWERS:
        print("ERROR: Specify --power <MajorPower> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    map_json = load_map_json()
    live_map = http_get_json(base_url, "/api/map", {"name": "Map", "viewer": viewer})
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    res = compute_spring_targets(decoded, sea_pieces, map_json, power, diplo)
    if args.json:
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


# ==================== March & Sail ====================

def cmd_march(args: argparse.Namespace, base_url: str, viewer: str, session: dict, sp: Optional[str]) -> int:
    power = normalize_role(args.power) if args.power else _resolve_actor(args, viewer, session)
    if not power or power not in POWERS:
        print("ERROR: Specify --power <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    caller, _ = detect_caller_role(session)
    actor = caller or power

    map_json = load_map_json()
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []

    leaders = split_csv_args(args.leaders if isinstance(args.leaders, list) else [args.leaders]) if args.leaders else None
    try:
        plan = plan_march(
            live_map,
            pool_pieces,
            map_json,
            power,
            args.origin,
            args.dest,
            unit_spec=args.units,
            leader_names=leaders,
            move_all=bool(args.all),
            actor=actor,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if plan["warnings"] and not args.force and not args.dry_run:
        # Warn clearly; block on severe formation-cap / solo-leader / pre-SL Electorate errors unless --force
        severe = [w for w in plan["warnings"] if "exceeds command cap" in w or "AUTO-CAPTURED" in w or "Rule 21.6:" in w]
        if severe:
            for w in plan["warnings"]:
                print(f"BLOCKED: {w}", file=sys.stderr)
            print("Re-run with --force to override if permitted by a special card/rule.", file=sys.stderr)
            return 2

    if args.dry_run:
        if args.json:
            print(json.dumps(plan, indent=2))
        else:
            print(f"[DRY-RUN] March {power}: {plan['origin']} -> {plan['dest']} ({plan['edgeType']}, {plan['cpCost']} CP)")
            print(f"  Force: {plan['movingTotal']} unit(s) {plan['movingCounts']} | leaders={plan['leaders']} | cap={plan['commandCap']}")
            print(f"  Outcome: {plan['outcome']} | ops={len(plan['actions'])}")
            for n in plan["notes"]:
                print(f"  Note: {n}")
            for w in plan["warnings"]:
                print(f"  WARN: {w}")
        return 0

    http_post_json(base_url, "/api/batch", {"actions": plan["actions"]})

    # Record CP & siege-start in impulse ledger
    cp_warn: Optional[str] = None
    cp_summary = ""
    if not args.free:
        def _upd(rt: dict) -> Tuple[dict, Optional[str]]:
            imp, w = record_impulse_cp(rt, power, plan["cpCost"])
            if plan["startsSiege"] and plan["dest"] not in imp["siegesStarted"]:
                imp["siegesStarted"].append(plan["dest"])
            return imp, w

        upd_res = update_impulse_runtime(sp, session, _upd)
        if upd_res:
            imp, cp_warn = upd_res
            if imp.get("cpBudget") is not None:
                cp_summary = f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"

    if args.json:
        print(json.dumps({**plan, "cpWarning": cp_warn}, indent=2))
        return 0

    u_desc = ", ".join(f"{v} {k}" for k, v in plan["movingCounts"].items()) or "0 units"
    ldr_desc = f" + {', '.join(plan['leaders'])}" if plan["leaders"] else ""
    print(f"Marched {power}: {plan['origin']} -> {plan['dest']} ({plan['edgeType']}, {plan['cpCost']} CP): {u_desc}{ldr_desc}{cp_summary}")
    for n in plan["notes"]:
        print(f"  Split: {n}")
    for w in plan["warnings"]:
        print(f"  WARN: {w}")
    if cp_warn:
        print(f"  WARN: {cp_warn}")

    oc = plan["outcome"]
    if oc == "siege_empty_fort":
        print(f"  Status: SIEGE STARTED on empty {plan['dstController']} fort {plan['dest']} (no separate siege marker needed in VASSAL; assault next impulse per Rule 15.1).")
    elif oc == "contested_fort":
        print(f"  Status: CONTESTED FORT ({plan['dstEnemyUnits']} defender(s) in {plan['dest']}) — check Field Battle or Withdrawal into Fortifications (siege started if defender withdraws).")
    elif oc == "field_battle":
        print(f"  Status: FIELD BATTLE in {plan['dest']} ({plan['dstEnemyUnits']} defender(s)) — run `./his battle {plan['dest']} --origin {plan['origin']}`.")
    elif oc == "unfortified_capture":
        print(f"  Status: UNFORTIFIED ENEMY SPACE ({plan['dstController']}) — flip control via `./his flip {plan['dest']} --control {power}` if you have LOC.")
    return 0


def cmd_sail(args: argparse.Namespace, base_url: str, viewer: str, session: dict, _sp: Optional[str]) -> int:
    power = normalize_role(args.power) if args.power else _resolve_actor(args, viewer, session)
    if not power or power not in POWERS:
        print("ERROR: Specify --power <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    caller, _ = detect_caller_role(session)
    actor = caller or power

    map_json = load_map_json()
    live_map = http_get_json(base_url, "/api/map", {"name": "Map", "viewer": viewer})
    leaders = split_csv_args(args.leaders if isinstance(args.leaders, list) else [args.leaders]) if args.leaders else None
    try:
        plan = plan_sail(
            live_map,
            map_json,
            power,
            args.origin,
            args.dest,
            count=args.count,
            unit_type=args.type,
            leader_names=leaders,
            move_all=bool(args.all),
            actor=actor,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if args.dry_run:
        if args.json:
            print(json.dumps(plan, indent=2))
        else:
            print(f"[DRY-RUN] Sail {power}: {plan['origin']} -> {plan['dest']} ({plan['shipsMoved']} ship(s) {plan['shipKinds']}, leaders={plan['leadersMoved']})")
            for w in plan["warnings"]:
                print(f"  WARN: {w}")
        return 0

    http_post_json(base_url, "/api/batch", {"actions": plan["actions"]})
    if args.json:
        print(json.dumps(plan, indent=2))
        return 0
    print(f"Sailed {power}: {plan['origin']} -> {plan['dest']} ({plan['shipsMoved']} ship(s) {plan['shipKinds']}" + (f", leaders={plan['leadersMoved']}" if plan["leadersMoved"] else "") + ").")
    print("  Note: 1 CP Naval Move moves ALL your naval units this action (Rule 16.1).")
    for w in plan["warnings"]:
        print(f"  WARN: {w}")
    return 0


# ==================== Battle, Assault & Piracy ====================

def cmd_battle(args: argparse.Namespace, base_url: str, viewer: str, session: dict, _sp: Optional[str]) -> int:
    attacker = normalize_role(args.attacker) if args.attacker else _resolve_actor(args, viewer, session)
    if attacker not in POWERS:
        print("ERROR: Specify --attacker <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    map_json = load_map_json()
    live_map = http_get_json(base_url, "/api/map", {"name": "Map", "viewer": viewer})
    try:
        info = compute_field_battle(
            live_map,
            map_json,
            args.space,
            attacker,
            origin=args.origin,
            att_mod=int(args.att_mod),
            def_mod=int(args.def_mod),
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    roll_res: Optional[dict] = None
    if args.roll:
        if info["attDice"] <= 0 or info["defDice"] <= 0:
            print("ERROR: Both sides must have >0 dice to roll a Field Battle.", file=sys.stderr)
            return 2
        def_actor = info["primaryDefender"] if info["primaryDefender"] in MAJOR_POWERS else "GM"
        lbl = f"Field Battle at {info['space']}"
        r_att = http_post_json(base_url, "/api/dice/roll", {"actor": info["attacker"], "count": info["attDice"], "label": f"{lbl} — {info['attacker']}"})
        r_def = http_post_json(base_url, "/api/dice/roll", {"actor": def_actor, "count": info["defDice"], "label": f"{lbl} — {info['primaryDefender']}"})
        d_att = _parse_dice_results(r_att.get("newLogLines") or [])
        d_def = _parse_dice_results(r_def.get("newLogLines") or [])
        h_att = sum(1 for x in d_att if x >= 5)
        h_def = sum(1 for x in d_def if x >= 5)
        winner = info["attacker"] if h_att > h_def else info["primaryDefender"]
        roll_res = {"attRolls": d_att, "attHits": h_att, "defRolls": d_def, "defHits": h_def, "winner": winner}

    if args.json:
        print(json.dumps({**info, "roll": roll_res}, indent=2))
        return 0

    af, df = info["attForces"], info["defForces"]
    print(f"=== Field Battle: {info['space']} ===")
    print(f"  Attacker ({', '.join(info['attPowers'])}): {af['total']} unit(s) (reg={af['regulars']}, merc={af['mercs']}, cav={af['cavalry']}) + ldr={af['bestBattle']} + mod={info['attMod']:+d} => {info['attDice']}d6 (cap={af['commandCap']})")
    print(f"  Defender ({', '.join(info['defPowers'])}): {df['total']} unit(s) (reg={df['regulars']}, merc={df['mercs']}, cav={df['cavalry']}) + ldr={df['bestBattle']} + 1 def + mod={info['defMod']:+d} => {info['defDice']}d6 (uncapped, wins ties)")
    print(f"  Retreats: Attacker -> {', '.join(info['attRetreat'])} | Defender -> {', '.join(info['defRetreats']) or 'NONE (ELIMINATED & LEADERS CAPTURED!)'}")
    for w in info["warnings"]:
        print(f"  WARN: {w}")
    if roll_res:
        print(f"  Roll Attacker ({info['attDice']}d6): {roll_res['attRolls']} -> {roll_res['attHits']} hit(s) (defender takes {roll_res['attHits']} loss(es))")
        print(f"  Roll Defender ({info['defDice']}d6): {roll_res['defRolls']} -> {roll_res['defHits']} hit(s) (attacker takes {roll_res['defHits']} loss(es))")
        print(f"  Winner: {roll_res['winner']} (ties go to defender). Apply simultaneous losses with `./his adjust` and retreat loser.")
    return 0


def cmd_assault(args: argparse.Namespace, base_url: str, viewer: str, session: dict, sp: Optional[str]) -> int:
    attacker = normalize_role(args.attacker) if args.attacker else _resolve_actor(args, viewer, session)
    if attacker not in POWERS:
        print("ERROR: Specify --attacker <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2

    map_json = load_map_json()
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards"})
    live_map = state["maps"]["Map"]
    gp = state.get("globalProperties") or {}
    sl_active = str(gp.get("SLeague") or "no").lower() not in ("no", "false", "0", "")

    sieges_started: List[str] = []
    if sp:
        try:
            rt = load_runtime(sp, session)
            imp = rt.get("impulse") or {}
            if imp.get("power") == attacker:
                sieges_started = list(imp.get("siegesStarted") or [])
        except Exception:
            pass

    try:
        info = compute_assault(
            live_map,
            map_json,
            args.space,
            attacker,
            schmalkaldic_active=sl_active,
            sieges_started_this_impulse=sieges_started,
            att_mod=int(args.att_mod),
            def_mod=int(args.def_mod),
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if not info["legal"] and args.roll and not args.force:
        for b in info["blockers"]:
            print(f"BLOCKED: {b}", file=sys.stderr)
        print("Re-run with --force only if permitted by a special event (e.g. Roxelana / Scots Raid).", file=sys.stderr)
        return 2

    roll_res: Optional[dict] = None
    captured = False
    if args.roll:
        if info["attDice"] <= 0:
            print("ERROR: Attacker has 0 assault dice (remember cavalry roll 0 assault dice!).", file=sys.stderr)
            return 2
        lbl = f"Siege Assault at {info['space']}"
        r_att = http_post_json(base_url, "/api/dice/roll", {"actor": info["attacker"], "count": info["attDice"], "label": f"{lbl} — {info['attacker']}"})
        d_att = _parse_dice_results(r_att.get("newLogLines") or [])
        h_att = sum(1 for x in d_att if x >= 5)
        d_def: List[int] = []
        h_def = 0
        if info["defDice"] > 0:
            def_side = info["defPowers"][0] if info["defPowers"] else info["controller"]
            def_actor = def_side if def_side in MAJOR_POWERS else "GM"
            r_def = http_post_json(base_url, "/api/dice/roll", {"actor": def_actor, "count": info["defDice"], "label": f"{lbl} — {def_side}"})
            d_def = _parse_dice_results(r_def.get("newLogLines") or [])
            h_def = sum(1 for x in d_def if x >= 5)

        def_eliminated = (h_att >= 1) if info["emptyFort"] else (h_att >= info["defForces"]["total"])
        att_survives = (info["attForces"]["total"] - h_def) > 0
        falls = def_eliminated and att_survives
        roll_res = {
            "attRolls": d_att,
            "attHits": h_att,
            "defRolls": d_def,
            "defHits": h_def,
            "fortFalls": falls,
        }
        update_impulse_runtime(sp, session, lambda rt: record_impulse_cp(rt, attacker, 1))

        if falls and args.capture:
            if info["key"]:
                plan = plan_key_capture(live_map, state["maps"]["Power Cards"], map_json, info["space"], attacker, actor=attacker)
                if plan["actions"]:
                    http_post_json(base_url, "/api/batch", {"actions": plan["actions"]})
                    captured = True
            else:
                decoded, _ = decode_spaces(live_map, map_json)
                hid = decoded[info["space"]].get("hexMarkerId")
                cmd = (POWERS.get(attacker) or {}).get("controlCommand")
                if hid and cmd:
                    http_post_json(base_url, "/api/pieces/command", {"pieceId": hid, "command": cmd, "actor": attacker})
                    captured = True

    if args.json:
        print(json.dumps({**info, "roll": roll_res, "captured": captured}, indent=2))
        return 0

    af, df = info["attForces"], info["defForces"]
    garr_lbl = "EMPTY FORT" if info["emptyFort"] else f"{df['total']} garrison"
    print(f"=== Siege Assault: {info['space']} ({garr_lbl}) ===")
    print(f"  LOC:      {'OK (' + ' -> '.join(info['loc']['path']) + ')' if info['loc']['hasLoc'] else 'FAILED — ' + info['loc'].get('reason', '')}")
    if info["portBlockade"]["isPort"]:
        print(f"  Blockade: {'BLOCKED — ' if info['portBlockade']['blocked'] else 'OK — '}{info['portBlockade']['detail']}")
    print(f"  Attacker ({attacker}): {af['nonCavalry']} non-cav ({af['cavalry']} cav=0d) + ldr={af['bestBattle']} => {info['attDice']}d6")
    if info["defDice"] > 0:
        print(f"  Defender ({', '.join(info['defPowers'])}): {df['total']} unit(s) + ldr={df['bestBattle']} + 1 def => {info['defDice']}d6")
    for b in info["blockers"]:
        print(f"  BLOCKER: {b}")
    for w in info["warnings"]:
        print(f"  WARN: {w}")
    if roll_res:
        print(f"  Roll Attacker ({info['attDice']}d6): {roll_res['attRolls']} -> {roll_res['attHits']} hit(s)")
        if info["defDice"] > 0:
            print(f"  Roll Defender ({info['defDice']}d6): {roll_res['defRolls']} -> {roll_res['defHits']} hit(s)")
        if roll_res["fortFalls"]:
            print(f"  RESULT: {info['space']} FALLS to {attacker}!" + (" (Control/Key captured!)" if captured else f" Run `./his {'capture-key' if info['key'] else 'flip'} {info['space']}` & apply casualties."))
        else:
            print("  RESULT: Assault repulsed — apply casualties (`./his adjust`) and check Rule 15.3 siege outnumbering.")
    return 0


def cmd_piracy(args: argparse.Namespace, base_url: str, viewer: str, session: dict, sp: Optional[str]) -> int:
    target = normalize_power(args.target)
    if not target:
        print(f"ERROR: Unknown target power '{args.target}'.", file=sys.stderr)
        return 2
    map_json = load_map_json()
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map"})
    live_map = state["maps"]["Map"]
    gp = state.get("globalProperties") or {}
    try:
        info = compute_piracy_combat(live_map, map_json, args.sea_zone, target, global_props=gp)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    roll_res: Optional[dict] = None
    if args.roll:
        anti_dice = int(info["antiPiracyDice"])
        pir_dice = int(info["piracyDice"])
        d_anti: List[int] = []
        h_anti = 0
        if anti_dice > 0:
            def_actor = target if target in MAJOR_POWERS else "GM"
            r_anti = http_post_json(base_url, "/api/dice/roll", {"actor": def_actor, "count": anti_dice, "label": f"Anti-Piracy in {info['seaZone']} ({target})"})
            d_anti = _parse_dice_results(r_anti.get("newLogLines") or [])
            h_anti = sum(1 for x in d_anti if x >= 5)
        surviving_dice = max(0, pir_dice - h_anti)
        d_pir: List[int] = []
        h_pir = 0
        if surviving_dice > 0:
            r_pir = http_post_json(base_url, "/api/dice/roll", {"actor": "Ottoman", "count": surviving_dice, "label": f"Ottoman Piracy in {info['seaZone']} vs {target}"})
            d_pir = _parse_dice_results(r_pir.get("newLogLines") or [])
            h_pir = sum(1 for x in d_pir if x >= 5)
        roll_res = {"antiRolls": d_anti, "antiHits": h_anti, "survivingPiracyDice": surviving_dice, "piracyRolls": d_pir, "piracyHits": h_pir}
        update_impulse_runtime(sp, session, lambda rt: record_impulse_cp(rt, "Ottoman", 2))

    if args.json:
        print(json.dumps({**info, "roll": roll_res}, indent=2))
        return 0

    print(f"=== Ottoman Piracy: {info['seaZone']} vs {target} ===")
    print(f"  Anti-Piracy ({target}): {info['antiPiracyDice']}d6 ({', '.join(info['antiPiracySources']) or 'none'})")
    ldrs = ", ".join(f"{l['name']}(+{l['piracy']})" for l in info["ottomanLeaders"]) or "none"
    print(f"  Ottoman Piracy: {info['corsairs']} corsair(s) | leaders={ldrs} => {info['piracyDice']}d6 | Piracy VP={info['currentPiracyVP']}/10")
    if roll_res:
        print(f"  Anti-Piracy Roll: {roll_res['antiRolls']} -> {roll_res['antiHits']} hit(s) (eliminate {roll_res['antiHits']} corsair(s))")
        print(f"  Piracy Roll ({roll_res['survivingPiracyDice']}d6): {roll_res['piracyRolls']} -> {roll_res['piracyHits']} hit(s)!")
        if roll_res["piracyHits"] > 0:
            print(f"  Target ({target}) must satisfy {roll_res['piracyHits']} piracy hit(s): +1 Piracy VP (max {info['vpCapRemaining']} left), give 1 random card, or eliminate 1 squadron in/bordering {info['seaZone']}.")
    return 0


# ==================== Track Adjustments ====================

TRACK_SPECS: Dict[str, dict] = {
    "chateaux": {"kind": "cmd", "piece": "Chateaux VP", "prop": "ChateauxVP", "inc": "Add VP", "dec": "Remove VP", "min": 0, "max": 6},
    "piracy": {"kind": "cmd", "piece": "Piracy VP", "prop": "PiracyVP", "inc": "Add VP", "dec": "Remove VP", "min": 0, "max": 10},
    "stpeters-cp": {"kind": "cmd", "piece": "St. Peter's CP", "prop": "StPetersCP", "inc": "Add CP", "dec": "Subtract CP", "min": 0, "max": 5},
    "stpeters-vp": {"kind": "cmd", "piece": "St. Peter's VP", "prop": "StPetersVP", "inc": "Add VP", "dec": "Remove VP", "min": 0, "max": 5},
    "german-nt": {"kind": "region", "piece": "German New Testament", "prop": "GermanNTCP", "zone": "New Testament", "min": 0, "max": 6},
    "english-nt": {"kind": "region", "piece": "English New Testament", "prop": "EnglishNTCP", "zone": "New Testament", "min": 0, "max": 6},
    "french-nt": {"kind": "region", "piece": "French New Testament", "prop": "FrenchNTCP", "zone": "New Testament", "min": 0, "max": 6},
    "german-bible": {"kind": "region", "piece": "German Bible", "prop": "GermanBibleCP", "zone": "Bibles", "min": 0, "max": 10},
    "english-bible": {"kind": "region", "piece": "English Bible", "prop": "EnglishBibleCP", "zone": "Bibles", "min": 0, "max": 10},
    "french-bible": {"kind": "region", "piece": "French Bible", "prop": "FrenchBibleCP", "zone": "Bibles", "min": 0, "max": 10},
}


def cmd_track(args: argparse.Namespace, base_url: str, viewer: str, session: dict, _sp: Optional[str]) -> int:
    key = norm_key(args.name).replace(" ", "-").replace("_", "-")
    aliases = {
        "chateau": "chateaux",
        "chateaux-vp": "chateaux",
        "piracy-vp": "piracy",
        "stpeters": "stpeters-cp",
        "st-peters": "stpeters-cp",
        "st-peters-cp": "stpeters-cp",
        "st-peters-vp": "stpeters-vp",
    }
    key = aliases.get(key, key)
    spec = TRACK_SPECS.get(key)
    if not spec:
        print(f"ERROR: Unknown track '{args.name}'. Valid: {', '.join(sorted(TRACK_SPECS))}.", file=sys.stderr)
        return 2

    raw_val = str(args.change).strip()
    is_abs = raw_val.startswith("=")
    try:
        num = int(raw_val[1:] if is_abs else raw_val)
    except ValueError:
        print(f"ERROR: Track change must be +N, -N, or =N (got '{args.change}').", file=sys.stderr)
        return 2

    actor = _resolve_actor(args, viewer, session)
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Power Cards"})
    gp = state.get("globalProperties") or {}
    cur_val = int(gp.get(spec["prop"]) or 0)
    new_val = num if is_abs else (cur_val + num)
    new_val = max(spec["min"], min(spec["max"], new_val))
    delta = new_val - cur_val

    pc_pieces = (state["maps"].get("Power Cards") or {}).get("pieces") or []
    piece = next((p for p in pc_pieces if norm_key(str(p.get("basicName") or "")) == norm_key(spec["piece"])), None)

    actions: List[dict] = []
    if spec["kind"] == "cmd" and piece is not None and delta != 0:
        cmd_name = spec["inc"] if delta > 0 else spec["dec"]
        for _ in range(abs(delta)):
            actions.append({"op": "command", "pieceId": piece["id"], "command": cmd_name, "actor": actor})
    elif spec["kind"] == "region" and piece is not None:
        actions.append({"op": "move", "pieceId": piece["id"], "map": "Power Cards", "region": str(new_val), "actor": actor})
        actions.append({"op": "prop", "name": spec["prop"], "value": new_val})
    else:
        actions.append({"op": "prop", "name": spec["prop"], "value": new_val})

    if args.dry_run:
        print(f"[DRY-RUN] track {key}: {cur_val} -> {new_val} (delta={delta:+d}, {len(actions)} op(s))")
        return 0

    for act in actions:
        if act["op"] == "prop":
            http_post_json(base_url, "/api/properties/set", {"name": act["name"], "value": act["value"]})
        elif act["op"] == "command":
            http_post_json(base_url, "/api/pieces/command", {"pieceId": act["pieceId"], "command": act["command"], "actor": actor})
        elif act["op"] == "move":
            http_post_json(base_url, "/api/pieces/move", {"pieceId": act["pieceId"], "map": act["map"], "region": act["region"], "actor": actor})

    print(f"Track '{key}' ({spec['prop']}): {cur_val} -> {new_val} (delta={delta:+d}).")
    return 0


# ==================== End-of-Turn Automation (VP Audit, New World, Turn Advance) ====================

def cmd_vp_audit(args: argparse.Namespace, base_url: str, viewer: str, _session: dict, _sp: Optional[str]) -> int:
    map_json = load_map_json()
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards,Religion"})
    audit = compute_vp_audit(state, map_json)
    if args.json:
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


def _parse_nw_assignments(raw_values: Optional[List[str]]) -> Tuple[Dict[str, str], Optional[str]]:
    """Parse repeatable/CSV `--explorer` / `--conquistador` specs (`Power=Name` or bare `Name`)."""
    by_power: Dict[str, str] = {}
    bare: Optional[str] = None
    for tok in split_csv_args(raw_values or []):
        if "=" in tok:
            raw_p, raw_nm = tok.split("=", 1)
            pwr = normalize_power(raw_p.strip())
            if pwr:
                by_power[pwr] = raw_nm.strip()
        else:
            bare = tok.strip()
    return by_power, bare


def _assign_nw_voyages(
    plan: dict,
    exp_by_p: Dict[str, str],
    exp_bare: Optional[str],
    conq_by_p: Dict[str, str],
    conq_bare: Optional[str],
    *,
    auto_draw: bool,
) -> Tuple[List[dict], List[dict]]:
    """Resolve Explorer/Conquistador assignments & sort into Rule 20.2 / 20.3 resolution order."""
    nw_tbl = plan["tables"]
    explorers_tbl = nw_tbl.get("explorers") or {}
    conq_tbl = nw_tbl.get("conquistadors") or {}
    avail_exp = {p: list(items) for p, items in (plan.get("availableExplorers") or {}).items()}
    avail_conq = {p: list(items) for p, items in (plan.get("availableConquistadors") or {}).items()}
    cabots = plan.get("cabotPieces") or {}
    all_exp_pieces = plan.get("explorerPieces") or []

    def _lookup_rating(tbl_map: dict, pwr: str, nm: str) -> Tuple[str, int]:
        for k, v in (tbl_map.get(pwr) or {}).items():
            if norm_key(k) == norm_key(nm):
                return k, int(v)
        return nm, 0

    assigned_exps: List[dict] = []
    for exp in plan["explorations"]:
        pwr = exp["power"]
        piece_obj: Optional[dict] = None
        drawn_randomly = False

        if exp.get("isCabot"):
            chosen_name = "Cabot"
            piece_obj = cabots.get(pwr) or (
                {"name": "Cabot", "power": pwr, "rating": 1, "id": exp["id"], "commands": exp.get("commands") or []}
                if exp.get("explorerPieceId")
                else None
            )
        else:
            chosen_name = exp_by_p.get(pwr) or exp_bare or exp.get("drawnExplorer") or ""
            if chosen_name:
                # Find matching piece in available pool, Cabot pool, or anywhere on Map
                if norm_key(chosen_name) == "cabot":
                    piece_obj = cabots.get(pwr)
                else:
                    pool = avail_exp.get(pwr) or []
                    for idx, cand in enumerate(pool):
                        if norm_key(cand["name"]) == norm_key(chosen_name):
                            piece_obj = pool.pop(idx)
                            break
                    if piece_obj is None:
                        piece_obj = next(
                            (c for c in all_exp_pieces if c["power"] == pwr and norm_key(c["name"]) == norm_key(chosen_name)),
                            None,
                        )
            elif auto_draw:
                pool = avail_exp.get(pwr) or []
                if pool:
                    picked_idx = secrets.randbelow(len(pool))
                    piece_obj = pool.pop(picked_idx)
                    chosen_name = piece_obj["name"]
                    drawn_randomly = True

        if piece_obj is not None:
            leader_lbl = piece_obj["name"]
            rating = int(piece_obj["rating"])
            piece_id = piece_obj["id"]
            piece_cmds = list(piece_obj.get("commands") or [])
        elif chosen_name:
            leader_lbl, rating = _lookup_rating(explorers_tbl, pwr, chosen_name)
            piece_id = exp.get("explorerPieceId")
            piece_cmds = list(exp.get("commands") or [])
        else:
            leader_lbl = exp["name"]
            rating = int(exp.get("drawnRating") or 0)
            piece_id = exp.get("explorerPieceId")
            piece_cmds = list(exp.get("commands") or [])

        assigned_exps.append({
            **exp,
            "leader": leader_lbl,
            "rating": rating,
            "pieceId": piece_id,
            "pieceCommands": piece_cmds,
            "drawnRandomly": drawn_randomly,
        })

    # Rule 20.2 resolution order: highest Explorer rating first; ties: England -> France -> Hapsburgs
    exp_tie_order = {"England": 0, "France": 1, "Hapsburgs": 2}
    assigned_exps.sort(key=lambda e: (-int(e["rating"]), exp_tie_order.get(e["power"], 9), str(e["id"])))

    assigned_conqs: List[dict] = []
    for conq in plan["conquests"]:
        pwr = conq["power"]
        chosen_name = conq_by_p.get(pwr) or conq_bare or conq.get("drawnConquistador") or ""
        piece_obj = None
        drawn_randomly = False

        if chosen_name:
            pool = avail_conq.get(pwr) or []
            for idx, cand in enumerate(pool):
                if norm_key(cand["name"]) == norm_key(chosen_name):
                    piece_obj = pool.pop(idx)
                    break
        elif auto_draw:
            pool = avail_conq.get(pwr) or []
            if pool:
                picked_idx = secrets.randbelow(len(pool))
                piece_obj = pool.pop(picked_idx)
                chosen_name = piece_obj["name"]
                drawn_randomly = True

        if piece_obj is not None:
            leader_lbl = piece_obj["name"]
            rating = int(piece_obj["rating"])
            piece_id = piece_obj["id"]
            piece_cmds = list(piece_obj.get("commands") or [])
        elif chosen_name:
            leader_lbl, rating = _lookup_rating(conq_tbl, pwr, chosen_name)
            piece_id = conq.get("conqPieceId")
            piece_cmds = list(conq.get("commands") or [])
        else:
            leader_lbl = conq["name"]
            rating = int(conq.get("drawnRating") or 0)
            piece_id = conq.get("conqPieceId")
            piece_cmds = list(conq.get("commands") or [])

        assigned_conqs.append({
            **conq,
            "leader": leader_lbl,
            "rating": rating,
            "pieceId": piece_id,
            "pieceCommands": piece_cmds,
            "drawnRandomly": drawn_randomly,
        })

    # Rule 20.3 resolution order: Hapsburgs -> England -> France
    conq_order = {"Hapsburgs": 0, "England": 1, "France": 2}
    assigned_conqs.sort(key=lambda c: (conq_order.get(c["power"], 9), str(c["id"])))
    return assigned_exps, assigned_conqs


def cmd_new_world(args: argparse.Namespace, base_url: str, viewer: str, session: dict, sp: Optional[str]) -> int:
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map"})
    commands_by_id: Dict[str, List[str]] = {}
    try:
        cmd_map = http_get_json(
            base_url,
            "/api/map",
            {
                "name": "Map",
                "viewer": viewer,
                "locations": "Crossing Atlantic,Seville,Corunna",
                "includeCommands": "true",
            },
        )
        for pc in cmd_map.get("pieces") or []:
            pid = pc.get("id")
            if pid:
                commands_by_id[pid] = [str(c.get("name") or "") for c in (pc.get("commands") or []) if c.get("name")]
    except Exception:
        pass

    plan = compute_new_world_plan(state, commands_by_id=commands_by_id)
    nw_tbl = plan["tables"]
    has_smallpox = any("smallpox" in m.lower() for m in plan["modifiers"])
    has_mercator = any("mercator" in m.lower() for m in plan["modifiers"]) or bool(getattr(args, "mercator", False))

    # Circumnavigation roll helper (`--circumnavigate [Power=]Explorer`)
    circ_spec = getattr(args, "circumnavigate", None)
    if circ_spec:
        update_impulse_runtime(sp, session, lambda rt: transition_runtime_phase(rt, "newworld"))
        if "=" in circ_spec:
            raw_p, raw_nm = circ_spec.split("=", 1)
            pwr = normalize_power(raw_p.strip()) or raw_p.strip()
            exp_name = raw_nm.strip()
        else:
            pwr = ""
            exp_name = circ_spec.strip()
        piece_obj = next(
            (
                c
                for c in (plan.get("explorerPieces") or [])
                if norm_key(c["name"]) == norm_key(exp_name) and (not pwr or c["power"] == pwr)
            ),
            None,
        )
        if piece_obj:
            pwr = piece_obj["power"]
            exp_name = piece_obj["name"]
            rating = int(piece_obj["rating"])
            piece_id = piece_obj["id"]
            piece_cmds = list(piece_obj.get("commands") or [])
            if not piece_cmds and piece_id:
                try:
                    detail = http_get_json(base_url, "/api/piece", {"id": piece_id, "viewer": viewer})
                    piece_cmds = [str(c.get("name") or "") for c in ((detail.get("piece") or detail).get("commands") or []) if c.get("name")]
                except Exception:
                    pass
        else:
            rating = 0
            piece_id = None
            piece_cmds = []
            for mp, tbl_e in (nw_tbl.get("explorers") or {}).items():
                if pwr and mp != pwr:
                    continue
                for k, v in tbl_e.items():
                    if norm_key(k) == norm_key(exp_name):
                        pwr = mp
                        exp_name = k
                        rating = int(v)
                        break

        mod = int(args.mod) + (2 if has_mercator else 0)
        r = http_post_json(
            base_url,
            "/api/dice/roll",
            {"actor": pwr if pwr in MAJOR_POWERS else "GM", "count": 2, "label": f"Circumnavigation — {pwr or '?'} ({exp_name})"},
        )
        dice = _parse_dice_results(r.get("newLogLines") or [])
        total = sum(dice[:2]) + rating + mod
        outcome = resolve_new_world_outcome(
            "circumnavigation",
            total,
            set(plan["claimedDiscoveries"].keys()),
            piece_commands=piece_cmds,
            tables={"newWorld": nw_tbl},
        )
        res = {
            "type": "circumnavigation",
            "power": pwr or "?",
            "leader": exp_name,
            "pieceId": piece_id,
            "dice": dice[:2],
            "rating": rating,
            "mod": mod,
            "total": total,
            "outcome": outcome,
        }
        if args.json:
            print(json.dumps(res, indent=2))
            return 0
        print("=== Circumnavigation Roll (Rule 20.2; never includes -1 Uncharted) ===")
        print(f"  [CIRCUMNAV] {res['power']} ({exp_name}): 2d6={dice[:2]} + rating({rating:+d}) + mod({mod:+d}) = {total} -> {outcome['summary']}")
        if piece_id and outcome.get("command"):
            if outcome["status"] in ("circumnavigated", "circumnavigated_card"):
                print(f"    Apply: `./his command {piece_id} \"{outcome['command']}\"`")
            else:
                print(f"    Apply (only if he did NOT claim Pacific Strait): `./his command {piece_id} \"{outcome['command']}\"`")
        if outcome.get("drawCard") and pwr in MAJOR_POWERS:
            print(f"    Spice cargo bonus: `./his draw 1 --to {pwr}`")
        return 0

    exp_by_p, exp_bare = _parse_nw_assignments(getattr(args, "explorer", None))
    conq_by_p, conq_bare = _parse_nw_assignments(getattr(args, "conquistador", None))
    do_draw = bool(getattr(args, "draw", False))
    do_roll = bool(args.roll)

    if do_draw or do_roll:
        update_impulse_runtime(sp, session, lambda rt: transition_runtime_phase(rt, "newworld"))

    assigned_exps: List[dict] = []
    assigned_conqs: List[dict] = []
    roll_outputs: List[dict] = []

    if do_draw or do_roll:
        assigned_exps, assigned_conqs = _assign_nw_voyages(
            plan, exp_by_p, exp_bare, conq_by_p, conq_bare, auto_draw=True
        )

    if do_roll:
        claimed_disc: Set[str] = set(plan["claimedDiscoveries"].keys())
        claimed_conq: Set[str] = set(plan["claimedConquests"].keys())
        flipped_uncharted: Set[str] = set()

        for exp in assigned_exps:
            pwr = exp["power"]
            mod = int(args.mod)
            uncharted_applies = bool(exp.get("uncharted")) and (pwr not in flipped_uncharted)
            if uncharted_applies:
                mod -= 1
                flipped_uncharted.add(pwr)
            if has_mercator:
                mod += 2
            rating = int(exp["rating"])
            leader_lbl = exp["leader"]
            r = http_post_json(
                base_url,
                "/api/dice/roll",
                {"actor": pwr if pwr in MAJOR_POWERS else "GM", "count": 2, "label": f"New World Exploration — {pwr} ({leader_lbl})"},
            )
            dice = _parse_dice_results(r.get("newLogLines") or [])
            total = sum(dice[:2]) + rating + mod
            outcome = resolve_new_world_outcome(
                "exploration",
                total,
                claimed_disc,
                piece_commands=exp.get("pieceCommands"),
                tables={"newWorld": nw_tbl},
            )
            if outcome.get("claimedProp"):
                claimed_disc.add(str(outcome["claimedProp"]))
            roll_outputs.append({
                "type": "exploration",
                "power": pwr,
                "leader": leader_lbl,
                "pieceId": exp.get("pieceId"),
                "markerId": exp.get("id"),
                "unchartedApplied": uncharted_applies,
                "chartsCmd": exp.get("chartsCmd"),
                "dice": dice[:2],
                "rating": rating,
                "mod": mod,
                "total": total,
                "outcome": outcome["summary"],
                "detail": outcome,
            })

        for conq in assigned_conqs:
            pwr = conq["power"]
            mod = int(args.mod) + (2 if has_smallpox else 0)
            rating = int(conq["rating"])
            leader_lbl = conq["leader"]
            r = http_post_json(
                base_url,
                "/api/dice/roll",
                {"actor": pwr if pwr in MAJOR_POWERS else "GM", "count": 2, "label": f"New World Conquest — {pwr} ({leader_lbl})"},
            )
            dice = _parse_dice_results(r.get("newLogLines") or [])
            total = sum(dice[:2]) + rating + mod
            outcome = resolve_new_world_outcome(
                "conquest",
                total,
                claimed_conq,
                piece_commands=conq.get("pieceCommands"),
                tables={"newWorld": nw_tbl},
            )
            if outcome.get("claimedProp"):
                claimed_conq.add(str(outcome["claimedProp"]))
            roll_outputs.append({
                "type": "conquest",
                "power": pwr,
                "leader": leader_lbl,
                "pieceId": conq.get("pieceId"),
                "markerId": conq.get("id"),
                "dice": dice[:2],
                "rating": rating,
                "mod": mod,
                "total": total,
                "outcome": outcome["summary"],
                "detail": outcome,
            })

    if args.json:
        print(
            json.dumps(
                {
                    **plan,
                    "tables": None,
                    "drawnExplorations": assigned_exps if (do_draw or do_roll) else None,
                    "drawnConquests": assigned_conqs if (do_draw or do_roll) else None,
                    "rolls": roll_outputs,
                },
                indent=2,
            )
        )
        return 0

    print("=== Phase 8: New World Status ===")
    print(
        "  Explorations underway: "
        + (
            ", ".join(
                f"{e['power']}:{e['name']} (id={e['id']}{', -1 Uncharted' if e['uncharted'] else ', 0 Charts Available'})"
                for e in plan["explorations"]
            )
            or "(none)"
        )
    )
    print(
        "  Conquests underway:    "
        + (", ".join(f"{c['power']}:{c['name']} (id={c['id']})" for c in plan["conquests"]) or "(none)")
    )
    print("  Active Colonies:       " + (", ".join(f"{c['name']}@{c['location']}" for c in plan["colonies"]) or "(none)"))
    if plan["modifiers"]:
        print("  Active Modifiers:      " + ", ".join(plan["modifiers"]))
    if plan["claimedDiscoveries"]:
        print("  Claimed Discoveries:   " + ", ".join(f"{k}={v}" for k, v in plan["claimedDiscoveries"].items()))
    if plan["claimedConquests"]:
        print("  Claimed Conquests:     " + ", ".join(f"{k}={v}" for k, v in plan["claimedConquests"].items()))

    # Show live unplaced Explorer / Conquistador pools
    exp_pools = plan.get("availableExplorers") or {}
    conq_pools = plan.get("availableConquistadors") or {}
    if any(exp_pools.values()):
        print("  Available Explorers:")
        for mp in ("Hapsburgs", "England", "France"):
            items = exp_pools.get(mp) or []
            if items:
                s = ", ".join(f"{x['name']}({x['rating']:+d}, id={x['id']})" for x in items)
                print(f"    {mp:<10}: {s}")
    if any(conq_pools.values()):
        print("  Available Conquistadors:")
        for mp in ("Hapsburgs", "England", "France"):
            items = conq_pools.get(mp) or []
            if items:
                s = ", ".join(f"{x['name']}({x['rating']:+d}, id={x['id']})" for x in items)
                print(f"    {mp:<10}: {s}")

    if do_draw and not do_roll:
        print("\n=== Random Draw & Resolution Order (Rules 20.2-20.3) ===")
        for idx, e in enumerate(assigned_exps, start=1):
            un_s = " | -1 Uncharted" if e["uncharted"] else " | 0 Charts Available"
            tag = " [drawn]" if e.get("drawnRandomly") else ""
            pid_s = f" piece={e['pieceId']}" if e.get("pieceId") else ""
            print(f"  {idx}. [EXPLORATION] {e['power']:<10} {e['leader']} ({e['rating']:+d}){tag}{un_s} | marker={e['id']}{pid_s}")
        for idx, c in enumerate(assigned_conqs, start=1):
            tag = " [drawn]" if c.get("drawnRandomly") else ""
            pid_s = f" piece={c['pieceId']}" if c.get("pieceId") else ""
            print(f"  {idx}. [CONQUEST]    {c['power']:<10} {c['leader']} ({c['rating']:+d}){tag} | marker={c['id']}{pid_s}")
        cmd_parts = ["./his new-world --roll"]
        non_cabot_exps = [e for e in assigned_exps if not e.get("isCabot")]
        if non_cabot_exps:
            cmd_parts.append("--explorer " + ",".join(f"{e['power']}={e['leader']}" for e in non_cabot_exps))
        if assigned_conqs:
            cmd_parts.append("--conquistador " + ",".join(f"{c['power']}={c['leader']}" for c in assigned_conqs))
        print("\n  Next: `" + " ".join(cmd_parts) + "`")
    elif roll_outputs:
        print("\n=== New World Rolls ===")
        for ro in roll_outputs:
            det = ro["detail"]
            print(f"  [{ro['type'].upper()}] {ro['power']} ({ro['leader']}): 2d6={ro['dice']} + rating({ro['rating']:+d}) + mod({ro['mod']:+d}) = {ro['total']} -> {ro['outcome']}")
            pid = ro.get("pieceId")
            mid = ro.get("markerId")
            if ro["type"] == "exploration" and ro.get("unchartedApplied") and ro.get("chartsCmd") and mid:
                print(f"    Flip marker: `./his command {mid} \"{ro['chartsCmd']}\"` (then `./his delete {mid}` when cleared)")
            elif mid and mid != pid:
                print(f"    Clear underway marker: `./his delete {mid}`")
            if det.get("choice"):
                for opt in det.get("choices") or []:
                    cmd_hint = f"`./his command {pid} \"{opt['command']}\"`" if (pid and opt.get("command")) else "(no command needed)"
                    extra = f" then `./his new-world --circumnavigate {ro['power']}={ro['leader']}`" if opt.get("circumnavigate") else ""
                    print(f"    Option: {opt['label']} -> {cmd_hint}{extra}")
            elif det.get("command") and pid:
                print(f"    Apply:  `./his command {pid} \"{det['command']}\"`")
            elif det.get("status") == "none":
                print("    Apply:  No discovery/conquest — explorer/conquistador stays in pool.")
    elif plan["explorations"] or plan["conquests"]:
        print("  Tip: run `./his new-world --draw` to randomly draw & sort voyages, or `--roll` to draw+roll in one step.")
    return 0


def cmd_turn_advance(args: argparse.Namespace, base_url: str, viewer: str, session: dict, sp: Optional[str]) -> int:
    """
    [GM] Guided Turn N -> N+1 transition pipeline:
      1. Auto-checkpoint `saves/auto-t<prev>-end.vsav`
      2. `./his turn next`
      3. Send `Turn <N>` deck (if present and non-empty) -> `Cards` & shuffle
      4. `purge-diplomacy`
      5. `deal-turn` (auto-calculated from keys + rulers + modifiers)
      6. Optional `./his reset --turn <N> --with-strategy`
    Dry-run by default; pass `--execute` to run live.
    """
    target_turn = int(args.to)
    map_json = load_map_json()
    tables_json = load_tables_json()
    state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards"})
    cur_turn = int(((state.get("turn") or {}).get("turn")) or 1)
    decks = {d["name"]: int(d.get("count") or 0) for d in (state.get("decks") or [])}
    turn_deck_name = f"Turn {target_turn}"
    turn_deck_count = decks.get(turn_deck_name, 0)
    draw_calc = compute_turn_draw_counts(state["maps"]["Map"], state["maps"]["Power Cards"], map_json, tables_json)
    draw_counts = {row["power"]: int(row["totalDraw"]) for row in draw_calc["draws"]}

    steps = [
        f"1. Save checkpoint: saves/auto-t{cur_turn}-end.vsav",
        f"2. Advance TurnTracker: Turn {cur_turn} -> Turn {target_turn}",
        f"3. Send deck '{turn_deck_name}' ({turn_deck_count} card(s)) -> Cards & shuffle" if turn_deck_count > 0 else f"3. (No '{turn_deck_name}' deck cards to add)",
        "4. Purge stray 2-player (D) cards from Cards -> Diplomacy Deck",
        "5. Deal Turn Card Draw: " + ", ".join(f"{p}:{draw_counts.get(p, 0)}" for p in MAJOR_POWERS),
        f"6. Reset AI panes & trigger Turn {target_turn} strategy.md update" if not args.no_reset else "6. (Skipped pane reset: --no-reset)",
    ]

    if not args.execute:
        print(f"=== [DRY-RUN] Turn Advance Pipeline (Turn {cur_turn} -> Turn {target_turn}) ===")
        for s in steps:
            print(f"  {s}")
        print("\nRe-run with `--execute` to run this sequence live.")
        return 0

    print(f"=== Executing Turn Advance (Turn {cur_turn} -> Turn {target_turn}) ===")
    if not args.no_checkpoint:
        saved = auto_checkpoint_save(base_url, f"t{cur_turn}-end", sp)
        print(f"  [1] Checkpoint saved: {saved or '(skipped)'}")

    http_post_json(base_url, "/api/turn", {"action": "next", "actor": "GM"})
    update_impulse_runtime(sp, session, lambda rt: transition_runtime_phase(rt, "card_draw"))
    print(f"  [2] TurnTracker advanced -> Turn {target_turn}.")

    if turn_deck_count > 0:
        http_post_json(base_url, "/api/decks/send", {"deck": turn_deck_name, "actor": "GM"})
        http_post_json(base_url, "/api/decks/shuffle", {"deck": "Cards", "actor": "GM"})
        print(f"  [3] Sent '{turn_deck_name}' ({turn_deck_count} card(s)) -> Cards & shuffled.")
    else:
        print(f"  [3] No '{turn_deck_name}' deck cards to add.")

    purge = http_post_json(base_url, "/api/decks/purge-diplomacy", {"deck": "Cards", "actor": "GM"})
    print(f"  [4] Purged {purge.get('purgedCount', 0)} stray (D) card(s).")

    # Recompute fresh draw counts after turn next (in case End Turn cleared markers/rulers)
    fresh_state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards"})
    fresh_calc = compute_turn_draw_counts(fresh_state["maps"]["Map"], fresh_state["maps"]["Power Cards"], map_json, tables_json)
    fresh_counts = {row["power"]: int(row["totalDraw"]) for row in fresh_calc["draws"]}
    for p in MAJOR_POWERS:
        cnt = int(fresh_counts.get(p, 0))
        if cnt > 0:
            http_post_json(base_url, "/api/decks/draw", {"deck": "Cards", "count": cnt, "toSide": p, "actor": "GM"})
    print("  [5] Dealt Turn Card Draw: " + ", ".join(f"{p}:{fresh_counts.get(p, 0)}" for p in MAJOR_POWERS))

    if not args.no_reset:
        import orchestrator  # type: ignore

        reset_ns = argparse.Namespace(
            config=sp,
            turn=target_turn,
            memory_dir=None,
            powers=[],
            harness=None,
            agy_cmd="agy",
            codex_cmd="codex",
            claude_cmd="claude --dangerously-skip-permissions",
            wait=5.0,
            boot_wait=25.0,
            note=args.summary or f"Turn {target_turn} cards dealt",
            no_brief=False,
            with_strategy=True,
            poll_ready=False,
            enter_delay=None,
            dry_run=False,
        )
        rc = orchestrator.cmd_reset(reset_ns)
        print(f"  [6] Pane reset + Turn {target_turn} strategy update launched (rc={rc}).")
        return rc

    return 0


# ==================== Subparser Registration ====================

def register_gameplay_subcommands(
    subparsers: Any,
    register_handler: Callable[[str, Callable[..., int]], None],
) -> None:
    p_dm = subparsers.add_parser("diplo-mark", help="Place or clear At War / Allied marker on VASSAL's Diplomacy grid.")
    p_dm.add_argument("power_a", help="First power (major or minor).")
    p_dm.add_argument("power_b", help="Second power (major or minor).")
    dm_g = p_dm.add_mutually_exclusive_group(required=True)
    dm_g.add_argument("--war", action="store_true", help="Place 'At War' marker (also prints Rule 9.6 DOW cost & warnings).")
    dm_g.add_argument("--ally", action="store_true", help="Place 'Allied' marker.")
    dm_g.add_argument("--clear", action="store_true", help="Remove At War / Allied marker from this pair's box.")
    p_dm.add_argument("--actor", default=None, help="Acting power (auto-detected).")
    p_dm.add_argument("--force", action="store_true", help="Allow clearing permanent religious war markers.")
    p_dm.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    register_handler("diplo-mark", cmd_diplo_mark)

    p_am = subparsers.add_parser("activate-minor", help="Atomically activate (or --deactivate) Venice/Scotland/Hungary/Genoa for a Major Power.")
    p_am.add_argument("minor", help="Minor power: Venice, Scotland, Hungary, or Genoa.")
    p_am.add_argument("--by", required=True, help="Activating Major Power.")
    p_am.add_argument("--deactivate", action="store_true", help="Deactivate minor alliance and return minor spaces.")
    p_am.add_argument("--actor", default=None, help="Acting power (auto-detected).")
    p_am.add_argument("--quiet", action="store_true", help="Skip silent [ACT] narration.")
    p_am.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    register_handler("activate-minor", cmd_activate_minor)

    p_dr = subparsers.add_parser("draw", help="Draw 1-2 cards from Cards into your own hand for Event effects (or [GM] any power).")
    p_dr.add_argument("count", nargs="?", type=int, default=1, help="Number of cards to draw (default: 1; max 2 for Power AIs).")
    p_dr.add_argument("--to", default=None, help="Target Major Power (auto-detected; Power AIs may only draw to own hand).")
    p_dr.add_argument("--deck", default="Cards", help="Source deck (default: Cards).")
    register_handler("draw", cmd_draw)

    p_rc = subparsers.add_parser("reach", help="List all spaces reachable from <space> within N steps with minimum CP cost.")
    p_rc.add_argument("space", help="Origin space name.")
    p_rc.add_argument("--steps", type=int, default=3, help="Maximum hop count (default: 3).")
    p_rc.add_argument("--no-passes", action="store_true", help="Exclude mountain passes (roads only).")
    register_handler("reach", cmd_reach)

    p_st = subparsers.add_parser("spring-targets", help="Compute Rule 10 legal Spring Deployment destinations from friendly capital(s).")
    p_st.add_argument("--power", default=None, help="Major Power (auto-detected from pane).")
    register_handler("spring-targets", cmd_spring_targets)

    p_mc = subparsers.add_parser("march", help="Piece-ID-free 1-step land march with auto counter-splitting and rules guardrails.")
    p_mc.add_argument("origin", help="Origin space.")
    p_mc.add_argument("dest", help="Adjacent destination space.")
    p_mc.add_argument("--units", default=None, help="Unit spec e.g. '4reg,2merc,1cav'.")
    p_mc.add_argument("--leaders", default=None, help="Comma-separated leader name(s) e.g. 'Suleiman,Ibrahim'.")
    p_mc.add_argument("--all", action="store_true", help="Move all own land units and army leaders in origin.")
    p_mc.add_argument("--power", default=None, help="Moving power (auto-detected).")
    p_mc.add_argument("--free", action="store_true", help="Do not charge CP in impulse ledger (e.g. Spring Deployment / retreat).")
    p_mc.add_argument("--force", action="store_true", help="Override command-cap / solo-leader guardrails.")
    p_mc.add_argument("--dry-run", action="store_true", help="Preview plan without mutating VASSAL.")
    register_handler("march", cmd_march)

    p_sl = subparsers.add_parser("sail", help="Piece-ID-free 1-step naval move (Port <-> Sea Zone or Sea <-> Sea) with adjacency checks.")
    p_sl.add_argument("origin", help="Origin port or sea zone.")
    p_sl.add_argument("dest", help="Adjacent destination port or sea zone.")
    p_sl.add_argument("--count", type=int, default=None, help="Number of naval units to move (default: all matching).")
    p_sl.add_argument("--type", default=None, help="Filter by 'squadron' or 'corsair'.")
    p_sl.add_argument("--leaders", default=None, help="Comma-separated naval leader(s) e.g. 'Barbarossa'.")
    p_sl.add_argument("--all", action="store_true", help="Move all own naval units and naval leaders in origin.")
    p_sl.add_argument("--power", default=None, help="Moving power (auto-detected).")
    p_sl.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    register_handler("sail", cmd_sail)

    p_bt = subparsers.add_parser("battle", help="Compute (and optionally --roll) a Rule 14 Field Battle with caps, ratings & retreats.")
    p_bt.add_argument("space", help="Battle space.")
    p_bt.add_argument("--attacker", default=None, help="Attacking power (auto-detected).")
    p_bt.add_argument("--origin", default=None, help="Attacker origin space (for exact retreat rule).")
    p_bt.add_argument("--att-mod", type=int, default=0, help="Attacker extra dice (e.g. combat card).")
    p_bt.add_argument("--def-mod", type=int, default=0, help="Defender extra dice (e.g. combat card).")
    p_bt.add_argument("--roll", action="store_true", help="Roll native VASSAL dice for both sides.")
    register_handler("battle", cmd_battle)

    p_as = subparsers.add_parser("assault", help="Validate & compute (and optionally --roll / --capture) a Rule 15.1 Siege Assault.")
    p_as.add_argument("space", help="Besieged fortified space.")
    p_as.add_argument("--attacker", default=None, help="Attacking power (auto-detected).")
    p_as.add_argument("--att-mod", type=int, default=0, help="Attacker extra dice (e.g. Siege Artillery).")
    p_as.add_argument("--def-mod", type=int, default=0, help="Defender extra dice.")
    p_as.add_argument("--roll", action="store_true", help="Roll native VASSAL assault dice.")
    p_as.add_argument("--capture", action="store_true", help="Auto-run capture-key / flip if the fortification falls.")
    p_as.add_argument("--force", action="store_true", help="Override 2-impulse/LOC/blockade blockers (e.g. Roxelana).")
    register_handler("assault", cmd_assault)

    p_pi = subparsers.add_parser("piracy", help="Compute (and optionally --roll) Rule 16.4 Ottoman Piracy & Anti-Piracy dice.")
    p_pi.add_argument("sea_zone", help="Target sea zone.")
    p_pi.add_argument("--target", required=True, help="Target power being raided.")
    p_pi.add_argument("--roll", action="store_true", help="Roll native VASSAL anti-piracy & piracy dice.")
    register_handler("piracy", cmd_piracy)

    p_tr = subparsers.add_parser("track", help="Adjust Power Card tracks (chateaux, piracy, stpeters-cp/vp, *-nt, *-bible).")
    p_tr.add_argument("name", help="Track name: chateaux, piracy, stpeters-cp, stpeters-vp, german/english/french-nt, german/english/french-bible.")
    p_tr.add_argument("change", help="Delta or absolute value: +1, +2, -1, or =4.")
    p_tr.add_argument("--actor", default=None, help="Acting power (auto-detected).")
    p_tr.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    register_handler("track", cmd_track)

    subparsers.add_parser("vp-audit", help="Recompute exact per-power VP from live board, diff VASSAL counters & check victory triggers.")
    register_handler("vp-audit", cmd_vp_audit)

    p_nw = subparsers.add_parser("new-world", help="Phase 8 New World status, --draw random explorers/conquistadors, --roll, or --circumnavigate.")
    p_nw.add_argument("--draw", action="store_true", help="Randomly draw available Explorers/Conquistadors & sort into Rule 20.2/20.3 resolution order.")
    p_nw.add_argument("--roll", action="store_true", help="Roll native VASSAL 2d6 for underway voyages (auto-drawing omitted leaders) and print VASSAL commands.")
    p_nw.add_argument("--circumnavigate", default=None, help="Roll Circumnavigation Table for '[Power=]Explorer' (e.g. Hapsburgs=DeSoto; never includes -1 Uncharted).")
    p_nw.add_argument("--explorer", action="append", default=[], help="Explorer assignment: 'Power=Name' or 'Name' (repeatable or comma-separated).")
    p_nw.add_argument("--conquistador", action="append", default=[], help="Conquistador assignment: 'Power=Name' or 'Name' (repeatable or comma-separated).")
    p_nw.add_argument("--mercator", action="store_true", help="Apply +2 Mercator's Map modifier explicitly.")
    p_nw.add_argument("--mod", type=int, default=0, help="Extra manual die modifier.")
    register_handler("new-world", cmd_new_world)

    p_ta = subparsers.add_parser("turn-advance", help="[GM] Guided Turn N -> N+1 pipeline (save, turn next, turn deck, purge, deal-turn, reset).")
    p_ta.add_argument("--to", type=int, required=True, help="Target new turn number (e.g. 2).")
    p_ta.add_argument("--execute", action="store_true", help="Execute live (default is dry-run preview).")
    p_ta.add_argument("--no-reset", action="store_true", help="Skip AI pane reset & strategy update.")
    p_ta.add_argument("--no-checkpoint", action="store_true", help="Skip auto-checkpoint save.")
    p_ta.add_argument("--summary", default="", help="Optional summary passed to Turn N+1 reset brief.")
    register_handler("turn-advance", cmd_turn_advance)
