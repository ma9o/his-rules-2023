#!/usr/bin/env python3
"""
Rule 14 Field Battle, Rule 15.1 Siege Assault, and Rule 16.4 Ottoman Piracy calculators.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Set

from bridge_common import MAJOR_POWERS, norm_key, normalize_power

from .data import (
    POWERS,
    _resolve_leader_owner,
    build_space_lookup,
    decode_spaces,
    infer_piece_owner,
    is_leader_piece,
    is_schmalkaldic_active,
    is_squadron_piece,
    normalize_unit_kind,
    piece_display_name,
    resolve_space_name,
    space_has_fortress,
)
from .diplomacy import DiplomacyState, formation_command_cap, get_leader_rating
from .movement import trace_loc


def _collect_side_forces(sp: dict, side_powers: Set[str]) -> dict:
    regulars = 0
    mercs = 0
    cavalry = 0
    leaders: List[dict] = []
    for u in sp["landUnits"]:
        if u["owner"] in side_powers:
            k = normalize_unit_kind(u["kind"]) or u["kind"]
            if k == "mercenary":
                mercs += u["count"]
            elif k == "cavalry":
                cavalry += u["count"]
            else:
                regulars += u["count"]
    for l in sp["leaders"]:
        if l.get("owner") in side_powers:
            lr = get_leader_rating(l["name"])
            if lr["type"] == "army":
                leaders.append({"name": l["name"], "battle": lr["battle"], "command": lr["command"], "owner": l["owner"]})
    best_battle = max((l["battle"] for l in leaders), default=0)
    cmd_cap = formation_command_cap([l["name"] for l in leaders])
    return {
        "regulars": regulars,
        "mercs": mercs,
        "cavalry": cavalry,
        "total": regulars + mercs + cavalry,
        "nonCavalry": regulars + mercs,
        "leaders": leaders,
        "bestBattle": best_battle,
        "commandCap": cmd_cap,
    }


def compute_field_battle(
    live_map: dict,
    map_json: dict,
    space_name: str,
    attacker: str,
    *,
    origin: Optional[str] = None,
    att_mod: int = 0,
    def_mod: int = 0,
) -> dict:
    """Compute exact Rule 14 Field Battle dice, formation caps, leader ratings, and legal retreats."""
    decoded, _ = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    sp_idx, _ = build_space_lookup(map_json)
    sp_canon, _ = resolve_space_name(space_name, sp_idx)
    if not sp_canon:
        raise ValueError(f"Unknown space '{space_name}'.")
    orig_canon = resolve_space_name(origin, sp_idx)[0] if origin else None

    att_p = normalize_power(attacker)
    if not att_p:
        raise ValueError(f"Unknown attacker '{attacker}'.")
    sp = decoded[sp_canon]

    att_powers = {att_p} | {p for p in POWERS if diplo.are_allied(att_p, p)}
    present_owners = {u["owner"] for u in sp["landUnits"]} | {l["owner"] for l in sp["leaders"] if l.get("owner")}
    def_powers = {p for p in present_owners if p not in att_powers}

    att_f = _collect_side_forces(sp, att_powers)
    def_f = _collect_side_forces(sp, def_powers)

    warnings: List[str] = []
    if att_f["total"] > att_f["commandCap"]:
        warnings.append(
            f"Attacker has {att_f['total']} units in {sp_canon} vs command cap {att_f['commandCap']} — "
            "Rule 14 attacker caps at formation size (check if only a legal formation entered)!"
        )

    att_dice = max(1, att_f["total"] + att_f["bestBattle"] + int(att_mod)) if att_f["total"] > 0 else 0
    def_dice = max(1, def_f["total"] + def_f["bestBattle"] + 1 + int(def_mod)) if def_f["total"] > 0 else 0

    def_retreats: List[str] = []
    primary_def = sorted(def_powers)[0] if def_powers else sp["controller"]
    for nxt in sp["roads"] + sp["passes"]:
        if nxt == orig_canon or nxt not in decoded:
            continue
        nsp = decoded[nxt]
        if nsp["unrest"]:
            continue
        ctrl_ok = (nsp["controller"] in def_powers) or any(diplo.are_allied(dp, nsp["controller"]) for dp in def_powers)
        if not ctrl_ok:
            continue
        has_att_units = any(u["owner"] in att_powers for u in nsp["landUnits"])
        if has_att_units:
            continue
        def_retreats.append(nxt)

    return {
        "space": sp_canon,
        "attacker": att_p,
        "attPowers": sorted(att_powers & present_owners) or [att_p],
        "defPowers": sorted(def_powers),
        "primaryDefender": primary_def,
        "attForces": att_f,
        "defForces": def_f,
        "attDice": att_dice,
        "defDice": def_dice,
        "attMod": int(att_mod),
        "defMod": int(def_mod),
        "tieWinner": "defender",
        "attRetreat": [orig_canon] if orig_canon else ["(origin space entered from)"],
        "defRetreats": sorted(def_retreats),
        "warnings": warnings,
    }


def compute_assault(
    live_map: dict,
    map_json: dict,
    space_name: str,
    attacker: str,
    *,
    schmalkaldic_active: Optional[bool] = True,
    sieges_started_this_impulse: Optional[List[str]] = None,
    att_mod: int = 0,
    def_mod: int = 0,
) -> dict:
    """
    Compute Rule 15.1 Siege Assault legality and exact dice:
    - 2-impulse siege rule check
    - Rule 12.1 LOC check
    - Port naval blockade check (excluding corsairs!)
    - Attacker rolls half non-cavalry dice rounded up vs >=1 defender (full non-cavalry vs empty fort);
      cavalry roll 0 assault dice!
    - Defender rolls all units + best leader battle rating + 1 defender die.
    """
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    sp_idx, _ = build_space_lookup(map_json)
    sp_canon, _ = resolve_space_name(space_name, sp_idx)
    if not sp_canon:
        raise ValueError(f"Unknown space '{space_name}'.")
    att_p = normalize_power(attacker)
    if not att_p:
        raise ValueError(f"Unknown attacker '{attacker}'.")

    sp = decoded[sp_canon]
    blockers: List[str] = []
    warnings: List[str] = []

    if not sp["fortified"]:
        blockers.append(f"{sp_canon} is not a fortified space.")

    started_norm = {norm_key(s) for s in (sieges_started_this_impulse or [])}
    if norm_key(sp_canon) in started_norm:
        blockers.append(
            f"Rule 15.1 two-impulse siege rule: {sp_canon} was put under siege THIS impulse (assault requires a later impulse unless Roxelana/Scots Raid)."
        )

    eff_sl = is_schmalkaldic_active(diplo=diplo) if schmalkaldic_active is None else bool(schmalkaldic_active)
    loc = trace_loc(decoded, sea_pieces, map_json, att_p, sp_canon, diplo, schmalkaldic_active=eff_sl)
    if not loc["hasLoc"]:
        blockers.append(f"Rule 15.1 LOC failed: {loc['reason']}")

    att_powers = {att_p} | {p for p in POWERS if diplo.are_allied(att_p, p)}
    present_owners = {u["owner"] for u in sp["landUnits"]} | {l["owner"] for l in sp["leaders"] if l.get("owner")}
    def_powers = {p for p in present_owners if p not in att_powers}
    if not def_powers and sp["controller"] not in att_powers:
        def_powers = {sp["controller"]}

    port_blockade: dict = {"isPort": bool(sp["ports"]), "blocked": False, "detail": "Not a port."}
    if sp["ports"]:
        def_port_sq = sum(
            1 for n in sp["navalUnits"]
            if n["owner"] in def_powers and "corsair" not in str(n.get("label") or n.get("name") or "").lower()
        )
        att_adj_sq = 0
        def_adj_sq = 0
        for sz in sp["ports"]:
            for p in sea_pieces.get(sz) or []:
                if not is_squadron_piece(p):
                    continue
                pname = infer_piece_owner(p)
                if pname in att_powers:
                    att_adj_sq += 1
                elif pname in def_powers:
                    def_adj_sq += 1
        if def_adj_sq > 0:
            port_blockade = {
                "isPort": True,
                "blocked": True,
                "detail": f"Defender has {def_adj_sq} squadron(s) in adjacent sea zone(s) {sp['ports']}!",
            }
            blockers.append(f"Rule 15.1 port blockade failed: {port_blockade['detail']}")
        elif def_port_sq > 0 and att_adj_sq <= def_port_sq:
            port_blockade = {
                "isPort": True,
                "blocked": True,
                "detail": f"Defender has {def_port_sq} squadron(s) in port; attacker has {att_adj_sq} in adjacent sea(s) (need strictly more).",
            }
            blockers.append(f"Rule 15.1 port blockade failed: {port_blockade['detail']}")
        else:
            port_blockade = {
                "isPort": True,
                "blocked": False,
                "detail": f"Port clear/blockaded (def port sq={def_port_sq}, def sea sq={def_adj_sq}, att sea sq={att_adj_sq}).",
            }

    att_f = _collect_side_forces(sp, att_powers)
    def_f = _collect_side_forces(sp, def_powers)

    if att_f["total"] <= def_f["total"] and def_f["total"] > 0:
        blockers.append(f"Attacker ({att_f['total']}) does not outnumber garrison ({def_f['total']}) — cannot assault!")
    if att_f["cavalry"] > 0:
        warnings.append(f"{att_f['cavalry']} attacking cavalry roll 0 assault dice (still count for outnumbering & casualties).")

    empty_fort = def_f["total"] == 0
    if empty_fort:
        base_att = att_f["nonCavalry"]
        att_dice = max(1, base_att + att_f["bestBattle"] + int(att_mod)) if att_f["nonCavalry"] > 0 else 0
        def_dice = 0
    else:
        base_att = math.ceil(att_f["nonCavalry"] / 2.0) if att_f["nonCavalry"] > 0 else 0
        att_dice = max(1, base_att + att_f["bestBattle"] + int(att_mod)) if (base_att > 0 or att_f["bestBattle"] > 0) else 0
        def_dice = max(1, def_f["total"] + def_f["bestBattle"] + 1 + int(def_mod))

    return {
        "space": sp_canon,
        "key": sp["key"],
        "controller": sp["controller"],
        "attacker": att_p,
        "defPowers": sorted(def_powers),
        "emptyFort": empty_fort,
        "loc": loc,
        "portBlockade": port_blockade,
        "attForces": att_f,
        "defForces": def_f,
        "attDice": att_dice,
        "defDice": def_dice,
        "blockers": blockers,
        "warnings": warnings,
        "legal": len(blockers) == 0,
    }


def compute_piracy_info(
    live_map: dict,
    map_json: dict,
    sea_zone: str,
    target_power: Optional[str] = None,
) -> dict:
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    _sp_idx, sea_idx = build_space_lookup(map_json)
    _, sea_name = resolve_space_name(sea_zone, {}, sea_idx)
    if not sea_name:
        raise ValueError(f"Unknown sea zone '{sea_zone}'")
    sz = map_json["seaZones"][sea_name]
    adj_seas = list(sz.get("adjacent") or [])
    ports = list(sz.get("ports") or [])

    diplo = DiplomacyState.from_map(live_map)
    ottoman_enemies = diplo.enemies_of("Ottoman")
    target_canon = normalize_power(target_power) if target_power else None
    anti_dice = 0
    anti_sources: List[str] = []
    naval_powers: Set[str] = set()

    for s_name, mult in [(sea_name, 2)] + [(a, 1) for a in adj_seas]:
        for p in sea_pieces.get(s_name, []):
            if not is_squadron_piece(p):
                continue
            disp = piece_display_name(p)
            ow = infer_piece_owner(p)
            if not ow or ow == "Ottoman":
                continue
            maj = diplo.major_controller(ow)
            if maj in MAJOR_POWERS and maj != "Ottoman":
                naval_powers.add(maj)
            if not target_canon or maj == target_canon or ow in ottoman_enemies:
                anti_dice += mult
                anti_sources.append(f"+{mult} {disp} in {s_name}")

    port_controllers: Set[str] = set()
    for p_name in ports:
        psp = decoded.get(p_name)
        if not psp:
            continue
        maj_ctrl = diplo.major_controller(psp["controller"])
        if maj_ctrl in MAJOR_POWERS and maj_ctrl != "Ottoman":
            port_controllers.add(maj_ctrl)
        for nu in psp["navalUnits"]:
            if not is_squadron_piece(nu):
                continue
            maj = diplo.major_controller(nu["owner"])
            if maj in MAJOR_POWERS and maj != "Ottoman":
                naval_powers.add(maj)
            if not target_canon or maj == target_canon or nu["owner"] in ottoman_enemies:
                anti_dice += 1
                anti_sources.append(f"+1 {nu['label']} in port {p_name}")
        if space_has_fortress(psp):
            if not target_canon or maj_ctrl == target_canon or maj_ctrl in ottoman_enemies:
                anti_dice += 1
                anti_sources.append(f"+1 fortress {p_name} ({maj_ctrl})")

    targets = (
        [target_canon]
        if target_canon and target_canon in MAJOR_POWERS
        else [p for p in MAJOR_POWERS if p in port_controllers]
    )
    return {
        "seaZone": sea_name,
        "targetPower": target_canon,
        "portControllers": sorted(port_controllers),
        "nearbyNavalPowers": [p for p in MAJOR_POWERS if p in naval_powers],
        "antiPiracyDice": anti_dice,
        "antiPiracySources": anti_sources,
        "allTargetPowers": targets,
    }


def compute_piracy_combat(
    live_map: dict,
    map_json: dict,
    sea_zone: str,
    target_power: str,
    global_props: Optional[dict] = None,
) -> dict:
    """Compute Rule 16.4 Ottoman Piracy dice (anti-piracy vs corsair/leader dice + Piracy VP cap)."""
    pinfo = compute_piracy_info(live_map, map_json, sea_zone, target_power=target_power)
    _, sea_pieces = decode_spaces(live_map, map_json)
    corsairs = 0
    ott_leaders: List[dict] = []
    for p in sea_pieces.get(pinfo["seaZone"]) or []:
        disp = piece_display_name(p)
        low = disp.lower()
        if is_leader_piece(p):
            lname, lowner = _resolve_leader_owner(p, disp)
            if lowner == "Ottoman":
                lr = get_leader_rating(lname)
                ott_leaders.append({"name": lname, "piracy": lr["piracy"], "battle": lr["battle"]})
        elif "corsair" in low:
            corsairs += 1

    piracy_bonus = sum(int(l["piracy"]) for l in ott_leaders)
    piracy_dice = corsairs + piracy_bonus
    cur_vp = int((global_props or {}).get("PiracyVP") or 0)
    return {
        **pinfo,
        "corsairs": corsairs,
        "ottomanLeaders": ott_leaders,
        "piracyDice": piracy_dice,
        "currentPiracyVP": cur_vp,
        "vpCapRemaining": max(0, 10 - cur_vp),
    }
