"""Military movement, recruitment, naval/land combat, assault, and unit-adjustment subcommands."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Tuple

from his_cli.domain import (
    NAVAL_UNIT_KINDS,
    POWERS,
    DiplomacyState,
    compute_assault,
    compute_field_battle,
    compute_naval_battle,
    compute_naval_casualties,
    compute_piracy_combat,
    piracy_roll_dice,
    decode_spaces,
    extract_foreign_wars,
    find_active_foreign_war,
    format_leader_badge,
    get_space_lookup,
    is_schmalkaldic_active,
    load_map_json,
    lookup_event_card_spec,
    make_validation,
    parse_signed_unit_spec,
    plan_build,
    plan_deploy,
    plan_foreign_war_build,
    plan_foreign_war_divert,
    plan_foreign_war_losses,
    plan_foreign_war_start,
    plan_foreign_war_victory,
    plan_intercept_or_avoid,
    plan_key_capture,
    plan_march,
    plan_march_route,
    plan_retreat,
    plan_sail,
    plan_transport,
    plan_unit_adjustment,
    resolve_foreign_war_spec,
    resolve_space_name,
    sea_zone_move_payload,
    validate_build_posthoc,
    validate_piracy_posthoc,
)
from his_cli.infra import (
    MAJOR_POWERS,
    default_impulse_ledger,
    get_impulse_ledger,
    http_get_json,
    http_post_json,
    http_request_status,
    norm_key,
    normalize_power,
    normalize_role,
    record_impulse_cp,
    roll_vassal_dice,
    save_impulse_ledger,
    split_csv_args,
    update_impulse_runtime,
)

from .context import (
    CliContext,
    SubparserAdder,
    check_cp_precondition,
    check_phase_and_turn_block,
    emit_override_audit,
    enforce_power_ownership,
    fetch_commands_by_id,
    filter_noop_free_audit,
    format_cp_summary,
    is_gm_caller,
    load_runtime_optional,
    post_batch,
    print_blockers_and_fail,
    print_validation_lines,
    resolve_actor,
    resolve_override,
    resolve_override_values,
)
from .orchestration import _evaluate_watch_exclusions, check_reactions


def _check_post_roll_gate(
    ctx: CliContext,
    *,
    trigger: str,
    attacker: str,
    combat_sides: Optional[List[str]] = None,
) -> dict:
    """
    Fog-of-war-safe 0ms post-roll eligibility check (`field_battle_post`, `naval_combat_post`,
    `assault_post`). Never exposes rival cardholder names — returns only counts & booleans.
    """
    if trigger == "field_battle_post":
        sides_norm = {normalize_role(s) or s for s in (combat_sides or [])}
        if "Ottoman" not in sides_norm:
            return {"trigger": trigger, "allClear": True, "otherEligibleCount": 0, "attackerEligible": False, "checked": True}
    rt = load_runtime_optional(ctx, ignore_errors=True) or {}
    human_power = normalize_role(ctx.session.get("humanPower"))
    payload: Dict[str, Any] = {"trigger": trigger, "actor": attacker, "includeAttacker": True}
    if combat_sides:
        payload["combatSides"] = list(combat_sides)
    excl = _evaluate_watch_exclusions(rt, attacker)
    if excl:
        payload["excludeCardsBySide"] = excl
    try:
        code, resp = http_request_status("POST", ctx.base_url, "/api/reactions/eligible", payload=payload)
    except Exception:
        return {"trigger": trigger, "allClear": False, "otherEligibleCount": 0, "attackerEligible": False, "checked": False}
    if code != 200 or not resp.get("ok"):
        return {"trigger": trigger, "allClear": False, "otherEligibleCount": 0, "attackerEligible": False, "checked": False}
    raw_sides = [normalize_role(str(s)) or str(s) for s in (resp.get("eligibleSides") or [])]
    att_norm = normalize_role(attacker) or attacker
    att_elig = att_norm in raw_sides
    others = [s for s in raw_sides if s != att_norm and s != human_power and s != "GM"]
    return {
        "trigger": trigger,
        "allClear": len(others) == 0,
        "otherEligibleCount": len(others),
        "attackerEligible": att_elig,
        "checked": True,
    }


def _add_react_flags(p: argparse.ArgumentParser) -> None:
    """Attach optional inline `--react` gating flags to a military verb."""
    p.add_argument("--react", action="store_true", help="Run zero-leak reaction gate BEFORE mutating VASSAL (holds cleanly if any response is needed).")
    p.add_argument("--wait", action="store_true", help="With --react, block synchronously until reactions complete and auto-execute if all pass.")
    p.add_argument("--no-wait", action="store_true", help="With --react, return immediately even when session syncReact is enabled.")
    p.add_argument("--wait-timeout", type=float, default=90.0, help="Max seconds for --wait before async fallback (default: 90).")
    p.add_argument("--announce", default="", help="Custom silent [ACT] narration for --react (auto-generated if omitted).")
    p.add_argument("--to", action="append", default=[], help="Extra explicit target power(s) for --react.")
    p.add_argument("--label", default="", help="Custom barrier label for --react.")
    p.add_argument("--include-halleys", action="store_true", help="Also gate Halley's Comet during --react.")


def _resolve_wait_arg(args: argparse.Namespace) -> Tuple[Optional[bool], float]:
    wait_arg: Optional[bool] = None
    if getattr(args, "wait", False):
        wait_arg = True
    elif getattr(args, "no_wait", False):
        wait_arg = False
    return wait_arg, float(getattr(args, "wait_timeout", 90.0) or 90.0)


def _add_override_flag(p: argparse.ArgumentParser) -> None:
    """Attach audited `--override '<card/rule reason>'` flag."""
    p.add_argument("--override", default=None, help="Audited CDG rule override reason (implies --force; add --free if 0 CP, e.g. --override 'Roxelana: immediate assault').")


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
    """Execute or dry-run a Rule 13.1 1-step or multi-step land march with optional inline --react and auto-flip."""
    resolved = _resolve_power_and_actor(args, ctx)
    if resolved is None:
        return 2
    power, actor = resolved
    force, is_free, override_reason = resolve_override(args, ctx)

    spaces_arg = list(getattr(args, "spaces", None) or [])
    if not spaces_arg and getattr(args, "origin", None) and getattr(args, "dest", None):
        spaces_arg = [args.origin, args.dest]
    if len(spaces_arg) < 2:
        print("ERROR: Provide origin and destination space(s) (e.g. `./his march Vienna Buda` or `./his march Brussels Liege Metz`).", file=sys.stderr)
        return 2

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
        plan = plan_march_route(
            live_map,
            pool_pieces,
            map_json,
            power,
            spaces_arg,
            unit_spec=args.units,
            leader_names=leaders,
            move_all=bool(args.all),
            actor=actor,
            schmalkaldic_active=sl_active,
            auto_flip=bool(getattr(args, "flip", False)),
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    route_str = " -> ".join(plan.get("route") or [plan["origin"], plan["dest"]])
    if args.dry_run:
        if ctx.as_json:
            print(json.dumps(plan, indent=2))
        else:
            print(f"[DRY-RUN] March {power}: {route_str} ({plan['edgeType']}, {plan['cpCost']} CP)")
            print(f"  Force: {plan['movingTotal']} unit(s) {plan['movingCounts']} | leaders={plan['leaders']} | cap={plan['commandCap']}")
            print(f"  Outcome: {plan['outcome']} | ops={len(plan['actions'])}")
            if plan.get("autoFlipped"):
                print(f"  Auto-flip: {', '.join(plan['autoFlipped'])}")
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
    cp_blk = check_cp_precondition(ctx, rt_pre, cp_power, int(plan["cpCost"]), free=is_free, force=force)
    if cp_blk:
        pre_blockers.append(cp_blk)
    if pre_blockers:
        rc = print_blockers_and_fail(pre_blockers, plan.get("warnings"))
        if plan.get("blockers"):
            print("Re-run with --override '<reason>' (or --force) if permitted by a special card/rule.", file=sys.stderr)
        return rc

    u_desc = ", ".join(f"{v} {k}" for k, v in plan["movingCounts"].items()) or "0 units"
    ldr_desc = f" + {', '.join(format_leader_badge(x) for x in plan['leaders'])}" if plan["leaders"] else ""

    if getattr(args, "react", False) and ctx.session_path and ctx.session:
        ann = getattr(args, "announce", "") or f"{power} marches {u_desc}{ldr_desc}: {route_str} ({plan['cpCost']} CP)."
        lbl = getattr(args, "label", "") or f"{power} march {route_str}"
        wait_arg, wait_to = _resolve_wait_arg(args)
        rc_r, outcome_r = check_reactions(
            ctx,
            sender=cp_power,
            trigger="move",
            origin=plan["origin"],
            dest=plan["dest"],
            route=plan["route"] if len(plan.get("route") or []) > 2 else [],
            to=list(getattr(args, "to", None) or []),
            leader=bool(plan["leaders"]),
            include_halleys=bool(getattr(args, "include_halleys", False)),
            label=lbl,
            announce=ann,
            wait=wait_arg,
            wait_timeout=wait_to,
        )
        if rc_r != 0:
            return rc_r
        if outcome_r in ("waiting", "escalated", "interrupted"):
            if outcome_r == "interrupted":
                print(f"[INTERRUPTED] March {route_str} NOT executed due to rival reaction above — pivot immediately.")
            else:
                print(
                    f"[HOLD] March {route_str} NOT yet executed in VASSAL while reaction check resolves. "
                    "Once cleared, re-run without `--react`."
                )
            return 0

    post_batch(ctx, plan["actions"], actor=actor)
    emit_override_audit(ctx, "march", override_reason, power=cp_power)

    cp_warn: Optional[str] = None
    cp_summary = ""
    if not is_free:
        upd_res = update_impulse_runtime(
            ctx.session_path, ctx.session, lambda rt: record_impulse_cp(rt, cp_power, plan["cpCost"])
        )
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

    print(f"Marched {power}: {route_str} ({plan['edgeType']}, {plan['cpCost']} CP): {u_desc}{ldr_desc}{cp_summary}")
    for n in plan["notes"]:
        print(f"  Split: {n}")
    if plan.get("autoFlipped"):
        print(f"  Auto-flipped unfortified space(s) -> {power}: {', '.join(plan['autoFlipped'])}")
    print_validation_lines(val)

    oc = plan["outcome"]
    if oc == "siege_empty_fort":
        print(f"  Status: SIEGE STARTED on empty {plan['dstController']} fort {plan['dest']} (no separate siege marker needed in VASSAL; assault next impulse per Rule 15.1).")
    elif oc == "contested_fort":
        print(f"  Status: CONTESTED FORT ({plan['dstEnemyUnits']} defender(s) in {plan['dest']}) — check Field Battle or Withdrawal into Fortifications (siege started if defender withdraws).")
    elif oc == "field_battle":
        print(f"  Status: FIELD BATTLE in {plan['dest']} ({plan['dstEnemyUnits']} defender(s)) — run `./his battle {plan['dest']} --origin {plan['origin']}`.")
    elif oc == "unfortified_capture" and plan["dest"] not in (plan.get("autoFlipped") or []):
        print(f"  Status: UNFORTIFIED ENEMY SPACE ({plan['dstController']}) — spend 1 CP via `./his flip {plan['dest']} --control {power}` (or pass `--flip` on march) to take control (Rule 12.2).")
    return 0


def cmd_transport(args: argparse.Namespace, ctx: CliContext) -> int:
    """Execute or dry-run a Rule 16.3 Naval Transport (port -> friendly sea chain -> port)."""
    resolved = _resolve_power_and_actor(args, ctx)
    if resolved is None:
        return 2
    power, actor = resolved
    force, is_free, override_reason = resolve_override(args, ctx)

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else None
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, power, what="transport", diplo=diplo, allow_allied_minor=True,
        force=force, explicit_actor=getattr(args, "actor", None),
    )
    cp_power = diplo.major_controller(power) if power not in MAJOR_POWERS else power

    leaders = _parse_leaders_arg(args.leaders)
    try:
        plan = plan_transport(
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
            auto_flip=bool(getattr(args, "flip", False)),
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    via_s = " -> ".join(f"[{z}]" for z in plan["seaPath"]) if plan["seaPath"] else "(no sea path)"
    if args.dry_run:
        if ctx.as_json:
            print(json.dumps(plan, indent=2))
        else:
            print(f"[DRY-RUN] Transport {power}: {plan['origin']} -> {via_s} -> {plan['dest']} ({plan['cpCost']} CP)")
            print(f"  Force: {plan['movingTotal']} unit(s) {plan['movingCounts']} | leaders={plan['leaders']} | cap={plan['commandCap']} (max 5)")
            print(f"  Outcome: {plan['outcome']} | ops={len(plan['actions'])}")
            for b in plan.get("blockers") or []:
                print(f"  BLOCKER: {b}")
            for w in plan["warnings"]:
                if w not in (plan.get("blockers") or []):
                    print(f"  WARN: {w}")
        return 0

    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    pre_blockers: List[str] = []
    ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="transport", force=force)
    if ph_blk:
        pre_blockers.append(ph_blk)
    if plan.get("blockers") and not force:
        pre_blockers.extend(plan["blockers"])
    cp_blk = check_cp_precondition(ctx, rt_pre, cp_power, int(plan["cpCost"]), free=is_free, force=force)
    if cp_blk:
        pre_blockers.append(cp_blk)
    if pre_blockers:
        return print_blockers_and_fail(pre_blockers, plan.get("warnings"))

    u_desc = ", ".join(f"{v} {k}" for k, v in plan["movingCounts"].items()) or "0 units"
    ldr_desc = f" + {', '.join(format_leader_badge(x) for x in plan['leaders'])}" if plan["leaders"] else ""

    if getattr(args, "react", False) and ctx.session_path and ctx.session:
        ann = getattr(args, "announce", "") or f"{power} naval transports {u_desc}{ldr_desc}: {plan['origin']} -> {via_s} -> {plan['dest']} ({plan['cpCost']} CP)."
        lbl = getattr(args, "label", "") or f"{power} transport {plan['origin']}->{plan['dest']}"
        wait_arg, wait_to = _resolve_wait_arg(args)
        rc_r, outcome_r = check_reactions(
            ctx,
            sender=cp_power,
            trigger="naval_transport",
            origin=plan["origin"],
            dest=plan["dest"],
            to=list(getattr(args, "to", None) or []),
            leader=bool(plan["leaders"]),
            include_halleys=bool(getattr(args, "include_halleys", False)),
            label=lbl,
            announce=ann,
            wait=wait_arg,
            wait_timeout=wait_to,
        )
        if rc_r != 0:
            return rc_r
        if outcome_r in ("waiting", "escalated", "interrupted"):
            if outcome_r == "interrupted":
                print(f"[INTERRUPTED] Transport {plan['origin']} -> {plan['dest']} NOT executed due to rival reaction above — pivot immediately.")
            else:
                print(
                    f"[HOLD] Transport {plan['origin']} -> {plan['dest']} NOT yet executed in VASSAL while reaction check resolves. "
                    "Once cleared, re-run without `--react`."
                )
            return 0

    post_batch(ctx, plan["actions"], actor=actor)
    emit_override_audit(ctx, "transport", override_reason, power=cp_power)

    cp_warn: Optional[str] = None
    cp_summary = ""
    if not is_free:
        def _upd_tr(rt: dict) -> Tuple[dict, Optional[str]]:
            imp, w = record_impulse_cp(rt, cp_power, plan["cpCost"])
            if plan["startsSiege"] and plan["dest"] not in imp["siegesStarted"]:
                imp["siegesStarted"].append(plan["dest"])
            return imp, w

        upd_res = update_impulse_runtime(ctx.session_path, ctx.session, _upd_tr)
        if upd_res:
            imp, cp_warn = upd_res
            cp_summary = format_cp_summary(imp)

    violations = list(plan.get("blockers") or [])
    if cp_warn:
        violations.append(cp_warn)
    val = make_validation(
        violations,
        [w for w in plan["warnings"] if w not in violations],
        notes=[f"Rule 16.3 transport via {via_s} ({plan['cpCost']} CP)"] if not violations else [],
    )
    if ctx.as_json:
        print(json.dumps({**plan, "cpWarning": cp_warn, "validation": val}, indent=2))
        return 0

    print(f"Transported {power}: {plan['origin']} -> {via_s} -> {plan['dest']} ({plan['cpCost']} CP): {u_desc}{ldr_desc}{cp_summary}")
    for n in plan["notes"]:
        print(f"  Split: {n}")
    if plan.get("autoFlipped"):
        print(f"  Auto-flipped unfortified port -> {power}: {', '.join(plan['autoFlipped'])}")
    print_validation_lines(val)
    return 0


def cmd_sail(args: argparse.Namespace, ctx: CliContext) -> int:
    """Execute or dry-run a Rule 16.1 1-step naval move (or Rule 19.3 `--winter` return to port)."""
    resolved = _resolve_power_and_actor(args, ctx)
    if resolved is None:
        return 2
    power, actor = resolved
    force, is_free, override_reason = resolve_override(args, ctx)
    is_winter = bool(getattr(args, "winter", False))
    rt_pre = load_runtime_optional(ctx, ignore_errors=True)

    map_json = load_map_json()
    if not is_winter and rt_pre and str(rt_pre.get("phase") or "").strip().lower() == "winter":
        sp_idx, sea_idx = get_space_lookup()
        dst_sp_chk, _ = resolve_space_name(args.dest, sp_idx, sea_idx)
        if dst_sp_chk:
            is_winter = True
    live_map = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer})
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, power, what="sail", diplo=diplo, allow_allied_minor=True,
        force=force, explicit_actor=getattr(args, "actor", None),
    )
    if power not in MAJOR_POWERS:
        cp_power = diplo.major_controller(power)
    elif ctx.caller_role in MAJOR_POWERS and ctx.caller_role != power and diplo.are_allied(power, ctx.caller_role):
        # Allied major sailing a loaned squadron explicitly via --power <Lender> still bills caller's impulse
        cp_power = ctx.caller_role
    else:
        cp_power = power

    leaders = _parse_leaders_arg(args.leaders)
    try:
        plan = plan_sail(
            live_map,
            map_json,
            power,
            args.origin,
            args.dest,
            unit_spec=getattr(args, "units", None),
            count=args.count,
            unit_type=args.type,
            leader_names=leaders,
            move_all=bool(args.all),
            winter=is_winter,
            actor=actor,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    imp_pre = get_impulse_ledger(rt_pre, cp_power) if rt_pre else {}
    prev_moved = set(imp_pre.get("navalMovedIds") or []) if imp_pre.get("power") == cp_power else set()
    move_ids = list(plan.get("moveIds") or [])
    base_sail_cp = 0 if is_winter else (1 if (not prev_moved or any(pid in prev_moved for pid in move_ids)) else 0)
    sail_cp = 0 if is_free else base_sail_cp

    if args.dry_run:
        if ctx.as_json:
            print(json.dumps({**plan, "cpCost": sail_cp}, indent=2))
        else:
            mode_tag = "Winter Naval Return" if is_winter else "Sail"
            sp_list = plan.get("seaPath") or []
            via_s = f" via {' -> '.join(sp_list)}" if len(sp_list) > 1 else ""
            print(f"[DRY-RUN] {mode_tag} {power}: {plan['origin']} -> {plan['dest']}{via_s} ({plan['shipsMoved']} ship(s) {plan['shipKinds']}, leaders={plan['leadersMoved']}, {sail_cp} CP)")
            if not is_winter:
                print("  Note: 1 CP Naval Move moves all unmoved ships 1 space each — subsequent legs in this impulse auto-cost 0 CP (no --free needed).")
            print_validation_lines(plan["validation"])
        return 0

    pre_blockers: List[str] = []
    ph_blk = check_phase_and_turn_block(
        ctx,
        rt_pre,
        allowed_phases=("winter",) if is_winter else ("action",),
        require_active=(not is_winter),
        what=("winter naval return" if is_winter else "sail"),
        force=force,
    )
    if ph_blk:
        pre_blockers.append(ph_blk)
    if not force and not is_gm_caller(ctx) and plan["validation"]["violations"]:
        pre_blockers.extend(plan["validation"]["violations"])
    cp_blk = check_cp_precondition(ctx, rt_pre, cp_power, sail_cp, free=is_free, force=force)
    if cp_blk:
        pre_blockers.append(cp_blk)
    if pre_blockers:
        return print_blockers_and_fail(pre_blockers, plan["validation"].get("warnings"))

    if getattr(args, "react", False) and not is_winter and ctx.session_path and ctx.session:
        ann = getattr(args, "announce", "") or f"{power} sails {plan['shipsMoved']} ship(s): {plan['origin']} -> {plan['dest']}."
        lbl = getattr(args, "label", "") or f"{power} sail {plan['origin']}->{plan['dest']}"
        wait_arg, wait_to = _resolve_wait_arg(args)
        rc_r, outcome_r = check_reactions(
            ctx,
            sender=cp_power,
            trigger="naval_move",
            origin=plan["origin"],
            dest=plan["dest"],
            to=list(getattr(args, "to", None) or []),
            include_halleys=bool(getattr(args, "include_halleys", False)),
            label=lbl,
            announce=ann,
            wait=wait_arg,
            wait_timeout=wait_to,
        )
        if rc_r != 0:
            return rc_r
        if outcome_r in ("waiting", "escalated", "interrupted"):
            if outcome_r == "interrupted":
                print(f"[INTERRUPTED] Sail {plan['origin']} -> {plan['dest']} NOT executed due to rival reaction above — pivot immediately.")
            else:
                print(
                    f"[HOLD] Sail {plan['origin']} -> {plan['dest']} NOT yet executed in VASSAL while reaction check resolves. "
                    "Once cleared, re-run without `--react`."
                )
            return 0

    post_batch(ctx, plan["actions"], actor=actor)
    sail_audit = filter_noop_free_audit(args, override_reason, cp_would_charge=base_sail_cp)
    emit_override_audit(ctx, "sail", sail_audit, power=cp_power)

    cp_summary = ""
    cp_warn: Optional[str] = None

    def _upd_sail(rt: dict) -> Tuple[dict, Optional[str]]:
        if sail_cp > 0:
            imp, w = record_impulse_cp(rt, cp_power, sail_cp, clear_naval_move=False)
            imp["navalMovedIds"] = list(move_ids)
            save_impulse_ledger(rt, cp_power, imp)
            return imp, w
        imp = get_impulse_ledger(rt, cp_power)
        if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != cp_power):
            imp = default_impulse_ledger(cp_power)
        imp["power"] = cp_power
        cur = list(imp.get("navalMovedIds") or [])
        for pid in move_ids:
            if pid not in cur:
                cur.append(pid)
        imp["navalMovedIds"] = cur
        save_impulse_ledger(rt, cp_power, imp)
        return imp, None

    if not is_winter:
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
    sp_list = plan.get("seaPath") or []
    via_s = f" via {' -> '.join(sp_list)}" if len(sp_list) > 1 else ""
    if is_winter:
        print(f"Winter Naval Return {power}: {plan['origin']} -> {plan['dest']}{via_s} ({plan['shipsMoved']} ship(s) {plan['shipKinds']}{ldr_s}, 0 CP).")
    else:
        cp_lbl = f", {sail_cp} CP" if sail_cp else ", 0 CP (same Naval Move)"
        print(f"Sailed {power}: {plan['origin']} -> {plan['dest']} ({plan['shipsMoved']} ship(s) {plan['shipKinds']}{ldr_s}{cp_lbl}){cp_summary}.")
        print("  Note: 1 CP Naval Move moves ALL your naval units 1 space each (Rule 16.1; subsequent unmoved legs auto-cost 0 CP).")
    print_validation_lines(val)
    return 0


def cmd_deploy(args: argparse.Namespace, ctx: CliContext) -> int:
    """Piece-ID-free multi-hop friendly move for Rule 10 Spring Deployment or Rule 19.3 Winter Return (`--winter`)."""
    resolved = _resolve_power_and_actor(args, ctx)
    if resolved is None:
        return 2
    power, actor = resolved
    force, _is_free, override_reason = resolve_override(args, ctx)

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

    post_batch(ctx, plan["actions"], actor=actor)
    emit_override_audit(ctx, "deploy", override_reason, power=power)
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


def _match_impulse_free_build(
    rt: Optional[dict],
    cp_power: str,
    ctx: CliContext,
    items: List[dict],
) -> Tuple[int, Optional[str], int, bool]:
    """
    Match `items` against any active event free-build grant in `rt["impulse"]` (driven by
    `EVENT_CARD_SPECS`). Returns `(units_used, card_name, remaining_before, is_cross_power_event)`.
    """
    imp = get_impulse_ledger(rt, cp_power) if rt else {}
    fb_kind = imp.get("freeBuildKind")
    fb_rem = int(imp.get("freeBuildRemaining") or 0)
    fb_card = imp.get("freeBuildCard") or imp.get("card")
    if not fb_kind or fb_rem <= 0:
        return 0, None, 0, False

    ev_spec = lookup_event_card_spec(fb_card)
    ev_fb = ev_spec.get("freeBuild") or {}
    any_power = bool(ev_fb.get("anyPower"))
    caller_matches = (imp.get("power") in (ctx.caller_role, cp_power)) or is_gm_caller(ctx)
    if imp.get("power") != cp_power and not (any_power and caller_matches):
        return 0, None, 0, False

    used = 0
    if fb_kind == "regular" and all(it["kind"] == "regular" for it in items):
        tot = sum(int(it["count"]) for it in items)
        if tot <= fb_rem:
            used = tot
    elif fb_kind == "mercenary" and all(it["kind"] == "mercenary" for it in items):
        tot = sum(int(it["count"]) for it in items)
        if tot <= fb_rem:
            used = tot
    elif fb_kind == "naval" and all(it["kind"] in ("squadron", "corsair") for it in items):
        tot = sum(int(it["count"]) * (2 if it["kind"] == "squadron" else 1) for it in items)
        if tot <= fb_rem:
            used = tot
    return used, (fb_card if used > 0 else None), fb_rem, (any_power and caller_matches)


def _record_build_cp_or_free(
    ctx: CliContext,
    cp_power: str,
    *,
    event_free_used: int,
    charge_cp: int,
    val: dict,
    allow_cross_power_event: bool = False,
) -> str:
    """Decrement free-build grant or debit impulse CP after a space/Foreign-War build."""
    if event_free_used > 0:
        def _dec_fb(rt: dict) -> Tuple[dict, Optional[str]]:
            imp = get_impulse_ledger(rt, cp_power)
            if isinstance(imp, dict) and (imp.get("power") == cp_power or (allow_cross_power_event and imp.get("power") in (cp_power, ctx.caller_role))):
                imp["freeBuildRemaining"] = max(0, int(imp.get("freeBuildRemaining") or 0) - event_free_used)
                if imp["freeBuildRemaining"] == 0:
                    imp["freeBuildKind"] = None
                save_impulse_ledger(rt, imp.get("power") or cp_power, imp)
            return imp or default_impulse_ledger(cp_power), None

        update_impulse_runtime(ctx.session_path, ctx.session, _dec_fb)
        return ""
    if charge_cp > 0:
        upd = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: record_impulse_cp(rt, cp_power, charge_cp))
        if upd:
            imp, cp_warn = upd
            if cp_warn:
                val["violations"] = list(val["violations"]) + [cp_warn]
                val["ok"] = False
            return format_cp_summary(imp)
    return ""


def cmd_build(args: argparse.Namespace, ctx: CliContext) -> int:
    """CP-aware recruitment (`./his build <space> --units 2reg,1merc`) with Rule 12 & Rule 21.7 validation."""
    resolved = _resolve_power_and_actor(args, ctx)
    if resolved is None:
        return 2
    power, actor = resolved
    force, is_free, override_reason = resolve_override(args, ctx)

    map_json = load_map_json()
    sp_idx, _ = get_space_lookup()
    canon_sp, _ = resolve_space_name(args.space, sp_idx)
    if not canon_sp and resolve_foreign_war_spec(args.space):
        return _execute_foreign_war_build(
            ctx,
            war_query=args.space,
            units=args.units,
            actor_arg=getattr(args, "actor", None),
            force=force,
            is_free=is_free,
            override_reason=override_reason,
            dry_run=bool(args.dry_run),
            args_for_audit=args,
        )

    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units,Power Cards"})
    live_map = state["maps"]["Map"]
    pc_map = state["maps"].get("Power Cards") or {}
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    gp = state.get("globalProperties") or {}
    sl_active = is_schmalkaldic_active(gp) if "SLeague" in gp else True
    diplo = DiplomacyState.from_map(live_map)
    cp_power = diplo.major_controller(power) if power not in MAJOR_POWERS else power
    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    imp_pre = get_impulse_ledger(rt_pre, cp_power) if rt_pre else {}
    ev_fb_pre = lookup_event_card_spec(imp_pre.get("freeBuildCard") or imp_pre.get("card")).get("freeBuild") or {}
    is_cross_power_ev = bool(
        ev_fb_pre.get("anyPower")
        and int(imp_pre.get("freeBuildRemaining") or 0) >= 1
        and (imp_pre.get("power") in (ctx.caller_role, cp_power) or is_gm_caller(ctx))
    )
    enforce_power_ownership(
        ctx, power, what="build", diplo=diplo, allow_allied_minor=True,
        force=(force or is_cross_power_ev), explicit_actor=getattr(args, "actor", None),
    )
    foreign_wars = extract_foreign_wars(live_map, pc_map)

    commands_by_id: Dict[str, List[str]] = {}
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
            runtime=rt_pre,
            foreign_wars=foreign_wars,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    event_free_used, fb_card, fb_rem, allow_cross_ev = _match_impulse_free_build(rt_pre, cp_power, ctx, plan["items"])
    base_build_cp = 0 if event_free_used > 0 else int(plan["cpCost"])
    charge_build_cp = 0 if is_free else base_build_cp

    if args.dry_run:
        if ctx.as_json:
            print(json.dumps({**plan, "cpCost": charge_build_cp, "eventFreeUsed": event_free_used}, indent=2))
        else:
            it_s = ", ".join(f"{x['count']} {x['kind']} ({x['cpCost']} CP)" for x in plan["items"])
            ev_s = f" [{fb_card} free event build]" if event_free_used > 0 else ""
            print(f"[DRY-RUN] Build {power} at {plan['space']}: {it_s} | total={charge_build_cp} CP{ev_s} ({len(plan['actions'])} ops)")
            print_validation_lines(plan["validation"])
        return 0

    pre_blockers: List[str] = []
    ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="build", force=force)
    if ph_blk:
        pre_blockers.append(ph_blk)
    if not force and not is_gm_caller(ctx) and plan["validation"]["violations"]:
        pre_blockers.extend(plan["validation"]["violations"])
    cp_blk = check_cp_precondition(ctx, rt_pre, cp_power, charge_build_cp, free=is_free, force=force)
    if cp_blk:
        pre_blockers.append(cp_blk)
    if pre_blockers:
        return print_blockers_and_fail(pre_blockers, plan["validation"].get("warnings"))

    post_batch(ctx, plan["actions"], actor=actor)
    build_audit = filter_noop_free_audit(args, override_reason, cp_would_charge=base_build_cp)
    emit_override_audit(ctx, "build", build_audit, power=cp_power)

    val = dict(plan["validation"])
    cp_summary = _record_build_cp_or_free(
        ctx,
        cp_power,
        event_free_used=event_free_used,
        charge_cp=charge_build_cp,
        val=val,
        allow_cross_power_event=allow_cross_ev,
    )

    if ctx.as_json:
        print(json.dumps({**plan, "cpCost": charge_build_cp, "eventFreeUsed": event_free_used, "validation": val}, indent=2))
        return 0

    it_s = ", ".join(f"{x['count']} {x['kind']}" for x in plan["items"])
    if event_free_used > 0:
        rem_after = max(0, fb_rem - event_free_used)
        cp_lbl = f"0 CP — {fb_card} event, {rem_after} free left"
    else:
        cp_lbl = f"{charge_build_cp} CP"
    print(f"Built {power} at {plan['space']}: {it_s} ({cp_lbl}){cp_summary}")
    print_validation_lines(val)
    return 0


def execute_intercept_or_avoid(
    ctx: CliContext,
    *,
    mode: str,
    origin: str,
    dest: str,
    power_arg: Optional[str] = None,
    units: Optional[str] = None,
    leaders_arg: Optional[List[str]] = None,
    move_all: bool = False,
    attacker_origin: Optional[str] = None,
    mod: int = 0,
    roll: bool = False,
    apply: bool = False,
    no_apply: bool = False,
    explicit_actor: Optional[str] = None,
    override: Optional[str] = None,
    force: bool = False,
) -> Tuple[int, Optional[dict]]:
    """Shared handler for land/naval Interception (Rule 13.2/16.2) and Avoid Battle (Rule 13.3/16.2)."""
    actor = (
        (normalize_role(explicit_actor) or normalize_power(explicit_actor) or str(explicit_actor))
        if explicit_actor
        else (ctx.actor or ctx.caller_role or "GM")
    )
    power = (
        normalize_power(power_arg)
        if power_arg
        else (actor if actor in POWERS else (ctx.viewer if ctx.viewer in MAJOR_POWERS else None))
    )
    if not power:
        print("ERROR: Specify --power <Power> (or run inside a power pane).", file=sys.stderr)
        return 2, None
    eff_force, _is_free, override_reason = resolve_override_values(ctx, override=override, force=force)

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, power, what=mode, diplo=diplo, allow_allied_minor=True,
        force=eff_force, explicit_actor=explicit_actor,
    )

    leaders = _parse_leaders_arg(leaders_arg)
    try:
        plan = plan_intercept_or_avoid(
            live_map,
            pool_pieces,
            map_json,
            power,
            origin,
            dest,
            mode=mode,
            unit_spec=units,
            leader_names=leaders,
            move_all=bool(move_all),
            attacker_origin=attacker_origin,
            mod=int(mod or 0),
            actor=actor,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2, None

    is_naval = plan.get("modeKind") == "naval"
    want_roll = bool(roll or apply)
    do_apply = want_roll and (not bool(no_apply))
    if want_roll and not eff_force and not is_gm_caller(ctx) and plan["validation"]["violations"]:
        return print_blockers_and_fail(plan["validation"]["violations"], plan["validation"].get("warnings")), None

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
        if success and do_apply and plan["actions"]:
            post_batch(ctx, plan["actions"], actor=actor)
            applied = True
        emit_override_audit(ctx, mode, override_reason, power=power)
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

    out_obj = {**plan, "roll": roll_res}
    if ctx.as_json:
        print(json.dumps(out_obj, indent=2))
        return 0, out_obj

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
        print(f"  Hint:    Response card 'Professional Rowers' (+/-2 to naval intercept/avoid) may be played after rolling (`./his react --trigger {trig}`).")
    if roll_res:
        verdict = "SUCCESS!" if roll_res["success"] else "FAILED (< 9)"
        app_s = " [MOVED IN VASSAL]" if applied else (" (pass without `--no-apply` to move stack)" if roll_res["success"] else "")
        cav_roll_s = f" + cav({cav_mod:+d})" if cav_mod else ""
        print(f"  Roll:    2d6={roll_res['dice']} ({roll_res['rawSum']}) + battle({roll_res['battleRating']:+d}){cav_roll_s} + mod({roll_res['mod']:+d}) = {roll_res['total']} -> {verdict}{app_s}")
    else:
        print("  Tip:     Pass `--roll` to roll 2d6 and move the stack automatically on 9+ (use `--no-apply` to roll without moving).")
    print_validation_lines(plan["validation"])
    return 0, out_obj


def _run_intercept_or_avoid(args: argparse.Namespace, ctx: CliContext, mode: str) -> int:
    rc, _ = execute_intercept_or_avoid(
        ctx,
        mode=mode,
        origin=args.origin,
        dest=args.dest,
        power_arg=getattr(args, "power", None),
        units=getattr(args, "units", None),
        leaders_arg=list(getattr(args, "leaders", None) or []),
        move_all=bool(getattr(args, "all", False)),
        attacker_origin=getattr(args, "attacker_origin", None),
        mod=int(getattr(args, "mod", 0) or 0),
        roll=bool(getattr(args, "roll", False)),
        apply=bool(getattr(args, "apply", False)),
        no_apply=bool(getattr(args, "no_apply", False)),
        explicit_actor=getattr(args, "actor", None),
        override=getattr(args, "override", None),
        force=bool(getattr(args, "force", False)),
    )
    return rc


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
    force, _is_free, override_reason = resolve_override(args, ctx)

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
        post_batch(ctx, plan["actions"], actor=actor)
    emit_override_audit(ctx, "retreat", override_reason, power=power)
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
    post_gate: Optional[dict] = None
    if want_roll:
        force, _is_free, override_reason = resolve_override(args, ctx)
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
        emit_override_audit(ctx, "battle", override_reason, power=attacker)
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
        involved_sides = sorted({p for p in (info.get("attPowers") or [info["attacker"]]) + (info.get("defPowers") or [def_side]) if p in MAJOR_POWERS})
        post_gate = _check_post_roll_gate(ctx, trigger="naval_combat_post", attacker=info["attacker"], combat_sides=involved_sides)
        roll_res = {
            "attRolls": d_att,
            "attHits": h_att,
            "defRolls": d_def,
            "defHits": h_def,
            "winner": winner,
            "attLosses": att_loss,
            "defLosses": def_loss,
            "bothEliminatedSurvivor": both_elim_survivor,
            "postRollGate": post_gate,
        }

    if ctx.as_json:
        print(json.dumps({**info, "validation": val, "roll": roll_res, "postRollGate": post_gate}, indent=2))
        return 0

    af, df = info["attForces"], info["defForces"]
    loc_lbl = info.get("location") or info.get("seaZone") or args.space
    att_ldrs = ", ".join(format_leader_badge(x["name"] if isinstance(x, dict) else x) for x in (af.get("leaders") or [])) or "none"
    def_ldrs = ", ".join(format_leader_badge(x["name"] if isinstance(x, dict) else x) for x in (df.get("leaders") or [])) or "none"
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
        if post_gate and post_gate.get("checked") and post_gate.get("allClear"):
            att_note = " (you hold an eligible post-roll card if you wish to play it)" if post_gate.get("attackerEligible") else ""
            print(f"  Post-Roll: [ALL CLEAR] 0 rival AI post-roll cards eligible{att_note} — apply casualties (`./his adjust`) & `./his retreat`!")
        else:
            print(f"  Post-Roll: [CHECK NEEDED] Eligible post-roll card(s) exist ('Professional Rowers'{jan_s}) — run `./his react --trigger naval_combat_post` before applying casualties & `./his retreat`.")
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
    post_gate: Optional[dict] = None
    if want_roll:
        force, _is_free, override_reason = resolve_override(args, ctx)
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
        emit_override_audit(ctx, "battle", override_reason, power=attacker)
        h_att = sum(1 for x in d_att if x >= 5)
        h_def = sum(1 for x in d_def if x >= 5)
        winner = info["attacker"] if h_att > h_def else info["primaryDefender"]
        involved_sides = sorted({p for p in (info.get("attPowers") or []) + (info.get("defPowers") or []) if p in MAJOR_POWERS})
        post_gate = _check_post_roll_gate(ctx, trigger="field_battle_post", attacker=info["attacker"], combat_sides=involved_sides)
        roll_res = {
            "attRolls": d_att,
            "attHits": h_att,
            "defRolls": d_def,
            "defHits": h_def,
            "winner": winner,
            "postRollGate": post_gate,
        }

    if ctx.as_json:
        print(json.dumps({**info, "validation": val, "roll": roll_res, "postRollGate": post_gate}, indent=2))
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
        if post_gate and post_gate.get("checked") and post_gate.get("allClear"):
            att_note = " (you hold Janissaries if you wish to play it)" if post_gate.get("attackerEligible") else ""
            print(f"  Post-Roll: [ALL CLEAR] 0 rival AI post-roll cards eligible{att_note}.")
        elif post_gate and post_gate.get("checked"):
            print("  Post-Roll: [CHECK NEEDED] Ottoman holds 'Janissaries' — run `./his react --trigger field_battle_post` before applying losses!")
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
    force, _is_free, _ov = resolve_override(args, ctx)
    enforce_power_ownership(
        ctx, attacker, what="battle", diplo=diplo, allow_allied_minor=True,
        force=force, explicit_actor=getattr(args, "actor", None),
    )
    sp_idx, sea_idx = get_space_lookup()
    _sp_canon, sea_canon = resolve_space_name(args.space, sp_idx, sea_idx)
    is_naval = bool(getattr(args, "naval", False)) or (sea_canon is not None)
    want_roll = bool(args.roll) and not bool(getattr(args, "dry_run", False))

    if is_naval:
        return _run_naval_battle(args, ctx, live_map, map_json, attacker, want_roll)
    return _run_field_battle(args, ctx, live_map, map_json, attacker, want_roll)


def cmd_assault(args: argparse.Namespace, ctx: CliContext) -> int:
    """Validate & compute (and optionally --roll / --react) a Rule 15.1 Siege Assault."""
    attacker = normalize_power(args.attacker) if args.attacker else resolve_actor(args, ctx)
    if attacker not in POWERS:
        print("ERROR: Specify --attacker <Power> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    force, is_free, override_reason = resolve_override(args, ctx)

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

    rt_cur = load_runtime_optional(ctx, ignore_errors=True)
    try:
        info = compute_assault(
            live_map,
            map_json,
            args.space,
            attacker,
            schmalkaldic_active=sl_active,
            att_mod=int(args.att_mod),
            def_mod=int(args.def_mod),
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    imp_cur = get_impulse_ledger(rt_cur, cp_power) if rt_cur else {}
    imp_ev = lookup_event_card_spec(imp_cur.get("card"))
    is_roxelana_free = bool(
        cp_power == "Ottoman"
        and imp_cur.get("power") == "Ottoman"
        and imp_cur.get("cardMode") == "event"
        and imp_ev.get("freeSuleimanAssault")
        and any("suleiman" in str(l).lower() for l in (info.get("attForces") or {}).get("leaders") or [])
    )
    base_assault_cp = 0 if is_roxelana_free else 1
    assault_cp = 0 if is_free else base_assault_cp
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
                print("Re-run with --override '<reason>' (or --force) only if permitted by a special event (e.g. Roxelana / Scots Raid).", file=sys.stderr)
            return rc

        if getattr(args, "react", False) and ctx.session_path and ctx.session:
            ann = getattr(args, "announce", "") or f"{attacker} declares Siege Assault on {info['space']} ({info['attDice']}d6 vs {info['defDice']}d6)."
            lbl = getattr(args, "label", "") or f"{attacker} assault {info['space']}"
            att_has_leader = bool((info.get("attForces") or {}).get("leaders"))
            wait_arg, wait_to = _resolve_wait_arg(args)
            rc_r, outcome_r = check_reactions(
                ctx,
                sender=cp_power,
                trigger="assault",
                dest=info["space"],
                to=list(getattr(args, "to", None) or []),
                leader=att_has_leader,
                include_halleys=bool(getattr(args, "include_halleys", False)),
                label=lbl,
                announce=ann,
                wait=wait_arg,
                wait_timeout=wait_to,
            )
            if rc_r != 0:
                return rc_r
            if outcome_r in ("waiting", "escalated", "interrupted"):
                if outcome_r == "interrupted":
                    print(f"[INTERRUPTED] Siege Assault on {info['space']} NOT rolled due to rival reaction above — pivot immediately.")
                else:
                    print(
                        f"[HOLD] Siege Assault on {info['space']} NOT yet rolled while reaction check resolves. "
                        "Once cleared, re-run without `--react`."
                    )
                return 0

    roll_res: Optional[dict] = None
    post_gate: Optional[dict] = None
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
        involved_sides = sorted({p for p in [info["attacker"]] + list(info.get("defPowers") or []) if p in MAJOR_POWERS})
        post_gate = _check_post_roll_gate(ctx, trigger="assault_post", attacker=info["attacker"], combat_sides=involved_sides)
        roll_res = {
            "attRolls": d_att,
            "attHits": h_att,
            "defRolls": d_def,
            "defHits": h_def,
            "fortFalls": falls,
            "postRollGate": post_gate,
        }
        assault_audit = filter_noop_free_audit(args, override_reason, cp_would_charge=base_assault_cp)
        emit_override_audit(ctx, "assault", assault_audit, power=cp_power)
        if assault_cp > 0:
            upd = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: record_impulse_cp(rt, cp_power, assault_cp))
            if upd:
                _imp, cp_warn = upd

        want_capture = bool(getattr(args, "capture", False)) or (
            not bool(getattr(args, "no_capture", False))
            and bool(post_gate and post_gate.get("checked") and post_gate.get("allClear"))
        )
        if falls and want_capture:
            if info["key"]:
                plan = plan_key_capture(live_map, state["maps"]["Power Cards"], map_json, info["space"], attacker, actor=attacker)
                if plan["actions"]:
                    post_batch(ctx, plan["actions"], actor=attacker)
                    captured = True
            else:
                decoded, _ = decode_spaces(live_map, map_json)
                hid = decoded[info["space"]].get("hexMarkerId")
                cmd = (POWERS.get(attacker) or {}).get("controlCommand")
                if hid and cmd:
                    http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": hid, "command": cmd, "actor": attacker, "viewer": ctx.viewer})
                    captured = True
    elif rt_cur is not None:
        imp = get_impulse_ledger(rt_cur, cp_power)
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
        print(json.dumps({**info, "roll": roll_res, "captured": captured, "postRollGate": post_gate, "validation": val}, indent=2))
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
        if post_gate and post_gate.get("checked") and post_gate.get("allClear"):
            att_note = " (you hold Siege Artillery if you wish to play it)" if post_gate.get("attackerEligible") else ""
            print(f"  Post-Roll: [ALL CLEAR] 0 rival AI 'Siege Artillery' cards eligible{att_note}.")
        elif post_gate and post_gate.get("checked"):
            print("  Post-Roll: [CHECK NEEDED] Eligible 'Siege Artillery' card exists — run `./his react --trigger assault_post` before finalizing capture/casualties!")
        if roll_res["fortFalls"]:
            print(
                f"  RESULT: {info['space']} FALLS to {attacker}!"
                + (" (Control/Key captured!)" if captured else f" Run `./his flip {info['space']} --controller {attacker}` & apply casualties.")
            )
        else:
            print("  RESULT: Assault repulsed — apply casualties (`./his adjust`) and check Rule 15.3 siege outnumbering.")
    print_validation_lines(val)
    return 0


def cmd_piracy(args: argparse.Namespace, ctx: CliContext) -> int:
    """Compute (and optionally `--roll` / `--react`) Rule 16.4 Ottoman Piracy & Anti-Piracy dice."""
    force, is_free, override_reason = resolve_override(args, ctx)
    enforce_power_ownership(
        ctx, "Ottoman", what="piracy", allowed_powers=("Ottoman",),
        force=force, explicit_actor=getattr(args, "actor", None),
    )
    target = normalize_power(args.target)
    if not target:
        print(f"ERROR: Unknown target power '{args.target}'.", file=sys.stderr)
        return 2
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pc_map = (state.get("maps") or {}).get("Power Cards") or {}
    pool_pieces = ((state.get("maps") or {}).get("Land/Naval Units") or {}).get("pieces") or []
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
    marker_placed = False
    corsairs_eliminated = 0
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

        if getattr(args, "react", False) and ctx.session_path and ctx.session:
            ann = getattr(args, "announce", "") or f"Ottoman initiates Piracy in {info['seaZone']} targeting {target} (2 CP)."
            lbl = getattr(args, "label", "") or f"Ottoman piracy {info['seaZone']} vs {target}"
            wait_arg, wait_to = _resolve_wait_arg(args)
            rc_r, outcome_r = check_reactions(
                ctx,
                sender="Ottoman",
                trigger="piracy",
                dest=info["seaZone"],
                to=list(getattr(args, "to", None) or []) + ([target] if target in MAJOR_POWERS else []),
                include_halleys=bool(getattr(args, "include_halleys", False)),
                label=lbl,
                announce=ann,
                wait=wait_arg,
                wait_timeout=wait_to,
            )
            if rc_r != 0:
                return rc_r
            if outcome_r in ("waiting", "escalated", "interrupted"):
                if outcome_r == "interrupted":
                    print(f"[INTERRUPTED] Piracy in {info['seaZone']} vs {target} NOT rolled due to rival reaction above — pivot immediately.")
                else:
                    print(
                        f"[HOLD] Piracy in {info['seaZone']} vs {target} NOT yet rolled while reaction check resolves. "
                        "Once cleared, re-run without `--react`."
                    )
                return 0

        anti_dice = int(info["antiPiracyDice"])
        d_anti: List[int] = []
        h_anti = 0
        if anti_dice > 0:
            def_actor = target if target in MAJOR_POWERS else "GM"
            d_anti = roll_vassal_dice(ctx.base_url, count=anti_dice, actor=def_actor, label=f"Anti-Piracy in {info['seaZone']} ({target})")["dice"]
            h_anti = sum(1 for x in d_anti if x >= 5)
        surviving_corsairs = max(0, int(info["corsairs"]) - h_anti)
        surviving_dice = piracy_roll_dice(
            surviving_corsairs,
            int(info.get("targetPortCount") or 0),
            int(info.get("piracyBonus") or 0),
        )
        d_pir: List[int] = []
        h_pir = 0
        if surviving_dice > 0:
            d_pir = roll_vassal_dice(ctx.base_url, count=surviving_dice, actor="Ottoman", label=f"Ottoman Piracy in {info['seaZone']} vs {target}")["dice"]
            h_pir = sum(1 for x in d_pir if x >= 5)

        if not bool(getattr(args, "no_apply", False)):
            apply_actions: List[dict] = []
            # Move an offboard Piracy marker from Power Cards to the target sea zone
            pir_piece = next(
                (p for p in (pc_map.get("pieces") or []) if norm_key(str(p.get("basicName") or "")) == "piracy"),
                None,
            )
            if pir_piece is not None:
                dest_sz = sea_zone_move_payload(info["seaZone"], map_json)
                apply_actions.append({"op": "move", "pieceId": pir_piece["id"], "actor": "Ottoman", **dest_sz})
                marker_placed = True
            # Auto-remove corsairs eliminated by anti-piracy hits (Rule 16.4 Step 3 -> next Turn Track)
            loss_n = min(h_anti, int(info["corsairs"]))
            if loss_n > 0:
                _, sea_pieces = decode_spaces(live_map, map_json)
                try:
                    adj_plan = plan_unit_adjustment(
                        None,
                        sea_pieces.get(info["seaZone"], []),
                        pool_pieces,
                        "Ottoman",
                        "corsair",
                        -loss_n,
                        dest_payload=sea_zone_move_payload(info["seaZone"], map_json),
                        actor="Ottoman",
                        eliminated_ships=True,
                    )
                    apply_actions.extend(adj_plan["actions"])
                    corsairs_eliminated = loss_n
                except ValueError:
                    pass
            if apply_actions:
                post_batch(ctx, apply_actions, actor="Ottoman")

        emit_override_audit(ctx, "piracy", override_reason, power="Ottoman")
        roll_res = {
            "antiRolls": d_anti,
            "antiHits": h_anti,
            "survivingPiracyDice": surviving_dice,
            "piracyRolls": d_pir,
            "piracyHits": h_pir,
            "markerPlaced": marker_placed,
            "corsairsEliminated": corsairs_eliminated,
        }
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
    print(
        f"  Ottoman Piracy: {info['corsairs']} corsair(s) | {info.get('targetPortCount', 0)} {target} port(s) "
        f"| leaders={ldrs} => {info['piracyDice']}d6 | Piracy VP={info['currentPiracyVP']}/10"
    )
    if roll_res:
        elim_s = f" [{corsairs_eliminated} corsair(s) sent to Turn Track]" if corsairs_eliminated else (f" (eliminate {roll_res['antiHits']} corsair(s))" if roll_res["antiHits"] else "")
        mk_s = " [Piracy marker placed]" if marker_placed else ""
        print(f"  Anti-Piracy Roll: {roll_res['antiRolls']} -> {roll_res['antiHits']} hit(s){elim_s}")
        print(f"  Piracy Roll ({roll_res['survivingPiracyDice']}d6): {roll_res['piracyRolls']} -> {roll_res['piracyHits']} hit(s)!{mk_s}")
        if roll_res["piracyHits"] > 0:
            print(f"  Target ({target}) must satisfy {roll_res['piracyHits']} piracy hit(s): +1 Piracy VP (max {info['vpCapRemaining']} left), give 1 random card, or eliminate 1 squadron in/bordering {info['seaZone']}.")
    print_validation_lines(val)
    return 0


def cmd_adjust(args: argparse.Namespace, ctx: CliContext) -> int:
    """Remove casualties (`--units -1merc,-3reg` or `--type ... --delta -N`) or add event units (`+N`)."""
    actor = resolve_actor(args, ctx)
    power = normalize_power(args.power) if args.power else (actor if actor in POWERS else (ctx.viewer if ctx.viewer in MAJOR_POWERS else None))
    if not power:
        print("ERROR: Specify --power <Power> (or run inside a power pane).", file=sys.stderr)
        return 2
    force, _is_free, override_reason = resolve_override(args, ctx)

    raw_units = getattr(args, "units", None)
    deltas_by_kind: Dict[str, int] = {}
    if raw_units:
        try:
            deltas_by_kind = parse_signed_unit_spec(raw_units)
        except ValueError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 2
        if not deltas_by_kind:
            print("ERROR: Provide non-zero --units (e.g. --units -1merc,-3reg or +2merc).", file=sys.stderr)
            return 2
    else:
        if not args.type:
            print("ERROR: Provide --units (e.g. '-1merc,-3reg') or --type <kind> --delta <N>.", file=sys.stderr)
            return 2
        delta = int(args.delta) if getattr(args, "delta", None) is not None else int(getattr(args, "count", 0) or 0)
        if delta == 0:
            print("ERROR: Provide non-zero --delta (e.g. -1 for casualty, or +2 for event units).", file=sys.stderr)
            return 2
        deltas_by_kind = {args.type: delta}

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
    rt = load_runtime_optional(ctx)
    imp_adj = get_impulse_ledger(rt, ctx.caller_role or power) if rt else {}
    is_casualty_or_event_adj = all(v < 0 for v in deltas_by_kind.values()) or (imp_adj.get("cardMode") in ("event", "mandatory"))
    enforce_power_ownership(
        ctx, power, what="adjust", diplo=diplo, allow_allied_minor=True,
        force=(force or is_casualty_or_event_adj), explicit_actor=getattr(args, "actor", None),
    )
    pool_pieces = ((state.get("maps") or {}).get("Land/Naval Units") or {}).get("pieces") or []
    decoded, sea_pieces = decode_spaces(live_map, map_json)

    commands_by_id: Dict[str, List[str]] = {}
    if sp_name:
        dest_payload: Dict[str, Any] = {"map": "Map", "region": decoded[sp_name]["vassalRegion"]}
        commands_by_id = fetch_commands_by_id(ctx.base_url, "Map", ctx.viewer, locations=decoded[sp_name]["vassalRegion"])
    else:
        dest_payload = sea_zone_move_payload(sea_name, map_json)

    to_pool = bool(getattr(args, "to_pool", False))
    plans: List[dict] = []
    all_actions: List[dict] = []
    used_pool_ids: set = set()
    used_removed_ids: set = set()
    all_violations: List[str] = []
    all_warnings: List[str] = []
    all_notes: List[str] = []

    for raw_kind, delta_v in deltas_by_kind.items():
        # Default naval removals to next Turn Track (`eliminated_ships=True`) per Rule 16.2/16.4 unless `--to-pool`
        is_naval_removal = delta_v < 0 and (raw_kind in NAVAL_UNIT_KINDS or norm_key(raw_kind) in ("sq", "sqdn", "squadron", "ship", "cor", "corsair"))
        eff_elim = bool(getattr(args, "eliminated", False)) or (is_naval_removal and not to_pool)
        avail_pool = [p for p in pool_pieces if p.get("id") not in used_pool_ids]
        sp_obj_adj = None
        if sp_name:
            sp_obj_adj = dict(decoded[sp_name])
            sp_obj_adj["landUnits"] = [u for u in sp_obj_adj["landUnits"] if u["id"] not in used_removed_ids]
            sp_obj_adj["navalUnits"] = [u for u in sp_obj_adj["navalUnits"] if u["id"] not in used_removed_ids]
        sea_adj = [p for p in sea_pieces.get(sea_name, []) if p.get("id") not in used_removed_ids] if sea_name else None

        sub_plan = plan_unit_adjustment(
            sp_obj_adj,
            sea_adj,
            avail_pool,
            power,
            raw_kind,
            delta_v,
            dest_payload=dest_payload,
            actor=actor,
            eliminated_ships=eff_elim,
            commands_by_id=commands_by_id,
            decoded_map=decoded if sp_name else None,
            excluded_map_ids=(used_pool_ids | used_removed_ids),
        )
        for act in sub_plan["actions"]:
            if act.get("op") == "move" and act.get("map") == "Map" and act.get("pieceId"):
                used_pool_ids.add(act["pieceId"])
            elif act.get("pieceId") and (act.get("map") == "Land/Naval Units" or act.get("op") == "command"):
                used_removed_ids.add(act["pieceId"])
        for tid in sub_plan.get("touchedMapIds") or ():
            used_pool_ids.add(tid)
        plans.append({**sub_plan, "delta": delta_v})
        all_actions.extend(sub_plan["actions"])

        sub_val = validate_build_posthoc(
            decoded[sp_name] if sp_name else None,
            power,
            sub_plan["kind"],
            delta_v,
            diplo=diplo,
            runtime=rt,
            sl_active=sl_active,
            global_props=gp,
            event_adjust=bool(imp_adj.get("cardMode") in ("event", "mandatory")),
        )
        all_violations.extend(sub_val.get("violations") or [])
        all_warnings.extend(sub_val.get("warnings") or [])
        all_notes.extend(sub_val.get("notes") or [])

    val = make_validation(
        list(dict.fromkeys(all_violations)),
        list(dict.fromkeys(all_warnings)),
        list(dict.fromkeys(all_notes)),
    )
    primary_plan = plans[0] if len(plans) == 1 else {
        "kind": ",".join(p["kind"] for p in plans),
        "plans": plans,
        "removed": [x for p in plans for x in p["removed"]],
        "added": [x for p in plans for x in p["added"]],
        "flipped": [x for p in plans for x in (p.get("flipped") or [])],
        "actions": all_actions,
    }

    if args.dry_run:
        if ctx.as_json:
            print(json.dumps({**primary_plan, "validation": val}, indent=2))
            return 0
        loc_lbl = sp_name or sea_name
        for sp_p in plans:
            flp_s = f" | flip={sp_p['flipped']}" if sp_p.get("flipped") else ""
            print(f"[DRY-RUN] Adjust {power} {sp_p['kind']} at {loc_lbl} (delta={sp_p['delta']:+d}): remove={sp_p['removed'] or '(none)'} | add={sp_p['added'] or '(none)'}{flp_s}")
        print(f"  Batch:  {len(all_actions)} step(s)")
        print_validation_lines(val)
        return 0

    resp = post_batch(ctx, all_actions, actor=actor)
    emit_override_audit(ctx, "adjust", override_reason, power=power)
    if ctx.as_json:
        print(json.dumps({"plan": primary_plan, "response": resp, "validation": val}, indent=2))
        return 0
    loc_lbl = sp_name or sea_name
    parts_s = ", ".join(
        f"{p['delta']:+d} {p['kind']}" + (f" ({p['currentTotal']} -> {p['targetTotal']})" if "currentTotal" in p else "")
        for p in plans
    )
    flp_cnt = len(primary_plan.get("flipped") or [])
    flp_tail = f", flipped={flp_cnt}" if flp_cnt else ""
    print(
        f"Adjusted {power} at {loc_lbl}: {parts_s} "
        f"(removed={len(primary_plan['removed'])}, added={len(primary_plan['added'])}{flp_tail}, logSeq=#{resp.get('logSeq', '?')})"
    )
    print_validation_lines(val)
    return 0


# ==================== Rule 21.7 Foreign War Cards ====================

def _format_foreign_war_summary(fw: dict) -> str:
    """Compact 1-line summary of an active Foreign War card."""
    f_bits = ", ".join(f"{v} {k}" for k, v in sorted((fw.get("friendlyCounts") or {}).items())) or "0 units"
    ldrs = ", ".join(format_leader_badge(l["name"]) for l in (fw.get("leaders") or []))
    ldr_s = f" + {ldrs}" if ldrs else ""
    req = int(fw["requiredFriendly"])
    ft = int(fw["friendlyTotal"])
    et = int(fw["enemyTotal"])
    reb_s = f" [MANDATORY REBUILD: -{fw['deficit']}]" if fw.get("mandatoryRebuild") else ""
    loc_s = f"{fw['map']}@{tuple(fw['coords'])}" if fw.get("map") == "Map" else f"{fw.get('map')}/{fw.get('zone') or '?'}"
    return (
        f"{fw['title']} [{fw['targetPower']} @ {loc_s}]: "
        f"{ft}/{req} ({f_bits}{ldr_s}; {fw['friendlyDice']}d6) vs "
        f"{et} {fw['enemyLabel']} ({fw['enemyDice']}d6){reb_s}"
    )


def _execute_foreign_war_build(
    ctx: CliContext,
    *,
    war_query: Optional[str],
    units: Optional[str],
    actor_arg: Optional[str],
    force: bool,
    is_free: bool,
    override_reason: Optional[str],
    dry_run: bool,
    args_for_audit: argparse.Namespace,
) -> int:
    """Shared Rule 21.7 Foreign War build handler used by `foreign-war build` and `build <war>`."""
    if not units:
        print("ERROR: Specify --units e.g. `--units 2reg` or `--units 1cav`.", file=sys.stderr)
        return 2
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units,Power Cards"})
    live_map = state["maps"]["Map"]
    pc_map = state["maps"].get("Power Cards") or {}
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []

    hint_power = ctx.caller_role if ctx.caller_role in MAJOR_POWERS else None
    fw = find_active_foreign_war(live_map, pc_map, war_query, power=hint_power)
    if not fw:
        print(f"ERROR: No active Foreign War matching '{war_query or '(auto)'}' found.", file=sys.stderr)
        return 2
    power = fw["targetPower"]
    enforce_power_ownership(
        ctx, power, what="foreign-war build", force=force, explicit_actor=actor_arg,
    )
    actor = (normalize_role(actor_arg) or normalize_power(actor_arg) or actor_arg) if actor_arg else (ctx.caller_role or power)
    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    try:
        plan = plan_foreign_war_build(
            live_map,
            pc_map,
            pool_pieces,
            map_json,
            fw["key"],
            units,
            actor=actor,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    event_free_used, fb_card, fb_rem, allow_cross_ev = _match_impulse_free_build(rt_pre, power, ctx, plan["items"])
    base_cp = 0 if event_free_used > 0 else int(plan["cpCost"])
    charge_cp = 0 if is_free else base_cp

    if dry_run:
        if ctx.as_json:
            print(json.dumps({**plan, "cpCost": charge_cp, "eventFreeUsed": event_free_used}, indent=2))
        else:
            it_s = ", ".join(f"{x['count']} {x['kind']} ({x['cpCost']} CP)" for x in plan["items"])
            ev_s = f" [{fb_card} free event build]" if event_free_used > 0 else ""
            print(
                f"[DRY-RUN] Build {power} onto '{plan['title']}': {it_s} "
                f"-> {plan['newFriendlyTotal']}/{plan['requiredFriendly']} | total={charge_cp} CP{ev_s} ({len(plan['actions'])} ops)"
            )
            print_validation_lines(plan["validation"])
        return 0

    pre_blockers: List[str] = []
    ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="foreign-war build", force=force)
    if ph_blk:
        pre_blockers.append(ph_blk)
    if not force and not is_gm_caller(ctx) and plan["validation"]["violations"]:
        pre_blockers.extend(plan["validation"]["violations"])
    cp_blk = check_cp_precondition(ctx, rt_pre, power, charge_cp, free=is_free, force=force)
    if cp_blk:
        pre_blockers.append(cp_blk)
    if pre_blockers:
        return print_blockers_and_fail(pre_blockers, plan["validation"].get("warnings"))

    post_batch(ctx, plan["actions"], actor=actor)
    build_audit = filter_noop_free_audit(args_for_audit, override_reason, cp_would_charge=base_cp)
    emit_override_audit(ctx, "foreign-war build", build_audit, power=power)

    val = dict(plan["validation"])
    cp_summary = _record_build_cp_or_free(
        ctx,
        power,
        event_free_used=event_free_used,
        charge_cp=charge_cp,
        val=val,
        allow_cross_power_event=allow_cross_ev,
    )

    if ctx.as_json:
        print(json.dumps({**plan, "cpCost": charge_cp, "eventFreeUsed": event_free_used, "validation": val}, indent=2))
        return 0
    it_s = ", ".join(f"{x['count']} {x['kind']}" for x in plan["items"])
    cp_lbl = f"0 CP — {fb_card} event, {max(0, fb_rem - event_free_used)} free left" if event_free_used > 0 else f"{charge_cp} CP"
    print(f"Built {power} onto '{plan['title']}': {it_s} -> {plan['newFriendlyTotal']}/{plan['requiredFriendly']} ({cp_lbl}){cp_summary}")
    print_validation_lines(val)
    return 0


def cmd_foreign_war(args: argparse.Namespace, ctx: CliContext) -> int:
    """Rule 21.7 Foreign War management: status, start, divert, build, fight, losses, resolve."""
    raw_action = str(getattr(args, "fw_action", None) or "status").strip().lower()
    war_arg = getattr(args, "war", None)
    valid_actions = ("status", "start", "divert", "build", "fight", "losses", "resolve")
    if raw_action not in valid_actions:
        if resolve_foreign_war_spec(raw_action) and not war_arg:
            war_arg = raw_action
            raw_action = "status"
        else:
            print(f"ERROR: Unknown foreign-war action '{raw_action}'. Choose: {', '.join(valid_actions)}.", file=sys.stderr)
            return 2

    force, is_free, override_reason = resolve_override(args, ctx)
    explicit_actor = getattr(args, "actor", None)
    hint_power = ctx.caller_role if ctx.caller_role in MAJOR_POWERS else None

    if raw_action == "build":
        return _execute_foreign_war_build(
            ctx,
            war_query=war_arg,
            units=getattr(args, "units", None),
            actor_arg=explicit_actor,
            force=force,
            is_free=is_free,
            override_reason=override_reason,
            dry_run=bool(args.dry_run),
            args_for_audit=args,
        )

    map_json = load_map_json()

    if raw_action == "status":
        state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
        live_map = state["maps"]["Map"]
        pc_map = state["maps"].get("Power Cards") or {}
        fws = extract_foreign_wars(live_map, pc_map)
        if war_arg:
            spec = resolve_foreign_war_spec(war_arg)
            if not spec:
                print(f"ERROR: Unknown Foreign War '{war_arg}'. Valid: persia, egypt, ireland.", file=sys.stderr)
                return 2
            fws = [fw for fw in fws if fw["key"] == spec["key"]]
        if ctx.as_json:
            print(json.dumps({"foreignWars": fws}, indent=2))
            return 0
        if not fws:
            print("No active Foreign Wars on Map or Power Cards.")
            return 0
        print(f"=== Active Foreign Wars ({len(fws)}) ===")
        for fw in fws:
            print(f"  - {_format_foreign_war_summary(fw)}")
            mc_s = "present" if fw.get("minusCardId") else "MISSING"
            ww_s = "on card" if fw.get("warWinnerMarkerId") else "MISSING (run `foreign-war start`)"
            print(f"    Markers: -1 Card={mc_s} | War Winner 1VP reminder={ww_s}")
            if fw["map"] != "Map":
                print(f"    Repair:  Card is on {fw['map']}/{fw['zone']}; run `./his foreign-war start {fw['key']}` to stage cleanly on Map.")
            elif fw["enemyTotal"] <= 0:
                print(f"    Next:    Enemy eliminated! Run `./his foreign-war resolve {fw['key']}` to return forces & award +1 VP.")
            elif fw["friendlyTotal"] == 0:
                print(f"    Next:    Divert {fw['requiredFriendly']} {fw['targetPower']} land units via `./his foreign-war divert {fw['key']} --from Space:units [--leader Name]`.")
            elif fw["mandatoryRebuild"]:
                print(f"    Next:    Rebuild {fw['deficit']} unit(s) via `./his foreign-war build {fw['key']} --units ...` before map land builds, or fight via `./his foreign-war fight {fw['key']} --roll`.")
            else:
                print(f"    Next:    Fight Foreign War (1 CP) via `./his foreign-war fight {fw['key']} --roll`.")
        return 0

    if raw_action == "start":
        if not war_arg:
            print("ERROR: Specify Foreign War (`persia`, `egypt`, or `ireland`).", file=sys.stderr)
            return 2
        actor = resolve_actor(args, ctx)
        state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units,Power Cards"})
        live_map = state["maps"]["Map"]
        pc_map = state["maps"].get("Power Cards") or {}
        pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
        decks: List[dict] = []
        if not getattr(args, "card_id", None) and not find_active_foreign_war(live_map, pc_map, war_arg):
            try:
                disc_resp = http_get_json(ctx.base_url, "/api/map", {"name": "Map", "viewer": ctx.viewer, "deck": "Discard Pile"})
                decks = [{"name": "Discard Pile", "pieces": disc_resp.get("pieces") or []}]
            except Exception:
                decks = []
        try:
            plan = plan_foreign_war_start(
                live_map,
                pc_map,
                pool_pieces,
                map_json,
                war_arg,
                decks=decks,
                card_piece_id=getattr(args, "card_id", None),
                enemy_count=getattr(args, "enemy", None),
                boost_from=getattr(args, "boost_from", None),
                boost_power=getattr(args, "boost_power", None) or (ctx.caller_role if ctx.caller_role in ("France", "Hapsburgs") else None),
                actor=actor,
            )
        except ValueError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 2
        if args.dry_run:
            if ctx.as_json:
                print(json.dumps({"dryRun": True, **plan}, indent=2))
            else:
                print(f"[DRY-RUN] Stage Foreign War '{plan['title']}' ({len(plan['actions'])} op(s)):")
                for n in plan["notes"]:
                    print(f"  - {n}")
            return 0
        if plan["actions"]:
            post_batch(ctx, plan["actions"], actor=actor)
        emit_override_audit(ctx, "foreign-war start", override_reason, power=actor)
        if ctx.as_json:
            print(json.dumps(plan, indent=2))
            return 0
        print(f"Staged Foreign War '{plan['title']}' on Map ({plan['mapCoords'][0]},{plan['mapCoords'][1]}):")
        for n in plan["notes"]:
            print(f"  - {n}")
        print(
            f"  Next ({plan['targetPower']}): divert {plan['requiredFriendly']} land units (non-besieged) + optional army leader via "
            f"`./his foreign-war divert {plan['war']} --from <Space>:<units> [--leader <Name>]`."
        )
        return 0

    if raw_action == "divert":
        state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units,Power Cards"})
        live_map = state["maps"]["Map"]
        pc_map = state["maps"].get("Power Cards") or {}
        pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
        fw = find_active_foreign_war(live_map, pc_map, war_arg, power=hint_power)
        if not fw:
            print(f"ERROR: No active Foreign War matching '{war_arg or '(auto)'}' found (run `foreign-war start` first).", file=sys.stderr)
            return 2
        target_p = fw["targetPower"]
        enforce_power_ownership(ctx, target_p, what="foreign-war divert", force=force, explicit_actor=explicit_actor)
        actor = resolve_actor(args, ctx) if explicit_actor else (ctx.caller_role or target_p)

        raw_froms = list(getattr(args, "from_specs", None) or [])
        sources: List[Tuple[str, str]] = []
        for entry in raw_froms:
            for part in str(entry).split(";"):
                part = part.strip()
                if not part:
                    continue
                if ":" not in part:
                    print(f"ERROR: Invalid --from '{part}' (expected `Space:units`, e.g. `--from Istanbul:3reg,1cav`).", file=sys.stderr)
                    return 2
                sp_s, u_s = part.split(":", 1)
                sources.append((sp_s.strip(), u_s.strip()))

        from_pool_spec = getattr(args, "from_pool", None)
        leader_name = getattr(args, "leader", None)
        if not sources and not from_pool_spec and not leader_name:
            print("ERROR: Provide --from Space:units (repeatable), --leader Name, or --from-pool units.", file=sys.stderr)
            return 2
        if from_pool_spec and not is_gm_caller(ctx) and not force:
            print("ERROR: `--from-pool` is reserved for GM board repairs (use `--from Space:units` or `--force`).", file=sys.stderr)
            return 2

        try:
            plan = plan_foreign_war_divert(
                live_map,
                pc_map,
                pool_pieces,
                map_json,
                fw["key"],
                sources,
                leader_name=leader_name,
                from_pool_spec=from_pool_spec,
                actor=actor,
            )
        except ValueError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 2

        if args.dry_run:
            if ctx.as_json:
                print(json.dumps({"dryRun": True, **plan}, indent=2))
            else:
                print(f"[DRY-RUN] Divert to '{plan['title']}' -> {plan['newFriendlyTotal']}/{plan['requiredFriendly']} ({len(plan['actions'])} op(s)):")
                print_validation_lines(plan["validation"])
            return 0

        if not force and not is_gm_caller(ctx) and plan["validation"]["violations"]:
            return print_blockers_and_fail(plan["validation"]["violations"], plan["validation"].get("warnings"))

        if plan["actions"]:
            post_batch(ctx, plan["actions"], actor=actor)
        emit_override_audit(ctx, "foreign-war divert", override_reason, power=target_p)
        if ctx.as_json:
            print(json.dumps(plan, indent=2))
            return 0
        ldr_s = f" + {plan['leader']}" if plan.get("leader") else ""
        print(
            f"Diverted {target_p} forces onto '{plan['title']}': "
            f"+{plan['movedTotal']} unit(s){ldr_s} -> {plan['newFriendlyTotal']}/{plan['requiredFriendly']}"
        )
        print_validation_lines(plan["validation"])
        return 0

    if raw_action == "losses":
        state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units,Power Cards"})
        live_map = state["maps"]["Map"]
        pc_map = state["maps"].get("Power Cards") or {}
        pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
        fw = find_active_foreign_war(live_map, pc_map, war_arg, power=hint_power)
        if not fw:
            print(f"ERROR: No active Foreign War matching '{war_arg or '(auto)'}' found.", file=sys.stderr)
            return 2
        target_p = fw["targetPower"]
        enforce_power_ownership(ctx, target_p, what="foreign-war losses", force=force, explicit_actor=explicit_actor)
        actor = resolve_actor(args, ctx) if explicit_actor else (ctx.caller_role or target_p)
        fr_spec = getattr(args, "units", None) or getattr(args, "losses", None)
        en_delta = int(getattr(args, "enemy", 0) or 0)
        if not fr_spec and en_delta == 0:
            print("ERROR: Specify --units <spec> (e.g. `-1cav` or `1reg`) and/or --enemy -N.", file=sys.stderr)
            return 2
        try:
            plan = plan_foreign_war_losses(
                live_map,
                pc_map,
                pool_pieces,
                map_json,
                fw["key"],
                friendly_spec=fr_spec,
                enemy_delta=en_delta,
                actor=actor,
            )
        except ValueError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 2
        if args.dry_run:
            if ctx.as_json:
                print(json.dumps({"dryRun": True, **plan}, indent=2))
            else:
                print(f"[DRY-RUN] Foreign War losses on '{plan['title']}': friendly -> {plan['friendlyRemaining']}, enemy -> {plan['enemyRemaining']}")
            return 0
        if plan["actions"]:
            post_batch(ctx, plan["actions"], actor=actor)
        emit_override_audit(ctx, "foreign-war losses", override_reason, power=target_p)
        if ctx.as_json:
            print(json.dumps(plan, indent=2))
            return 0
        print(f"Applied Foreign War losses on '{plan['title']}': friendly={plan['friendlyRemaining']}, {fw['enemyLabel']}={plan['enemyRemaining']}")
        if plan["enemyRemaining"] == 0:
            print(f"  All {fw['enemyLabel']} eliminated! Run `./his foreign-war resolve {fw['key']}` to return survivors & claim +1 VP.")
        return 0

    if raw_action == "resolve":
        state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
        live_map = state["maps"]["Map"]
        pc_map = state["maps"].get("Power Cards") or {}
        fw = find_active_foreign_war(live_map, pc_map, war_arg, power=hint_power)
        if not fw:
            print(f"ERROR: No active Foreign War matching '{war_arg or '(auto)'}' found.", file=sys.stderr)
            return 2
        target_p = fw["targetPower"]
        enforce_power_ownership(ctx, target_p, what="foreign-war resolve", force=force, explicit_actor=explicit_actor)
        actor = resolve_actor(args, ctx) if explicit_actor else (ctx.caller_role or target_p)
        if fw["enemyTotal"] > 0 and not force and not is_gm_caller(ctx):
            return print_blockers_and_fail([
                f"Rule 21.7: {fw['enemyTotal']} {fw['enemyLabel']} unit(s) remain on '{fw['title']}' — fight via `./his foreign-war fight {fw['key']} --roll` until 0 remain."
            ])
        try:
            plan = plan_foreign_war_victory(
                live_map,
                pc_map,
                map_json,
                fw["key"],
                return_to=getattr(args, "return_to", None),
                actor=actor,
            )
        except ValueError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 2
        if args.dry_run:
            if ctx.as_json:
                print(json.dumps({"dryRun": True, **plan}, indent=2))
            else:
                print(f"[DRY-RUN] Resolve Foreign War '{plan['title']}' (return -> {plan['returnTo']}, {len(plan['actions'])} op(s)):")
                for n in plan["notes"]:
                    print(f"  - {n}")
            return 0
        if plan["actions"]:
            post_batch(ctx, plan["actions"], actor=actor)
        emit_override_audit(ctx, "foreign-war resolve", override_reason, power=target_p)
        if ctx.as_json:
            print(json.dumps(plan, indent=2))
            return 0
        print(f"=== FOREIGN WAR WON: {plan['title']} ({target_p}) ===")
        for n in plan["notes"]:
            print(f"  - {n}")
        return 0

    # raw_action == "fight"
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units,Power Cards"})
    live_map = state["maps"]["Map"]
    pc_map = state["maps"].get("Power Cards") or {}
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []
    fw = find_active_foreign_war(live_map, pc_map, war_arg, power=hint_power)
    if not fw:
        print(f"ERROR: No active Foreign War matching '{war_arg or '(auto)'}' found.", file=sys.stderr)
        return 2
    target_p = fw["targetPower"]
    enforce_power_ownership(ctx, target_p, what="foreign-war fight", force=force, explicit_actor=explicit_actor)
    actor = resolve_actor(args, ctx) if explicit_actor else (ctx.caller_role or target_p)

    att_mod = int(getattr(args, "att_mod", 0) or 0)
    def_mod = int(getattr(args, "def_mod", 0) or 0)
    f_dice_cnt = max(0, int(fw["friendlyDice"]) + att_mod)
    e_dice_cnt = max(0, int(fw["enemyDice"]) + def_mod)

    want_roll = bool(getattr(args, "roll", False))
    if not want_roll:
        if ctx.as_json:
            print(json.dumps({"foreignWar": fw, "friendlyDice": f_dice_cnt, "enemyDice": e_dice_cnt, "cpCost": 1}, indent=2))
            return 0
        print(f"=== Rule 21.7 Fight Foreign War: {fw['title']} (1 CP) ===")
        print(f"  {_format_foreign_war_summary(fw)}")
        print(f"  Dice: {target_p} {f_dice_cnt}d6 vs {fw['enemyLabel']} {e_dice_cnt}d6 (hits on 5-6; no formation cap, no +1 defender die, no retreat)")
        print(f"  Run `./his foreign-war fight {fw['key']} --roll` to spend 1 CP and roll.")
        return 0

    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    charge_cp = 0 if is_free else 1
    pre_blockers: List[str] = []
    if fw["enemyTotal"] <= 0:
        pre_blockers.append(f"All {fw['enemyLabel']} already eliminated — run `./his foreign-war resolve {fw['key']}`.")
    if fw["friendlyTotal"] <= 0:
        pre_blockers.append(f"Rule 21.7: No {target_p} land units on '{fw['title']}' — divert or build units onto the card first.")
    ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="fight foreign war", force=force)
    if ph_blk:
        pre_blockers.append(ph_blk)
    mod_blk = _check_combat_mod_allowed(ctx, rt_pre, att_mod, def_mod, force=force)
    if mod_blk:
        pre_blockers.append(mod_blk)
    cp_blk = check_cp_precondition(ctx, rt_pre, target_p, charge_cp, free=is_free, force=force)
    if cp_blk:
        pre_blockers.append(cp_blk)
    if pre_blockers:
        return print_blockers_and_fail(pre_blockers)

    f_rolls = roll_vassal_dice(
        ctx.base_url, count=f_dice_cnt, actor=target_p, label=f"{fw['title']} ({target_p})"
    )["dice"] if f_dice_cnt > 0 else []
    e_rolls = roll_vassal_dice(
        ctx.base_url, count=e_dice_cnt, actor="GM", label=f"{fw['title']} ({fw['enemyLabel']})"
    )["dice"] if e_dice_cnt > 0 else []
    f_hits = sum(1 for x in f_rolls if x >= 5)
    e_hits = sum(1 for x in e_rolls if x >= 5)

    en_loss = min(f_hits, int(fw["enemyTotal"]))
    fr_loss = min(e_hits, int(fw["friendlyTotal"]))
    enemy_left = int(fw["enemyTotal"]) - en_loss
    friendly_left = int(fw["friendlyTotal"]) - fr_loss

    cp_summary = ""
    cp_warn: Optional[str] = None
    if charge_cp > 0:
        upd = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: record_impulse_cp(rt, target_p, charge_cp))
        if upd:
            imp, cp_warn = upd
            cp_summary = format_cp_summary(imp)
    emit_override_audit(ctx, "foreign-war fight", override_reason, power=target_p)

    # Determine whether friendly losses can be auto-applied unambiguously
    explicit_losses = getattr(args, "losses", None)
    friendly_spec_to_apply: Optional[str] = None
    friendly_needs_choice = False
    if fr_loss == 0:
        friendly_spec_to_apply = None
    elif explicit_losses:
        friendly_spec_to_apply = explicit_losses
    elif fr_loss >= int(fw["friendlyTotal"]):
        friendly_spec_to_apply = ",".join(f"-{v}{k}" for k, v in (fw.get("friendlyCounts") or {}).items() if v > 0)
    elif len([k for k, v in (fw.get("friendlyCounts") or {}).items() if v > 0]) == 1:
        sole_k = next(k for k, v in fw["friendlyCounts"].items() if v > 0)
        friendly_spec_to_apply = f"-{fr_loss}{sole_k}"
    else:
        friendly_needs_choice = True

    applied_losses = False
    victory_plan: Optional[dict] = None
    if not bool(getattr(args, "no_apply", False)):
        if en_loss > 0 or friendly_spec_to_apply:
            loss_plan = plan_foreign_war_losses(
                live_map,
                pc_map,
                pool_pieces,
                map_json,
                fw["key"],
                friendly_spec=friendly_spec_to_apply,
                enemy_delta=-en_loss if en_loss > 0 else 0,
                actor=actor,
            )
            if loss_plan["actions"]:
                post_batch(ctx, loss_plan["actions"], actor=actor)
                applied_losses = True
        if enemy_left == 0 and not friendly_needs_choice:
            st_after = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
            victory_plan = plan_foreign_war_victory(
                st_after["maps"]["Map"],
                st_after["maps"].get("Power Cards") or {},
                map_json,
                fw["key"],
                return_to=getattr(args, "return_to", None),
                actor=actor,
            )
            if victory_plan["actions"]:
                post_batch(ctx, victory_plan["actions"], actor=actor)

    result_obj = {
        "war": fw["key"],
        "title": fw["title"],
        "targetPower": target_p,
        "cpCost": charge_cp,
        "friendlyRolls": f_rolls,
        "friendlyHits": f_hits,
        "enemyRolls": e_rolls,
        "enemyHits": e_hits,
        "enemyLosses": en_loss,
        "friendlyLosses": fr_loss,
        "enemyRemaining": enemy_left,
        "friendlyRemaining": friendly_left,
        "appliedLosses": applied_losses,
        "friendlyNeedsChoice": friendly_needs_choice,
        "victoryResolved": victory_plan is not None,
        "victory": victory_plan,
        "cpWarning": cp_warn,
    }
    if ctx.as_json:
        print(json.dumps(result_obj, indent=2))
        return 0

    print(f"=== Fight Foreign War: {fw['title']} ({charge_cp} CP){cp_summary} ===")
    print(f"  {target_p:<11} ({f_dice_cnt}d6): {f_rolls} -> {f_hits} hit(s) => {en_loss} {fw['enemyLabel']} loss(es) ({enemy_left} left)")
    print(f"  {fw['enemyLabel']:<11} ({e_dice_cnt}d6): {e_rolls} -> {e_hits} hit(s) => {fr_loss} {target_p} loss(es) ({friendly_left} left)")
    if victory_plan is not None:
        print(f"  [FOREIGN WAR WON!] {fw['title']} ended:")
        for n in victory_plan["notes"]:
            print(f"    - {n}")
    elif friendly_needs_choice:
        print(
            f"  [ACTION REQUIRED] Mixed {target_p} unit types ({fw['friendlyCounts']}) — take {fr_loss} loss(es) via "
            f"`./his foreign-war losses {fw['key']} --units -...`"
            + (f", then run `./his foreign-war resolve {fw['key']}`!" if enemy_left == 0 else ".")
        )
    elif enemy_left == 0:
        print(f"  All {fw['enemyLabel']} eliminated! Run `./his foreign-war resolve {fw['key']}` to return survivors & award +1 VP.")
    elif friendly_left < int(fw["requiredFriendly"]):
        def_n = int(fw["requiredFriendly"]) - friendly_left
        print(
            f"  [MANDATORY REBUILD] {target_p} now at {friendly_left}/{fw['requiredFriendly']} (-{def_n}) on '{fw['title']}' — "
            f"new land builds must go to `./his foreign-war build {fw['key']} --units ...` until {fw['requiredFriendly']} is restored."
        )
    if cp_warn:
        print(f"  [VALIDATION VIOLATION] {cp_warn}")
    return 0


def register_military_subcommands(add_sub: SubparserAdder) -> None:
    """Register military movement, transport, recruitment, naval/land combat, assault, piracy, and unit-adjust subcommands."""
    p_mc = add_sub("march", help="Land march (1-step or multi-step route) with auto-split, optional --flip (+1 CP/space), and --react.")
    p_mc.add_argument("spaces", nargs="+", help="Origin followed by 1+ consecutive destination spaces (e.g. Vienna Buda or Brussels Liege Metz).")
    p_mc.add_argument("--units", default=None, help="Unit spec e.g. '4reg,2merc,1cav'.")
    p_mc.add_argument("--leaders", default=None, help="Comma-separated leader name(s) e.g. 'Suleiman,Ibrahim'.")
    p_mc.add_argument("--all", action="store_true", help="Move all own land units and army leaders in origin.")
    p_mc.add_argument("--flip", action="store_true", help="Also spend +1 CP per unfortified enemy space entered (with LOC) to flip control (Rule 12.2).")
    p_mc.add_argument("--power", default=None, help="Moving power (auto-detected).")
    p_mc.add_argument("--actor", default=None, help="Actor attribution / override.")
    _add_react_flags(p_mc)
    p_mc.add_argument("--free", action="store_true", help="Do not charge CP in impulse ledger (e.g. Event move).")
    p_mc.add_argument("--force", action="store_true", help="Override command-cap / solo-leader / war / turn-order guardrails.")
    _add_override_flag(p_mc)
    p_mc.add_argument("--dry-run", action="store_true", help="Preview plan without mutating VASSAL.")
    p_mc.set_defaults(func=cmd_march)

    p_tr = add_sub("transport", help="Rule 16.3 Naval Transport (port -> friendly sea chain -> port) with auto-split, --flip, and --react.")
    p_tr.add_argument("origin", help="Origin port space.")
    p_tr.add_argument("dest", help="Destination port space.")
    p_tr.add_argument("--units", default=None, help="Unit spec (max 5 land units, e.g. '4reg,1cav').")
    p_tr.add_argument("--leaders", default=None, help="Comma-separated army leader name(s).")
    p_tr.add_argument("--all", action="store_true", help="Transport all own land units (up to 5) and army leaders in origin.")
    p_tr.add_argument("--flip", action="store_true", help="Also spend +1 CP to flip unfortified enemy destination port (with LOC, Rule 12.2).")
    p_tr.add_argument("--power", default=None, help="Transporting power (auto-detected).")
    p_tr.add_argument("--actor", default=None, help="Actor attribution / override.")
    _add_react_flags(p_tr)
    p_tr.add_argument("--free", action="store_true", help="Do not charge CP in impulse ledger.")
    p_tr.add_argument("--force", action="store_true", help="Override transport / war / turn-order guardrails.")
    _add_override_flag(p_tr)
    p_tr.add_argument("--dry-run", action="store_true", help="Preview plan without mutating VASSAL.")
    p_tr.set_defaults(func=cmd_transport)

    p_sl = add_sub("sail", help="Rule 16.1 1-step naval move (Port <-> Sea or Sea <-> Sea; auto-includes allied minor/loaned ships) or Rule 19.3 --winter return.")
    p_sl.add_argument("origin", help="Origin port or sea zone.")
    p_sl.add_argument("dest", help="Adjacent destination port or sea zone.")
    p_sl.add_argument("--units", default=None, help="Naval unit spec e.g. '2sqdn,1cor' (uniform grammar).")
    p_sl.add_argument("--count", type=int, default=None, help="Legacy: number of naval units to move (prefer --units).")
    p_sl.add_argument("--type", default=None, help="Legacy: filter by 'squadron' or 'corsair' (prefer --units).")
    p_sl.add_argument("--leaders", default=None, help="Comma-separated naval leader(s) e.g. 'Barbarossa'.")
    p_sl.add_argument("--all", action="store_true", help="Move all own/loaned/allied-minor naval units and naval leaders in origin.")
    p_sl.add_argument("--winter", action="store_true", help="Validate as Rule 19.3 Winter naval return from sea zone to friendly port (0 CP, allowed in winter phase).")
    p_sl.add_argument("--power", default=None, help="Moving power (auto-detected).")
    p_sl.add_argument("--actor", default=None, help="Actor attribution / override.")
    _add_react_flags(p_sl)
    p_sl.add_argument("--free", action="store_true", help="Do not charge CP in impulse ledger (subsequent legs of unmoved ships in the same 1-CP Naval Move & --winter returns are already 0 CP).")
    p_sl.add_argument("--force", action="store_true", help="Override adjacency / port / turn-order guardrails.")
    _add_override_flag(p_sl)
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
    _add_override_flag(p_dp)
    p_dp.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_dp.set_defaults(func=cmd_deploy)

    p_bl = add_sub("build", help="CP-aware recruitment (`--units 2reg,1merc` or `1sqdn`) with post-hoc Rule 12 validation.")
    p_bl.add_argument("space", help="Space to build units in.")
    p_bl.add_argument("--units", required=True, help="Unit spec e.g. '2reg,1merc', '2cav', '1sqdn', '2cor'.")
    p_bl.add_argument("--power", default=None, help="Building power (auto-detected).")
    p_bl.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_bl.add_argument("--free", action="store_true", help="Do not debit impulse CP ledger (e.g. Event free build).")
    p_bl.add_argument("--force", action="store_true", help="Override Rule 12 / phase / turn-order guardrails.")
    _add_override_flag(p_bl)
    p_bl.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_bl.set_defaults(func=cmd_build)

    p_ic = add_sub("intercept", help="Rule 13.2 Land / Rule 16.2 Naval Interception (`--roll` auto-moves on 9+ unless `--no-apply`).")
    p_ic.add_argument("origin", help="Origin space, port, or sea zone of intercepting stack.")
    p_ic.add_argument("dest", help="Target space, port, or sea zone being entered.")
    p_ic.add_argument("--units", default=None, help="Unit spec e.g. '4reg,1cav' or '2sqdn,1cor' (default: all own units).")
    p_ic.add_argument("--leaders", default=None, help="Comma-separated leader(s) (default: all own matching leaders).")
    p_ic.add_argument("--all", action="store_true", help="Use all own matching units and leaders in origin.")
    p_ic.add_argument("--power", default=None, help="Intercepting power (auto-detected).")
    p_ic.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_ic.add_argument("--mod", type=int, default=0, help="Extra die modifier (note: Ottoman land cavalry +/-1 is auto-included).")
    p_ic.add_argument("--force", action="store_true", help="Override validation guardrails.")
    _add_override_flag(p_ic)
    p_ic.add_argument("--roll", action="store_true", help="Roll native VASSAL 2d6 and auto-move stack on 9+.")
    p_ic.add_argument("--apply", action="store_true", help="Alias for --roll (auto-moves on 9+).")
    p_ic.add_argument("--no-apply", action="store_true", help="Roll 2d6 without moving the stack on 9+.")
    p_ic.set_defaults(func=cmd_intercept)

    p_av = add_sub("avoid", help="Rule 13.3 Land / Rule 16.2 Naval Avoid Battle (`--roll` auto-moves on 9+ unless `--no-apply`).")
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
    _add_override_flag(p_av)
    p_av.add_argument("--roll", action="store_true", help="Roll native VASSAL 2d6 and auto-move stack on 9+.")
    p_av.add_argument("--apply", action="store_true", help="Alias for --roll (auto-moves on 9+).")
    p_av.add_argument("--no-apply", action="store_true", help="Roll 2d6 without moving the stack on 9+.")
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
    _add_override_flag(p_rt)
    p_rt.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_rt.set_defaults(func=cmd_retreat)

    p_bt = add_sub("battle", help="Compute (and optionally --roll w/ inline post-roll gate) Rule 14 Land or Rule 16.2 Naval Battle.")
    p_bt.add_argument("space", help="Battle space or sea zone.")
    p_bt.add_argument("--attacker", default=None, help="Attacking power (auto-detected).")
    p_bt.add_argument("--defender", default=None, help="Specific defending power (for multi-power naval battles).")
    p_bt.add_argument("--origin", default=None, help="Attacker origin space (for exact land retreat rule).")
    p_bt.add_argument("--naval", action="store_true", help="Force Naval Battle mode (e.g. naval combat inside a port).")
    p_bt.add_argument("--att-mod", type=int, default=0, help="Attacker extra dice (e.g. combat card).")
    p_bt.add_argument("--def-mod", type=int, default=0, help="Defender extra dice (e.g. combat card).")
    p_bt.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_bt.add_argument("--force", action="store_true", help="Override ownership / modifier / validation guardrails.")
    _add_override_flag(p_bt)
    p_bt.add_argument("--roll", action="store_true", help="Roll native VASSAL dice and run zero-leak post-roll gate.")
    p_bt.add_argument("--dry-run", action="store_true", help="Preview battle calculation without rolling dice.")
    p_bt.set_defaults(func=cmd_battle)

    p_as = add_sub("assault", help="Rule 15.1 Siege Assault (--roll checks post-roll gate & auto-captures on fall; supports --react).")
    p_as.add_argument("space", help="Besieged fortified space.")
    p_as.add_argument("--attacker", default=None, help="Attacking power (auto-detected).")
    p_as.add_argument("--att-mod", type=int, default=0, help="Attacker extra dice (e.g. Siege Artillery).")
    p_as.add_argument("--def-mod", type=int, default=0, help="Defender extra dice.")
    p_as.add_argument("--actor", default=None, help="Actor attribution / override.")
    _add_react_flags(p_as)
    p_as.add_argument("--roll", action="store_true", help="Roll native VASSAL assault dice.")
    p_as.add_argument("--capture", action="store_true", help="Force auto-capture on fall (default when post-roll gate is ALL CLEAR).")
    p_as.add_argument("--no-capture", action="store_true", help="Do not auto-capture fortification on fall.")
    p_as.add_argument("--free", action="store_true", help="Do not charge 1 CP to impulse ledger.")
    p_as.add_argument("--force", action="store_true", help="Override 2-impulse / LOC / blockade / turn-order blockers (e.g. Roxelana).")
    _add_override_flag(p_as)
    p_as.set_defaults(func=cmd_assault)

    p_pi = add_sub("piracy", help="Rule 16.4 Ottoman Piracy (--roll places Piracy marker & removes sunk corsairs; supports --react).")
    p_pi.add_argument("sea_zone", help="Target sea zone.")
    p_pi.add_argument("--target", required=True, help="Target power being raided.")
    p_pi.add_argument("--actor", default=None, help="Actor attribution / override.")
    _add_react_flags(p_pi)
    p_pi.add_argument("--free", action="store_true", help="Do not charge 2 CP to impulse ledger.")
    p_pi.add_argument("--force", action="store_true", help="Override phase / turn-order / piracy guardrails.")
    _add_override_flag(p_pi)
    p_pi.add_argument("--roll", action="store_true", help="Roll anti-piracy & piracy dice, place Piracy marker, and remove sunk corsairs.")
    p_pi.add_argument("--no-apply", action="store_true", help="Roll dice without placing Piracy marker or removing sunk corsairs.")
    p_pi.set_defaults(func=cmd_piracy)

    p_adj = add_sub("adjust", help="Remove casualties (`--units -1merc,-3reg`) or add event units (`--units +2merc`); ships default to Turn Track.")
    p_adj.add_argument("space", help="Target space (or sea zone for naval units)")
    p_adj.add_argument("--units", default=None, help="Signed multi-type unit spec e.g. '-1merc,-3reg', '-2sqdn,-1cor', or '+2merc'.")
    p_adj.add_argument("--type", default=None, help="Legacy single unit type: regular, merc, cavalry, squadron, corsair (prefer --units).")
    p_adj.add_argument("--delta", type=int, default=None, help="Legacy signed change (`-N` for casualties; `+N` for event units).")
    p_adj.add_argument("--count", type=int, default=None, help="Legacy positive count to add (alias for --delta +N).")
    p_adj.add_argument("--power", default=None, help="Unit owner power (defaults to own role)")
    p_adj.add_argument("--eliminated", action="store_true", help="Send removed ships to next Turn Track (default for negative naval deltas).")
    p_adj.add_argument("--to-pool", action="store_true", help="Return removed ships to Force Pool instead of next Turn Track.")
    p_adj.add_argument("--actor", default=None, help="Actor attribution / override")
    p_adj.add_argument("--force", action="store_true", help="Override power ownership check (e.g. cross-power event effect)")
    _add_override_flag(p_adj)
    p_adj.add_argument("--dry-run", action="store_true", help="Preview counter swap plan without mutating")
    p_adj.set_defaults(func=cmd_adjust)

    p_fw = add_sub(
        "foreign-war",
        aliases=["fw"],
        help="Rule 21.7 Foreign War cards (#92 Egypt, #93 Ireland, #110 Persia): status, start, divert, build, fight, losses, resolve.",
    )
    p_fw.add_argument("fw_action", nargs="?", default="status", help="Sub-action: status (default), start, divert, build, fight, losses, resolve.")
    p_fw.add_argument("war", nargs="?", default=None, help="Foreign War key/name: persia, egypt, or ireland (optional when only 1 war is active).")
    p_fw.add_argument("--from", dest="from_specs", action="append", default=[], help="Divert source `Space:units` (repeatable, e.g. `--from Istanbul:3reg,1cav`).")
    p_fw.add_argument("--leader", default=None, help="Army leader name to divert onto the Foreign War card.")
    p_fw.add_argument("--from-pool", default=None, help="[GM] Place diverted friendly units from Force Pool (board repair).")
    p_fw.add_argument("--units", default=None, help="Unit spec for `build` (`2reg,1cav`) or `losses` (`-1cav,-1reg`).")
    p_fw.add_argument("--losses", default=None, help="Pre-specified friendly casualty spec for mixed-unit `fight --roll` (or alias for `--units` in `losses`).")
    p_fw.add_argument("--enemy", type=int, default=None, help="Enemy strength (`start`) or enemy delta e.g. `-2` (`losses`).")
    p_fw.add_argument("--card-id", default=None, help="Explicit card piece ID for `start`.")
    p_fw.add_argument("--boost-from", default=None, help="Card #93 Ireland: `Space[:kind]` to remove 1 French/Hapsburg land unit to boost Irish 3 -> 4.")
    p_fw.add_argument("--boost-power", default=None, help="Card #93 Ireland: France or Hapsburgs for `--boost-from`.")
    p_fw.add_argument("--return-to", default=None, help="Override capital/home key return space for `resolve` / `fight --roll` victory.")
    p_fw.add_argument("--att-mod", type=int, default=0, help="Extra friendly dice modifier for `fight --roll`.")
    p_fw.add_argument("--def-mod", type=int, default=0, help="Extra foreign-enemy dice modifier for `fight --roll`.")
    p_fw.add_argument("--roll", action="store_true", help="Spend 1 CP, roll native VASSAL dice, and auto-apply hits/victory (`fight`).")
    p_fw.add_argument("--no-apply", action="store_true", help="Roll `fight` dice without mutating units or running victory cleanup.")
    p_fw.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_fw.add_argument("--free", action="store_true", help="Do not charge CP to impulse ledger (`build` / `fight`).")
    p_fw.add_argument("--force", action="store_true", help="Override phase / turn-order / Rule 21.7 guardrails.")
    _add_override_flag(p_fw)
    p_fw.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_fw.set_defaults(func=cmd_foreign_war)
