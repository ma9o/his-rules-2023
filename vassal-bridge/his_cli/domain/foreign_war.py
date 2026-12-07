#!/usr/bin/env python3
"""
Rule 21.7 Foreign War Cards domain model and atomic action planners:
  - #92 Revolt in Egypt (Ottoman: 3 friendly vs 3 Egyptians, -1 Card, +1 War Winner VP)
  - #93 Revolt in Ireland (England: 4 friendly vs 3-4 Irish, -1 Card, +1 War Winner VP)
  - #110 War in Persia (Ottoman: 5 friendly vs 4 Persians, -1 Card, +1 War Winner VP)
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Set, Tuple

from his_cli.infra import MAJOR_POWERS, norm_key, normalize_power

from .data import (
    LAND_UNIT_KINDS,
    LAND_UNIT_RE,
    MINOR_POWERS,
    POWERS,
    _resolve_leader_owner,
    build_space_lookup,
    decode_spaces,
    infer_piece_owner,
    is_leader_piece,
    normalize_unit_kind,
    parse_signed_unit_spec,
    parse_unit_spec,
    piece_display_name,
    resolve_space_name,
    space_is_fortified,
)
from .diplomacy import DiplomacyState, get_leader_rating
from .movement import _select_counters_or_split
from .units import (
    _flip_alt_count,
    _pool_power_land_counters,
    _solve_exact_subset,
    build_pool_return_actions,
    plan_unit_adjustment,
)
from .validation import UNIT_BUILD_COSTS, make_validation


# Distance threshold (px) for pieces stacked on/around an active Foreign War card.
FOREIGN_WAR_STACK_RADIUS_PX = 135.0

FOREIGN_WAR_SPECS: Dict[str, dict] = {
    "persia": {
        "key": "persia",
        "title": "War in Persia",
        "cardNumber": 110,
        "targetPower": "Ottoman",
        "requiredFriendly": 5,
        "enemyStart": 4,
        "enemyMax": 4,
        "enemyLabel": "Persians",
        "vp": 1,
        "aliases": ("persia", "war in persia", "persians", "110"),
        # Anatolia (open tan space between Istanbul & Rhodes, >300px from all spaces/sea centers)
        "mapCoords": (4920, 2320),
        "friendlyCoords": (4885, 2320),
        "enemyCoords": (4955, 2320),
        "vpCoords": (4920, 2245),
        "minusCardTarget": {"map": "Power Cards", "zone": "Ottoman Bonus VP", "x": 945, "y": 680, "snap": False},
        "bonusVpZone": "Ottoman Bonus VP",
        "bonusVpRegion": "Ottoman",
    },
    "egypt": {
        "key": "egypt",
        "title": "Revolt in Egypt",
        "cardNumber": 92,
        "targetPower": "Ottoman",
        "requiredFriendly": 3,
        "enemyStart": 3,
        "enemyMax": 3,
        "enemyLabel": "Egyptians",
        "vp": 1,
        "aliases": ("egypt", "revolt in egypt", "egyptians", "92"),
        # Open Africa between Algiers & Tunis (>350px from all spaces/sea centers & above VP track)
        "mapCoords": (2750, 2940),
        "friendlyCoords": (2715, 2940),
        "enemyCoords": (2785, 2940),
        "vpCoords": (2750, 2865),
        "minusCardTarget": {"map": "Power Cards", "zone": "Ottoman Bonus VP", "x": 945, "y": 640, "snap": False},
        "bonusVpZone": "Ottoman Bonus VP",
        "bonusVpRegion": "Ottoman",
    },
    "ireland": {
        "key": "ireland",
        "title": "Revolt in Ireland",
        "cardNumber": 93,
        "targetPower": "England",
        "requiredFriendly": 4,
        "enemyStart": 3,
        "enemyMax": 4,
        "enemyLabel": "Irish",
        "vp": 1,
        "aliases": ("ireland", "revolt in ireland", "irish", "93"),
        # Open Ireland / west of Wales & Glasgow (>380px from Wales/Glasgow, >330px from Irish Sea center)
        "mapCoords": (1130, 620),
        "friendlyCoords": (1095, 620),
        "enemyCoords": (1165, 620),
        "vpCoords": (1130, 545),
        "minusCardTarget": {"map": "Power Cards", "zone": "England -1 Card"},
        "bonusVpZone": "English Bonus VP",
        "bonusVpRegion": "England",
    },
}


def resolve_foreign_war_spec(raw: Optional[str]) -> Optional[dict]:
    """Resolve a Foreign War name, card #, or alias (`persia`, `egypt`, `ireland`, `110`, etc.)."""
    if not raw:
        return None
    k = norm_key(str(raw).lstrip("#"))
    if not k:
        return None
    for spec in FOREIGN_WAR_SPECS.values():
        if k == spec["key"] or k == norm_key(spec["title"]) or k in spec["aliases"]:
            return spec
    for spec in FOREIGN_WAR_SPECS.values():
        if k in norm_key(spec["title"]):
            return spec
    return None


def is_foreign_war_card_title(title: Optional[str]) -> bool:
    return resolve_foreign_war_spec(title) is not None


def _piece_is_minus_card_for_power(pc: dict, power: str) -> bool:
    bn = str(pc.get("basicName") or "")
    nm = str(pc.get("name") or "")
    low = f"{bn} {nm}".lower()
    if "-1 card" not in low:
        return False
    loc_low = norm_key(f"{pc.get('location') or ''} {pc.get('zone') or ''}")
    pmeta = POWERS.get(power) or {}
    return any(v in loc_low for v in (norm_key(power), norm_key(pmeta.get("adjective") or "")))


def _is_foreign_war_card_piece(pc: dict) -> Optional[dict]:
    if pc.get("deck"):
        return None
    bn = str(pc.get("basicName") or "").strip()
    nm = str(pc.get("name") or "").strip()
    for cand in (bn, nm):
        spec = resolve_foreign_war_spec(cand)
        if spec is not None and norm_key(cand) == norm_key(spec["title"]):
            return spec
    return None


def extract_foreign_wars(
    live_map: Optional[dict],
    power_cards_map: Optional[dict] = None,
) -> List[dict]:
    """
    Detect all active Foreign War cards on `Map` (Rule 21.7 standard) or `Power Cards`
    (manual placement fallback), collecting stacked friendly units, army leaders, enemy
    Independent/minor units, `War Winner 1VP` reminder, and matching `-1 Card` marker.
    """
    pc_pieces = (power_cards_map or {}).get("pieces") or []
    map_pieces = (live_map or {}).get("pieces") or []

    found_cards: List[Tuple[str, dict, dict, List[dict]]] = []
    seen_keys: Set[str] = set()
    for map_name, pieces in (("Map", map_pieces), ("Power Cards", pc_pieces)):
        for p in pieces:
            spec = _is_foreign_war_card_piece(p)
            if spec and spec["key"] not in seen_keys:
                seen_keys.add(spec["key"])
                found_cards.append((map_name, spec, p, pieces))

    # Track `-1 Card` markers per power on Power Cards so multiple wars don't claim the same marker ID
    used_minus_ids: Set[str] = set()
    out: List[dict] = []

    for map_name, spec, card_pc, host_pieces in found_cards:
        cx = float(card_pc.get("x") or 0)
        cy = float(card_pc.get("y") or 0)
        card_zone = str(card_pc.get("zone") or "")
        target_p = spec["targetPower"]

        friendly_units: List[dict] = []
        friendly_counts: Dict[str, int] = {}
        enemy_units: List[dict] = []
        leaders: List[dict] = []
        war_winner_id: Optional[str] = None

        for p in host_pieces:
            if p.get("id") == card_pc.get("id") or p.get("deck"):
                continue
            px, py = p.get("x"), p.get("y")
            same_spot = False
            if px is not None and py is not None and (cx or cy):
                if math.hypot(float(px) - cx, float(py) - cy) <= FOREIGN_WAR_STACK_RADIUS_PX:
                    same_spot = True
            elif map_name == "Power Cards" and card_zone and str(p.get("zone") or "") == card_zone:
                same_spot = True
            if not same_spot:
                continue

            bn = str(p.get("basicName") or "")
            disp = piece_display_name(p)
            props = p.get("properties") or {}

            # War Winner 1VP reminder (only on Map, never mistake Power Cards Bonus VP markers)
            if map_name == "Map" and "war winner 1" in f"{bn} {disp}".lower():
                war_winner_id = p.get("id")
                continue

            m_land = LAND_UNIT_RE.match(disp)
            if m_land:
                ow = infer_piece_owner(p) or normalize_power(m_land.group("owner")) or m_land.group("owner")
                cnt = int(m_land.group("count"))
                uk = normalize_unit_kind(m_land.group("kind")) or "regular"
                rec = {"id": p["id"], "owner": ow, "count": cnt, "kind": uk, "label": disp, "basicName": bn}
                if ow == target_p:
                    friendly_units.append(rec)
                    friendly_counts[uk] = friendly_counts.get(uk, 0) + cnt
                elif ow == "Independent" or ow in MINOR_POWERS:
                    enemy_units.append(rec)
                continue

            if is_leader_piece(p):
                if str(props.get("Captured") or "").strip().lower() == "true":
                    continue
                lname, lowner = _resolve_leader_owner(p, disp)
                lr = get_leader_rating(lname)
                if lowner == target_p and lr["type"] == "army":
                    leaders.append({
                        "id": p["id"],
                        "name": lname,
                        "owner": lowner,
                        "battle": int(lr["battle"]),
                        "command": int(lr["command"]),
                    })

        minus_card_id: Optional[str] = None
        for p in pc_pieces:
            if p.get("id") in used_minus_ids or p.get("deck"):
                continue
            if _piece_is_minus_card_for_power(p, target_p):
                minus_card_id = p.get("id")
                used_minus_ids.add(minus_card_id)
                break

        friendly_total = sum(u["count"] for u in friendly_units)
        enemy_total = sum(u["count"] for u in enemy_units)
        best_ldr_b = max((l["battle"] for l in leaders), default=0)
        req_f = int(spec["requiredFriendly"])
        deficit = max(0, req_f - friendly_total)
        # Rule 21.7: Mandatory rebuild applies whenever the war is active and friendly strength < required
        mandatory_rebuild = bool(friendly_total < req_f and (enemy_total > 0 or friendly_total == 0))

        # Target coords for adding units/leaders to this active card
        if map_name == "Map":
            fx, fy = (int(cx) - 35, int(cy)) if (cx or cy) else spec["friendlyCoords"]
            ex, ey = (int(cx) + 35, int(cy)) if (cx or cy) else spec["enemyCoords"]
        else:
            fx, fy = int(cx), int(cy)
            ex, ey = int(cx), int(cy)

        out.append({
            "key": spec["key"],
            "title": spec["title"],
            "cardNumber": spec["cardNumber"],
            "cardId": card_pc.get("id"),
            "map": map_name,
            "zone": card_zone,
            "coords": [int(cx), int(cy)],
            "friendlyCoords": [fx, fy],
            "enemyCoords": [ex, ey],
            "targetPower": target_p,
            "requiredFriendly": req_f,
            "enemyStart": int(spec["enemyStart"]),
            "enemyLabel": spec["enemyLabel"],
            "friendlyUnits": friendly_units,
            "friendlyCounts": friendly_counts,
            "friendlyTotal": friendly_total,
            "leaders": leaders,
            "bestLeaderBattle": best_ldr_b,
            "friendlyDice": friendly_total + best_ldr_b,
            "enemyUnits": enemy_units,
            "enemyTotal": enemy_total,
            "enemyDice": enemy_total,
            "deficit": deficit,
            "mandatoryRebuild": mandatory_rebuild,
            "warWinnerMarkerId": war_winner_id,
            "minusCardId": minus_card_id,
        })

    return out


def find_active_foreign_war(
    live_map: Optional[dict],
    power_cards_map: Optional[dict],
    war_query: Optional[str] = None,
    *,
    power: Optional[str] = None,
) -> Optional[dict]:
    """Find a specific active Foreign War by name/key, or the sole active war for `power`."""
    active = extract_foreign_wars(live_map, power_cards_map)
    if war_query:
        spec = resolve_foreign_war_spec(war_query)
        if not spec:
            return None
        return next((fw for fw in active if fw["key"] == spec["key"]), None)
    if power:
        cp = normalize_power(power) or power
        matching = [fw for fw in active if fw["targetPower"] == cp]
        return matching[0] if len(matching) == 1 else None
    return active[0] if len(active) == 1 else None


def _pick_foreign_enemy_pool_counters(
    pool_pieces: List[dict],
    want_count: int,
    *,
    excluded_ids: Optional[Set[str]] = None,
) -> Tuple[List[dict], List[str]]:
    """
    Rule 21.7: Pick Independent land counters summing to `want_count` from `Land/Naval Units`
    (falling back to available minor power counters if Independent counters are exhausted).
    """
    excl = set(excluded_ids or ())
    notes: List[str] = []

    def _pool_for(ow: str) -> List[dict]:
        return [c for c in _pool_power_land_counters(pool_pieces, ow) if c["id"] not in excl]

    ind_pool = _pool_for("Independent")
    sol = _solve_exact_subset(ind_pool, want_count, allow_flip=True)
    if sol is not None:
        return sol, notes

    # Fallback: combine Independent + minor power pool counters (Rule 21.7)
    combined = list(ind_pool)
    for mp in MINOR_POWERS:
        combined.extend(_pool_for(mp))
    sol = _solve_exact_subset(combined, want_count, allow_flip=True)
    if sol is not None:
        notes.append("Rule 21.7 fallback: supplemented Independent counters with minor-power pool counter(s)")
        return sol, notes

    avail_sum = sum(max(c["count"], c.get("altCount") or 0) for c in combined)
    raise ValueError(
        f"Cannot form {want_count} foreign enemy land unit(s) from Independent/minor force pool "
        f"(available strength: {avail_sum})."
    )


def plan_foreign_war_start(
    live_map: dict,
    power_cards_map: dict,
    pool_pieces: List[dict],
    map_json: dict,
    war_query: str,
    *,
    decks: Optional[List[dict]] = None,
    card_piece_id: Optional[str] = None,
    enemy_count: Optional[int] = None,
    boost_from: Optional[str] = None,
    boost_power: Optional[str] = None,
    actor: str = "GM",
) -> dict:
    """
    Stage (or relocate/repair) an active Foreign War card cleanly onto `Map` per Rule 21.7:
      1. Moves the Foreign War card out of `Discard Pile` (or `Power Cards`) -> `Map` Foreign War coords.
      2. Spawns `-1 Card` marker on `Power Cards` for `targetPower` (if not already present).
      3. Spawns `War Winner 1VP` reminder on the card on `Map` (so it does NOT award VP prematurely).
      4. Places `enemy_count` Independent land units from pool onto the card on `Map` (if fewer currently present).
      5. Optional `#93 Revolt in Ireland` boost: removes 1 French/Hapsburg unit from `boost_from` to set Irish = 4.
    """
    spec = resolve_foreign_war_spec(war_query)
    if not spec:
        raise ValueError(f"Unknown Foreign War '{war_query}'. Valid: persia (War in Persia), egypt (Revolt in Egypt), ireland (Revolt in Ireland).")

    target_p = spec["targetPower"]
    existing = find_active_foreign_war(live_map, power_cards_map, spec["key"])
    actions: List[dict] = []
    notes: List[str] = []
    warnings: List[str] = []

    # Locate the Foreign War card piece (existing on Map/Power Cards, explicit ID, or in Discard Pile)
    card_id = card_piece_id or (existing["cardId"] if existing else None)
    if not card_id:
        for d in decks or []:
            if str(d.get("name") or "") == "Discard Pile":
                for p in d.get("pieces") or []:
                    bn = str(p.get("basicName") or p.get("name") or "")
                    if norm_key(bn) == norm_key(spec["title"]):
                        card_id = p.get("id")
                        break
            if card_id:
                break
    if not card_id:
        raise ValueError(
            f"Could not find '{spec['title']}' on Map, Power Cards, or Discard Pile. "
            "Play the card `--as event` first (or pass --card-id)."
        )

    mx, my = spec["mapCoords"]
    fx, fy = spec["friendlyCoords"]
    ex, ey = spec["enemyCoords"]
    vx, vy = spec["vpCoords"]

    # Always place/relocate the card onto Map at clean Foreign War coords
    already_at_map_spot = bool(
        existing
        and existing["map"] == "Map"
        and math.hypot(existing["coords"][0] - mx, existing["coords"][1] - my) <= 20.0
    )
    if not already_at_map_spot:
        actions.append({"op": "move", "pieceId": card_id, "map": "Map", "x": mx, "y": my, "snap": False, "actor": actor})
        notes.append(f"Placed '{spec['title']}' ({card_id}) on Map ({mx},{my})")

    # If repairing an active war previously placed on Power Cards, bring along any friendly units & leaders stacked there!
    if existing and existing["map"] != "Map":
        for u in existing["friendlyUnits"]:
            actions.append({"op": "move", "pieceId": u["id"], "map": "Map", "x": fx, "y": fy, "snap": False, "actor": actor})
            notes.append(f"Relocated {u['label']} -> Map ({fx},{fy})")
        for ldr in existing["leaders"]:
            actions.append({"op": "move", "pieceId": ldr["id"], "map": "Map", "x": fx, "y": fy, "snap": False, "actor": actor})
            notes.append(f"Relocated leader {ldr['name']} -> Map ({fx},{fy})")
        for eu in existing["enemyUnits"]:
            actions.append({"op": "move", "pieceId": eu["id"], "map": "Map", "x": ex, "y": ey, "snap": False, "actor": actor})

    # Optional Ireland boost (France or Hapsburgs removes 1 land unit to raise Irish 3 -> 4)
    want_enemy = int(enemy_count) if enemy_count is not None else int(spec["enemyStart"])
    if boost_from:
        if spec["key"] != "ireland":
            raise ValueError("--boost-from is only valid for #93 Revolt in Ireland (France/Hapsburgs boosts Irish 3 -> 4).")
        bp = normalize_power(boost_power) if boost_power else None
        if bp not in ("France", "Hapsburgs"):
            raise ValueError("--boost-from requires --boost-power France or Hapsburgs (Card #93).")
        decoded, _ = decode_spaces(live_map, map_json)
        sp_idx, _ = build_space_lookup(map_json)
        raw_bsp, _, raw_bkind = boost_from.partition(":")
        bsp, _ = resolve_space_name(raw_bsp.strip(), sp_idx)
        if not bsp:
            raise ValueError(f"Unknown --boost-from space '{boost_from}'.")
        boost_kind = normalize_unit_kind(raw_bkind.strip()) if raw_bkind.strip() else None
        if not boost_kind:
            present_kinds = [
                normalize_unit_kind(u["kind"]) or "regular"
                for u in decoded[bsp]["landUnits"]
                if u["owner"] == bp and int(u["count"]) > 0
            ]
            boost_kind = "mercenary" if ("mercenary" in present_kinds and "regular" not in present_kinds) else (
                present_kinds[0] if present_kinds else "regular"
            )
        b_adj = plan_unit_adjustment(
            decoded[bsp],
            None,
            pool_pieces,
            bp,
            boost_kind,
            -1,
            dest_payload={"map": "Map", "region": decoded[bsp]["vassalRegion"]},
            actor=bp,
            decoded_map=decoded,
        )
        actions.extend(b_adj["actions"])
        want_enemy = 4
        notes.append(f"Card #93 boost: removed 1 {bp} {boost_kind} from {bsp} -> Irish strength 4")

    # Place missing foreign enemy units from Independent/minor force pool
    cur_enemy = existing["enemyTotal"] if existing else 0
    need_enemy = max(0, want_enemy - cur_enemy)
    if need_enemy > 0:
        picked_en, en_notes = _pick_foreign_enemy_pool_counters(pool_pieces, need_enemy)
        notes.extend(en_notes)
        for c in picked_en:
            if c.get("flipped"):
                actions.append({"op": "command", "pieceId": c["id"], "command": "Flip", "actor": actor})
            actions.append({"op": "move", "pieceId": c["id"], "map": "Map", "x": ex, "y": ey, "snap": False, "actor": actor})
        notes.append(f"Placed {need_enemy} {spec['enemyLabel']} unit(s) onto '{spec['title']}' ({ex},{ey})")

    # Spawn `-1 Card` marker on Power Cards if not already present for this war
    if not (existing and existing.get("minusCardId")):
        mc_target = dict(spec["minusCardTarget"])
        actions.append({"op": "spawn", "slot": "-1 Card", "actor": actor, **mc_target})
        notes.append(f"Spawned '-1 Card' marker on Power Cards for {target_p}")

    # Spawn `War Winner 1VP` reminder on Map (never Power Cards Bonus VP, to avoid premature +1 VP!)
    if not (existing and existing.get("warWinnerMarkerId")):
        actions.append({"op": "spawn", "slot": "War Winner 1VP", "map": "Map", "x": vx, "y": vy, "snap": False, "actor": actor})
        notes.append(f"Placed 'War Winner 1VP' reminder on '{spec['title']}' ({vx},{vy})")

    return {
        "war": spec["key"],
        "title": spec["title"],
        "cardId": card_id,
        "targetPower": target_p,
        "requiredFriendly": spec["requiredFriendly"],
        "enemyTotal": max(cur_enemy, want_enemy),
        "enemyLabel": spec["enemyLabel"],
        "mapCoords": [mx, my],
        "notes": notes,
        "warnings": warnings,
        "actions": actions,
    }


def plan_foreign_war_divert(
    live_map: dict,
    power_cards_map: dict,
    pool_pieces: List[dict],
    map_json: dict,
    war_query: str,
    sources: List[Tuple[str, str]],
    *,
    leader_name: Optional[str] = None,
    from_pool_spec: Optional[str] = None,
    actor: Optional[str] = None,
) -> dict:
    """
    Rule 21.7: Physically move diverted land units from 1+ non-besieged map spaces (and an
    optional army leader from any space, even under siege) ONTO the active Foreign War card.
    Supports `from_pool_spec` (GM repair when units were already removed to pool).
    """
    fw = find_active_foreign_war(live_map, power_cards_map, war_query)
    if not fw:
        raise ValueError(f"No active Foreign War matching '{war_query}' found on Map/Power Cards (run `foreign-war start` first).")

    target_p = fw["targetPower"]
    eff_actor = actor or target_p
    decoded, _ = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    allies = diplo.allies_of(target_p)
    sp_idx, _ = build_space_lookup(map_json)

    fx, fy = fw["friendlyCoords"]
    dest_payload = {"map": fw["map"], "x": fx, "y": fy, "snap": False}
    if fw["map"] == "Power Cards" and fw.get("zone"):
        dest_payload["zone"] = fw["zone"]

    actions: List[dict] = []
    notes: List[str] = []
    violations: List[str] = []
    warnings: List[str] = []
    rem_pool = list(pool_pieces)
    moved_counts: Dict[str, int] = {}
    moved_total = 0

    resolved_sources: List[Tuple[str, str]] = []
    for raw_sp, raw_units in sources:
        sp_name, _ = resolve_space_name(raw_sp, sp_idx)
        if not sp_name:
            raise ValueError(f"Unknown origin space '{raw_sp}'.")
        resolved_sources.append((sp_name, raw_units))
    all_source_spaces: Set[str] = {sp_name for sp_name, _ in resolved_sources}
    touched_ids: Set[str] = set()

    for sp_name, raw_units in resolved_sources:
        sp = decoded[sp_name]
        # Rule 21.7: Land units cannot be diverted from a space under siege
        enemy_land = [u for u in sp["landUnits"] if u["owner"] not in allies]
        if space_is_fortified(sp) and enemy_land and (sp["controller"] in allies or diplo.major_controller(sp["controller"]) in allies):
            violations.append(f"Rule 21.7: Cannot divert land units from besieged space {sp_name}.")

        parsed = parse_unit_spec(raw_units)
        if not parsed:
            raise ValueError(f"Invalid unit spec '{raw_units}' for {sp_name}.")
        for kind, cnt in parsed.items():
            if kind not in LAND_UNIT_KINDS:
                raise ValueError(f"Rule 21.7: Only land units may be diverted to a Foreign War (got '{kind}').")
            own_units = [u for u in sp["landUnits"] if u["owner"] == target_p and u["id"] not in touched_ids]
            move_ids, pre_acts, snotes = _select_counters_or_split(
                own_units,
                rem_pool,
                target_p,
                kind,
                cnt,
                sp["vassalRegion"],
                eff_actor,
                decoded_map=decoded,
                origin_space=sp_name,
                exclude_spaces=all_source_spaces,
                excluded_ids=touched_ids,
            )
            actions.extend(pre_acts)
            for pid in move_ids:
                actions.append({"op": "move", "pieceId": pid, "actor": eff_actor, **dest_payload})
            pre_touched = {a["pieceId"] for a in pre_acts if a.get("pieceId")}
            touched_ids.update(move_ids)
            touched_ids.update(pre_touched)
            # Keep in-memory decoded spaces & remaining pool consistent across multi-space diverts
            removed_from_sp = set(move_ids) | {
                a["pieceId"] for a in pre_acts if a.get("op") == "move" and a.get("map") == "Land/Naval Units"
            }
            if removed_from_sp:
                sp["landUnits"] = [u for u in sp["landUnits"] if u["id"] not in removed_from_sp]
            used_pool_ids = {a["pieceId"] for a in pre_acts if a.get("op") == "move" and a.get("map") == "Map"}
            rem_pool = [pc for pc in rem_pool if pc.get("id") not in used_pool_ids]
            notes.extend(snotes)
            notes.append(f"Diverted {cnt} {target_p} {kind} from {sp_name} -> '{fw['title']}'")
            moved_counts[kind] = moved_counts.get(kind, 0) + cnt
            moved_total += cnt

    if from_pool_spec:
        parsed_p = parse_unit_spec(from_pool_spec)
        used_map_ids: Set[str] = set()
        for kind, cnt in parsed_p.items():
            if kind not in LAND_UNIT_KINDS:
                raise ValueError(f"Rule 21.7: Only land units may be placed on a Foreign War (got '{kind}').")
            dummy_sp = {
                "name": fw["title"],
                "vassalRegion": fw["title"],
                "landUnits": list(fw["friendlyUnits"]),
                "navalUnits": [],
            }
            p_adj = plan_unit_adjustment(
                dummy_sp,
                None,
                rem_pool,
                target_p,
                kind,
                cnt,
                dest_payload=dest_payload,
                actor=eff_actor,
                decoded_map=decoded,
                excluded_map_ids=used_map_ids,
            )
            used_p = {a["pieceId"] for a in p_adj["actions"] if a.get("op") == "move" and a.get("map") == fw["map"]}
            used_map_ids.update(p_adj.get("touchedMapIds") or ())
            rem_pool = [pc for pc in rem_pool if pc.get("id") not in used_p]
            actions.extend(p_adj["actions"])
            notes.append(f"Placed {cnt} {target_p} {kind} from pool -> '{fw['title']}'")
            moved_counts[kind] = moved_counts.get(kind, 0) + cnt
            moved_total += cnt

    moved_leader: Optional[str] = None
    if leader_name:
        if fw["leaders"]:
            warnings.append(f"Rule 21.7: '{fw['title']}' already has leader(s) ({', '.join(l['name'] for l in fw['leaders'])}).")
        lk = norm_key(leader_name)
        hit_ldr: Optional[Tuple[str, dict]] = None
        for sp_name, sp in decoded.items():
            for l in sp["leaders"]:
                if l.get("owner") == target_p and (norm_key(l["name"]) == lk or lk in norm_key(l["name"])):
                    if get_leader_rating(l["name"])["type"] != "army":
                        raise ValueError(f"Rule 21.7: Only an army leader may fight a Foreign War (not naval leader {l['name']}).")
                    hit_ldr = (sp_name, l)
                    break
            if hit_ldr:
                break
        if not hit_ldr:
            # Also check if already on the card
            already_on = next((l for l in fw["leaders"] if norm_key(l["name"]) == lk or lk in norm_key(l["name"])), None)
            if already_on:
                notes.append(f"Leader {already_on['name']} is already on '{fw['title']}'")
                moved_leader = already_on["name"]
            else:
                raise ValueError(f"Army leader '{leader_name}' ({target_p}) not found on Map.")
        else:
            src_sp_name, l_obj = hit_ldr
            actions.append({"op": "move", "pieceId": l_obj["id"], "actor": eff_actor, **dest_payload})
            moved_leader = l_obj["name"]
            notes.append(f"Diverted leader {l_obj['name']} from {src_sp_name} -> '{fw['title']}'")

    new_total = fw["friendlyTotal"] + moved_total
    if new_total > fw["requiredFriendly"]:
        violations.append(
            f"Rule 21.7: '{fw['title']}' holds {new_total} {target_p} land units, exceeding maximum {fw['requiredFriendly']}."
        )
    elif new_total < fw["requiredFriendly"] and moved_total > 0:
        warnings.append(
            f"Rule 21.7: '{fw['title']}' now has {new_total}/{fw['requiredFriendly']} {target_p} land units "
            f"(need {fw['requiredFriendly'] - new_total} more)."
        )

    return {
        "war": fw["key"],
        "title": fw["title"],
        "targetPower": target_p,
        "movedCounts": moved_counts,
        "movedTotal": moved_total,
        "newFriendlyTotal": new_total,
        "requiredFriendly": fw["requiredFriendly"],
        "leader": moved_leader,
        "validation": make_validation(violations, warnings, notes),
        "actions": actions,
    }


def plan_foreign_war_build(
    live_map: dict,
    power_cards_map: dict,
    pool_pieces: List[dict],
    map_json: dict,
    war_query: str,
    unit_spec: str,
    *,
    actor: Optional[str] = None,
    commands_by_id: Optional[Dict[str, List[str]]] = None,
) -> dict:
    """
    Rule 21.7: Build new land units directly onto an active Foreign War card (up to original required strength).
    """
    fw = find_active_foreign_war(live_map, power_cards_map, war_query)
    if not fw:
        raise ValueError(f"No active Foreign War matching '{war_query}' found.")

    target_p = fw["targetPower"]
    eff_actor = actor or target_p
    decoded, _ = decode_spaces(live_map, map_json)
    spec = parse_unit_spec(unit_spec)
    if not spec:
        raise ValueError("Provide --units e.g. '2reg' or '1cav'.")

    fx, fy = fw["friendlyCoords"]
    dest_payload: Dict[str, Any] = {"map": fw["map"], "x": fx, "y": fy, "snap": False}
    if fw["map"] == "Power Cards" and fw.get("zone"):
        dest_payload["zone"] = fw["zone"]

    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    actions: List[dict] = []
    items: List[dict] = []
    total_cp = 0
    added_total = 0
    rem_pool = list(pool_pieces)
    used_map_ids: Set[str] = set()

    for kind, cnt in spec.items():
        if kind not in LAND_UNIT_KINDS:
            violations.append(f"Rule 21.7: Only land units may be built onto a Foreign War card (got '{kind}').")
            continue
        if target_p == "Ottoman" and kind == "mercenary":
            violations.append("Rule 12: Ottoman cannot build mercenaries (use regulars or cavalry).")
            continue
        if target_p != "Ottoman" and kind == "cavalry":
            violations.append(f"Rule 12: {target_p} cannot build cavalry.")
            continue

        dummy_sp = {
            "name": fw["title"],
            "vassalRegion": fw["title"],
            "landUnits": list(fw["friendlyUnits"]),
            "navalUnits": [],
        }
        p_adj = plan_unit_adjustment(
            dummy_sp,
            None,
            rem_pool,
            target_p,
            kind,
            cnt,
            dest_payload=dest_payload,
            actor=eff_actor,
            commands_by_id=commands_by_id,
            decoded_map=decoded,
            excluded_map_ids=used_map_ids,
        )
        used_p = {a["pieceId"] for a in p_adj["actions"] if a.get("op") == "move" and a.get("map") == fw["map"]}
        used_map_ids.update(p_adj.get("touchedMapIds") or ())
        rem_pool = [pc for pc in rem_pool if pc.get("id") not in used_p]
        actions.extend(p_adj["actions"])
        cp_cost = UNIT_BUILD_COSTS.get(kind, 2) * cnt
        total_cp += cp_cost
        added_total += cnt
        items.append({"kind": kind, "count": cnt, "cpCost": cp_cost, "added": p_adj["added"], "removed": p_adj["removed"]})
        for cn in p_adj.get("changeNotes") or ():
            if cn not in notes:
                notes.append(cn)

    new_total = fw["friendlyTotal"] + added_total
    if new_total > fw["requiredFriendly"]:
        violations.append(
            f"Rule 21.7: Building {added_total} unit(s) onto '{fw['title']}' would bring strength to "
            f"{new_total} > max {fw['requiredFriendly']}."
        )
    if not violations:
        notes.append(f"Rule 21.7 build onto '{fw['title']}': {fw['friendlyTotal']} -> {new_total}/{fw['requiredFriendly']} ({total_cp} CP)")

    return {
        "war": fw["key"],
        "title": fw["title"],
        "power": target_p,
        "items": items,
        "cpCost": total_cp,
        "newFriendlyTotal": new_total,
        "requiredFriendly": fw["requiredFriendly"],
        "validation": make_validation(violations, warnings, notes),
        "actions": actions,
    }


def plan_foreign_war_losses(
    live_map: dict,
    power_cards_map: dict,
    pool_pieces: List[dict],
    map_json: dict,
    war_query: str,
    *,
    friendly_spec: Optional[str] = None,
    enemy_delta: int = 0,
    actor: Optional[str] = None,
    commands_by_id: Optional[Dict[str, List[str]]] = None,
) -> dict:
    """Apply friendly and/or foreign-enemy casualties on an active Foreign War card."""
    fw = find_active_foreign_war(live_map, power_cards_map, war_query)
    if not fw:
        raise ValueError(f"No active Foreign War matching '{war_query}' found.")

    target_p = fw["targetPower"]
    eff_actor = actor or target_p
    decoded, _ = decode_spaces(live_map, map_json)
    cmds_map = commands_by_id or {}

    fx, fy = fw["friendlyCoords"]
    ex, ey = fw["enemyCoords"]
    f_dest: Dict[str, Any] = {"map": fw["map"], "x": fx, "y": fy, "snap": False}
    e_dest: Dict[str, Any] = {"map": fw["map"], "x": ex, "y": ey, "snap": False}
    if fw["map"] == "Power Cards" and fw.get("zone"):
        f_dest["zone"] = fw["zone"]
        e_dest["zone"] = fw["zone"]

    actions: List[dict] = []
    notes: List[str] = []
    rem_pool = list(pool_pieces)
    used_map_ids: Set[str] = set()
    friendly_removed = 0
    friendly_net = 0
    enemy_removed = 0

    if friendly_spec:
        # Accept either signed ("-1cav,-1reg") or unsigned ("1cav,1reg" -> treated as losses)
        raw_s = friendly_spec.strip()
        if raw_s.startswith(("+", "-")):
            deltas = parse_signed_unit_spec(raw_s)
        else:
            deltas = {k: -abs(v) for k, v in parse_unit_spec(raw_s).items()}
        for kind, dv in deltas.items():
            if kind not in LAND_UNIT_KINDS:
                raise ValueError(f"Foreign War losses only apply to land units (got '{kind}').")
            dummy_sp = {
                "name": fw["title"],
                "vassalRegion": fw["title"],
                "landUnits": list(fw["friendlyUnits"]),
                "navalUnits": [],
            }
            p_adj = plan_unit_adjustment(
                dummy_sp,
                None,
                rem_pool,
                target_p,
                kind,
                dv,
                dest_payload=f_dest,
                actor=eff_actor,
                commands_by_id=cmds_map,
                decoded_map=decoded,
                excluded_map_ids=used_map_ids,
            )
            used_p = {a["pieceId"] for a in p_adj["actions"] if a.get("op") == "move" and a.get("map") == fw["map"]}
            used_map_ids.update(p_adj.get("touchedMapIds") or ())
            rem_pool = [pc for pc in rem_pool if pc.get("id") not in used_p]
            actions.extend(p_adj["actions"])
            friendly_net += dv
            if dv < 0:
                friendly_removed += abs(dv)
            notes.append(f"Friendly {target_p} {kind}: {dv:+d} on '{fw['title']}'")

    if enemy_delta != 0:
        cur_en = fw["enemyTotal"]
        want_en = max(0, cur_en + int(enemy_delta))
        if enemy_delta < 0:
            enemy_removed = cur_en - want_en
        en_items = [
            {
                "id": u["id"],
                "count": u["count"],
                "altCount": _flip_alt_count(str(u.get("basicName") or ""), int(u["count"])),
                "kind": u["kind"],
                "owner": u["owner"],
                "inSpace": True,
            }
            for u in fw["enemyUnits"]
        ]
        if want_en == 0:
            for u in fw["enemyUnits"]:
                actions.extend(
                    build_pool_return_actions(
                        u["id"], u["count"], u["kind"], eff_actor, available_cmds=cmds_map.get(u["id"]), snap=False
                    )
                )
        else:
            ind_pool = [dict(c, inSpace=False) for c in _pool_power_land_counters(rem_pool, "Independent")]
            final_en = _solve_exact_subset(en_items + ind_pool, want_en, allow_flip=True)
            if final_en is None:
                # Fallback to including minor pool counters
                for mp in MINOR_POWERS:
                    ind_pool.extend(dict(c, inSpace=False) for c in _pool_power_land_counters(rem_pool, mp))
                final_en = _solve_exact_subset(en_items + ind_pool, want_en, allow_flip=True)
            if final_en is None:
                raise ValueError(f"Cannot adjust {fw['enemyLabel']} units on '{fw['title']}' from {cur_en} to {want_en}.")
            keep_ids = {x["id"] for x in final_en}
            for u in fw["enemyUnits"]:
                if u["id"] not in keep_ids:
                    actions.extend(
                        build_pool_return_actions(
                            u["id"], u["count"], u["kind"], eff_actor, available_cmds=cmds_map.get(u["id"]), snap=False
                        )
                    )
            for x in final_en:
                if x.get("inSpace") and x.get("flipped"):
                    actions.append({"op": "command", "pieceId": x["id"], "command": "Flip", "actor": eff_actor})
                elif not x.get("inSpace"):
                    if x.get("flipped"):
                        actions.append({"op": "command", "pieceId": x["id"], "command": "Flip", "actor": eff_actor})
                    actions.append({"op": "move", "pieceId": x["id"], "actor": eff_actor, **e_dest})
        notes.append(f"{fw['enemyLabel']}: {cur_en} -> {want_en} on '{fw['title']}'")

    return {
        "war": fw["key"],
        "title": fw["title"],
        "friendlyRemoved": friendly_removed,
        "enemyRemoved": enemy_removed,
        "friendlyRemaining": max(0, fw["friendlyTotal"] + friendly_net),
        "enemyRemaining": max(0, fw["enemyTotal"] + (int(enemy_delta) if enemy_delta else 0)),
        "notes": notes,
        "actions": actions,
    }


def plan_foreign_war_victory(
    live_map: dict,
    power_cards_map: dict,
    map_json: dict,
    war_query: str,
    *,
    return_to: Optional[str] = None,
    actor: Optional[str] = None,
) -> dict:
    """
    Rule 21.7 Foreign War Victory Cleanup (once all foreign enemy units are eliminated):
      1. Return all surviving friendly units & leader(s) to target power's capital
         (or another friendly home key if capital is enemy-occupied, or explicit `--return-to`).
      2. Move `War Winner 1VP` reminder (or spawn it) into `Power Cards / <Power> Bonus VP` (+1 VP).
      3. Delete the matching `-1 Card` marker on `Power Cards`.
      4. Discard the Foreign War card into `Discard Pile`.
    """
    fw = find_active_foreign_war(live_map, power_cards_map, war_query)
    if not fw:
        raise ValueError(f"No active Foreign War matching '{war_query}' found.")

    spec = FOREIGN_WAR_SPECS[fw["key"]]
    target_p = fw["targetPower"]
    eff_actor = actor or target_p
    decoded, _ = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    allies = diplo.allies_of(target_p)
    sp_idx, _ = build_space_lookup(map_json)

    # Determine Rule 21.7 return destination (capital if friendly & no enemy units, else friendly home key)
    dest_sp_name: Optional[str] = None
    if return_to:
        dest_sp_name, _ = resolve_space_name(return_to, sp_idx)
        if not dest_sp_name:
            raise ValueError(f"Unknown --return-to space '{return_to}'.")
    else:
        caps = list((POWERS.get(target_p) or {}).get("capitals") or [])
        for cap in caps:
            csp = decoded.get(cap)
            if csp and csp["controller"] == target_p and not any(u["owner"] not in allies for u in csp["landUnits"]):
                dest_sp_name = cap
                break
        if not dest_sp_name:
            for sp_name, sp in sorted(decoded.items()):
                if sp["home"] == target_p and sp["key"] and sp["controller"] == target_p and not any(u["owner"] not in allies for u in sp["landUnits"]):
                    dest_sp_name = sp_name
                    break
        if not dest_sp_name and caps:
            dest_sp_name = caps[0]

    assert dest_sp_name is not None
    dest_region = decoded[dest_sp_name]["vassalRegion"]
    actions: List[dict] = []
    notes: List[str] = []

    # 1. Return surviving friendly units + leader(s)
    for u in fw["friendlyUnits"]:
        actions.append({"op": "move", "pieceId": u["id"], "map": "Map", "region": dest_region, "actor": eff_actor})
    for l in fw["leaders"]:
        actions.append({"op": "move", "pieceId": l["id"], "map": "Map", "region": dest_region, "actor": eff_actor})
    if fw["friendlyUnits"] or fw["leaders"]:
        notes.append(
            f"Returned {fw['friendlyTotal']} {target_p} unit(s)"
            + (f" + {', '.join(l['name'] for l in fw['leaders'])}" if fw["leaders"] else "")
            + f" -> {dest_sp_name}"
        )

    # Return any remaining enemy units to pool if called directly
    for eu in fw["enemyUnits"]:
        actions.extend(build_pool_return_actions(eu["id"], eu["count"], eu["kind"], eff_actor, snap=False))

    # 2. Award +1 War Winner VP on Power Cards Bonus VP
    if fw.get("warWinnerMarkerId"):
        actions.append({
            "op": "move",
            "pieceId": fw["warWinnerMarkerId"],
            "map": "Power Cards",
            "zone": spec["bonusVpZone"],
            "region": spec["bonusVpRegion"],
            "actor": eff_actor,
        })
        notes.append(f"Moved 'War Winner 1VP' -> Power Cards/{spec['bonusVpZone']} (+1 VP)")
    else:
        actions.append({
            "op": "spawn",
            "slot": "War Winner 1VP",
            "map": "Power Cards",
            "zone": spec["bonusVpZone"],
            "region": spec["bonusVpRegion"],
            "actor": eff_actor,
        })
        notes.append(f"Spawned 'War Winner 1VP' in Power Cards/{spec['bonusVpZone']} (+1 VP)")

    # 3. Remove `-1 Card` marker
    if fw.get("minusCardId"):
        actions.append({"op": "delete", "pieceId": fw["minusCardId"], "actor": eff_actor})
        notes.append(f"Deleted '-1 Card' marker ({fw['minusCardId']}) for {target_p}")

    # 4. Return Foreign War card to Discard Pile
    if fw.get("cardId"):
        actions.append({"op": "move", "pieceId": fw["cardId"], "deck": "Discard Pile", "actor": eff_actor})
        notes.append(f"Discarded '{fw['title']}' -> Discard Pile")

    return {
        "war": fw["key"],
        "title": fw["title"],
        "targetPower": target_p,
        "returnTo": dest_sp_name,
        "notes": notes,
        "actions": actions,
    }
