#!/usr/bin/env python3
"""
Unified post-hoc validation helpers and build cost tables for Here I Stand commands.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Set

from bridge_common import norm_key, normalize_power

from .data import (
    LAND_UNIT_RE,
    MINOR_POWERS,
    POWERS,
    _resolve_leader_owner,
    build_space_lookup,
    decode_spaces,
    is_leader_piece,
    is_naval_piece,
    is_schmalkaldic_active,
    normalize_unit_kind,
    piece_display_name,
    resolve_space_name,
)
from .diplomacy import DiplomacyState, formation_command_cap, get_leader_rating


UNIT_BUILD_COSTS: Dict[str, int] = {
    "regular": 2,
    "mercenary": 1,
    "cavalry": 1,
    "squadron": 2,
    "corsair": 1,
}


def make_validation(
    violations: Optional[List[str]] = None,
    warnings: Optional[List[str]] = None,
    notes: Optional[List[str]] = None,
) -> dict:
    """Standard post-hoc validation payload attached to every board-mutating command."""
    v = [str(x) for x in (violations or []) if x]
    w = [str(x) for x in (warnings or []) if x]
    n = [str(x) for x in (notes or []) if x]
    return {
        "ok": len(v) == 0,
        "violations": v,
        "warnings": w,
        "notes": n,
    }


def format_validation_lines(val: dict) -> List[str]:
    """Render concise post-hoc validation lines for CLI stdout."""
    lines: List[str] = []
    violations = val.get("violations") or []
    warnings = val.get("warnings") or []
    notes = val.get("notes") or []
    if violations:
        for v in violations:
            lines.append(f"  [VALIDATION VIOLATION] {v}")
        for w in warnings:
            lines.append(f"  [VALIDATION WARNING]   {w}")
        lines.append("  -> If not covered by a special Event card exception, correct or run `./his undo`.")
    elif warnings:
        for w in warnings:
            lines.append(f"  [VALIDATION WARNING]   {w}")
    else:
        note_s = f" — {'; '.join(notes)}" if notes else ""
        lines.append(f"  Validation: OK{note_s}")
    return lines


def validate_cp_posthoc(runtime: Optional[dict], power: str) -> List[str]:
    """Return a violation if `power` exceeded its active impulse card's CP budget."""
    imp = (runtime or {}).get("impulse") or {}
    if imp.get("power") != power:
        return []
    budget = imp.get("cpBudget")
    spent = int(imp.get("cpSpent") or 0)
    if budget is not None and spent > int(budget):
        return [
            f"Rule 11 CP Budget Exceeded: {power} spent {spent} CP vs {budget} CP from '{imp.get('card') or 'card'}'."
        ]
    return []


def validate_build_posthoc(
    sp: Optional[dict],
    power: str,
    unit_kind: str,
    count: int,
    *,
    diplo: Optional[DiplomacyState] = None,
    runtime: Optional[dict] = None,
    sl_active: Optional[bool] = True,
) -> dict:
    """Post-hoc Rule 12 / Rule 21.6 validation for recruiting/adding units to a space."""
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    p = normalize_power(power) or power
    k = normalize_unit_kind(unit_kind) or unit_kind
    eff_sl = is_schmalkaldic_active(diplo=diplo) if sl_active is None else bool(sl_active)

    if count <= 0:
        return make_validation(notes=["removal / casualty adjustment"])

    if not eff_sl and p == "Protestant" and k in ("regular", "mercenary", "cavalry", "squadron", "corsair"):
        violations.append("Rule 21.6: Protestant cannot build military units prior to Schmalkaldic League.")
    if p == "Ottoman" and k == "mercenary":
        violations.append("Rule 12: Ottoman cannot build mercenaries (use cavalry or regulars).")
    if p != "Ottoman" and k in ("cavalry", "corsair"):
        violations.append(f"Rule 12: Only Ottoman can build {k} units.")

    if sp is None:
        violations.extend(validate_cp_posthoc(runtime, p))
        return make_validation(violations, warnings, notes)

    sp_name = sp["name"]
    ctrl = sp["controller"]
    is_ally_minor = bool(diplo and ctrl in MINOR_POWERS and diplo.major_controller(ctrl) == p)
    if ctrl != p and not is_ally_minor:
        violations.append(f"Rule 12: Cannot build in {sp_name} — controlled by {ctrl}, not {p}.")
    if sp["unrest"]:
        violations.append(f"Rule 12: Cannot build in {sp_name} while space is in UNREST.")

    enemy_land = [
        u for u in sp["landUnits"]
        if u["owner"] != p and not (diplo and diplo.are_allied(p, u["owner"]))
    ]
    if enemy_land:
        e_owners = ", ".join(sorted({u["owner"] for u in enemy_land}))
        violations.append(f"Rule 12: Cannot build in {sp_name} while enemy units ({e_owners}) are present / besieging.")

    if k in ("regular", "cavalry", "squadron", "corsair"):
        home = sp["home"]
        home_ok = (home == p) or (home in MINOR_POWERS and diplo and diplo.major_controller(home) == p)
        if not home_ok:
            violations.append(f"Rule 12: {k.title()}s must be built in a friendly controlled HOME space ({sp_name} is {home} home).")
    if k in ("squadron", "corsair") and not sp["ports"]:
        violations.append(f"Rule 12: {k.title()}s can only be built in a port ({sp_name} is not a port).")

    violations.extend(validate_cp_posthoc(runtime, p))
    if not violations:
        notes.append(f"Rule 12 legal build at {sp_name}")
    return make_validation(violations, warnings, notes)


def validate_flip_posthoc(
    sp: dict,
    *,
    want_rel: Optional[str] = None,
    want_ctrl: Optional[str] = None,
    want_unrest: Optional[bool] = None,
    sl_active: bool = True,
) -> dict:
    """Post-hoc validation after flipping space religion, control, or unrest."""
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    if want_rel and not sp["christian"]:
        violations.append(f"Rule 18: {sp['name']} is not a Christian space and cannot hold Catholic/Protestant influence.")
    if want_ctrl == "Protestant" and not sl_active:
        violations.append(f"Rule 21.6: Protestant cannot gain political control of {sp['name']} prior to Schmalkaldic League.")
    if want_rel == "Catholic" and sp["reformers"]:
        warnings.append(f"Verify Reformer rule: {sp['name']} contains Reformer ({', '.join(r['name'] for r in sp['reformers'])}).")
    if want_unrest is not None:
        notes.append(f"unrest={'ON' if want_unrest else 'OFF'}")
    if not violations and not notes:
        notes.append(f"{sp['name']} state valid")
    return make_validation(violations, warnings, notes)


def validate_move_posthoc(
    pre_map: dict,
    map_json: dict,
    power: str,
    piece_ids: List[str],
    *,
    dest_space: Optional[str] = None,
    dest_sea: Optional[str] = None,
    diplo: Optional[DiplomacyState] = None,
    sl_active: Optional[bool] = True,
    runtime: Optional[dict] = None,
) -> dict:
    """
    Post-hoc validation for raw `./his move <pieceIds> --to <dest>` calls:
    inspects the moved pieces from `pre_map` and checks war state, command cap,
    solo-leader auto-capture, pre-SL Electorates, Atlantic naval bans, and adjacency.
    """
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    p = normalize_power(power) or power
    if p not in POWERS:
        return make_validation(notes=["non-power / GM piece move"])

    decoded, _ = decode_spaces(pre_map, map_json)
    eff_diplo = diplo if diplo is not None else DiplomacyState.from_map(pre_map)
    eff_sl = is_schmalkaldic_active(diplo=eff_diplo) if sl_active is None else bool(sl_active)
    pieces_by_id = {pc["id"]: pc for pc in (pre_map.get("pieces") or []) if pc.get("id")}
    sp_idx, _ = build_space_lookup(map_json)

    land_total = 0
    army_leaders: List[str] = []
    naval_total = 0
    naval_leaders: List[str] = []
    origins: Set[str] = set()

    for pid in piece_ids:
        pc = pieces_by_id.get(pid)
        if not pc:
            continue
        loc_raw = str(pc.get("location") or "")
        orig_sp, _ = resolve_space_name(loc_raw, sp_idx) if loc_raw else (None, None)
        if orig_sp:
            origins.add(orig_sp)
        disp = piece_display_name(pc)
        if is_leader_piece(pc):
            lname, _low = _resolve_leader_owner(pc, disp)
            if get_leader_rating(lname)["type"] == "naval":
                naval_leaders.append(lname)
            else:
                army_leaders.append(lname)
        elif is_naval_piece(pc):
            naval_total += 1
        else:
            m = LAND_UNIT_RE.match(disp)
            if m:
                land_total += int(m.group("count"))

    if dest_space and dest_space in decoded and (land_total > 0 or army_leaders):
        dst_sp = decoded[dest_space]
        ctrl = dst_sp["controller"]
        allies = eff_diplo.allies_of(p)
        enemies = eff_diplo.enemies_of(p)

        if ctrl != p and ctrl not in allies and ctrl not in ("Independent", "None", ""):
            ctrl_maj = eff_diplo.major_controller(ctrl)
            if ctrl not in enemies and (not ctrl_maj or ctrl_maj not in enemies):
                violations.append(
                    f"Rule 13.1: {p} moved land forces into {ctrl}-controlled {dest_space} while NOT at war (and not allied)."
                )

        if not eff_sl:
            if p == "Protestant":
                violations.append("Rule 21.6: Protestant cannot move military units prior to Schmalkaldic League.")
            elif dst_sp["electorate"]:
                violations.append(f"Rule 21.6: Units may not move into Electorate {dest_space} prior to Schmalkaldic League.")

        cap = formation_command_cap(army_leaders)
        if land_total > cap:
            violations.append(
                f"Rule 13.1: Moved {land_total} land units > command cap {cap} "
                f"({'leaders: ' + ', '.join(army_leaders) if army_leaders else 'no army leader (max 4)'})."
            )

        dst_enemies = sum(u["count"] for u in dst_sp["landUnits"] if u["owner"] != p and u["owner"] not in allies)
        if land_total == 0 and army_leaders and dst_enemies > 0:
            violations.append(
                f"Rule 13.1: Solo leader(s) ({', '.join(army_leaders)}) moved into enemy-occupied {dest_space} (auto-capture!)."
            )

        if len(origins) == 1:
            orig = next(iter(origins))
            if orig != dest_space and dest_space not in decoded[orig]["roads"] and dest_space not in decoded[orig]["passes"]:
                warnings.append(
                    f"Non-adjacent land move {orig} -> {dest_space} (legal only for Spring Deployment, Winter Return, Naval Transport, or Event — consider `./his deploy`)."
                )

    if naval_total > 0 or naval_leaders:
        if dest_sea == "Atlantic Ocean":
            if any(norm_key(l) in ("andrea doria", "doria") for l in naval_leaders):
                violations.append("Rule 16.1: Andrea Doria / Genoese / Venetian naval units may NEVER enter the Atlantic Ocean.")
        if dest_space and dest_space in decoded:
            dst_sp = decoded[dest_space]
            if not dst_sp["ports"]:
                violations.append(f"Rule 16.1: Naval units moved to non-port space {dest_space}.")
            ctrl = dst_sp["controller"]
            if ctrl != p and ctrl not in eff_diplo.allies_of(p):
                violations.append(f"Rule 16.1: Naval units moved into non-allied port {dest_space} (controlled by {ctrl}).")

    violations.extend(validate_cp_posthoc(runtime, p))
    return make_validation(violations, warnings, notes)
