"""Board-mutating gameplay action subcommands for `./his`."""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

from his_cli.domain import (
    MINOR_POWERS,
    POWERS,
    DiplomacyState,
    build_space_lookup,
    compute_assault,
    compute_chateau_plan,
    compute_field_battle,
    compute_naval_battle,
    compute_naval_casualties,
    compute_piracy_combat,
    compute_pregnancy_plan,
    decode_spaces,
    diplomacy_region_name,
    evaluate_chateau_roll,
    evaluate_pregnancy_roll,
    extract_active_debaters,
    format_leader_badge,
    format_validation_lines,
    is_schmalkaldic_active,
    load_map_json,
    lookup_dow_cost,
    make_validation,
    minor_power_spaces,
    plan_build,
    plan_deploy,
    plan_intercept_or_avoid,
    plan_key_capture,
    plan_march,
    plan_retreat,
    plan_sail,
    plan_unit_adjustment,
    resolve_space_name,
    sea_zone_move_payload,
    validate_activate_minor_posthoc,
    validate_build_posthoc,
    validate_capture_key_posthoc,
    validate_debate_posthoc,
    validate_diplo_mark_posthoc,
    validate_flip_posthoc,
    validate_move_posthoc,
    validate_piracy_posthoc,
    validate_play_posthoc,
    validate_track_posthoc,
    validate_unrest_posthoc,
)
from his_cli.infra import (
    MAJOR_POWERS,
    http_get_json,
    http_post_json,
    http_request_status,
    load_runtime,
    norm_key,
    normalize_power,
    normalize_role,
    parse_dice_results,
    post_act_silent,
    record_impulse_card,
    record_impulse_cp,
    split_csv_args,
    update_impulse_runtime,
)

from .context import (
    CliContext,
    SubparserAdder,
    deploy_electorate_if_needed,
    match_hand_card,
    resolve_actor,
    run_debater_turn_setup,
)
from .orchestration import check_reactions


TRACK_SPECS: Dict[str, dict] = {
    "chateaux": {"kind": "cmd", "piece": "Chateaux VP", "prop": "ChateauxVP", "inc": "Add VP", "dec": "Remove VP", "min": 0, "max": 6, "power": "France", "cpTrack": False},
    "piracy": {"kind": "cmd", "piece": "Piracy VP", "prop": "PiracyVP", "inc": "Add VP", "dec": "Remove VP", "min": 0, "max": 10, "power": "Ottoman", "cpTrack": False},
    "stpeters-cp": {"kind": "cmd", "piece": "St. Peter's CP", "prop": "StPetersCP", "inc": "Add CP", "dec": "Remove CP", "min": 0, "max": 5, "power": "Papacy", "cpTrack": True},
    "stpeters-vp": {"kind": "cmd", "piece": "St. Peter's VP", "prop": "StPetersVP", "inc": "Add VP", "dec": "Remove VP", "min": 0, "max": 5, "power": "Papacy", "cpTrack": False},
    "german-nt": {"kind": "region", "piece": "German New Testament", "prop": "GermanNTCP", "zone": "New Testament", "min": 0, "max": 6, "power": "Protestant", "cpTrack": True, "lang": "German", "kindLabel": "nt"},
    "english-nt": {"kind": "region", "piece": "English New Testament", "prop": "EnglishNTCP", "zone": "New Testament", "min": 0, "max": 6, "power": "Protestant", "cpTrack": True, "lang": "English", "kindLabel": "nt"},
    "french-nt": {"kind": "region", "piece": "French New Testament", "prop": "FrenchNTCP", "zone": "New Testament", "min": 0, "max": 6, "power": "Protestant", "cpTrack": True, "lang": "French", "kindLabel": "nt"},
    "german-bible": {"kind": "region", "piece": "German Bible", "prop": "GermanBibleCP", "zone": "Bibles", "min": 0, "max": 10, "power": "Protestant", "cpTrack": True, "lang": "German", "kindLabel": "bible"},
    "english-bible": {"kind": "region", "piece": "English Bible", "prop": "EnglishBibleCP", "zone": "Bibles", "min": 0, "max": 10, "power": "Protestant", "cpTrack": True, "lang": "English", "kindLabel": "bible"},
    "french-bible": {"kind": "region", "piece": "French Bible", "prop": "FrenchBibleCP", "zone": "Bibles", "min": 0, "max": 10, "power": "Protestant", "cpTrack": True, "lang": "French", "kindLabel": "bible"},
}


# ==================== Helpers ====================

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


# ==================== Card Play & Hand Actions ====================

def cmd_play(args: argparse.Namespace, ctx: CliContext) -> int:
    actor = resolve_actor(args, ctx)
    side = actor if actor in MAJOR_POWERS else (ctx.viewer if ctx.viewer in MAJOR_POWERS else None)
    if not side or side not in MAJOR_POWERS:
        print("ERROR: Specify a Major Power via HIS_ROLE or --actor <Power>.", file=sys.stderr)
        return 2

    hand_resp = http_get_json(ctx.base_url, "/api/hand", {"side": side, "viewer": ctx.viewer})
    pieces = hand_resp.get("pieces") or []
    matched = match_hand_card(args.card, pieces)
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
        resp = http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": pc["id"], "command": give_cmd, "actor": side})
        rt = load_runtime(ctx.session_path, ctx.session) if (ctx.session_path and ctx.session) else None
        val = validate_play_posthoc(side, info, "give", pieces, runtime=rt)
        if ctx.as_json:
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
            resp = http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": pc["id"], "command": disc_cmd, "actor": side})
        else:
            resp = http_post_json(ctx.base_url, "/api/pieces/move", {"pieceId": pc["id"], "deck": "Discard Pile", "actor": side})
        rt = load_runtime(ctx.session_path, ctx.session) if (ctx.session_path and ctx.session) else None
        val = validate_play_posthoc(side, info, mode, pieces, runtime=rt)
        if ctx.as_json:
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

    if getattr(args, "react", False) and mode in ("event", "mandatory"):
        cat_norm = norm_key(info.get("category") or "")
        is_mandatory = (mode == "mandatory") or (cat_norm == "mandatory")
        is_non_papal_home = (cat_norm == "home") and (side != "Papacy")
        announce_txt = getattr(args, "announce", "") or f"{side} plays {info['title']} as {'Mandatory Event' if is_mandatory else 'Event'}."
        react_label = getattr(args, "label", "") or f"{side} {info['title']}"
        rc_react, outcome = check_reactions(
            ctx,
            sender=side,
            trigger="event",
            to=list(getattr(args, "to", None) or []),
            mandatory=is_mandatory,
            non_papal_home=is_non_papal_home,
            include_halleys=bool(getattr(args, "include_halleys", False)),
            no_auto_targets=True,
            label=react_label,
            announce=announce_txt,
            dry_run=bool(args.dry_run),
        )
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
            http_post_json(ctx.base_url, "/api/chat", {"actor": side, "message": chat_msg})
        except Exception as e:
            print(f"WARN: Could not post [ACT] VASSAL chat announcement: {e}", file=sys.stderr)

    resp = http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": pc["id"], "command": chosen_cmd, "actor": side})
    if mode in ("cp", "mandatory"):
        cp_val = int(info["cp"]) if info["cp"] is not None and str(info["cp"]).isdigit() else None
        update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: record_impulse_card(rt, side, info["title"], cp_val))
    elif mode == "event":
        update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: record_impulse_card(rt, side, info["title"], None))
    rt = load_runtime(ctx.session_path, ctx.session) if (ctx.session_path and ctx.session) else None
    val = validate_play_posthoc(side, info, mode, pieces, runtime=rt)

    if ctx.as_json:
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


def cmd_draw(args: argparse.Namespace, ctx: CliContext) -> int:
    caller = ctx.caller_role
    is_gm = (caller == "GM") or (caller is None and norm_key(ctx.viewer) in ("gm", "omni"))

    target = normalize_role(args.to) if args.to else (caller if caller in MAJOR_POWERS else (ctx.viewer if ctx.viewer in MAJOR_POWERS else None))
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
        ctx.base_url,
        "/api/decks/draw",
        {"deck": args.deck, "count": int(args.count), "toSide": target, "actor": caller or target},
    )
    warnings: List[str] = []
    if norm_key(args.deck) != "cards" or int(args.count) < 1 or int(args.count) > 2:
        warnings.append(f"Non-standard draw: {args.count} card(s) from '{args.deck}' -> {target} (standard Event draws are 1-2 from 'Cards').")
    val = make_validation(
        warnings=warnings,
        notes=[f"Drew {args.count} card(s) from '{args.deck}' -> {target}"] if not warnings else [],
    )
    if ctx.as_json:
        print(json.dumps({**res, "validation": val}, indent=2))
        return 0

    print(f"Drew {args.count} card(s) from '{args.deck}' -> {target} hand.")
    post_act_silent(ctx.base_url, caller or target, f"{target} drew {args.count} card(s) from {args.deck}.")

    if target == caller or (not is_gm and target == ctx.viewer):
        hdata = http_get_json(ctx.base_url, "/api/hand", {"side": target, "viewer": target})
        pieces = hdata.get("pieces") or []
        print(f"  {target} hand now has {len(pieces)} card(s): " + ", ".join(str(p.get("name") or p.get("basicName")) for p in pieces))
    for ln in format_validation_lines(val):
        print(ln)
    return 0


# ==================== March, Sail, Battle, Assault, Piracy ====================

def cmd_march(args: argparse.Namespace, ctx: CliContext) -> int:
    power = normalize_role(args.power) if args.power else resolve_actor(args, ctx)
    if not power or power not in POWERS:
        print("ERROR: Specify --power <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    actor = ctx.caller_role or power

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else None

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
            schmalkaldic_active=sl_active,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if plan.get("blockers") and not args.force and not args.dry_run:
        for b in plan["blockers"]:
            print(f"BLOCKED: {b}", file=sys.stderr)
        for w in plan["warnings"]:
            if w not in plan["blockers"]:
                print(f"WARN: {w}", file=sys.stderr)
        print("Re-run with --force to override if permitted by a special card/rule.", file=sys.stderr)
        return 2

    if args.dry_run:
        if ctx.as_json:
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

    http_post_json(ctx.base_url, "/api/batch", {"actions": plan["actions"]})

    cp_warn: Optional[str] = None
    cp_summary = ""
    if not args.free:
        def _upd(rt: dict) -> Tuple[dict, Optional[str]]:
            imp, w = record_impulse_cp(rt, power, plan["cpCost"])
            if plan["startsSiege"] and plan["dest"] not in imp["siegesStarted"]:
                imp["siegesStarted"].append(plan["dest"])
            return imp, w

        upd_res = update_impulse_runtime(ctx.session_path, ctx.session, _upd)
        if upd_res:
            imp, cp_warn = upd_res
            if imp.get("cpBudget") is not None:
                cp_summary = f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"

    violations = list(dict.fromkeys(
        list(plan.get("blockers") or [])
        + [w for w in plan["warnings"] if any(k in w for k in ("Rule 13.1:", "Rule 21.6:", "exceeds command cap", "AUTO-CAPTURED"))]
    ))
    other_warns = [w for w in plan["warnings"] if w not in violations]
    if cp_warn:
        violations.append(cp_warn)
    val = make_validation(
        violations,
        other_warns,
        notes=[f"{plan['edgeType']} {plan['cpCost']} CP ({plan['movingTotal']}/{plan['commandCap']} cap)"] if not violations else [],
    )

    if ctx.as_json:
        print(json.dumps({**plan, "cpWarning": cp_warn, "validation": val}, indent=2))
        return 0

    u_desc = ", ".join(f"{v} {k}" for k, v in plan["movingCounts"].items()) or "0 units"
    ldr_desc = f" + {', '.join(format_leader_badge(x) for x in plan['leaders'])}" if plan["leaders"] else ""
    print(f"Marched {power}: {plan['origin']} -> {plan['dest']} ({plan['edgeType']}, {plan['cpCost']} CP): {u_desc}{ldr_desc}{cp_summary}")
    for n in plan["notes"]:
        print(f"  Split: {n}")
    for ln in format_validation_lines(val):
        print(ln)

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


def cmd_sail(args: argparse.Namespace, ctx: CliContext) -> int:
    power = normalize_role(args.power) if args.power else resolve_actor(args, ctx)
    if not power or power not in POWERS:
        print("ERROR: Specify --power <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    actor = ctx.caller_role or power

    map_json = load_map_json()
    live_map = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer})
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
        if ctx.as_json:
            print(json.dumps(plan, indent=2))
        else:
            print(f"[DRY-RUN] Sail {power}: {plan['origin']} -> {plan['dest']} ({plan['shipsMoved']} ship(s) {plan['shipKinds']}, leaders={plan['leadersMoved']})")
            for w in plan["warnings"]:
                print(f"  WARN: {w}")
        return 0

    http_post_json(ctx.base_url, "/api/batch", {"actions": plan["actions"]})
    val = make_validation(
        violations=[w for w in plan["warnings"] if "Rule 16.1:" in w],
        warnings=[w for w in plan["warnings"] if "Rule 16.1:" not in w],
        notes=[f"{plan['shipsMoved']} naval unit(s) {plan['origin']} -> {plan['dest']}"] if not plan["warnings"] else [],
    )
    if ctx.as_json:
        print(json.dumps({**plan, "validation": val}, indent=2))
        return 0
    ldr_s = f", leaders={[format_leader_badge(x) for x in plan['leadersMoved']]}" if plan["leadersMoved"] else ""
    print(f"Sailed {power}: {plan['origin']} -> {plan['dest']} ({plan['shipsMoved']} ship(s) {plan['shipKinds']}{ldr_s}).")
    print("  Note: 1 CP Naval Move moves ALL your naval units this action (Rule 16.1).")
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_deploy(args: argparse.Namespace, ctx: CliContext) -> int:
    """Piece-ID-free multi-hop friendly move for Rule 10 Spring Deployment or Rule 19.3 Winter Return (`--winter`)."""
    power = normalize_role(args.power) if args.power else resolve_actor(args, ctx)
    if not power or power not in POWERS:
        print("ERROR: Specify --power <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    actor = ctx.caller_role or power

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else True

    leaders = split_csv_args(args.leaders if isinstance(args.leaders, list) else [args.leaders]) if args.leaders else None
    try:
        plan = plan_deploy(
            live_map,
            pool_pieces,
            map_json,
            power,
            args.origin,
            args.dest,
            unit_spec=args.units,
            leader_names=leaders,
            move_all=bool(args.all),
            winter=bool(args.winter),
            spring_prep=bool(args.spring_prep),
            actor=actor,
            sl_active=sl_active,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    mode_lbl = "Winter Return" if plan["mode"] == "winter" else "Spring Deployment"
    if args.dry_run:
        if ctx.as_json:
            print(json.dumps(plan, indent=2))
        else:
            sea_s = f" via [{plan['seaZone']}]" if plan["seaZone"] else ""
            print(f"[DRY-RUN] {mode_lbl} {power}: {' -> '.join(plan['path'])}{sea_s}")
            print(f"  Force: {plan['movingTotal']} unit(s) {plan['movingCounts']} | leaders={[format_leader_badge(x) for x in plan['leaders']]} | cap={plan['commandCap']}")
            for ln in format_validation_lines(plan["validation"]):
                print(ln)
        return 0

    http_post_json(ctx.base_url, "/api/batch", {"actions": plan["actions"]})
    if ctx.as_json:
        print(json.dumps(plan, indent=2))
        return 0

    u_desc = ", ".join(f"{v} {k}" for k, v in plan["movingCounts"].items()) or "0 units"
    ldr_desc = f" + {', '.join(format_leader_badge(x) for x in plan['leaders'])}" if plan["leaders"] else ""
    sea_s = f" via [{plan['seaZone']}]" if plan["seaZone"] else ""
    print(f"{mode_lbl} {power}: {' -> '.join(plan['path'])}{sea_s}: {u_desc}{ldr_desc}")
    for sn in plan["splitNotes"]:
        print(f"  Split: {sn}")
    for ln in format_validation_lines(plan["validation"]):
        print(ln)
    return 0


def cmd_build(args: argparse.Namespace, ctx: CliContext) -> int:
    """CP-aware recruitment (`./his build <space> --units 2reg,1merc`) with post-hoc Rule 12 validation."""
    power = normalize_role(args.power) if args.power else resolve_actor(args, ctx)
    if not power or power not in POWERS:
        print("ERROR: Specify --power <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    actor = ctx.caller_role or power

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else True

    commands_by_id: Dict[str, List[str]] = {}
    sp_idx, _ = build_space_lookup(map_json)
    canon_sp, _ = resolve_space_name(args.space, sp_idx)
    if canon_sp:
        try:
            reg = map_json["spaces"][canon_sp].get("vassalRegion") or canon_sp
            cmd_map = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer, "locations": reg, "includeCommands": "true"})
            for pc in cmd_map.get("pieces") or []:
                commands_by_id[pc["id"]] = [str(c.get("name") or "") for c in (pc.get("commands") or []) if c.get("name")]
        except Exception:
            pass

    try:
        plan = plan_build(
            live_map,
            pool_pieces,
            map_json,
            power,
            args.space,
            args.units,
            actor=actor,
            commands_by_id=commands_by_id,
            sl_active=sl_active,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if args.dry_run:
        if ctx.as_json:
            print(json.dumps(plan, indent=2))
        else:
            it_s = ", ".join(f"{x['count']} {x['kind']} ({x['cpCost']} CP)" for x in plan["items"])
            print(f"[DRY-RUN] Build {power} at {plan['space']}: {it_s} | total={plan['cpCost']} CP ({len(plan['actions'])} ops)")
            for ln in format_validation_lines(plan["validation"]):
                print(ln)
        return 0

    http_post_json(ctx.base_url, "/api/batch", {"actor": actor, "actions": plan["actions"]})

    cp_summary = ""
    val = dict(plan["validation"])
    if not args.free:
        upd = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: record_impulse_cp(rt, power, plan["cpCost"]))
        if upd:
            imp, cp_warn = upd
            if imp.get("cpBudget") is not None:
                cp_summary = f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"
            if cp_warn:
                val["violations"] = list(val["violations"]) + [cp_warn]
                val["ok"] = False

    if ctx.as_json:
        print(json.dumps({**plan, "validation": val}, indent=2))
        return 0

    it_s = ", ".join(f"{x['count']} {x['kind']}" for x in plan["items"])
    print(f"Built {power} at {plan['space']}: {it_s} ({plan['cpCost']} CP){cp_summary}")
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def _run_intercept_or_avoid(args: argparse.Namespace, ctx: CliContext, mode: str) -> int:
    power = normalize_role(args.power) if args.power else resolve_actor(args, ctx)
    if not power or power not in POWERS:
        print("ERROR: Specify --power <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    actor = ctx.caller_role or power

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    leaders = split_csv_args(args.leaders if isinstance(args.leaders, list) else [args.leaders]) if args.leaders else None
    try:
        plan = plan_intercept_or_avoid(
            live_map,
            pool_pieces,
            map_json,
            power,
            args.origin,
            args.dest,
            mode=mode,
            unit_spec=args.units,
            leader_names=leaders,
            move_all=bool(args.all),
            attacker_origin=getattr(args, "attacker_origin", None),
            mod=int(args.mod),
            actor=actor,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    want_roll = bool(args.roll or args.apply)
    roll_res: Optional[dict] = None
    applied = False
    if want_roll:
        lbl = f"{'Interception' if mode == 'intercept' else 'Avoid Battle'} ({power}: {plan['origin']} -> {plan['dest']})"
        r = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": power if power in MAJOR_POWERS else "GM", "count": 2, "label": lbl})
        dice = parse_dice_results(r.get("newLogLines") or [])
        raw_sum = sum(dice[:2])
        total = raw_sum + plan["battleRating"] + plan["mod"]
        success = total >= 9
        if success and args.apply and plan["actions"]:
            http_post_json(ctx.base_url, "/api/batch", {"actor": actor, "actions": plan["actions"]})
            applied = True
        roll_res = {"dice": dice[:2], "rawSum": raw_sum, "battleRating": plan["battleRating"], "mod": plan["mod"], "total": total, "success": success, "applied": applied}

    if ctx.as_json:
        print(json.dumps({**plan, "roll": roll_res}, indent=2))
        return 0

    is_naval = plan.get("modeKind") == "naval"
    if is_naval:
        title = "Naval Interception (Rule 16.2)" if mode == "intercept" else "Naval Avoid Battle (Rule 16.2)"
    else:
        title = "Interception (Rule 13.2)" if mode == "intercept" else "Avoid Battle (Rule 13.3)"
    ldr_s = ", ".join(format_leader_badge(x) for x in plan["leaders"]) or "none"
    print(f"=== {title}: {power} {plan['origin']} -> {plan['dest']} ===")
    print(f"  Force:   {plan['movingTotal']} unit(s) {plan['movingCounts']} | leaders: {ldr_s} | battle={plan['battleRating']:+d} | mod={plan['mod']:+d} | need {max(2, plan['needed2d6'])}+ on 2d6")
    if is_naval:
        trig = "naval_intercept" if mode == "intercept" else "naval_avoid"
        print(f"  Hint:    Response card 'Professional Rowers' (+/-2 to naval intercept/avoid) may be played before rolling (`./his react --trigger {trig}`).")
    if roll_res:
        verdict = "SUCCESS!" if roll_res["success"] else "FAILED (< 9)"
        app_s = " [MOVED IN VASSAL]" if applied else (" (pass `--apply` to move stack)" if roll_res["success"] else "")
        print(f"  Roll:    2d6={roll_res['dice']} ({roll_res['rawSum']}) + battle({roll_res['battleRating']:+d}) + mod({roll_res['mod']:+d}) = {roll_res['total']} -> {verdict}{app_s}")
    else:
        print("  Tip:     Pass `--roll --apply` to roll 2d6 and move the stack automatically on 9+.")
    for ln in format_validation_lines(plan["validation"]):
        print(ln)
    return 0


def cmd_intercept(args: argparse.Namespace, ctx: CliContext) -> int:
    return _run_intercept_or_avoid(args, ctx, mode="intercept")


def cmd_avoid(args: argparse.Namespace, ctx: CliContext) -> int:
    return _run_intercept_or_avoid(args, ctx, mode="avoid")


def cmd_retreat(args: argparse.Namespace, ctx: CliContext) -> int:
    """Post-battle land (Rule 14) or naval (Rule 16.2) retreat with counter-splitting & validation."""
    power = normalize_role(args.power) if args.power else resolve_actor(args, ctx)
    if not power or power not in POWERS:
        print("ERROR: Specify --power <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    actor = ctx.caller_role or power

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp)
    leaders = split_csv_args(args.leaders if isinstance(args.leaders, list) else [args.leaders]) if args.leaders else None
    try:
        plan = plan_retreat(
            live_map,
            pool_pieces,
            map_json,
            power,
            args.origin,
            args.dest,
            unit_spec=args.units,
            leader_names=leaders,
            move_all=bool(args.all),
            attacker_origin=getattr(args, "attacker_origin", None),
            sl_active=sl_active,
            actor=actor,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    u_desc = ", ".join(f"{v} {k}" for k, v in plan["movingCounts"].items()) or "0 units"
    ldr_s = f" + {', '.join(format_leader_badge(x) for x in plan['leaders'])}" if plan["leaders"] else ""

    if args.dry_run:
        if ctx.as_json:
            print(json.dumps(plan, indent=2))
        else:
            print(f"[DRY-RUN] Retreat ({plan['mode']}) {power}: {plan['origin']} -> {plan['dest']}: {u_desc}{ldr_s} ({len(plan['actions'])} op(s))")
            for sn in plan.get("splitNotes") or []:
                print(f"  Split: {sn}")
            for ln in format_validation_lines(plan["validation"]):
                print(ln)
        return 0

    if plan["actions"]:
        http_post_json(ctx.base_url, "/api/batch", {"actor": actor, "actions": plan["actions"]})
    if ctx.as_json:
        print(json.dumps(plan, indent=2))
        return 0

    print(f"Retreated ({plan['mode']}) {power}: {plan['origin']} -> {plan['dest']}: {u_desc}{ldr_s}")
    for sn in plan.get("splitNotes") or []:
        print(f"  Split: {sn}")
    for ln in format_validation_lines(plan["validation"]):
        print(ln)
    return 0


def cmd_battle(args: argparse.Namespace, ctx: CliContext) -> int:
    attacker = normalize_role(args.attacker) if args.attacker else resolve_actor(args, ctx)
    if attacker not in POWERS:
        print("ERROR: Specify --attacker <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    map_json = load_map_json()
    live_map = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer})
    sp_idx, sea_idx = build_space_lookup(map_json)
    _sp_canon, sea_canon = resolve_space_name(args.space, sp_idx, sea_idx)
    is_naval = bool(getattr(args, "naval", False)) or (sea_canon is not None)
    want_roll = bool(args.roll) and not bool(getattr(args, "dry_run", False))

    if is_naval:
        try:
            info = compute_naval_battle(
                live_map,
                map_json,
                args.space,
                attacker,
                defender=getattr(args, "defender", None),
                att_mod=int(args.att_mod),
                def_mod=int(args.def_mod),
            )
        except ValueError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 2

        val = info.get("validation") or make_validation(
            warnings=info.get("warnings"),
            notes=[f"Naval Battle at {info.get('location') or info.get('seaZone') or args.space} ({info['attDice']}d6 vs {info['defDice']}d6)"]
            if not info.get("warnings")
            else [],
        )
        roll_res: Optional[dict] = None
        if want_roll:
            if info["attDice"] <= 0 or info["defDice"] <= 0:
                print("ERROR: Both sides must have >0 dice to roll a Naval Battle.", file=sys.stderr)
                return 2
            def_side = info.get("primaryDefender") or "GM"
            def_actor = def_side if def_side in MAJOR_POWERS else "GM"
            loc_lbl = info.get("location") or info.get("seaZone") or args.space
            lbl = f"Naval Battle in {loc_lbl}"
            r_att = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": info["attacker"], "count": info["attDice"], "label": f"{lbl} — {info['attacker']}"})
            r_def = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": def_actor, "count": info["defDice"], "label": f"{lbl} — {def_side}"})
            d_att = parse_dice_results(r_att.get("newLogLines") or [])
            d_def = parse_dice_results(r_def.get("newLogLines") or [])
            h_att = sum(1 for x in d_att if x >= 5)
            h_def = sum(1 for x in d_def if x >= 5)
            winner = info["attacker"] if h_att > h_def else def_side
            af = info["attForces"]
            df = info["defForces"]
            att_loss = compute_naval_casualties(int(af.get("squadrons") or 0), int(af.get("corsairs") or 0), h_def, is_loser=(winner != info["attacker"]))
            def_loss = compute_naval_casualties(int(df.get("squadrons") or 0), int(df.get("corsairs") or 0), h_att, is_loser=(winner != def_side))
            att_rem = (int(af.get("squadrons") or 0) - att_loss["squadronsLost"]) + (int(af.get("corsairs") or 0) - att_loss["corsairsLost"])
            def_rem = (int(df.get("squadrons") or 0) - def_loss["squadronsLost"]) + (int(df.get("corsairs") or 0) - def_loss["corsairsLost"])
            both_elim_survivor = (info["attacker"] if info["attDice"] > info["defDice"] else def_side) if (att_rem <= 0 and def_rem <= 0) else None
            roll_res = {
                "attRolls": d_att,
                "attHits": h_att,
                "defRolls": d_def,
                "defHits": h_def,
                "winner": winner,
                "attLosses": att_loss,
                "defLosses": def_loss,
                "bothEliminatedSurvivor": both_elim_survivor,
            }

        if ctx.as_json:
            print(json.dumps({**info, "validation": val, "roll": roll_res}, indent=2))
            return 0

        af, df = info["attForces"], info["defForces"]
        loc_lbl = info.get("location") or info.get("seaZone") or args.space
        att_ldrs = ", ".join(format_leader_badge(x) for x in (af.get("leaders") or [])) or "none"
        def_ldrs = ", ".join(format_leader_badge(x) for x in (df.get("leaders") or [])) or "none"
        def_bonus = " + 1 port def" if info.get("isPort") else ""
        att_pwrs_lbl = ", ".join(p for p in (info.get("attPowers") or [info["attacker"]]) if p) or info["attacker"]
        def_pwrs_lbl = ", ".join(p for p in (info.get("defPowers") or ([info.get("primaryDefender")] if info.get("primaryDefender") else [])) if p) or "none"
        print(f"=== Naval Battle: {loc_lbl} ===")
        print(f"  Attacker ({att_pwrs_lbl}): {af.get('squadrons', 0)} sqdn (2d each), {af.get('corsairs', 0)} cor (1d each) | ldrs={att_ldrs} (+{af.get('bestBattle', 0)}) | mod={info['attMod']:+d} => {info['attDice']}d6")
        print(f"  Defender ({def_pwrs_lbl}): {df.get('squadrons', 0)} sqdn (2d each), {df.get('corsairs', 0)} cor (1d each) | ldrs={def_ldrs} (+{df.get('bestBattle', 0)}){def_bonus} | mod={info['defMod']:+d} => {info['defDice']}d6 (wins ties)")
        att_ret = ", ".join(info.get("attRetreats") or info.get("attRetreat") or []) or "NONE"
        def_ret = ", ".join(info.get("defRetreats") or []) or ("(attacker always retreats from port)" if info.get("isPort") else "NONE (ELIMINATED & LEADERS TO TURN TRACK!)")
        print(f"  Retreats: Attacker -> {att_ret} | Defender -> {def_ret}")
        if info.get("hitRule"):
            print(f"  Hit Rule: {info['hitRule']}")
        ch = info.get("cardHints")
        if isinstance(ch, dict):
            if ch.get("preRoll"):
                print(f"  Pre-Roll Cards:  {', '.join(ch['preRoll'])}")
            if ch.get("postRoll"):
                print(f"  Post-Roll Cards: {', '.join(ch['postRoll'])}")
        elif isinstance(ch, list):
            for h in ch:
                print(f"  Hint: {h}")
        for w in info.get("warnings") or []:
            print(f"  WARN: {w}")
        if roll_res:
            al = roll_res["attLosses"]
            dl = roll_res["defLosses"]
            print(f"  Roll Attacker ({info['attDice']}d6): {roll_res['attRolls']} -> {roll_res['attHits']} hit(s) (defender loses {dl['squadronsLost']} sqdn, {dl['corsairsLost']} cor)")
            print(f"  Roll Defender ({info['defDice']}d6): {roll_res['defRolls']} -> {roll_res['defHits']} hit(s) (attacker loses {al['squadronsLost']} sqdn, {al['corsairsLost']} cor)")
            print(f"  Winner: {roll_res['winner']} (ties go to defender).")
            if roll_res.get("bothEliminatedSurvivor"):
                print(f"  Tie-Breaker (Rule 16.2 Step 8): Both sides eliminated -> {roll_res['bothEliminatedSurvivor']} retains 1 naval unit ({info['attDice']}d vs {info['defDice']}d).")
            involved = set(info.get("attPowers") or [info["attacker"]]) | set(info.get("defPowers") or [])
            jan_s = " or Ottoman 'Janissaries' (+4d)" if "Ottoman" in involved else ""
            print(f"  Post-Roll: Check 'Professional Rowers' (+/-3d){jan_s} via `./his react --trigger naval_combat_post` before applying casualties & `./his retreat`.")
        for ln in format_validation_lines(val):
            print(ln)
        return 0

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

    val = info.get("validation") or make_validation(
        warnings=info.get("warnings"),
        notes=[f"Field Battle at {info['space']} ({info['attDice']}d6 vs {info['defDice']}d6)"]
        if not info.get("warnings")
        else [],
    )
    roll_res = None
    if want_roll:
        if info["attDice"] <= 0 or info["defDice"] <= 0:
            print("ERROR: Both sides must have >0 dice to roll a Field Battle.", file=sys.stderr)
            return 2
        def_actor = info["primaryDefender"] if info["primaryDefender"] in MAJOR_POWERS else "GM"
        lbl = f"Field Battle at {info['space']}"
        r_att = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": info["attacker"], "count": info["attDice"], "label": f"{lbl} — {info['attacker']}"})
        r_def = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": def_actor, "count": info["defDice"], "label": f"{lbl} — {info['primaryDefender']}"})
        d_att = parse_dice_results(r_att.get("newLogLines") or [])
        d_def = parse_dice_results(r_def.get("newLogLines") or [])
        h_att = sum(1 for x in d_att if x >= 5)
        h_def = sum(1 for x in d_def if x >= 5)
        winner = info["attacker"] if h_att > h_def else info["primaryDefender"]
        roll_res = {"attRolls": d_att, "attHits": h_att, "defRolls": d_def, "defHits": h_def, "winner": winner}

    if ctx.as_json:
        print(json.dumps({**info, "validation": val, "roll": roll_res}, indent=2))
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
        print(f"  Winner: {roll_res['winner']} (ties go to defender). Apply simultaneous losses with `./his adjust` and retreat loser (`./his retreat`).")
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_assault(args: argparse.Namespace, ctx: CliContext) -> int:
    attacker = normalize_role(args.attacker) if args.attacker else resolve_actor(args, ctx)
    if attacker not in POWERS:
        print("ERROR: Specify --attacker <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
    live_map = state["maps"]["Map"]
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else None

    sieges_started: List[str] = []
    rt_cur: Optional[dict] = None
    if ctx.session_path and ctx.session:
        try:
            rt_cur = load_runtime(ctx.session_path, ctx.session)
            imp = rt_cur.get("impulse") or {}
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
    cp_warn: Optional[str] = None
    if args.roll:
        if info["attDice"] <= 0:
            print("ERROR: Attacker has 0 assault dice (remember cavalry roll 0 assault dice!).", file=sys.stderr)
            return 2
        lbl = f"Siege Assault at {info['space']}"
        r_att = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": info["attacker"], "count": info["attDice"], "label": f"{lbl} — {info['attacker']}"})
        d_att = parse_dice_results(r_att.get("newLogLines") or [])
        h_att = sum(1 for x in d_att if x >= 5)
        d_def: List[int] = []
        h_def = 0
        if info["defDice"] > 0:
            def_side = info["defPowers"][0] if info["defPowers"] else info["controller"]
            def_actor = def_side if def_side in MAJOR_POWERS else "GM"
            r_def = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": def_actor, "count": info["defDice"], "label": f"{lbl} — {def_side}"})
            d_def = parse_dice_results(r_def.get("newLogLines") or [])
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
        upd = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: record_impulse_cp(rt, attacker, 1))
        if upd:
            _imp, cp_warn = upd

        if falls and args.capture:
            if info["key"]:
                plan = plan_key_capture(live_map, state["maps"]["Power Cards"], map_json, info["space"], attacker, actor=attacker)
                if plan["actions"]:
                    http_post_json(ctx.base_url, "/api/batch", {"actions": plan["actions"]})
                    captured = True
            else:
                decoded, _ = decode_spaces(live_map, map_json)
                hid = decoded[info["space"]].get("hexMarkerId")
                cmd = (POWERS.get(attacker) or {}).get("controlCommand")
                if hid and cmd:
                    http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": hid, "command": cmd, "actor": attacker})
                    captured = True
    elif rt_cur is not None:
        imp = rt_cur.get("impulse") or {}
        if imp.get("power") == attacker and imp.get("cpBudget") is not None:
            if int(imp.get("cpSpent") or 0) + 1 > int(imp["cpBudget"]):
                cp_warn = (
                    f"CP budget warning: {attacker} would spend {int(imp.get('cpSpent') or 0) + 1} CP "
                    f"vs {imp['cpBudget']} CP from '{imp.get('card') or 'card'}'."
                )

    violations = list(info.get("blockers") or [])
    if cp_warn:
        violations.append(cp_warn)
    val = make_validation(
        violations=violations,
        warnings=list(info.get("warnings") or []),
        notes=[f"Rule 15.1 Assault at {info['space']} ({info['attDice']}d6 vs {info['defDice']}d6)"] if not violations else [],
    )

    if ctx.as_json:
        print(json.dumps({**info, "roll": roll_res, "captured": captured, "validation": val}, indent=2))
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
            print(
                f"  RESULT: {info['space']} FALLS to {attacker}!"
                + (" (Control/Key captured!)" if captured else f" Run `./his {'capture-key' if info['key'] else 'flip'} {info['space']}` & apply casualties.")
            )
        else:
            print("  RESULT: Assault repulsed — apply casualties (`./his adjust`) and check Rule 15.3 siege outnumbering.")
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_piracy(args: argparse.Namespace, ctx: CliContext) -> int:
    target = normalize_power(args.target)
    if not target:
        print(f"ERROR: Unknown target power '{args.target}'.", file=sys.stderr)
        return 2
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map"})
    live_map = state["maps"]["Map"]
    gp = state.get("globalProperties") or {}
    try:
        info = compute_piracy_combat(live_map, map_json, args.sea_zone, target, global_props=gp)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    roll_res: Optional[dict] = None
    rt_for_val: Optional[dict] = None
    cp_warn: Optional[str] = None
    if args.roll:
        anti_dice = int(info["antiPiracyDice"])
        pir_dice = int(info["piracyDice"])
        d_anti: List[int] = []
        h_anti = 0
        if anti_dice > 0:
            def_actor = target if target in MAJOR_POWERS else "GM"
            r_anti = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": def_actor, "count": anti_dice, "label": f"Anti-Piracy in {info['seaZone']} ({target})"})
            d_anti = parse_dice_results(r_anti.get("newLogLines") or [])
            h_anti = sum(1 for x in d_anti if x >= 5)
        surviving_dice = max(0, pir_dice - h_anti)
        d_pir: List[int] = []
        h_pir = 0
        if surviving_dice > 0:
            r_pir = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": "Ottoman", "count": surviving_dice, "label": f"Ottoman Piracy in {info['seaZone']} vs {target}"})
            d_pir = parse_dice_results(r_pir.get("newLogLines") or [])
            h_pir = sum(1 for x in d_pir if x >= 5)
        roll_res = {"antiRolls": d_anti, "antiHits": h_anti, "survivingPiracyDice": surviving_dice, "piracyRolls": d_pir, "piracyHits": h_pir}
        upd = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: (*record_impulse_cp(rt, "Ottoman", 2), dict(rt)))
        if upd:
            _imp, cp_warn, rt_for_val = upd
    elif ctx.session_path and ctx.session:
        try:
            rt_for_val = load_runtime(ctx.session_path, ctx.session)
        except Exception:
            rt_for_val = None

    val = validate_piracy_posthoc(live_map, map_json, info["seaZone"], target, info, global_props=gp, runtime=rt_for_val)
    if cp_warn and cp_warn not in (val.get("violations") or []):
        val = make_validation(
            violations=list(val.get("violations") or []) + [cp_warn],
            warnings=list(val.get("warnings") or []),
            notes=list(val.get("notes") or []),
        )

    if ctx.as_json:
        print(json.dumps({**info, "roll": roll_res, "validation": val}, indent=2))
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
    for ln in format_validation_lines(val):
        print(ln)
    return 0


# ==================== Units, Keys, Flips, Diplomacy, Minors, Tracks ====================

def cmd_adjust(args: argparse.Namespace, ctx: CliContext) -> int:
    actor = resolve_actor(args, ctx)
    power = normalize_power(args.power) if args.power else (actor if actor in MAJOR_POWERS else (ctx.viewer if ctx.viewer in MAJOR_POWERS else None))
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

    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else True
    pool_pieces = ((state.get("maps") or {}).get("Land/Naval Units") or {}).get("pieces") or []
    decoded, sea_pieces = decode_spaces(live_map, map_json)

    commands_by_id: Dict[str, List[str]] = {}
    if sp_name:
        dest_payload: Dict[str, Any] = {"map": "Map", "region": decoded[sp_name]["vassalRegion"]}
        try:
            cmd_map = http_get_json(
                ctx.base_url,
                "/api/map",
                {"name": "Map", "viewer": ctx.viewer, "locations": decoded[sp_name]["vassalRegion"], "includeCommands": "true"},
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

    rt = load_runtime(ctx.session_path, ctx.session) if (ctx.session_path and ctx.session) else None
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
        if ctx.as_json:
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

    resp = http_post_json(ctx.base_url, "/api/batch", {"actor": actor, "actions": plan["actions"]})
    if ctx.as_json:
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


def cmd_capture_key(args: argparse.Namespace, ctx: CliContext) -> int:
    actor = resolve_actor(args, ctx)
    target_p = normalize_power(args.by) if args.by else (actor if actor in MAJOR_POWERS else None)
    if not target_p:
        print("ERROR: Specify --by <Power>.", file=sys.stderr)
        return 2

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    pc_map = (state.get("maps") or {}).get("Power Cards") or {}

    decoded, _ = decode_spaces(live_map, map_json)
    plan = plan_key_capture(live_map, pc_map, map_json, args.space, target_p, actor=actor)
    if plan.get("alreadyControlled"):
        print(f"{plan['space']} is already controlled by {target_p}.")
        return 0

    val = validate_capture_key_posthoc(decoded, plan["space"], target_p)
    if args.dry_run:
        if ctx.as_json:
            print(json.dumps({**plan, "validation": val}, indent=2))
            return 0
        print(f"[DRY-RUN] Capture Key {plan['space']}: {plan['oldController']} -> {plan['newController']}")
        for n in plan.get("notes") or []:
            print(f"  - {n}")
        for ln in format_validation_lines(val):
            print(ln)
        return 0

    resp = http_post_json(ctx.base_url, "/api/batch", {"actor": actor, "actions": plan["actions"]})
    if ctx.as_json:
        print(json.dumps({"plan": plan, "response": resp, "validation": val}, indent=2))
        return 0
    print(f"Captured Key {plan['space']}: {plan['oldController']} -> {plan['newController']} (logSeq=#{resp.get('logSeq', '?')})")
    for n in plan.get("notes") or []:
        print(f"  - {n}")
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_flip(args: argparse.Namespace, ctx: CliContext) -> int:
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    gp = state.get("globalProperties") or {}
    decoded, _ = decode_spaces(live_map, map_json)
    space_idx, _ = build_space_lookup(map_json)

    sp_name, _ = resolve_space_name(args.space, space_idx)
    if not sp_name:
        print(f"ERROR: Unknown space '{args.space}'.", file=sys.stderr)
        return 2
    sp = decoded[sp_name]
    actor = resolve_actor(args, ctx)
    actions_done: List[str] = []
    diplo = None if "SLeague" in gp else DiplomacyState.from_map(live_map)
    sl_active = is_schmalkaldic_active(gp, diplo)
    want_rel_val: Optional[str] = None
    want_ctrl_val: Optional[str] = None
    want_unrest_val: Optional[bool] = None
    unrest_val: Optional[dict] = None
    cp_summary = ""

    if args.religion:
        want_rel = (
            "Catholic" if norm_key(args.religion).startswith("cat") else (
                "Protestant" if norm_key(args.religion).startswith("prot") else None
            )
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
            http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": marker_id, "command": cmd_name, "actor": actor})
            actions_done.append(f"religion -> {want_rel} (piece {marker_id})")
            if want_rel == "Protestant" and sp.get("electorate") and not getattr(args, "no_electorate_troops", False):
                deployed, note = deploy_electorate_if_needed(ctx.base_url, live_map, sp, sl_active)
                if deployed:
                    actions_done.append(f"deployed Electorate troops ({', '.join(deployed)}) -> {sp_name}")
                elif note:
                    actions_done.append(note)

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
            http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": marker_id, "command": ctrl_cmd, "actor": actor})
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
            detail = http_get_json(ctx.base_url, "/api/piece", {"id": marker_id, "viewer": ctx.viewer})
            cmds = [c.get("name", "") for c in ((detail.get("piece") or detail).get("commands") or [])]
            cmd_name = next((c for c in cmds if "unrest" in c.lower()), "Unrest")
            http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": marker_id, "command": cmd_name, "actor": actor})
            actions_done.append(f"unrest -> {'ON' if want_unrest else 'OFF'} via '{cmd_name}'")
            if not want_unrest:
                is_free = bool(getattr(args, "free", False))
                unrest_cp = 0 if is_free else 2
                if not is_free:
                    upd_res = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: record_impulse_cp(rt, actor, 2))
                    if upd_res:
                        imp, _ = upd_res
                        if imp.get("cpBudget") is not None:
                            cp_summary = f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"
                rt = load_runtime(ctx.session_path, ctx.session) if (ctx.session_path and ctx.session) else None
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
    if ctx.as_json:
        print(json.dumps({"space": sp_name, "actions": actions_done, "validation": val}, indent=2))
        return 0
    print(f"Updated {sp_name}: " + "; ".join(actions_done) + cp_summary)
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_diplo_mark(args: argparse.Namespace, ctx: CliContext) -> int:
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
    actor = resolve_actor(args, ctx)
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp)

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
    val = validate_diplo_mark_posthoc(live_map, a, b, mode, sl_active=sl_active)

    if args.dry_run:
        out = {"pair": [a, b], "region": region, "zone": zone, "mode": mode, "actions": actions, "dow": dow_info, "validation": val}
        if ctx.as_json:
            print(json.dumps(out, indent=2))
        else:
            print(f"[DRY-RUN] diplo-mark {a} <-> {b} ({region}): mode={mode} ({len(actions)} action(s))")
            if dow_info:
                print(f"  DOW Cost ({a} -> {b}): {dow_info['cost']}")
                for w in dow_info["warnings"]:
                    print(f"  WARN: {w}")
            for ln in format_validation_lines(val):
                print(ln)
        return 0

    if actions:
        res = http_post_json(ctx.base_url, "/api/batch", {"actions": actions})
        if ctx.as_json:
            print(json.dumps({"region": region, "mode": mode, "dow": dow_info, "result": res, "validation": val}, indent=2))
            return 0
    elif ctx.as_json:
        print(json.dumps({"region": region, "mode": mode, "noop": True, "validation": val}, indent=2))
        return 0

    lbl = "AT WAR" if mode == "war" else ("ALLIED" if mode == "ally" else "CLEARED")
    print(f"Diplomacy box '{region}' ({zone}) -> {lbl} ({len(actions)} op(s)).")
    if dow_info:
        print(f"  Rule 9.6 DOW cost ({a} -> {b}): {dow_info['cost']}")
        for w in dow_info["warnings"]:
            print(f"  WARN: {w}")
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_activate_minor(args: argparse.Namespace, ctx: CliContext) -> int:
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

    explicit_from: Optional[str] = None
    if getattr(args, "from_power", None):
        explicit_from = normalize_power(args.from_power)
        if not explicit_from:
            print(f"ERROR: Unknown --from power '{args.from_power}'.", file=sys.stderr)
            return 2

    actor = resolve_actor(args, ctx)
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
    live_map = state["maps"]["Map"]
    pc_map = state["maps"]["Power Cards"]
    decoded, _ = decode_spaces(live_map, map_json)
    key_spaces, non_key_spaces = minor_power_spaces(minor, map_json)

    actions: List[dict] = []
    notes: List[str] = []

    all_minor_regions: Dict[str, str] = {}
    for mp in MAJOR_POWERS:
        rname, _ = diplomacy_region_name(mp, minor)
        if rname:
            all_minor_regions[rname] = mp

    prev_allies: List[str] = []
    for p in live_map.get("pieces") or []:
        loc = str(p.get("location") or "")
        bn = str(p.get("basicName") or "")
        if loc not in all_minor_regions:
            continue
        mp = all_minor_regions[loc]
        if not args.deactivate:
            if bn == "Allied":
                if mp != by_power and mp not in prev_allies:
                    prev_allies.append(mp)
                actions.append({"op": "delete", "pieceId": p["id"], "actor": actor})
                notes.append(f"Removed Allied in '{loc}'")
            elif bn == "At War" and loc == region:
                actions.append({"op": "delete", "pieceId": p["id"], "actor": actor})
                notes.append(f"Removed At War in '{loc}'")
        elif loc == region and bn in ("At War", "Allied"):
            actions.append({"op": "delete", "pieceId": p["id"], "actor": actor})
            notes.append(f"Removed {bn} in '{loc}'")

    if not args.deactivate:
        actions.append({"op": "spawn", "slot": "Allied", "map": "Map", "region": region, "actor": actor})
        notes.append(f"Placed Allied marker in '{region}'")

    if not args.deactivate:
        from_sources: Set[str] = {minor}
        from_sources.update(prev_allies)
        if explicit_from:
            from_sources.add(explicit_from)
        from_sources.discard(by_power)

        ctrl_cmd = (POWERS.get(by_power) or {}).get("controlCommand")
        used_key_ids = set()
        for ksp in key_spaces:
            if decoded[ksp]["controller"] in from_sources:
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
            if sp["controller"] in from_sources and sp.get("hexMarkerId") and ctrl_cmd:
                actions.append({"op": "command", "pieceId": sp["hexMarkerId"], "command": ctrl_cmd, "actor": actor})
                notes.append(f"Flipped {nsp} -> {by_power}")
    else:
        deact_sources = {by_power}
        if explicit_from:
            deact_sources.add(explicit_from)
        for ksp in key_spaces:
            if decoded[ksp]["controller"] in deact_sources:
                plan = plan_key_capture(live_map, pc_map, map_json, ksp, minor, actor=actor)
                actions.extend(plan["actions"])
                notes.extend(plan.get("notes") or [f"Returned Key {ksp} -> {minor}"])
        for nsp in non_key_spaces:
            sp = decoded[nsp]
            if sp["controller"] in deact_sources and sp.get("hexMarkerId"):
                actions.append({"op": "command", "pieceId": sp["hexMarkerId"], "command": "Independent", "actor": actor})
                notes.append(f"Returned {nsp} -> {minor} (Independent hex)")

    val = validate_activate_minor_posthoc(live_map, map_json, minor, by_power, deactivate=bool(args.deactivate))

    if args.dry_run:
        if ctx.as_json:
            print(json.dumps({"minor": minor, "by": by_power, "prevAllies": prev_allies, "deactivate": bool(args.deactivate), "notes": notes, "actions": actions, "validation": val}, indent=2))
        else:
            verb = "Deactivate" if args.deactivate else "Activate"
            prev_s = f" (transferring from {', '.join(prev_allies)})" if prev_allies and not args.deactivate else ""
            print(f"[DRY-RUN] {verb} {minor} ({by_power}){prev_s} — {len(actions)} op(s):")
            for n in notes:
                print(f"  - {n}")
            for ln in format_validation_lines(val):
                print(ln)
        return 0

    if actions:
        http_post_json(ctx.base_url, "/api/batch", {"actions": actions})
    if ctx.as_json:
        print(json.dumps({"minor": minor, "by": by_power, "prevAllies": prev_allies, "deactivate": bool(args.deactivate), "notes": notes, "actions": actions, "validation": val}, indent=2))
        return 0
    verb = "Deactivated" if args.deactivate else "Activated"
    prev_s = f" (transferred from {', '.join(prev_allies)})" if prev_allies and not args.deactivate else ""
    print(f"{verb} {minor} for {by_power}{prev_s} ({len(actions)} op(s)):")
    for n in notes:
        print(f"  - {n}")
    for ln in format_validation_lines(val):
        print(ln)
    if not args.quiet:
        post_act_silent(ctx.base_url, actor, f"{verb} {minor} as {by_power} ally ({', '.join(key_spaces + non_key_spaces)}).")
    return 0


def cmd_track(args: argparse.Namespace, ctx: CliContext) -> int:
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

    actor = resolve_actor(args, ctx)
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Power Cards"})
    gp = state.get("globalProperties") or {}
    cur_val = int(gp.get(spec["prop"]) or 0)
    raw_target = num if is_abs else (cur_val + num)

    pc_pieces = (state["maps"].get("Power Cards") or {}).get("pieces") or []
    piece = next((p for p in pc_pieces if norm_key(str(p.get("basicName") or "")) == norm_key(spec["piece"])), None)

    cur_vp = int(gp.get("StPetersVP") or 0)
    new_vp = cur_vp
    vp_gain = 0
    cp_spent_delta = 0

    if key == "stpeters-cp" and raw_target >= 5:
        rollovers = raw_target // 5
        vp_room = max(0, 5 - cur_vp)
        vp_gain = min(rollovers, vp_room)
        new_vp = cur_vp + vp_gain
        new_val = (raw_target % 5) if vp_room > 0 else 5
        cp_spent_delta = num if not is_abs else max(0, raw_target - cur_val)
    else:
        new_val = max(spec["min"], min(spec["max"], raw_target))
        cp_spent_delta = max(0, new_val - cur_val)

    delta = new_val - cur_val
    actions: List[dict] = []

    if key == "stpeters-cp" and vp_gain > 0:
        if piece is not None:
            if delta != 0:
                cmd_name = spec["inc"] if delta > 0 else spec["dec"]
                for _ in range(abs(delta)):
                    actions.append({"op": "command", "pieceId": piece["id"], "command": cmd_name, "actor": actor})
        else:
            actions.append({"op": "property", "name": spec["prop"], "value": new_val, "actor": actor})
        vp_piece = next((p for p in pc_pieces if norm_key(str(p.get("basicName") or "")) == norm_key("St. Peter's VP")), None)
        if vp_piece is not None:
            for _ in range(vp_gain):
                actions.append({"op": "command", "pieceId": vp_piece["id"], "command": "Add VP", "actor": actor})
        else:
            actions.append({"op": "property", "name": "StPetersVP", "value": new_vp, "actor": actor})
    elif spec["kind"] == "cmd" and piece is not None and delta != 0:
        cmd_name = spec["inc"] if delta > 0 else spec["dec"]
        for _ in range(abs(delta)):
            actions.append({"op": "command", "pieceId": piece["id"], "command": cmd_name, "actor": actor})
    elif spec["kind"] == "region" and piece is not None:
        rx: Optional[int] = None
        ry: Optional[int] = None
        try:
            locs = http_get_json(ctx.base_url, "/api/locations", {"map": "Power Cards"})
            for reg in locs.get("regions") or []:
                if str(reg.get("name") or "") == str(new_val) and norm_key(reg.get("zone")) == norm_key(spec["zone"]):
                    if reg.get("x") is not None and reg.get("y") is not None:
                        rx = int(reg["x"])
                        ry = int(reg["y"])
                    break
        except Exception:
            pass
        move_act: dict = {
            "op": "move",
            "pieceId": piece["id"],
            "map": "Power Cards",
            "zone": spec["zone"],
            "region": str(new_val),
            "actor": actor,
        }
        if rx is not None and ry is not None:
            move_act["x"] = rx
            move_act["y"] = ry
            move_act["snap"] = False
        actions.append(move_act)
        actions.append({"op": "property", "name": spec["prop"], "value": new_val, "actor": actor})
    else:
        actions.append({"op": "property", "name": spec["prop"], "value": new_val, "actor": actor})

    eff_power = actor if actor in MAJOR_POWERS else spec["power"]
    charge_cp = cp_spent_delta if (spec.get("cpTrack") and cp_spent_delta > 0 and not getattr(args, "free", False)) else 0

    completion_banner: Optional[str] = None
    if spec.get("kindLabel") == "nt" and new_val == 6 and cur_val < 6:
        completion_banner = f"*** {spec['lang']} New Testament COMPLETE (6/6)! Immediately execute 6 Reformation attempts in the {spec['lang']} language zone (Rule 18.1). ***"
    elif spec.get("kindLabel") == "bible" and new_val == 10 and cur_val < 10:
        completion_banner = f"*** {spec['lang']} Full Bible COMPLETE (10/10)! Immediately execute 6 Reformation attempts in the {spec['lang']} language zone (+1 Protestant die roll modifier from now on) AND award +1 Bonus VP to Protestant (Rule 18.1)! ***"

    rollover_banner: Optional[str] = None
    if vp_gain > 0:
        rollover_banner = f"*** ST. PETER'S ROLLOVER (Rule 18.7): +{cp_spent_delta} CP rolled over +{vp_gain} StPetersVP ({cur_vp} -> {new_vp}/5 VP; StPetersCP {cur_val} -> {new_val})! ***"

    if args.dry_run:
        rt_cur: Optional[dict] = None
        if ctx.session_path and ctx.session:
            try:
                rt_cur = load_runtime(ctx.session_path, ctx.session)
            except Exception:
                rt_cur = None
        val = validate_track_posthoc(key, cur_val, new_val, eff_power, global_props=gp, cp_cost=charge_cp, runtime=rt_cur)
        if ctx.as_json:
            print(json.dumps({
                "dryRun": True,
                "track": key,
                "prop": spec["prop"],
                "curVal": cur_val,
                "newVal": new_val,
                "delta": delta,
                "cpCost": charge_cp,
                "rollover": {"vpGain": vp_gain, "curVP": cur_vp, "newVP": new_vp} if key == "stpeters-cp" else None,
                "actions": actions,
                "validation": val,
            }, indent=2))
            return 0
        print(f"[DRY-RUN] track {key}: {cur_val} -> {new_val} (delta={delta:+d}, cp={charge_cp}, {len(actions)} op(s))")
        if rollover_banner:
            print(f"  {rollover_banner}")
        if completion_banner:
            print(f"  {completion_banner}")
        for ln in format_validation_lines(val):
            print(ln)
        return 0

    res = http_post_json(ctx.base_url, "/api/batch", {"actor": actor, "actions": actions}) if actions else {"ok": True, "noop": True}
    rt_for_val: Optional[dict] = None
    cp_warn: Optional[str] = None
    cp_summary = ""
    if charge_cp > 0:
        upd = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: (*record_impulse_cp(rt, eff_power, charge_cp), dict(rt)))
        if upd:
            imp, cp_warn, rt_for_val = upd
            if imp.get("cpBudget") is not None:
                cp_summary = f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"
    elif ctx.session_path and ctx.session:
        try:
            rt_for_val = load_runtime(ctx.session_path, ctx.session)
        except Exception:
            rt_for_val = None

    val = validate_track_posthoc(key, cur_val, new_val, eff_power, global_props=gp, cp_cost=charge_cp, runtime=rt_for_val)
    if cp_warn and cp_warn not in (val.get("violations") or []):
        val = make_validation(
            violations=list(val.get("violations") or []) + [cp_warn],
            warnings=list(val.get("warnings") or []),
            notes=list(val.get("notes") or []),
        )

    if ctx.as_json:
        print(json.dumps({
            "track": key,
            "prop": spec["prop"],
            "curVal": cur_val,
            "newVal": new_val,
            "delta": delta,
            "cpCost": charge_cp,
            "rollover": {"vpGain": vp_gain, "curVP": cur_vp, "newVP": new_vp} if key == "stpeters-cp" else None,
            "actions": actions,
            "result": res,
            "validation": val,
        }, indent=2))
        return 0

    print(f"Track '{key}' ({spec['prop']}): {cur_val} -> {new_val} (delta={delta:+d}){cp_summary}.")
    if rollover_banner:
        print(f"  {rollover_banner}")
    if completion_banner:
        print(f"  {completion_banner}")
    for ln in format_validation_lines(val):
        print(ln)
    return 0


# ==================== Low-Level Piece, Property, Dice & Chat Actions ====================

def cmd_command(args: argparse.Namespace, ctx: CliContext) -> int:
    raw_ids = list(args.piece_ids)
    cmd_name = args.cmd_name
    if not cmd_name:
        if len(raw_ids) < 2:
            print("ERROR: Usage: `./his command <pieceId...> \"<Command Name>\"` (or pass --cmd).", file=sys.stderr)
            return 2
        cmd_name = raw_ids[-1]
        raw_ids = raw_ids[:-1]

    piece_ids = split_csv_args(raw_ids)
    if not piece_ids:
        print("ERROR: Provide one or more piece IDs.", file=sys.stderr)
        return 2
    actor = resolve_actor(args, ctx)
    resp = http_post_json(ctx.base_url, "/api/pieces/command", {"pieceIds": piece_ids, "command": cmd_name, "actor": actor})
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
        return 0
    print(f"Executed '{cmd_name}' on {len(piece_ids)} piece(s) (logSeq=#{resp.get('logSeq', '?')})")
    for ln in resp.get("newLogLines") or []:
        print(f"  {ln}")
    return 0


def cmd_move(args: argparse.Namespace, ctx: CliContext) -> int:
    piece_ids = split_csv_args(args.piece_ids)
    if not piece_ids:
        print("ERROR: Provide one or more piece IDs.", file=sys.stderr)
        return 2

    actor = resolve_actor(args, ctx)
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
                pre_state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map"})
        except Exception:
            pre_state = None

    resp = http_post_json(ctx.base_url, "/api/pieces/move", payload)

    val: Optional[dict] = None
    if pre_state and map_json and (dest_space or dest_sea):
        try:
            pre_map = (pre_state.get("maps") or {}).get("Map") or {}
            gp = pre_state.get("globalProperties") or {}
            sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else True
            rt = load_runtime(ctx.session_path, ctx.session) if (ctx.session_path and ctx.session) else None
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

    if ctx.as_json:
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


def cmd_spawn(args: argparse.Namespace, ctx: CliContext) -> int:
    actor = resolve_actor(args, ctx)
    dest_raw = args.to.strip()
    dest_payload = build_destination_payload(dest_raw, args.map, args.zone)
    payload: Dict[str, Any] = {"slot": args.slot, "actor": actor, **dest_payload}

    resp = http_post_json(ctx.base_url, "/api/pieces/spawn", payload)
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
    else:
        pid = (resp.get("piece") or {}).get("id") or resp.get("pieceId") or "?"
        print(f"Spawned '{args.slot}' -> {payload.get('map', args.map or 'Map')}/{dest_raw} (id={pid})")
    return 0


def cmd_delete(args: argparse.Namespace, ctx: CliContext) -> int:
    piece_ids = split_csv_args(args.piece_ids)
    if not piece_ids:
        print("ERROR: Provide one or more piece IDs.", file=sys.stderr)
        return 2
    actor = resolve_actor(args, ctx)
    resp = http_post_json(ctx.base_url, "/api/pieces/delete", {"pieceIds": piece_ids, "actor": actor})
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
        return 0
    print(f"Deleted {len(piece_ids)} piece(s) (logSeq=#{resp.get('logSeq', '?')})")
    return 0


def cmd_prop(args: argparse.Namespace, ctx: CliContext) -> int:
    actor = resolve_actor(args, ctx)
    resp = http_post_json(ctx.base_url, "/api/properties/set", {"name": args.name, "value": args.value, "actor": actor})
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
    else:
        print(f"Property {resp.get('name')}: {resp.get('oldValue')} -> {resp.get('newValue')}")
    return 0


def cmd_roll(args: argparse.Namespace, ctx: CliContext) -> int:
    default_actor = resolve_actor(args, ctx)
    results = []
    for spec in args.specs:
        if ":" in spec:
            raw_actor, raw_count = spec.split(":", 1)
            actor = normalize_power(raw_actor) or raw_actor
            count = int(raw_count)
        else:
            actor = default_actor
            count = int(spec)
        label = args.label or ""
        roll_label = f"{label} ({actor} {count}d6)" if (len(args.specs) > 1 and label) else label
        payload: Dict[str, Any] = {"actor": actor, "count": count}
        if roll_label:
            payload["label"] = roll_label
        resp = http_post_json(ctx.base_url, "/api/dice/roll", payload)
        lines = resp.get("newLogLines") or []
        dice = parse_dice_results(lines)
        results.append({
            "actor": actor,
            "count": count,
            "dice": dice,
            "hits56": sum(1 for d in dice if d >= 5),
            "hits36": sum(1 for d in dice if d >= 3),
            "highest": max(dice) if dice else None,
            "newLogLines": lines,
        })

    if ctx.as_json:
        print(json.dumps(results, indent=2))
        return 0

    for r in results:
        dice_s = ", ".join(str(d) for d in r["dice"]) if r["dice"] else "(check log)"
        extra = f" | 3-6 hits={r['hits36']}" if args.siege_artillery else ""
        print(f"{r['actor']} ({r['count']}d6): [{dice_s}] -> 5-6 hits={r['hits56']}, high={r['highest']}{extra}")
    return 0


def cmd_chat(args: argparse.Namespace, ctx: CliContext) -> int:
    msg = " ".join(args.message).strip()
    if not msg:
        print("ERROR: Chat message cannot be empty.", file=sys.stderr)
        return 2
    actor = resolve_actor(args, ctx)
    resp = http_post_json(ctx.base_url, "/api/chat", {"actor": actor, "message": msg})
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
    else:
        print(f"Posted chat as {actor} (logSeq=#{resp.get('logSeq', '?')}): {msg}")
    return 0


def cmd_button(args: argparse.Namespace, ctx: CliContext) -> int:
    actor = resolve_actor(args, ctx)
    payload: Dict[str, Any] = {"name": args.name, "actor": actor}
    if args.map:
        payload["map"] = args.map
    resp = http_post_json(ctx.base_url, "/api/buttons/trigger", payload)
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
        return 0
    print(f"Triggered button '{args.name}' (logSeq=#{resp.get('logSeq', '?')})")
    for ln in resp.get("newLogLines") or []:
        print(f"  {ln}")
    return 0


# ==================== Theological Debate ====================

def cmd_debate(args: argparse.Namespace, ctx: CliContext) -> int:
    human_power = normalize_role(ctx.session.get("humanPower"))
    if ctx.caller_role and ctx.caller_role != "GM":
        if ctx.caller_role not in ("Papacy", "Protestant"):
            print(f"ERROR: Only GM, Papacy, or Protestant may invoke `./his debate` (detected role: {ctx.caller_role}).", file=sys.stderr)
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

    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Religion,Map"})
    all_debaters = extract_active_debaters(
        state.get("maps") or {},
        include_offboard=False,
        include_excomm_luther=True,
    )
    debaters = [
        d for d in all_debaters
        if d.get("status") in ("active", "excommunicated") and (d.get("map") == "Religion" or d.get("excommunicated"))
    ]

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
        sub_check: Optional[dict] = None
        if lang_zone == "German" and not args.dry_run:
            code, resp = http_request_status("POST", ctx.base_url, "/api/reactions/eligible", payload={"trigger": "debate_german", "actor": att_side})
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

            upd_res = update_impulse_runtime(ctx.session_path, ctx.session, _charge_debate_draw)
            if upd_res:
                imp, _ = upd_res
                if imp.get("cpBudget") is not None:
                    cp_summary = f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"

        post_rt = load_runtime(ctx.session_path, ctx.session) if (ctx.session_path and ctx.session) else None
        val = validate_debate_posthoc(
            lang_zone,
            att_side,
            attacker,
            defender,
            cp_cost=eff_cp,
            runtime=post_rt,
        )
        if ctx.as_json:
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

        upd_res = update_impulse_runtime(ctx.session_path, ctx.session, _charge_debate_resolve)
        if upd_res:
            imp, _ = upd_res
            if imp.get("cpBudget") is not None:
                cp_summary = f" | Impulse CP: {imp['cpSpent']}/{imp['cpBudget']} ({imp['cpBudget'] - imp['cpSpent']} left)"

    lbl = f"{lang_zone} Debate: {attacker['name']} ({att_dice}d6) vs {defender['name']} ({def_dice}d6)"
    r_att = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": att_side, "count": att_dice, "label": f"{lbl} — {att_side}"})
    r_def = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": def_side, "count": def_dice, "label": f"{lbl} — {def_side}"})
    d_att = parse_dice_results(r_att.get("newLogLines") or [])
    d_def = parse_dice_results(r_def.get("newLogLines") or [])
    h_att = sum(1 for x in d_att if x >= 5)
    h_def = sum(1 for x in d_def if x >= 5)

    for deb, side_owner in ((attacker, att_side), (defender, def_side)):
        if not deb["committed"]:
            http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": deb["id"], "command": "Commit", "actor": side_owner})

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
            http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": loser_deb["id"], "command": fate_cmd, "actor": winner})
            fate_applied = True

    campeggio_check = bool(campeggio_active and winner is not None and winner != "Papacy")
    post_rt = load_runtime(ctx.session_path, ctx.session) if (ctx.session_path and ctx.session) else None
    val = validate_debate_posthoc(
        lang_zone,
        att_side,
        attacker,
        defender,
        cp_cost=eff_cp,
        runtime=post_rt,
    )

    if ctx.as_json:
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


def cmd_sort_stacks(args: argparse.Namespace, ctx: CliContext) -> int:
    """Sort and consolidate mixed map stacks cleanly bottom-to-top via `POST /api/map/sort-stacks`."""
    map_name = (args.map or "Map").strip() or "Map"
    raw_spaces = split_csv_args(args.spaces)
    spaces: List[str] = []
    if raw_spaces:
        if norm_key(map_name) == "map":
            map_json = load_map_json()
            space_idx, sea_idx = build_space_lookup(map_json)
            for tok in raw_spaces:
                sp_name, sea_name = resolve_space_name(tok, space_idx, sea_idx)
                resolved = sp_name or sea_name or tok
                if resolved not in spaces:
                    spaces.append(resolved)
        else:
            for tok in raw_spaces:
                if tok not in spaces:
                    spaces.append(tok)

    actor = resolve_actor(args, ctx)
    payload: Dict[str, Any] = {
        "map": map_name,
        "snap": not bool(args.no_snap),
        "consolidate": not bool(args.no_consolidate),
        "dryRun": bool(args.dry_run),
        "actor": actor,
    }
    if spaces:
        payload["spaces"] = spaces

    res = http_post_json(ctx.base_url, "/api/map/sort-stacks", payload)
    if ctx.as_json:
        print(json.dumps(res, indent=2))
        return 0

    prefix = "[DRY-RUN] " if (bool(args.dry_run) or res.get("dryRun")) else ""
    sorted_cnt = int(res.get("sortedStacks") or 0)
    consolidated_cnt = int(res.get("consolidatedStacks") or 0)
    moved_cnt = int(res.get("movedPieces") or 0)
    chit_groups = int(res.get("consolidatedChitGroups") or 0)
    chits_reduced = int(res.get("chitsReduced") or 0)
    chit_s = (
        f", chitGroups={chit_groups}, chitsReduced={chits_reduced}"
        if (chit_groups or chits_reduced)
        else ""
    )
    affected = list(res.get("spaces") or [])
    sp_summary = ", ".join(str(s) for s in affected) if affected else "(none)"
    print(
        f"{prefix}Sorted {sorted_cnt} stack(s) on '{res.get('map', map_name)}' "
        f"(consolidated={consolidated_cnt}, moved={moved_cnt}{chit_s}): {sp_summary}"
    )
    return 0


def cmd_debater(args: argparse.Namespace, ctx: CliContext) -> int:
    """Piece-ID-free debater mutation (`--commit`, `--uncommit`, `--burn`, `--disgrace`, `--return-pool`) or GM `--turn-setup N`."""
    if args.turn_setup is not None:
        if ctx.caller_role and ctx.caller_role != "GM":
            print("ERROR: Only GM can run `./his debater --turn-setup <N>`.", file=sys.stderr)
            return 2
        res = run_debater_turn_setup(ctx.base_url, ctx.viewer, int(args.turn_setup), dry_run=bool(args.dry_run))
        if ctx.as_json:
            print(json.dumps(res, indent=2))
            return 0
        pfx = "[DRY-RUN] " if args.dry_run else ""
        print(f"{pfx}Debater Turn {res['turn']} Setup:")
        print("  Uncommitted: " + (", ".join(res["uncommitted"]) or "(none)"))
        print("  Entered:     " + (", ".join(res["entered"]) or "(none)"))
        if res["skippedConditional"]:
            print("  Conditional (held offboard): " + ", ".join(res["skippedConditional"]))
        return 0

    if not args.name:
        print("ERROR: Provide a debater name (e.g. `./his debater Bucer --commit`) or `--turn-setup <N>`.", file=sys.stderr)
        return 2

    actor = resolve_actor(args, ctx)
    rel_map = http_get_json(ctx.base_url, "/api/map", {"name": "Religion", "viewer": ctx.viewer, "includeCommands": "true"})
    q = norm_key(args.name)
    matches = []
    for p in rel_map.get("pieces") or []:
        props = p.get("properties") or {}
        if "DebateVal" not in props:
            continue
        dname = str(p.get("basicName") or p.get("name") or "")
        if norm_key(dname) == q or q in norm_key(dname):
            matches.append(p)
    if not matches:
        print(f"ERROR: Debater '{args.name}' not found on Religion map.", file=sys.stderr)
        return 2
    if len(matches) > 1:
        exact = [p for p in matches if norm_key(str(p.get("basicName") or "")) == q]
        if len(exact) == 1:
            matches = exact
        else:
            print("ERROR: Ambiguous debater name: " + ", ".join(str(p.get("basicName")) for p in matches), file=sys.stderr)
            return 2

    pc = matches[0]
    dname = str(pc.get("basicName") or pc.get("name") or "")
    props = pc.get("properties") or {}
    cmds = [str(c.get("name") or "") for c in (pc.get("commands") or []) if c.get("name")]
    rel = str(props.get("Religion") or "")
    loc = str(pc.get("location") or "")

    want_action = (
        "commit" if args.commit else
        "uncommit" if args.uncommit else
        "burn" if args.burn else
        "disgrace" if args.disgrace else
        "return_pool" if args.return_pool else ""
    )
    if not want_action:
        print(f"Debater {dname} (id={pc['id']} | {rel} | val={props.get('DebateVal')} | {props.get('Commitment')} @ {loc}) | cmds={cmds}")
        return 0

    cmd_needles = {
        "commit": ("commit",),
        "uncommit": ("uncommit",),
        "burn": ("burned at the stake", "burn"),
        "disgrace": ("disgraced", "disgrace"),
        "return_pool": ("return to pool",),
    }[want_action]
    chosen_cmd = None
    for nd in cmd_needles:
        for c in cmds:
            if norm_key(c) == norm_key(nd) or nd in c.lower():
                chosen_cmd = c
                break
        if chosen_cmd:
            break

    violations: List[str] = []
    if loc == "offboard" and want_action != "return_pool":
        violations.append(f"Debater {dname} is offboard (EntryTurn={props.get('EntryTurn')}) — cannot {want_action}.")
    if want_action == "burn" and rel == "Catholic":
        violations.append(f"Rule 18.5: Catholic debater {dname} is Disgraced, not Burned at the Stake.")
    if want_action == "disgrace" and rel != "Catholic":
        violations.append(f"Rule 18.5: Protestant debater {dname} is Burned at the Stake, not Disgraced.")

    if not chosen_cmd:
        print(f"ERROR: Command for '--{want_action.replace('_', '-')}' not enabled on {dname} (available: {cmds}).", file=sys.stderr)
        return 2

    val = make_validation(violations, notes=[] if violations else [f"{dname} -> '{chosen_cmd}'"])
    if args.dry_run:
        if ctx.as_json:
            print(json.dumps({"dryRun": True, "debater": dname, "id": pc["id"], "command": chosen_cmd, "validation": val}, indent=2))
        else:
            print(f"[DRY-RUN] Debater {dname} ({pc['id']}): '{chosen_cmd}'")
            for ln in format_validation_lines(val):
                print(ln)
        return 0

    http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": pc["id"], "command": chosen_cmd, "actor": actor})
    if ctx.as_json:
        print(json.dumps({"debater": dname, "id": pc["id"], "command": chosen_cmd, "validation": val}, indent=2))
        return 0
    print(f"Debater {dname} ({pc['id']}): executed '{chosen_cmd}'.")
    for ln in format_validation_lines(val):
        print(ln)
    return 0


def cmd_chateau(args: argparse.Namespace, ctx: CliContext) -> int:
    """Compute (and optionally --roll / --apply) France's Patron of the Arts Chateau Table."""
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
    plan = compute_chateau_plan(state, map_json, tournament=bool(args.tournament))
    extra_mod = int(args.mod)
    total_mod = plan["totalMod"] + extra_mod

    roll_res: Optional[dict] = None
    want_roll = bool(args.roll or args.apply)
    if want_roll:
        r = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": "France", "count": 1, "label": "Patron of the Arts — Chateau Table"})
        dice = parse_dice_results(r.get("newLogLines") or [])
        raw = dice[0] if dice else 0
        total = raw + total_mod
        ev = evaluate_chateau_roll(total)
        vp_applied = False
        if args.apply and ev["vp"] > 0:
            pc_pieces = (state["maps"].get("Power Cards") or {}).get("pieces") or []
            ch_pc = next((p for p in pc_pieces if norm_key(str(p.get("basicName") or "")) == "chateaux vp"), None)
            if ch_pc:
                for _ in range(ev["vp"]):
                    http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": ch_pc["id"], "command": "Add VP", "actor": "France"})
                vp_applied = True
        roll_res = {"die": raw, "totalMod": total_mod, "total": total, **ev, "vpApplied": vp_applied}

    if ctx.as_json:
        print(json.dumps({**plan, "extraMod": extra_mod, "roll": roll_res}, indent=2))
        return 0

    print("=== Patron of the Arts — Chateau Table ===")
    print(f"  Ruler: {plan['ruler']} @ {plan['francisSpace'] or '?'} | Current ChateauxVP: {plan['currentChateauxVP']}")
    if plan["modifiers"]:
        for m in plan["modifiers"]:
            print(f"  Mod:   {m['value']:+d} — {m['reason']}")
    else:
        print("  Mod:   +0 (no board modifiers)")
    if extra_mod:
        print(f"  Extra: {extra_mod:+d} (--mod)")
    print(f"  Total: {total_mod:+d} to 1d6")
    if roll_res:
        app_s = " [ChateauxVP UPDATED]" if roll_res["vpApplied"] else (" (pass `--apply` or run `./his track chateaux +1`)" if roll_res["vp"] > 0 else "")
        print(f"  Roll:  1d6=[{roll_res['die']}] + ({roll_res['totalMod']:+d}) = {roll_res['total']} -> +{roll_res['vp']} VP | Cards: {roll_res['cards']}{app_s}")
    else:
        print("  Tip:   Pass `--roll --apply` to roll 1d6 and increment ChateauxVP automatically.")
    for ln in format_validation_lines(plan["validation"]):
        print(ln)
    return 0


def cmd_pregnancy(args: argparse.Namespace, ctx: CliContext) -> int:
    """Compute (and optionally --roll / --apply) England's Henry's Wives Pregnancy Chart (Rule 21.3)."""
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Power Cards"})
    cmds_by_id: Dict[str, List[str]] = {}
    try:
        pc_cmd = http_get_json(ctx.base_url, "/api/map", {"name": "Power Cards", "viewer": ctx.viewer, "includeCommands": "true"})
        for pc in pc_cmd.get("pieces") or []:
            pid = pc.get("id")
            if pid:
                cmds_by_id[pid] = [str(c.get("name") or "") for c in (pc.get("commands") or []) if c.get("name")]
    except Exception:
        pass

    plan = compute_pregnancy_plan(state, wife_override=args.wife, commands_by_id=cmds_by_id)
    want_roll = bool(args.roll or args.apply)
    roll_res: Optional[dict] = None
    if want_roll:
        r = http_post_json(ctx.base_url, "/api/dice/roll", {"actor": "England", "count": 1, "label": f"Henry's Wives Pregnancy Chart ({plan['wifeName']})"})
        dice = parse_dice_results(r.get("newLogLines") or [])
        raw = dice[0] if dice else 1
        ev = evaluate_pregnancy_roll(raw, plan, mod=int(args.mod))
        applied = False
        if args.apply and ev.get("pieceId") and ev.get("command"):
            http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": ev["pieceId"], "command": ev["command"], "actor": "England"})
            applied = True
        roll_res = {**ev, "applied": applied}

    if ctx.as_json:
        print(json.dumps({**plan, "chart": None, "roll": roll_res}, indent=2))
        return 0

    print("=== Henry's Wives Pregnancy Chart (Rule 21.3) ===")
    print(f"  Status:   {plan['maritalStatus'] or '?'} | Wife: {plan['wifeName']} | Jane Seymour bonus: {plan['janeBonus']:+d}")
    print(f"  Occupied: {plan['occupiedSlots'] or '(none)'} | EdwardBorn={plan['edwardBorn']} | ElizabethBorn={plan['elizabethBorn']}")
    if roll_res:
        bump_s = f" (bumped UP from occupied line {roll_res['bumpedFrom']}!)" if roll_res["bumpedFrom"] is not None else ""
        app_s = " [APPLIED IN VASSAL]" if roll_res["applied"] else (f" -> `./his command {roll_res['pieceId']} \"{roll_res['command']}\"`" if roll_res.get("pieceId") else "")
        print(f"  Roll:     1d6=[{roll_res['rawDie']}] -> mod={roll_res['modifiedRoll']} -> Line {roll_res['resolvedSlot']}{bump_s}: {roll_res['result']}{app_s}")
    else:
        print("  Tip:      Pass `--roll --apply` to roll 1d6, bump past occupied lines, and place the wife marker.")
    for ln in format_validation_lines(plan["validation"]):
        print(ln)
    return 0


# ==================== Subparser Registration ====================

def register_action_subcommands(add_sub: SubparserAdder) -> None:
    """Register all board-mutating gameplay action subcommands."""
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

    p_mc = add_sub("march", help="Piece-ID-free 1-step land march with auto counter-splitting and rules guardrails.")
    p_mc.add_argument("origin", help="Origin space.")
    p_mc.add_argument("dest", help="Adjacent destination space.")
    p_mc.add_argument("--units", default=None, help="Unit spec e.g. '4reg,2merc,1cav'.")
    p_mc.add_argument("--leaders", default=None, help="Comma-separated leader name(s) e.g. 'Suleiman,Ibrahim'.")
    p_mc.add_argument("--all", action="store_true", help="Move all own land units and army leaders in origin.")
    p_mc.add_argument("--power", default=None, help="Moving power (auto-detected).")
    p_mc.add_argument("--free", action="store_true", help="Do not charge CP in impulse ledger (e.g. Spring Deployment / retreat).")
    p_mc.add_argument("--force", action="store_true", help="Override command-cap / solo-leader guardrails.")
    p_mc.add_argument("--dry-run", action="store_true", help="Preview plan without mutating VASSAL.")
    p_mc.set_defaults(func=cmd_march)

    p_sl = add_sub("sail", help="Piece-ID-free 1-step naval move (Port <-> Sea Zone or Sea <-> Sea) with adjacency checks.")
    p_sl.add_argument("origin", help="Origin port or sea zone.")
    p_sl.add_argument("dest", help="Adjacent destination port or sea zone.")
    p_sl.add_argument("--count", type=int, default=None, help="Number of naval units to move (default: all matching).")
    p_sl.add_argument("--type", default=None, help="Filter by 'squadron' or 'corsair'.")
    p_sl.add_argument("--leaders", default=None, help="Comma-separated naval leader(s) e.g. 'Barbarossa'.")
    p_sl.add_argument("--all", action="store_true", help="Move all own naval units and naval leaders in origin.")
    p_sl.add_argument("--power", default=None, help="Moving power (auto-detected).")
    p_sl.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_sl.set_defaults(func=cmd_sail)

    p_dp = add_sub("deploy", help="Piece-ID-free multi-hop friendly move for Spring Deployment (Rule 10) or Winter Return (--winter).")
    p_dp.add_argument("origin", help="Origin space (capital for Spring Deployment; any stack for --winter).")
    p_dp.add_argument("dest", help="Destination friendly space.")
    p_dp.add_argument("--units", default=None, help="Unit spec e.g. '2reg,3cav'.")
    p_dp.add_argument("--leaders", default=None, help="Comma-separated army leader name(s).")
    p_dp.add_argument("--all", action="store_true", help="Move all own land units and army leaders in origin.")
    p_dp.add_argument("--winter", action="store_true", help="Validate as Rule 19.3 Winter Return to Home instead of Rule 10 Spring Deployment.")
    p_dp.add_argument("--spring-prep", action="store_true", help="Spring Preparations active (ignores passes, blocked seas & 5-unit sea cap).")
    p_dp.add_argument("--power", default=None, help="Deploying power (auto-detected).")
    p_dp.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_dp.set_defaults(func=cmd_deploy)

    p_bl = add_sub("build", help="CP-aware recruitment (`--units 2reg,1merc` or `1sqdn`) with post-hoc Rule 12 validation.")
    p_bl.add_argument("space", help="Space to build units in.")
    p_bl.add_argument("--units", required=True, help="Unit spec e.g. '2reg,1merc', '2cav', '1sqdn', '2cor'.")
    p_bl.add_argument("--power", default=None, help="Building power (auto-detected).")
    p_bl.add_argument("--free", action="store_true", help="Do not debit impulse CP ledger (e.g. Event free build).")
    p_bl.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_bl.set_defaults(func=cmd_build)

    p_ic = add_sub("intercept", help="Rule 13.2 Land / Rule 16.2 Naval Interception calculator, 2d6 roll (`--roll`), and optional auto-move (`--apply`).")
    p_ic.add_argument("origin", help="Origin space, port, or sea zone of intercepting stack.")
    p_ic.add_argument("dest", help="Target space, port, or sea zone being entered.")
    p_ic.add_argument("--units", default=None, help="Unit spec e.g. '4reg,1cav' or '2sqdn,1cor' (default: all own units).")
    p_ic.add_argument("--leaders", default=None, help="Comma-separated leader(s) (default: all own matching leaders).")
    p_ic.add_argument("--all", action="store_true", help="Use all own matching units and leaders in origin.")
    p_ic.add_argument("--power", default=None, help="Intercepting power (auto-detected).")
    p_ic.add_argument("--mod", type=int, default=0, help="Extra die modifier.")
    p_ic.add_argument("--roll", action="store_true", help="Roll native VASSAL 2d6.")
    p_ic.add_argument("--apply", action="store_true", help="Roll 2d6 and move the stack automatically if 9+.")
    p_ic.set_defaults(func=cmd_intercept)

    p_av = add_sub("avoid", help="Rule 13.3 Land / Rule 16.2 Naval Avoid Battle calculator, 2d6 roll (`--roll`), and optional auto-move (`--apply`).")
    p_av.add_argument("origin", help="Attacked space or sea zone to avoid battle from.")
    p_av.add_argument("dest", help="Adjacent friendly space, port, or sea zone to avoid into.")
    p_av.add_argument("--units", default=None, help="Unit spec e.g. '4reg,1cav' or '2sqdn,1cor' (default: all own units).")
    p_av.add_argument("--leaders", default=None, help="Comma-separated leader(s) (default: all own matching leaders).")
    p_av.add_argument("--all", action="store_true", help="Move all own matching units and leaders.")
    p_av.add_argument("--attacker-origin", default=None, help="Space attacker came from (Rule 13.3 forbids avoiding into it).")
    p_av.add_argument("--power", default=None, help="Avoiding power (auto-detected).")
    p_av.add_argument("--mod", type=int, default=0, help="Extra die modifier.")
    p_av.add_argument("--roll", action="store_true", help="Roll native VASSAL 2d6.")
    p_av.add_argument("--apply", action="store_true", help="Roll 2d6 and move the stack automatically if 9+.")
    p_av.set_defaults(func=cmd_avoid)

    p_rt = add_sub("retreat", help="Post-battle land (Rule 14) or naval (Rule 16.2) retreat with counter-splitting & validation.")
    p_rt.add_argument("origin", help="Origin space or sea zone retreating from.")
    p_rt.add_argument("dest", help="Adjacent destination space, port, or sea zone.")
    p_rt.add_argument("--units", default=None, help="Unit spec e.g. '2reg,1merc' or '1sqdn,1cor' (default: all own units).")
    p_rt.add_argument("--leaders", default=None, help="Comma-separated leader name(s).")
    p_rt.add_argument("--all", action="store_true", help="Retreat all own units and leaders in origin.")
    p_rt.add_argument("--attacker-origin", default=None, help="Space attacker came from (Rule 14 forbids retreating into it).")
    p_rt.add_argument("--power", default=None, help="Retreating power (auto-detected).")
    p_rt.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_rt.set_defaults(func=cmd_retreat)

    p_bt = add_sub("battle", help="Compute (and optionally --roll) a Rule 14 Field Battle or Rule 16.2 Naval Battle (`--naval` / sea zone).")
    p_bt.add_argument("space", help="Battle space or sea zone.")
    p_bt.add_argument("--attacker", default=None, help="Attacking power (auto-detected).")
    p_bt.add_argument("--defender", default=None, help="Specific defending power (for multi-power naval battles).")
    p_bt.add_argument("--origin", default=None, help="Attacker origin space (for exact land retreat rule).")
    p_bt.add_argument("--naval", action="store_true", help="Force Naval Battle mode (e.g. naval combat inside a port).")
    p_bt.add_argument("--att-mod", type=int, default=0, help="Attacker extra dice (e.g. combat card).")
    p_bt.add_argument("--def-mod", type=int, default=0, help="Defender extra dice (e.g. combat card).")
    p_bt.add_argument("--roll", action="store_true", help="Roll native VASSAL dice for both sides.")
    p_bt.add_argument("--dry-run", action="store_true", help="Preview battle calculation without rolling dice.")
    p_bt.set_defaults(func=cmd_battle)

    p_as = add_sub("assault", help="Validate & compute (and optionally --roll / --capture) a Rule 15.1 Siege Assault.")
    p_as.add_argument("space", help="Besieged fortified space.")
    p_as.add_argument("--attacker", default=None, help="Attacking power (auto-detected).")
    p_as.add_argument("--att-mod", type=int, default=0, help="Attacker extra dice (e.g. Siege Artillery).")
    p_as.add_argument("--def-mod", type=int, default=0, help="Defender extra dice.")
    p_as.add_argument("--roll", action="store_true", help="Roll native VASSAL assault dice.")
    p_as.add_argument("--capture", action="store_true", help="Auto-run capture-key / flip if the fortification falls.")
    p_as.add_argument("--force", action="store_true", help="Override 2-impulse/LOC/blockade blockers (e.g. Roxelana).")
    p_as.set_defaults(func=cmd_assault)

    p_pi = add_sub("piracy", help="Compute (and optionally --roll) Rule 16.4 Ottoman Piracy & Anti-Piracy dice.")
    p_pi.add_argument("sea_zone", help="Target sea zone.")
    p_pi.add_argument("--target", required=True, help="Target power being raided.")
    p_pi.add_argument("--roll", action="store_true", help="Roll native VASSAL anti-piracy & piracy dice.")
    p_pi.set_defaults(func=cmd_piracy)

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

    p_flip = add_sub("flip", help="Flip space religion (auto-deploying waiting Electorate regulars), non-key control, or unrest cleanly.")
    p_flip.add_argument("space", help="Space name (accent-insensitive)")
    p_flip.add_argument("--religion", default=None, help="Catholic or Protestant")
    p_flip.add_argument("--controller", "--control", dest="controller", default=None, help="New controller for non-Key space")
    p_flip.add_argument("--unrest", default=None, help="on, off, or clear")
    p_flip.add_argument("--no-electorate-troops", action="store_true", help="Skip auto-deploying waiting Electorate Display regulars when converting an Electorate to Protestant")
    p_flip.add_argument("--free", action="store_true", help="Do not charge 2 CP to impulse ledger when clearing unrest")
    p_flip.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_flip.set_defaults(func=cmd_flip)

    p_cmd = add_sub("command", help="Invoke a right-click command on 1+ piece IDs (e.g. `./his command <id> Commit`).")
    p_cmd.add_argument("piece_ids", nargs="+", help="Piece ID(s) followed by the command name as the last argument — OR pass --cmd")
    p_cmd.add_argument("--cmd", dest="cmd_name", default=None, help="Exact right-click command name (if omitted, last positional arg is used)")
    p_cmd.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_cmd.set_defaults(func=cmd_command)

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

    p_dm = add_sub("diplo-mark", help="Place or clear At War / Allied marker on VASSAL's Diplomacy grid.")
    p_dm.add_argument("power_a", help="First power (major or minor).")
    p_dm.add_argument("power_b", help="Second power (major or minor).")
    dm_g = p_dm.add_mutually_exclusive_group(required=True)
    dm_g.add_argument("--war", action="store_true", help="Place 'At War' marker (also prints Rule 9.6 DOW cost & warnings).")
    dm_g.add_argument("--ally", action="store_true", help="Place 'Allied' marker.")
    dm_g.add_argument("--clear", action="store_true", help="Remove At War / Allied marker from this pair's box.")
    p_dm.add_argument("--actor", default=None, help="Acting power (auto-detected).")
    p_dm.add_argument("--force", action="store_true", help="Allow clearing permanent religious war markers.")
    p_dm.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_dm.set_defaults(func=cmd_diplo_mark)

    p_am = add_sub("activate-minor", help="Atomically activate (or --deactivate) Venice/Scotland/Hungary/Genoa for a Major Power.")
    p_am.add_argument("minor", help="Minor power: Venice, Scotland, Hungary, or Genoa.")
    p_am.add_argument("--by", required=True, help="Activating Major Power.")
    p_am.add_argument("--from", dest="from_power", default=None, help="Previous major ally whose control markers on minor spaces should transfer (auto-detected if omitted).")
    p_am.add_argument("--deactivate", action="store_true", help="Deactivate minor alliance and return minor spaces.")
    p_am.add_argument("--actor", default=None, help="Acting power (auto-detected).")
    p_am.add_argument("--quiet", action="store_true", help="Skip silent [ACT] narration.")
    p_am.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_am.set_defaults(func=cmd_activate_minor)

    p_dr = add_sub("draw", help="Draw 1-2 cards from Cards into your own hand for Event effects (or [GM] any power).")
    p_dr.add_argument("count", nargs="?", type=int, default=1, help="Number of cards to draw (default: 1; max 2 for Power AIs).")
    p_dr.add_argument("--to", default=None, help="Target Major Power (auto-detected; Power AIs may only draw to own hand).")
    p_dr.add_argument("--deck", default="Cards", help="Source deck (default: Cards).")
    p_dr.set_defaults(func=cmd_draw)

    p_tr = add_sub("track", help="Adjust Power Card tracks (chateaux, piracy, stpeters-cp/vp, *-nt, *-bible).")
    p_tr.add_argument("name", help="Track name: chateaux, piracy, stpeters-cp, stpeters-vp, german/english/french-nt, german/english/french-bible.")
    p_tr.add_argument("change", help="Delta or absolute value: +1, +2, -1, or =4.")
    p_tr.add_argument("--actor", default=None, help="Acting power (auto-detected).")
    p_tr.add_argument("--free", action="store_true", help="Do not debit impulse CP ledger (e.g. debater translation bonus / event).")
    p_tr.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_tr.set_defaults(func=cmd_track)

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

    p_sort = add_sub("sort-stacks", aliases=["tidy", "sort"], help="Sort and consolidate mixed map stacks cleanly bottom-to-top.")
    p_sort.add_argument("spaces", nargs="*", help="Optional space/sea names (space- or comma-separated; omit to sort all)")
    p_sort.add_argument("--map", default="Map", help="Target map name (default: Map)")
    p_sort.add_argument("--no-snap", action="store_true", help="Do not snap/consolidate nearby pieces onto region center before sorting")
    p_sort.add_argument("--no-consolidate", action="store_true", help="Skip automatic pool chit consolidation (6/4/2/1 denominations)")
    p_sort.add_argument("--dry-run", action="store_true", help="Preview stack sorting without mutating VASSAL")
    p_sort.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_sort.set_defaults(func=cmd_sort_stacks)

    p_db = add_sub("debater", help="Piece-ID-free debater management (--commit/--uncommit/--burn/--disgrace/--return-pool or [GM] --turn-setup N).")
    p_db.add_argument("name", nargs="?", default=None, help="Debater name (e.g. Bucer, Eck, Contarini).")
    db_g = p_db.add_mutually_exclusive_group()
    db_g.add_argument("--commit", action="store_true", help="Commit debater.")
    db_g.add_argument("--uncommit", action="store_true", help="Uncommit debater.")
    db_g.add_argument("--burn", action="store_true", help="Burn Protestant debater at the stake.")
    db_g.add_argument("--disgrace", action="store_true", help="Disgrace Catholic debater.")
    db_g.add_argument("--return-pool", action="store_true", help="Return debater to its Religion pool (e.g. from offboard).")
    db_g.add_argument("--turn-setup", type=int, default=None, help="[GM] Uncommit all debaters & add Turn N debaters onto Religion.")
    p_db.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_db.set_defaults(func=cmd_debater)

    p_ch = add_sub("chateau", help="France's Patron of the Arts Chateau Table calculator, 1d6 --roll, and --apply ChateauxVP.")
    p_ch.add_argument("--roll", action="store_true", help="Roll native VASSAL 1d6 on the Chateau Table.")
    p_ch.add_argument("--apply", action="store_true", help="Roll 1d6 and increment ChateauxVP automatically if 3+.")
    p_ch.add_argument("--tournament", action="store_true", help="Include +1 Tournament Scenario modifier.")
    p_ch.add_argument("--mod", type=int, default=0, help="Extra manual die modifier.")
    p_ch.set_defaults(func=cmd_chateau)

    p_pr = add_sub("pregnancy", help="England's Henry's Wives Pregnancy Chart (Rule 21.3) calculator, 1d6 --roll, and --apply.")
    p_pr.add_argument("--roll", action="store_true", help="Roll native VASSAL 1d6 and auto-bump past occupied lines.")
    p_pr.add_argument("--apply", action="store_true", help="Roll 1d6 and trigger the resolved Wife marker command in VASSAL.")
    p_pr.add_argument("--wife", default=None, help="Override current wife name (auto-detected from Henry's Marital Status).")
    p_pr.add_argument("--mod", type=int, default=0, help="Extra manual die modifier.")
    p_pr.set_defaults(func=cmd_pregnancy)
