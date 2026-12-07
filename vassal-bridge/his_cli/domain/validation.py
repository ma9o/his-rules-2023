#!/usr/bin/env python3
"""
Pre-execution build validation, structured check helpers, and unit build cost table.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from his_cli.infra import get_impulse_ledger, norm_key, normalize_power

from .data import (
    MINOR_POWERS,
    is_schmalkaldic_active,
    is_truthy_prop,
    lookup_event_card_spec,
    normalize_unit_kind,
)
from .diplomacy import DiplomacyState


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
    """Standard structured check payload returned by action planners."""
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
    """Render violation/warning lines when present (stays silent when clean)."""
    lines: List[str] = []
    violations = val.get("violations") or []
    warnings = val.get("warnings") or []
    if violations:
        for v in violations:
            lines.append(f"  [VALIDATION VIOLATION] {v}")
        for w in warnings:
            lines.append(f"  [VALIDATION WARNING]   {w}")
    elif warnings:
        for w in warnings:
            lines.append(f"  [VALIDATION WARNING]   {w}")
    return lines


def validate_build(
    sp: Optional[dict],
    power: str,
    unit_kind: str,
    count: int,
    *,
    diplo: Optional[DiplomacyState] = None,
    runtime: Optional[dict] = None,
    sl_active: Optional[bool] = True,
    global_props: Optional[dict] = None,
    foreign_wars: Optional[List[dict]] = None,
    event_adjust: bool = False,
) -> dict:
    """Pre-execution Rule 12 / Rule 21.6 validation for recruiting (`./his build`)."""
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
    if p == "Protestant" and k in ("squadron", "corsair"):
        violations.append(f"Rule 11.1: Protestant cannot build naval units ({k}).")
    if p == "Ottoman" and k == "mercenary":
        violations.append("Rule 12: Ottoman cannot build mercenaries (use cavalry or regulars).")
    if p != "Ottoman" and k in ("cavalry", "corsair"):
        violations.append(f"Rule 12: Only Ottoman can build {k} units.")
    if k == "corsair" and not event_adjust and global_props is not None and "BarbaryPirates" in global_props:
        if not is_truthy_prop(global_props.get("BarbaryPirates")):
            violations.append("Rule 16.4: Ottoman cannot build corsairs until Barbary Pirates has been played.")

    if sp is None:
        return make_validation(violations, warnings, notes)

    sp_name = sp["name"]
    if k in ("squadron", "corsair") and not sp["ports"]:
        violations.append(f"Rule 12: {k.title()}s can only be built in a port ({sp_name} is not a port).")

    if event_adjust:
        if not violations:
            notes.append(f"event unit placement at {sp_name}")
        return make_validation(violations, warnings, notes)

    imp_rt = get_impulse_ledger(runtime, p) if runtime is not None else {}
    ev_card_name = imp_rt.get("freeBuildCard") or (imp_rt.get("card") if imp_rt.get("cardMode") == "event" else None)
    ev_spec = lookup_event_card_spec(ev_card_name)
    ev_fb = ev_spec.get("freeBuild") or {}
    fb_kind = imp_rt.get("freeBuildKind") or ev_fb.get("kind")
    fb_rem = int(imp_rt.get("freeBuildRemaining") or 0)
    ev_fb_matches_kind = (
        (fb_kind == "regular" and k == "regular")
        or (fb_kind == "mercenary" and k == "mercenary")
        or (fb_kind == "naval" and k in ("squadron", "corsair"))
    )
    ev_fb_active = bool(
        ev_fb
        and ev_fb_matches_kind
        and (fb_rem >= count or (imp_rt.get("cardMode") == "event" and imp_rt.get("card")))
        and (ev_fb.get("anyPower") or imp_rt.get("power") == p)
    )
    allow_any_controlled = bool(
        (ev_fb_active and ev_fb.get("anySpace"))
        or (ev_spec.get("buildAnyControlled") and imp_rt.get("power") == p and imp_rt.get("cardMode") == "event")
    )

    if k in ("regular", "mercenary", "cavalry") and foreign_wars and not (ev_fb_active and ev_fb.get("anyPower")):
        for fw in foreign_wars:
            if fw.get("targetPower") == p and fw.get("mandatoryRebuild"):
                violations.append(
                    f"Rule 21.7: Active '{fw['title']}' has {fw['friendlyTotal']}/{fw['requiredFriendly']} {p} land units "
                    f"(deficit {fw['deficit']}) — all new {p} land unit builds MUST be placed on the Foreign War card "
                    f"via `./his foreign-war build {fw['key']} --units ...` until {fw['requiredFriendly']} is restored."
                )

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
        home_ok = (
            (home == p)
            or (home in MINOR_POWERS and diplo and diplo.major_controller(home) == p)
            or allow_any_controlled
        )
        if not home_ok and p == "Ottoman" and k == "corsair":
            is_pirate_port = (
                norm_key(sp_name) == "algiers"
                or any(
                    "pirate" in str(m.get("label") or "").lower() and "haven" in str(m.get("label") or "").lower()
                    for m in (sp.get("markers") or [])
                )
            )
            if is_pirate_port:
                home_ok = True
        if not home_ok:
            violations.append(f"Rule 12: {k.title()}s must be built in a friendly controlled HOME space ({sp_name} is {home} home).")

    if not violations:
        notes.append(f"Rule 12 legal build at {sp_name}")
    return make_validation(violations, warnings, notes)
