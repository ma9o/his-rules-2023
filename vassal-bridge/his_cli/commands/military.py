"""Military movement, recruitment, naval/land combat, assault, and unit-adjustment subcommands."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Tuple

from his_cli.domain import (
    POWERS,
    DiplomacyState,
    compute_assault,
    compute_field_battle,
    compute_naval_battle,
    compute_naval_casualties,
    compute_piracy_combat,
    decode_spaces,
    format_leader_badge,
    get_space_lookup,
    is_schmalkaldic_active,
    load_map_json,
    make_validation,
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
    validate_build_posthoc,
    validate_piracy_posthoc,
)
from his_cli.infra import (
    MAJOR_POWERS,
    default_impulse_ledger,
    http_get_json,
    http_post_json,
    norm_key,
    normalize_power,
    record_impulse_cp,
    roll_vassal_dice,
    split_csv_args,
    update_impulse_runtime,
)

from .context import (
    CliContext,
    SubparserAdder,
    check_cp_precondition,
    check_phase_and_turn_block,
    enforce_power_ownership,
    fetch_commands_by_id,
    format_cp_summary,
    is_gm_caller,
    load_runtime_optional,
    print_blockers_and_fail,
    print_validation_lines,
    resolve_actor,
)


def _check_combat_mod_allowed(
    ctx: CliContext,
    rt: Optional[dict],
    att_mod: int,
    def_mod: int,
    *,
    force: bool = False,
) -> Optional[str]:
    """Sanity-check combat dice modifiers (overridable with --force)."""
    if force or is_gm_caller(ctx) or (att_mod == 0 and def_mod == 0):
        return None
    if abs(att_mod) > 10 or abs(def_mod) > 10:
        return (
            f"Combat modifier guardrail: --att-mod={att_mod:+d} / --def-mod={def_mod:+d} "
            "exceeds normal bounds ([-10, +10]; pass --force to override)."
        )
    return None


def _resolve_power_and_actor(args: argparse.Namespace, ctx: CliContext) -> Optional[Tuple[str, str]]:
    """Resolve acting `--power` (validated against `POWERS`) and bridge `actor` attribution."""
    explicit_actor = getattr(args, "actor", None)
    power = normalize_power(args.power) if getattr(args, "power", None) else resolve_actor(args, ctx)
    if not power or power not in POWERS:
        print("ERROR: Specify --power <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return None
    actor = resolve_actor(args, ctx) if explicit_actor else (ctx.caller_role or power)
    return power, actor


def _parse_leaders_arg(raw_leaders: Any) -> Optional[List[str]]:
    """Normalize optional `--leaders` string/list argument into CSV-split leader names."""
    if not raw_leaders:
        return None
    return split_csv_args(raw_leaders if isinstance(raw_leaders, list) else [raw_leaders])


def cmd_march(args: argparse.Namespace, ctx: CliContext) -> int:
    """Execute or dry-run a Rule 13.1 1-step land march with auto counter-splitting."""
    resolved = _resolve_power_and_actor(args, ctx)
    if resolved is None:
        return 2
    power, actor = resolved
    force = bool(getattr(args, "force", False))

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else None
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, power, what="march", diplo=diplo, allow_allied_minor=True,
        force=force, explicit_actor=getattr(args, "actor", None),
    )
    cp_power = diplo.major_controller(power) if power not in MAJOR_POWERS else power

    leaders = _parse_leaders_arg(args.leaders)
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

    if args.dry_run:
        if ctx.as_json:
            print(json.dumps(plan, indent=2))
        else:
            print(f"[DRY-RUN] March {power}: {plan['origin']} -> {plan['dest']} ({plan['edgeType']}, {plan['cpCost']} CP)")
            print(f"  Force: {plan['movingTotal']} unit(s) {plan['movingCounts']} | leaders={plan['leaders']} | cap={plan['commandCap']}")
            print(f"  Outcome: {plan['outcome']} | ops={len(plan['actions'])}")
            for n in plan["notes"]:
                print(f"  Note: {n}")
            for b in plan.get("blockers") or []:
                print(f"  BLOCKER: {b}")
            for w in plan["warnings"]:
                if w not in (plan.get("blockers") or []):
                    print(f"  WARN: {w}")
        return 0

    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    pre_blockers: List[str] = []
    ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="march", force=force)
    if ph_blk:
        pre_blockers.append(ph_blk)
    if plan.get("blockers") and not force:
        pre_blockers.extend(plan["blockers"])
    cp_blk = check_cp_precondition(ctx, rt_pre, cp_power, int(plan["cpCost"]), free=bool(args.free), force=force)
    if cp_blk:
        pre_blockers.append(cp_blk)
    if pre_blockers:
        rc = print_blockers_and_fail(pre_blockers, plan.get("warnings"))
        if plan.get("blockers"):
            print("Re-run with --force to override if permitted by a special card/rule.", file=sys.stderr)
        return rc

    http_post_json(ctx.base_url, "/api/batch", {"actions": plan["actions"]})

    cp_warn: Optional[str] = None
    cp_summary = ""
    if not args.free:
        def _upd(rt: dict) -> Tuple[dict, Optional[str]]:
            imp, w = record_impulse_cp(rt, cp_power, plan["cpCost"])
            if plan["startsSiege"] and plan["dest"] not in imp["siegesStarted"]:
                imp["siegesStarted"].append(plan["dest"])
            return imp, w

        upd_res = update_impulse_runtime(ctx.session_path, ctx.session, _upd)
        if upd_res:
            imp, cp_warn = upd_res
            cp_summary = format_cp_summary(imp)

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
    print_validation_lines(val)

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
    """Execute or dry-run a Rule 16.1 1-step naval move between ports and sea zones."""
    resolved = _resolve_power_and_actor(args, ctx)
    if resolved is None:
        return 2
    power, actor = resolved
    force = bool(getattr(args, "force", False))
    is_free = bool(getattr(args, "free", False))

    map_json = load_map_json()
    live_map = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer})
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, power, what="sail", diplo=diplo, allow_allied_minor=True,
        force=force, explicit_actor=getattr(args, "actor", None),
    )
    cp_power = diplo.major_controller(power) if power not in MAJOR_POWERS else power

    leaders = _parse_leaders_arg(args.leaders)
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

    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    imp_pre = (rt_pre.get("impulse") or {}) if rt_pre else {}
    prev_moved = set(imp_pre.get("navalMovedIds") or []) if imp_pre.get("power") == cp_power else set()
    move_ids = list(plan.get("moveIds") or [])
    sail_cp = 0 if is_free else (1 if (not prev_moved or any(pid in prev_moved for pid in move_ids)) else 0)

    if args.dry_run:
        if ctx.as_json:
            print(json.dumps({**plan, "cpCost": sail_cp}, indent=2))
        else:
            print(f"[DRY-RUN] Sail {power}: {plan['origin']} -> {plan['dest']} ({plan['shipsMoved']} ship(s) {plan['shipKinds']}, leaders={plan['leadersMoved']}, {sail_cp} CP)")
            print_validation_lines(plan["validation"])
        return 0

    pre_blockers: List[str] = []
    ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="sail", force=force)
    if ph_blk:
        pre_blockers.append(ph_blk)
    if not force and not is_gm_caller(ctx) and plan["validation"]["violations"]:
        pre_blockers.extend(plan["validation"]["violations"])
    cp_blk = check_cp_precondition(ctx, rt_pre, cp_power, sail_cp, free=is_free, force=force)
    if cp_blk:
        pre_blockers.append(cp_blk)
    if pre_blockers:
        return print_blockers_and_fail(pre_blockers, plan["validation"].get("warnings"))

    http_post_json(ctx.base_url, "/api/batch", {"actions": plan["actions"]})

    cp_summary = ""
    cp_warn: Optional[str] = None

    def _upd_sail(rt: dict) -> Tuple[dict, Optional[str]]:
        if sail_cp > 0:
            imp, w = record_impulse_cp(rt, cp_power, sail_cp)
            imp["navalMovedIds"] = list(move_ids)
            return imp, w
        imp = rt.get("impulse")
        if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != cp_power):
            imp = default_impulse_ledger(cp_power)
        imp["power"] = cp_power
        cur = list(imp.get("navalMovedIds") or [])
        for pid in move_ids:
            if pid not in cur:
                cur.append(pid)
        imp["navalMovedIds"] = cur
        rt["impulse"] = imp
        return imp, None

    upd_res = update_impulse_runtime(ctx.session_path, ctx.session, _upd_sail)
    if upd_res:
        imp, cp_warn = upd_res
        cp_summary = format_cp_summary(imp)

    val = dict(plan["validation"])
    if cp_warn:
        val["violations"] = list(val.get("violations") or []) + [cp_warn]
        val["ok"] = False

    if ctx.as_json:
        print(json.dumps({**plan, "cpCost": sail_cp, "cpWarning": cp_warn, "validation": val}, indent=2))
        return 0
    ldr_s = f", leaders={[format_leader_badge(x) for x in plan['leadersMoved']]}" if plan["leadersMoved"] else ""
    cp_lbl = f", {sail_cp} CP" if sail_cp else ", 0 CP (same Naval Move)"
    print(f"Sailed {power}: {plan['origin']} -> {plan['dest']} ({plan['shipsMoved']} ship(s) {plan['shipKinds']}{ldr_s}{cp_lbl}){cp_summary}.")
    print("  Note: 1 CP Naval Move moves ALL your naval units 1 space each (Rule 16.1).")
    print_validation_lines(val)
    return 0


def cmd_deploy(args: argparse.Namespace, ctx: CliContext) -> int:
    """Piece-ID-free multi-hop friendly move for Rule 10 Spring Deployment or Rule 19.3 Winter Return (`--winter`)."""
    resolved = _resolve_power_and_actor(args, ctx)
    if resolved is None:
        return 2
    power, actor = resolved
    force = bool(getattr(args, "force", False))

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else True
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, power, what="deploy", diplo=diplo, allow_allied_minor=True,
        force=force, explicit_actor=getattr(args, "actor", None),
    )

    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    if args.spring_prep and not is_gm_caller(ctx) and not force:
        sp_powers = list(((rt_pre or {}).get("turnEvents") or {}).get("springPreparations") or [])
        if power not in sp_powers and ctx.caller_role not in sp_powers:
            raise PermissionError(
                "Spring Preparations guardrail: `--spring-prep` requires playing 'Spring Preparations' first (pass --force to override)."
            )

    leaders = _parse_leaders_arg(args.leaders)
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
            print_validation_lines(plan["validation"])
        return 0

    pre_blockers: List[str] = []
    req_phases = ("winter",) if args.winter else ("spring",)
    ph_blk = check_phase_and_turn_block(
        ctx,
        rt_pre,
        allowed_phases=req_phases,
        require_active=(not args.winter),
        what=("winter return" if args.winter else "spring deployment"),
        force=force,
    )
    if ph_blk:
        pre_blockers.append(ph_blk)
    if not force and not is_gm_caller(ctx) and plan["validation"]["violations"]:
        pre_blockers.extend(plan["validation"]["violations"])
    if pre_blockers:
        return print_blockers_and_fail(pre_blockers, plan["validation"].get("warnings"))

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
    print_validation_lines(plan["validation"])
    return 0


def cmd_build(args: argparse.Namespace, ctx: CliContext) -> int:
    """CP-aware recruitment (`./his build <space> --units 2reg,1merc`) with Rule 12 validation."""
    resolved = _resolve_power_and_actor(args, ctx)
    if resolved is None:
        return 2
    power, actor = resolved
    force = bool(getattr(args, "force", False))

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else True
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, power, what="build", diplo=diplo, allow_allied_minor=True,
        force=force, explicit_actor=getattr(args, "actor", None),
    )
    cp_power = diplo.major_controller(power) if power not in MAJOR_POWERS else power

    commands_by_id: Dict[str, List[str]] = {}
    sp_idx, _ = get_space_lookup()
    canon_sp, _ = resolve_space_name(args.space, sp_idx)
    if canon_sp:
        reg = map_json["spaces"][canon_sp].get("vassalRegion") or canon_sp
        commands_by_id = fetch_commands_by_id(ctx.base_url, "Map", ctx.viewer, locations=reg)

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
            global_props=gp,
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
            print_validation_lines(plan["validation"])
        return 0

    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    pre_blockers: List[str] = []
    ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="build", force=force)
    if ph_blk:
        pre_blockers.append(ph_blk)
    if not force and not is_gm_caller(ctx) and plan["validation"]["violations"]:
        pre_blockers.extend(plan["validation"]["violations"])
    cp_blk = check_cp_precondition(ctx, rt_pre, cp_power, int(plan["cpCost"]), free=bool(args.free), force=force)
    if cp_blk:
        pre_blockers.append(cp_blk)
    if pre_blockers:
        return print_blockers_and_fail(pre_blockers, plan["validation"].get("warnings"))

    http_post_json(ctx.base_url, "/api/batch", {"actor": actor, "actions": plan["actions"]})

    cp_summary = ""
    val = dict(plan["validation"])
    if not args.free:
        upd = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: record_impulse_cp(rt, cp_power, plan["cpCost"]))
        if upd:
            imp, cp_warn = upd
            cp_summary = format_cp_summary(imp)
            if cp_warn:
                val["violations"] = list(val["violations"]) + [cp_warn]
                val["ok"] = False

    if ctx.as_json:
        print(json.dumps({**plan, "validation": val}, indent=2))
        return 0

    it_s = ", ".join(f"{x['count']} {x['kind']}" for x in plan["items"])
    print(f"Built {power} at {plan['space']}: {it_s} ({plan['cpCost']} CP){cp_summary}")
    print_validation_lines(val)
    return 0


def _run_intercept_or_avoid(args: argparse.Namespace, ctx: CliContext, mode: str) -> int:
    """Shared handler for land/naval Interception (Rule 13.2/16.2) and Avoid Battle (Rule 13.3/16.2)."""
    resolved = _resolve_power_and_actor(args, ctx)
    if resolved is None:
        return 2
    power, actor = resolved
    force = bool(getattr(args, "force", False))

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, power, what=mode, diplo=diplo, allow_allied_minor=True,
        force=force, explicit_actor=getattr(args, "actor", None),
    )

    leaders = _parse_leaders_arg(args.leaders)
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

    is_naval = plan.get("modeKind") == "naval"
    want_roll = bool(args.roll or args.apply)
    if want_roll and not force and not is_gm_caller(ctx) and plan["validation"]["violations"]:
        return print_blockers_and_fail(plan["validation"]["violations"], plan["validation"].get("warnings"))

    roll_res: Optional[dict] = None
    applied = False
    cav_mod = int(plan.get("cavMod") or 0)
    if want_roll:
        lbl = f"{'Interception' if mode == 'intercept' else 'Avoid Battle'} ({power}: {plan['origin']} -> {plan['dest']})"
        dice = roll_vassal_dice(
            ctx.base_url,
            count=2,
            actor=power if power in MAJOR_POWERS else "GM",
            label=lbl,
        )["dice"]
        raw_sum = sum(dice[:2])
        total = raw_sum + plan["battleRating"] + cav_mod + plan["mod"]
        success = total >= 9
        if success and args.apply and plan["actions"]:
            http_post_json(ctx.base_url, "/api/batch", {"actor": actor, "actions": plan["actions"]})
            applied = True
        roll_res = {
            "dice": dice[:2],
            "rawSum": raw_sum,
            "battleRating": plan["battleRating"],
            "cavMod": cav_mod,
            "mod": plan["mod"],
            "total": total,
            "success": success,
            "applied": applied,
        }

    if ctx.as_json:
        print(json.dumps({**plan, "roll": roll_res}, indent=2))
        return 0

    if is_naval:
        title = "Naval Interception (Rule 16.2)" if mode == "intercept" else "Naval Avoid Battle (Rule 16.2)"
    else:
        title = "Interception (Rule 13.2)" if mode == "intercept" else "Avoid Battle (Rule 13.3)"
    ldr_s = ", ".join(format_leader_badge(x) for x in plan["leaders"]) or "none"
    cav_s = f" | cav={cav_mod:+d}" if cav_mod else ""
    print(f"=== {title}: {power} {plan['origin']} -> {plan['dest']} ===")
    print(f"  Force:   {plan['movingTotal']} unit(s) {plan['movingCounts']} | leaders: {ldr_s} | battle={plan['battleRating']:+d}{cav_s} | mod={plan['mod']:+d} | need {max(2, plan['needed2d6'])}+ on 2d6")
    if is_naval:
        trig = "naval_intercept" if mode == "intercept" else "naval_avoid"
        print(f"  Hint:    Response card 'Professional Rowers' (+/-2 to naval intercept/avoid) may be played before rolling (`./his react --trigger {trig}`).")
    if roll_res:
        verdict = "SUCCESS!" if roll_res["success"] else "FAILED (< 9)"
        app_s = " [MOVED IN VASSAL]" if applied else (" (pass `--apply` to move stack)" if roll_res["success"] else "")
        cav_roll_s = f" + cav({cav_mod:+d})" if cav_mod else ""
        print(f"  Roll:    2d6={roll_res['dice']} ({roll_res['rawSum']}) + battle({roll_res['battleRating']:+d}){cav_roll_s} + mod({roll_res['mod']:+d}) = {roll_res['total']} -> {verdict}{app_s}")
    else:
        print("  Tip:     Pass `--roll --apply` to roll 2d6 and move the stack automatically on 9+.")
    print_validation_lines(plan["validation"])
    return 0


def cmd_intercept(args: argparse.Namespace, ctx: CliContext) -> int:
    """Resolve a Rule 13.2 land or Rule 16.2 naval interception."""
    return _run_intercept_or_avoid(args, ctx, mode="intercept")


def cmd_avoid(args: argparse.Namespace, ctx: CliContext) -> int:
    """Resolve a Rule 13.3 land or Rule 16.2 naval Avoid Battle move."""
    return _run_intercept_or_avoid(args, ctx, mode="avoid")


def cmd_retreat(args: argparse.Namespace, ctx: CliContext) -> int:
    """Post-battle land (Rule 14) or naval (Rule 16.2) retreat with counter-splitting & validation."""
    resolved = _resolve_power_and_actor(args, ctx)
    if resolved is None:
        return 2
    power, actor = resolved
    force = bool(getattr(args, "force", False))

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp)
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, power, what="retreat", diplo=diplo, allow_allied_minor=True,
        force=force, explicit_actor=getattr(args, "actor", None),
    )

    leaders = _parse_leaders_arg(args.leaders)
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
            print_validation_lines(plan["validation"])
        return 0

    if not force and not is_gm_caller(ctx) and plan["validation"]["violations"]:
        return print_blockers_and_fail(plan["validation"]["violations"], plan["validation"].get("warnings"))

    if plan["actions"]:
        http_post_json(ctx.base_url, "/api/batch", {"actor": actor, "actions": plan["actions"]})
    if ctx.as_json:
        print(json.dumps(plan, indent=2))
        return 0

    print(f"Retreated ({plan['mode']}) {power}: {plan['origin']} -> {plan['dest']}: {u_desc}{ldr_s}")
    for sn in plan.get("splitNotes") or []:
        print(f"  Split: {sn}")
    print_validation_lines(plan["validation"])
    return 0


def _run_naval_battle(
    args: argparse.Namespace,
    ctx: CliContext,
    live_map: dict,
    map_json: dict,
    attacker: str,
    want_roll: bool,
) -> int:
    """Compute and optionally roll a Rule 16.2 Naval Battle."""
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
        force = bool(getattr(args, "force", False))
        rt_pre = load_runtime_optional(ctx, ignore_errors=True)
        pre_blockers: List[str] = []
        mod_blk = _check_combat_mod_allowed(ctx, rt_pre, int(args.att_mod), int(args.def_mod), force=force)
        if mod_blk:
            pre_blockers.append(mod_blk)
        if not force and not is_gm_caller(ctx) and val.get("violations"):
            pre_blockers.extend(val["violations"])
        if pre_blockers:
            return print_blockers_and_fail(pre_blockers, val.get("warnings"))
        if info["attDice"] <= 0 or info["defDice"] <= 0:
            print("ERROR: Both sides must have >0 dice to roll a Naval Battle.", file=sys.stderr)
            return 2
        def_side = info.get("primaryDefender") or "GM"
        def_actor = def_side if def_side in MAJOR_POWERS else "GM"
        loc_lbl = info.get("location") or info.get("seaZone") or args.space
        lbl = f"Naval Battle in {loc_lbl}"
        d_att = roll_vassal_dice(ctx.base_url, count=info["attDice"], actor=info["attacker"], label=f"{lbl} — {info['attacker']}")["dice"]
        d_def = roll_vassal_dice(ctx.base_url, count=info["defDice"], actor=def_actor, label=f"{lbl} — {def_side}")["dice"]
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
    print_validation_lines(val)
    return 0


def _run_field_battle(
    args: argparse.Namespace,
    ctx: CliContext,
    live_map: dict,
    map_json: dict,
    attacker: str,
    want_roll: bool,
) -> int:
    """Compute and optionally roll a Rule 14 Field Battle."""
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
    roll_res: Optional[dict] = None
    if want_roll:
        force = bool(getattr(args, "force", False))
        rt_pre = load_runtime_optional(ctx, ignore_errors=True)
        pre_blockers: List[str] = []
        mod_blk = _check_combat_mod_allowed(ctx, rt_pre, int(args.att_mod), int(args.def_mod), force=force)
        if mod_blk:
            pre_blockers.append(mod_blk)
        if not force and not is_gm_caller(ctx) and val.get("violations"):
            pre_blockers.extend(val["violations"])
        if pre_blockers:
            return print_blockers_and_fail(pre_blockers, val.get("warnings"))
        if info["attDice"] <= 0 or info["defDice"] <= 0:
            print("ERROR: Both sides must have >0 dice to roll a Field Battle.", file=sys.stderr)
            return 2
        def_actor = info["primaryDefender"] if info["primaryDefender"] in MAJOR_POWERS else "GM"
        lbl = f"Field Battle at {info['space']}"
        d_att = roll_vassal_dice(ctx.base_url, count=info["attDice"], actor=info["attacker"], label=f"{lbl} — {info['attacker']}")["dice"]
        d_def = roll_vassal_dice(ctx.base_url, count=info["defDice"], actor=def_actor, label=f"{lbl} — {info['primaryDefender']}")["dice"]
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
    print_validation_lines(val)
    return 0


def cmd_battle(args: argparse.Namespace, ctx: CliContext) -> int:
    """Compute (and optionally `--roll`) a Rule 14 Field Battle or Rule 16.2 Naval Battle."""
    attacker = normalize_power(args.attacker) if args.attacker else resolve_actor(args, ctx)
    if attacker not in POWERS:
        print("ERROR: Specify --attacker <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    map_json = load_map_json()
    live_map = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer})
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, attacker, what="battle", diplo=diplo, allow_allied_minor=True,
        force=bool(getattr(args, "force", False)), explicit_actor=getattr(args, "actor", None),
    )
    sp_idx, sea_idx = get_space_lookup()
    _sp_canon, sea_canon = resolve_space_name(args.space, sp_idx, sea_idx)
    is_naval = bool(getattr(args, "naval", False)) or (sea_canon is not None)
    want_roll = bool(args.roll) and not bool(getattr(args, "dry_run", False))

    if is_naval:
        return _run_naval_battle(args, ctx, live_map, map_json, attacker, want_roll)
    return _run_field_battle(args, ctx, live_map, map_json, attacker, want_roll)


def cmd_assault(args: argparse.Namespace, ctx: CliContext) -> int:
    """Validate & compute (and optionally `--roll` / `--capture`) a Rule 15.1 Siege Assault."""
    attacker = normalize_power(args.attacker) if args.attacker else resolve_actor(args, ctx)
    if attacker not in POWERS:
        print("ERROR: Specify --attacker <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    force = bool(getattr(args, "force", False))
    is_free = bool(getattr(args, "free", False))

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
    live_map = state["maps"]["Map"]
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else None
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, attacker, what="assault", diplo=diplo, allow_allied_minor=True,
        force=force, explicit_actor=getattr(args, "actor", None),
    )
    cp_power = diplo.major_controller(attacker) if attacker not in MAJOR_POWERS else attacker

    sieges_started: List[str] = []
    rt_cur = load_runtime_optional(ctx, ignore_errors=True)
    if rt_cur is not None:
        imp = rt_cur.get("impulse") or {}
        if imp.get("power") in (attacker, cp_power):
            sieges_started = list(imp.get("siegesStarted") or [])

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

    assault_cp = 0 if is_free else 1
    if args.roll:
        pre_blockers: List[str] = []
        ph_blk = check_phase_and_turn_block(ctx, rt_cur, allowed_phases=("action",), require_active=True, what="assault", force=force)
        if ph_blk:
            pre_blockers.append(ph_blk)
        mod_blk = _check_combat_mod_allowed(ctx, rt_cur, int(args.att_mod), int(args.def_mod), force=force)
        if mod_blk:
            pre_blockers.append(mod_blk)
        if not info["legal"] and not force:
            pre_blockers.extend(info["blockers"])
        cp_blk = check_cp_precondition(ctx, rt_cur, cp_power, assault_cp, free=is_free, force=force)
        if cp_blk:
            pre_blockers.append(cp_blk)
        if pre_blockers:
            rc = print_blockers_and_fail(pre_blockers, info.get("warnings"))
            if not info["legal"]:
                print("Re-run with --force only if permitted by a special event (e.g. Roxelana / Scots Raid).", file=sys.stderr)
            return rc

    roll_res: Optional[dict] = None
    captured = False
    cp_warn: Optional[str] = None
    if args.roll:
        if info["attDice"] <= 0:
            print("ERROR: Attacker has 0 assault dice (remember cavalry roll 0 assault dice!).", file=sys.stderr)
            return 2
        lbl = f"Siege Assault at {info['space']}"
        d_att = roll_vassal_dice(ctx.base_url, count=info["attDice"], actor=info["attacker"], label=f"{lbl} — {info['attacker']}")["dice"]
        h_att = sum(1 for x in d_att if x >= 5)
        d_def: List[int] = []
        h_def = 0
        if info["defDice"] > 0:
            def_side = info["defPowers"][0] if info["defPowers"] else info["controller"]
            def_actor = def_side if def_side in MAJOR_POWERS else "GM"
            d_def = roll_vassal_dice(ctx.base_url, count=info["defDice"], actor=def_actor, label=f"{lbl} — {def_side}")["dice"]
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
        if assault_cp > 0:
            upd = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: record_impulse_cp(rt, cp_power, assault_cp))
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
        if imp.get("power") == cp_power and imp.get("cpBudget") is not None:
            if int(imp.get("cpSpent") or 0) + 1 > int(imp["cpBudget"]):
                cp_warn = (
                    f"CP budget warning: {cp_power} would spend {int(imp.get('cpSpent') or 0) + 1} CP "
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
    print_validation_lines(val)
    return 0


def cmd_piracy(args: argparse.Namespace, ctx: CliContext) -> int:
    """Compute (and optionally `--roll`) Rule 16.4 Ottoman Piracy & Anti-Piracy dice."""
    force = bool(getattr(args, "force", False))
    is_free = bool(getattr(args, "free", False))
    enforce_power_ownership(
        ctx, "Ottoman", what="piracy", allowed_powers=("Ottoman",),
        force=force, explicit_actor=getattr(args, "actor", None),
    )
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
    pir_cp = 0 if is_free else 2
    if args.roll:
        rt_pre = load_runtime_optional(ctx, ignore_errors=True)
        pre_val = validate_piracy_posthoc(live_map, map_json, info["seaZone"], target, info, global_props=gp, runtime=rt_pre)
        pre_blockers: List[str] = []
        ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="piracy", force=force)
        if ph_blk:
            pre_blockers.append(ph_blk)
        if not force and not is_gm_caller(ctx) and pre_val.get("violations"):
            pre_blockers.extend(pre_val["violations"])
        cp_blk = check_cp_precondition(ctx, rt_pre, "Ottoman", pir_cp, free=is_free, force=force)
        if cp_blk:
            pre_blockers.append(cp_blk)
        if pre_blockers:
            return print_blockers_and_fail(pre_blockers, pre_val.get("warnings"))

        anti_dice = int(info["antiPiracyDice"])
        pir_dice = int(info["piracyDice"])
        d_anti: List[int] = []
        h_anti = 0
        if anti_dice > 0:
            def_actor = target if target in MAJOR_POWERS else "GM"
            d_anti = roll_vassal_dice(ctx.base_url, count=anti_dice, actor=def_actor, label=f"Anti-Piracy in {info['seaZone']} ({target})")["dice"]
            h_anti = sum(1 for x in d_anti if x >= 5)
        surviving_dice = max(0, pir_dice - h_anti)
        d_pir: List[int] = []
        h_pir = 0
        if surviving_dice > 0:
            d_pir = roll_vassal_dice(ctx.base_url, count=surviving_dice, actor="Ottoman", label=f"Ottoman Piracy in {info['seaZone']} vs {target}")["dice"]
            h_pir = sum(1 for x in d_pir if x >= 5)
        roll_res = {"antiRolls": d_anti, "antiHits": h_anti, "survivingPiracyDice": surviving_dice, "piracyRolls": d_pir, "piracyHits": h_pir}
        if pir_cp > 0:
            upd = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: (*record_impulse_cp(rt, "Ottoman", pir_cp), dict(rt)))
            if upd:
                _imp, cp_warn, rt_for_val = upd
        else:
            rt_for_val = load_runtime_optional(ctx, ignore_errors=True)
    else:
        rt_for_val = load_runtime_optional(ctx, ignore_errors=True)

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
    print_validation_lines(val)
    return 0


def cmd_adjust(args: argparse.Namespace, ctx: CliContext) -> int:
    """Remove casualties (`-N`) or add event units (`+N`) with automatic 1/2/4/6 denomination making-change."""
    actor = resolve_actor(args, ctx)
    power = normalize_power(args.power) if args.power else (actor if actor in POWERS else (ctx.viewer if ctx.viewer in MAJOR_POWERS else None))
    if not power:
        print("ERROR: Specify --power <Power> (or run inside a power pane).", file=sys.stderr)
        return 2

    delta = int(args.delta) if getattr(args, "delta", None) is not None else int(getattr(args, "count", 0))
    if delta == 0:
        print("ERROR: Provide non-zero --delta (e.g. -1 for casualty, or +2 for event units).", file=sys.stderr)
        return 2

    map_json = load_map_json()
    sp_idx, sea_idx = get_space_lookup()
    sp_name, sea_name = resolve_space_name(args.space, sp_idx, sea_idx)
    if not sp_name and not sea_name:
        print(f"ERROR: Unknown space or sea zone '{args.space}'.", file=sys.stderr)
        return 2

    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else True
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, power, what="adjust", diplo=diplo, allow_allied_minor=True,
        force=bool(getattr(args, "force", False)), explicit_actor=getattr(args, "actor", None),
    )
    pool_pieces = ((state.get("maps") or {}).get("Land/Naval Units") or {}).get("pieces") or []
    decoded, sea_pieces = decode_spaces(live_map, map_json)

    commands_by_id: Dict[str, List[str]] = {}
    if sp_name:
        dest_payload: Dict[str, Any] = {"map": "Map", "region": decoded[sp_name]["vassalRegion"]}
        commands_by_id = fetch_commands_by_id(ctx.base_url, "Map", ctx.viewer, locations=decoded[sp_name]["vassalRegion"])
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

    rt = load_runtime_optional(ctx)
    val = validate_build_posthoc(
        decoded[sp_name] if sp_name else None,
        power,
        plan["kind"],
        delta,
        diplo=diplo,
        runtime=rt,
        sl_active=sl_active,
        global_props=gp,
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
        print_validation_lines(val)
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
    print_validation_lines(val)
    return 0


def register_military_subcommands(add_sub: SubparserAdder) -> None:
    """Register military movement, recruitment, naval/land combat, assault, piracy, and unit-adjust subcommands."""
    p_mc = add_sub("march", help="Piece-ID-free 1-step land march with auto counter-splitting and rules guardrails.")
    p_mc.add_argument("origin", help="Origin space.")
    p_mc.add_argument("dest", help="Adjacent destination space.")
    p_mc.add_argument("--units", default=None, help="Unit spec e.g. '4reg,2merc,1cav'.")
    p_mc.add_argument("--leaders", default=None, help="Comma-separated leader name(s) e.g. 'Suleiman,Ibrahim'.")
    p_mc.add_argument("--all", action="store_true", help="Move all own land units and army leaders in origin.")
    p_mc.add_argument("--power", default=None, help="Moving power (auto-detected).")
    p_mc.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_mc.add_argument("--free", action="store_true", help="Do not charge CP in impulse ledger (e.g. Event move).")
    p_mc.add_argument("--force", action="store_true", help="Override command-cap / solo-leader / war / turn-order guardrails.")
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
    p_sl.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_sl.add_argument("--free", action="store_true", help="Do not charge CP in impulse ledger.")
    p_sl.add_argument("--force", action="store_true", help="Override adjacency / port / turn-order guardrails.")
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
    p_dp.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_dp.add_argument("--force", action="store_true", help="Override phase / turn-order / path guardrails.")
    p_dp.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_dp.set_defaults(func=cmd_deploy)

    p_bl = add_sub("build", help="CP-aware recruitment (`--units 2reg,1merc` or `1sqdn`) with post-hoc Rule 12 validation.")
    p_bl.add_argument("space", help="Space to build units in.")
    p_bl.add_argument("--units", required=True, help="Unit spec e.g. '2reg,1merc', '2cav', '1sqdn', '2cor'.")
    p_bl.add_argument("--power", default=None, help="Building power (auto-detected).")
    p_bl.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_bl.add_argument("--free", action="store_true", help="Do not debit impulse CP ledger (e.g. Event free build).")
    p_bl.add_argument("--force", action="store_true", help="Override Rule 12 / phase / turn-order guardrails.")
    p_bl.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_bl.set_defaults(func=cmd_build)

    p_ic = add_sub("intercept", help="Rule 13.2 Land / Rule 16.2 Naval Interception calculator, 2d6 roll (`--roll`), and optional auto-move (`--apply`).")
    p_ic.add_argument("origin", help="Origin space, port, or sea zone of intercepting stack.")
    p_ic.add_argument("dest", help="Target space, port, or sea zone being entered.")
    p_ic.add_argument("--units", default=None, help="Unit spec e.g. '4reg,1cav' or '2sqdn,1cor' (default: all own units).")
    p_ic.add_argument("--leaders", default=None, help="Comma-separated leader(s) (default: all own matching leaders).")
    p_ic.add_argument("--all", action="store_true", help="Use all own matching units and leaders in origin.")
    p_ic.add_argument("--power", default=None, help="Intercepting power (auto-detected).")
    p_ic.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_ic.add_argument("--mod", type=int, default=0, help="Extra die modifier (note: Ottoman land cavalry +/-1 is auto-included).")
    p_ic.add_argument("--force", action="store_true", help="Override validation guardrails.")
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
    p_av.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_av.add_argument("--mod", type=int, default=0, help="Extra die modifier (note: Ottoman land cavalry +/-1 is auto-included).")
    p_av.add_argument("--force", action="store_true", help="Override validation guardrails.")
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
    p_rt.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_rt.add_argument("--force", action="store_true", help="Override retreat legality / ownership guardrails.")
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
    p_bt.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_bt.add_argument("--force", action="store_true", help="Override ownership / modifier / validation guardrails.")
    p_bt.add_argument("--roll", action="store_true", help="Roll native VASSAL dice for both sides.")
    p_bt.add_argument("--dry-run", action="store_true", help="Preview battle calculation without rolling dice.")
    p_bt.set_defaults(func=cmd_battle)

    p_as = add_sub("assault", help="Validate & compute (and optionally --roll / --capture) a Rule 15.1 Siege Assault.")
    p_as.add_argument("space", help="Besieged fortified space.")
    p_as.add_argument("--attacker", default=None, help="Attacking power (auto-detected).")
    p_as.add_argument("--att-mod", type=int, default=0, help="Attacker extra dice (e.g. Siege Artillery).")
    p_as.add_argument("--def-mod", type=int, default=0, help="Defender extra dice.")
    p_as.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_as.add_argument("--roll", action="store_true", help="Roll native VASSAL assault dice.")
    p_as.add_argument("--capture", action="store_true", help="Auto-run capture-key / flip if the fortification falls.")
    p_as.add_argument("--free", action="store_true", help="Do not charge 1 CP to impulse ledger.")
    p_as.add_argument("--force", action="store_true", help="Override 2-impulse / LOC / blockade / turn-order blockers (e.g. Roxelana).")
    p_as.set_defaults(func=cmd_assault)

    p_pi = add_sub("piracy", help="Compute (and optionally --roll) Rule 16.4 Ottoman Piracy & Anti-Piracy dice.")
    p_pi.add_argument("sea_zone", help="Target sea zone.")
    p_pi.add_argument("--target", required=True, help="Target power being raided.")
    p_pi.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_pi.add_argument("--free", action="store_true", help="Do not charge 2 CP to impulse ledger.")
    p_pi.add_argument("--force", action="store_true", help="Override phase / turn-order / piracy guardrails.")
    p_pi.add_argument("--roll", action="store_true", help="Roll native VASSAL anti-piracy & piracy dice.")
    p_pi.set_defaults(func=cmd_piracy)

    p_adj = add_sub("adjust", aliases=["recruit"], help="Remove casualties (`-N`) or add event units (`+N`) with automatic 1/2/4/6 making-change.")
    p_adj.add_argument("space", help="Target space (or sea zone for naval units)")
    p_adj.add_argument("--type", required=True, help="Unit type: regular, merc, cavalry, squadron, corsair")
    p_adj.add_argument("--delta", type=int, default=None, help="Signed change (`-N` for casualties; `+N` for event units)")
    p_adj.add_argument("--count", type=int, default=None, help="Positive count to add (alias for --delta +N)")
    p_adj.add_argument("--power", default=None, help="Unit owner power (defaults to own role)")
    p_adj.add_argument("--eliminated", action="store_true", help="For removed ships, send to next Turn Track via 'Eliminated'")
    p_adj.add_argument("--actor", default=None, help="Actor attribution / override")
    p_adj.add_argument("--force", action="store_true", help="Override power ownership check (e.g. cross-power event effect)")
    p_adj.add_argument("--dry-run", action="store_true", help="Preview counter swap plan without mutating")
    p_adj.set_defaults(func=cmd_adjust)
