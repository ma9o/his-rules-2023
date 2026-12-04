#!/usr/bin/env python3
"""
Unified post-hoc validation helpers and build cost tables for Here I Stand commands.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Set

from his_cli.infra import MAJOR_POWERS, get_impulse_ledger, is_power_active, norm_key, normalize_power

from .data import (
    LAND_UNIT_RE,
    MINOR_POWERS,
    POWERS,
    _resolve_leader_owner,
    build_space_lookup,
    debater_bonus_map,
    decode_spaces,
    is_leader_piece,
    is_naval_piece,
    is_schmalkaldic_active,
    lookup_event_card_spec,
    normalize_unit_kind,
    piece_display_name,
    resolve_space_name,
)
from .diplomacy import (
    DiplomacyState,
    diplomacy_region_name,
    formation_command_cap,
    get_leader_rating,
    minor_power_spaces,
    port_enemy_naval_units,
)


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
    imp = get_impulse_ledger(runtime, power) if runtime is not None else {}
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
    global_props: Optional[dict] = None,
    foreign_wars: Optional[List[dict]] = None,
    event_adjust: bool = False,
) -> dict:
    """
    Post-hoc Rule 12 / Rule 21.6 validation for recruiting (`event_adjust=False`)
    or event-driven unit adjustments (`event_adjust=True`, skipping CP-recruitment restrictions).
    """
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
        bp = global_props.get("BarbaryPirates")
        if str(bp).strip().lower() in ("false", "0", "no", ""):
            violations.append("Rule 16.4: Ottoman cannot build corsairs until Barbary Pirates has been played.")

    if sp is None:
        if not event_adjust:
            violations.extend(validate_cp_posthoc(runtime, p))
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
            # Rule 17 & 21.1: Once Barbary Pirates is active, Algiers and Pirate Haven ports
            # (Oran/Tripoli with a Pirate Haven marker) are legal Ottoman corsair build ports.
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
                if port_enemy_naval_units(dst_sp, p, eff_diplo):
                    notes.append(f"Rule 16.1 enemy-occupied port attack into {dest_space}")
                else:
                    violations.append(f"Rule 16.1: Naval units moved into non-allied port {dest_space} (controlled by {ctrl}).")

    violations.extend(validate_cp_posthoc(runtime, p))
    return make_validation(violations, warnings, notes)


def validate_play_posthoc(
    side: str,
    card_info: dict,
    mode: str,
    hand_pieces: List[dict],
    *,
    runtime: Optional[dict] = None,
) -> dict:
    """Post-hoc Rule 11 validation after playing, discarding, or giving a card."""
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    p = normalize_power(side) or side
    mode_low = (mode or "").strip().lower()
    title = str((card_info or {}).get("title") or (card_info or {}).get("name") or "card")
    raw_cat = str((card_info or {}).get("category") or "")
    cat = norm_key(raw_cat)
    cp_val = (card_info or {}).get("cp")

    if mode_low == "cp" and cat == "mandatory":
        violations.append(
            f"Rule 11: Mandatory Event '{title}' cannot be played purely for CP (use `--as mandatory`)."
        )
    elif mode_low == "mandatory" and cat and cat != "mandatory":
        violations.append(f"Rule 11: Card '{title}' has category '{raw_cat}', not Mandatory.")
    elif mode_low == "discard":
        if cat == "home":
            imp = get_impulse_ledger(runtime, p) if runtime is not None else {}
            active_p = (runtime or {}).get("activePower")
            has_barrier = any(
                p in (b.get("waiting") or []) or p in (b.get("targets") or []) or p in (b.get("pending") or [])
                for b in ((runtime or {}).get("barriers") or {}).values()
                if isinstance(b, dict)
            )
            has_wartburg = any(
                "wartburg" in norm_key(c.get("card") or "")
                for c in (imp.get("combatCards") or [])
                if isinstance(c, dict)
            )
            is_event_context = (
                bool(active_p and not is_power_active(runtime, p))
                or has_barrier
                or has_wartburg
                or (imp.get("cardMode") in ("event", "mandatory"))
            )
            if is_event_context:
                notes.append(f"Rule 6.1: Home card '{title}' discarded onto Power Card (event/forced discard).")
            else:
                violations.append(
                    f"Rule 11: Home card '{title}' cannot be voluntarily discarded in Action Phase (use only when forced/permitted by an event or rule)."
                )
        elif cat == "mandatory":
            warnings.append(
                f"Mandatory Event '{title}' discarded — valid only if forced/random discard or post-turn excess."
            )
    elif mode_low == "combat" and cat and cat not in ("combat", "home"):
        violations.append(f"Rule 11: Card '{title}' ({raw_cat}) cannot be played via `--as combat`.")
    elif mode_low == "response" and cat and cat not in ("response", "home"):
        violations.append(f"Rule 11: Card '{title}' ({raw_cat}) cannot be played via `--as response`.")
    elif mode_low == "event" and cat == "combat":
        violations.append(f"Rule 11: Combat card '{title}' may NEVER be played as an Event.")
    elif mode_low == "event" and cat == "mandatory" and cp_val not in (None, 0, "0"):
        notes.append(f"Mandatory Event '{title}' played via `--as event` (ensure both Event and CP are applied).")

    if mode_low not in ("cp", "mandatory"):
        violations.extend(validate_cp_posthoc(runtime, p))

    if not violations:
        cp_s = f" ({cp_val} CP)" if cp_val is not None else ""
        notes.append(f"{p} {mode_low or 'play'} '{title}'{cp_s}; hand had {len(hand_pieces or [])} card(s)")
    return make_validation(violations, warnings, notes)


def validate_refo_posthoc(
    refo_info: dict,
    power: str,
    space: str,
    *,
    is_counter: bool = False,
    debater_bonus: Optional[str] = None,
    cp_cost: int = 0,
    runtime: Optional[dict] = None,
) -> dict:
    """Post-hoc Rule 18.3/18.4 validation after a Reformation or Counter-Reformation attempt."""
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    p = normalize_power(power) or power
    sp_name = (refo_info or {}).get("space") or space
    kind_lbl = "Counter-Reformation" if is_counter else "Reformation"

    if refo_info is not None and not refo_info.get("eligible"):
        violations.append(
            str(refo_info.get("eligibilityError") or f"Rule 18: {sp_name} is not eligible for {kind_lbl}.")
        )
    if cp_cost < 0:
        violations.append("Invalid negative CP cost.")
    if debater_bonus:
        db_map = debater_bonus_map()
        if norm_key(debater_bonus) not in db_map:
            warnings.append(f"Debater '{debater_bonus}' not found in tables.json debater registry.")
        else:
            notes.append(f"debater bonus: {debater_bonus}")

    violations.extend(validate_cp_posthoc(runtime, p))
    if not violations:
        cp_s = f" ({cp_cost} CP)" if cp_cost else ""
        notes.append(f"{kind_lbl} at {sp_name}{cp_s}")
    return make_validation(violations, warnings, notes)


def validate_debate_posthoc(
    lang_zone: str,
    att_side: str,
    attacker: dict,
    defender: dict,
    *,
    cp_cost: int = 0,
    runtime: Optional[dict] = None,
    round2: bool = False,
) -> dict:
    """Post-hoc Rule 18.5 validation for a Theological Debate."""
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    p = normalize_power(att_side) or att_side
    z_norm = norm_key(lang_zone)

    if p not in ("Papacy", "Protestant"):
        violations.append(f"Rule 18.5: Debate attacker must be Papacy or Protestant (got '{att_side}').")
    if z_norm not in ("german", "french", "english"):
        violations.append(f"Rule 18.5: Invalid debate language zone '{lang_zone}'.")

    att_name = str((attacker or {}).get("name") or "attacker")
    def_name = str((defender or {}).get("name") or "defender")
    att_is_his_luther = (p == "Protestant" and z_norm == "german" and norm_key(att_name) == "luther")
    if (attacker or {}).get("committed") and not round2 and not att_is_his_luther:
        violations.append(f"Rule 18.5: Attacking debater '{att_name}' must be uncommitted.")
    if (attacker or {}).get("excommunicated") and not att_is_his_luther:
        violations.append(f"Rule 18.5: Excommunicated debater '{att_name}' cannot initiate a debate.")
    if (defender or {}).get("excommunicated") and z_norm != "german":
        violations.append("Rule 21.1: Excommunicated Luther can only substitute in German zone debates.")

    expected_rel = {"german": "Lutheran", "french": "Calvinist", "english": "Anglican"}.get(z_norm)
    def_is_r2_bullinger = bool(round2 and p == "Papacy" and norm_key(def_name) == "bullinger")
    att_is_r2_bullinger = bool(round2 and p == "Protestant" and norm_key(att_name) == "bullinger")
    if p == "Papacy" and expected_rel and (defender or {}).get("religion") and defender.get("religion") != expected_rel and not def_is_r2_bullinger:
        violations.append(f"Rule 18.5: Defender '{def_name}' ({defender.get('religion')}) does not match {lang_zone} zone ({expected_rel}).")
    elif p == "Protestant":
        if (defender or {}).get("religion") and defender.get("religion") != "Catholic":
            violations.append(f"Rule 18.5: Papal defender '{def_name}' must be Catholic.")
        if expected_rel and (attacker or {}).get("religion") and attacker.get("religion") != expected_rel and not att_is_r2_bullinger:
            violations.append(f"Rule 18.5: Attacker '{att_name}' ({attacker.get('religion')}) does not match {lang_zone} zone ({expected_rel}).")

    for deb in (attacker or {}, defender or {}):
        if deb.get("committed"):
            continue
        eff = (deb.get("meta") or {}).get("debateEffect") or {}
        if eff.get("ignoreLossOn56") or norm_key(deb.get("name") or "") == "campeggio":
            warnings.append("Campeggio active: if Papacy loses, roll 1d6 (5-6 ignores result).")
        if eff.get("winnerBonusFlip") or norm_key(deb.get("name") or "") == "aleander":
            notes.append("Aleander active: winner flips +1 extra space.")

    if cp_cost < 0:
        violations.append("Invalid negative CP cost.")
    violations.extend(validate_cp_posthoc(runtime, p))
    if not violations:
        notes.append(f"{lang_zone} debate: {att_name} vs {def_name}")
    return make_validation(violations, warnings, notes)


def validate_piracy_posthoc(
    live_map: dict,
    map_json: dict,
    sea_zone: str,
    target: str,
    piracy_info: dict,
    *,
    global_props: Optional[dict] = None,
    runtime: Optional[dict] = None,
) -> dict:
    """Post-hoc Rule 16.4 validation for Ottoman Piracy."""
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    target_p = normalize_power(target) or target
    sz_name = (piracy_info or {}).get("seaZone") or sea_zone

    if int((piracy_info or {}).get("corsairs") or 0) <= 0:
        violations.append(f"Rule 16.4: Ottoman has no corsairs in {sz_name} to initiate piracy.")

    port_ctrls = (piracy_info or {}).get("portControllers") or []
    if target_p not in port_ctrls:
        violations.append(
            f"Rule 16.4: {target_p} controls no port adjacent to {sz_name} (adjacent controllers: {', '.join(port_ctrls) or 'none'})."
        )

    if global_props is not None and "BarbaryPirates" in global_props:
        bp = global_props.get("BarbaryPirates")
        if str(bp).strip().lower() in ("false", "0", "no", ""):
            violations.append("Rule 16.4: Global property BarbaryPirates is False — Ottoman cannot initiate piracy until Barbary Pirates has been played.")

    # Check Piracy markers on live_map (Rule 16.4: max 4/turn, max 1/sea zone/turn)
    piracy_markers = 0
    piracy_in_zone = False
    for pc in (live_map or {}).get("pieces") or []:
        if pc.get("deck"):
            continue
        disp = piece_display_name(pc).lower()
        bn = str(pc.get("basicName") or "").lower()
        zn = str(pc.get("zone") or "")
        loc = str(pc.get("location") or "")
        if ("piracy" in disp or "piracy" in bn) and "haven" not in disp and "haven" not in bn and norm_key(zn) != "ottoman piracy":
            piracy_markers += 1
            if norm_key(zn) == norm_key(sz_name) or norm_key(loc) == norm_key(sz_name):
                piracy_in_zone = True
    if piracy_in_zone:
        violations.append(f"Rule 16.4: {sz_name} already has a Piracy marker this turn (max 1 piracy per sea zone per turn).")
    if piracy_markers >= 4:
        violations.append(f"Rule 16.4: {piracy_markers} Piracy markers already on Map (max 4 per turn).")

    violations.extend(validate_cp_posthoc(runtime, "Ottoman"))
    if not violations:
        notes.append(f"Rule 16.4 Piracy in {sz_name} vs {target_p} (Piracy VP={piracy_info.get('currentPiracyVP', 0)}/10)")
    return make_validation(violations, warnings, notes)


def validate_diplo_mark_posthoc(
    live_map: dict,
    power_a: str,
    power_b: str,
    mode: str,
    *,
    sl_active: bool = False,
) -> dict:
    """Post-hoc Rule 9 / Rule 21.6 validation for Diplomacy grid marker updates."""
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    a = normalize_power(power_a) or power_a
    b = normalize_power(power_b) or power_b
    m = (mode or "").strip().lower()

    reg, _zone = diplomacy_region_name(a, b)
    if not reg:
        violations.append(f"Rule 9: No Diplomacy grid box exists for {a} and {b}.")
        return make_validation(violations, warnings, notes)

    diplo = DiplomacyState.from_map(live_map or {})
    pair = {a, b}

    if m == "ally":
        if pair == {"Papacy", "Ottoman"}:
            violations.append("Rule 9.2: Papacy and Ottoman may NEVER become allies.")
        if pair == {"Papacy", "Hapsburgs"}:
            notes.append("Rule 9.2: Papacy may not ally with Hapsburgs if Papacy granted Henry VIII's divorce this turn.")
        if diplo.are_at_war(a, b):
            violations.append(f"Rule 9.2: {a} and {b} are currently At War — must clear war/make peace before forming an alliance.")
        for mp in (a, b):
            if mp in MINOR_POWERS:
                prev = diplo.major_controller(mp)
                other = b if mp == a else a
                if prev != mp and prev != other:
                    warnings.append(f"Minor power {mp} already has Allied marker with {prev} (replace or use `./his activate-minor`).")
    elif m == "war":
        if not sl_active and "Protestant" in pair:
            if "Hapsburgs" in pair or "Papacy" in pair:
                warnings.append("Rule 9.6 / 21.6: Protestant war with Hapsburgs/Papacy activates the Schmalkaldic League.")
            else:
                violations.append(f"Rule 9.6 / 21.6: Cannot declare war involving Protestant before Schmalkaldic League ({a} vs {b}).")
        if diplo.are_allied(a, b):
            violations.append(f"Rule 9.6: {a} and {b} are currently Allied — cannot declare war on a current ally.")
        for mp in (a, b):
            if mp in MINOR_POWERS:
                maj = diplo.major_controller(mp)
                if maj != mp:
                    violations.append(f"Rule 9.6: {mp} is allied to {maj} — DOW must target {maj} instead.")
    elif m == "clear":
        if sl_active and "Protestant" in pair and ("Hapsburgs" in pair or "Papacy" in pair):
            violations.append("Rule 9.1 / 9.3: Protestant may never end wars with Hapsburgs or Papacy triggered by Schmalkaldic League.")

    if not violations:
        notes.append(f"Diplomacy {reg}: {m or 'update'}")
    return make_validation(violations, warnings, notes)


def validate_activate_minor_posthoc(
    live_map: dict,
    map_json: dict,
    minor: str,
    by_power: str,
    *,
    deactivate: bool = False,
) -> dict:
    """Post-hoc Rule 22 validation for activating or deactivating a minor power ally."""
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    m = normalize_power(minor) or minor
    p = normalize_power(by_power) or by_power

    if m not in MINOR_POWERS:
        violations.append(f"Unknown minor power '{minor}'.")
        return make_validation(violations, warnings, notes)
    if p not in MAJOR_POWERS:
        violations.append(f"Major power required for minor activation (got '{by_power}').")
        return make_validation(violations, warnings, notes)

    reg, _zone = diplomacy_region_name(p, m)
    if not reg:
        violations.append(f"Rule 22: {p} cannot form an alliance with {m} (no Diplomacy box).")
        return make_validation(violations, warnings, notes)

    diplo = DiplomacyState.from_map(live_map or {})
    if not deactivate:
        prev = diplo.major_controller(m)
        direct_war = any({p, m} == set(wp) for wp in diplo._war_pairs)
        if prev != m and prev != p:
            notes.append(f"Rule 22.2/22.4 transfer: cleared {m} alliance from {prev} -> {p} (ends inherited war)")
            if direct_war:
                notes.append(f"Rule 22.2 Step 5: cleared At War marker in '{reg}'")
        elif direct_war:
            violations.append(f"Rule 9.2 / 22.2: {p} cannot activate {m} while directly At War with {m}.")
        if m == "Hungary":
            notes.append("Rule 22.5: Verify Hungary/Bohemia activation trigger (Ottoman defeat of Hungary or Hapsburg natural ally).")
    else:
        notes.append(f"Deactivated {m} from {p}")

    k_sp, nk_sp = minor_power_spaces(m, map_json)
    if not violations:
        notes.append(f"{m} spaces ({len(k_sp)} key, {len(nk_sp)} non-key)")
    return make_validation(violations, warnings, notes)


def validate_track_posthoc(
    track_key: str,
    cur_val: int,
    new_val: int,
    power: str,
    *,
    global_props: Optional[dict] = None,
    cp_cost: int = 0,
    runtime: Optional[dict] = None,
) -> dict:
    """Post-hoc validation for Power Cards tracks (St. Peter's, Translations/Bibles, Chateaux, Piracy)."""
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    p = normalize_power(power) or power
    tk = norm_key(track_key).replace(" ", "-").replace("_", "-")

    if new_val < 0:
        violations.append(f"Track '{track_key}' cannot be negative ({new_val}).")
    if cp_cost < 0:
        violations.append("Invalid negative CP cost.")

    if tk in ("chateaux", "chateau", "chateaux-vp") and p in MAJOR_POWERS and p != "France":
        warnings.append(f"Chateaux track adjusted by {p} (normally France).")
    elif tk in ("piracy", "piracy-vp") and p in MAJOR_POWERS and p != "Ottoman":
        warnings.append(f"Piracy VP track adjusted by {p} (normally Ottoman).")
    elif tk in ("stpeters-cp", "stpeters-vp", "st-peters-cp", "st-peters-vp") and p in MAJOR_POWERS and p != "Papacy":
        warnings.append(f"St. Peter's track adjusted by {p} (normally Papacy).")
    elif tk.endswith("-nt") or tk.endswith("-bible"):
        if p in ("Ottoman", "Papacy"):
            warnings.append(f"Translation track '{track_key}' adjusted by {p} (normally Protestant/England).")

    if tk in ("stpeters-cp", "st-peters-cp") and new_val >= 5:
        notes.append("Rule 18.7: St. Peter's reached 5 CP -> roll over to +1 St. Peter's VP (max 5 VP).")
    elif tk.endswith("-nt") and new_val == 6 and cur_val < 6:
        notes.append("Rule 18.6: New Testament completed (6/6) — trigger Reformation attempts.")
    elif tk.endswith("-bible") and new_val == 10 and cur_val < 10:
        notes.append("Rule 18.6: Full Bible completed (10/10) — trigger Reformation attempts + +1 VP.")

    if tk.endswith("-bible") and new_val > cur_val and global_props is not None:
        lang_prefix = tk.split("-", 1)[0].capitalize()
        nt_prop = f"{lang_prefix}NTCP"
        if nt_prop in global_props and int(global_props.get(nt_prop) or 0) < 6:
            violations.append(
                f"Rule 18.1: Cannot advance {lang_prefix} Full Bible until {lang_prefix} New Testament is complete "
                f"({nt_prop}={global_props.get(nt_prop)}/6)."
            )

    if global_props and tk in ("piracy", "piracy-vp") and int(global_props.get("PiracyVP") or 0) > 10:
        violations.append("Rule 16.4: Piracy VP cannot exceed 10.")

    violations.extend(validate_cp_posthoc(runtime, p))
    if not violations and not notes:
        notes.append(f"track {track_key}: {cur_val} -> {new_val}")
    return make_validation(violations, warnings, notes)


def validate_capture_key_posthoc(
    decoded: dict,
    space: str,
    by_power: str,
) -> dict:
    """Post-hoc Rule 12.2 / 15 validation for Key capture."""
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    p = normalize_power(by_power) or by_power
    sp = (decoded or {}).get(space)
    if sp is None:
        sk = norm_key(space)
        sp = next((v for k, v in (decoded or {}).items() if norm_key(k) == sk), None)

    if sp is None:
        violations.append(f"Unknown space '{space}'.")
        return make_validation(violations, warnings, notes)

    if not sp.get("key"):
        violations.append(f"{sp['name']} is not a Key space (use `./his flip` instead).")
    if p not in POWERS:
        violations.append(f"Unknown power '{by_power}'.")
    else:
        enemy_owners = sorted({u["owner"] for u in sp.get("landUnits") or [] if u.get("owner") and u["owner"] != p})
        own_units = sum(int(u.get("count") or 0) for u in sp.get("landUnits") or [] if u.get("owner") == p)
        if enemy_owners and own_units == 0:
            warnings.append(
                f"Verify Rule 12.2 / 15: {sp['name']} has enemy units ({', '.join(enemy_owners)}) and no {p} units."
            )
    if not violations:
        notes.append(f"Key {sp['name']} control -> {p}")
    return make_validation(violations, warnings, notes)


def validate_unrest_posthoc(
    decoded: dict,
    space: str,
    power: str,
    *,
    clear: bool = True,
    cp_cost: int = 0,
    runtime: Optional[dict] = None,
) -> dict:
    """Post-hoc Rule 12.4 validation for clearing or adding Unrest."""
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    p = normalize_power(power) or power
    sp = (decoded or {}).get(space)
    if sp is None:
        sk = norm_key(space)
        sp = next((v for k, v in (decoded or {}).items() if norm_key(k) == sk), None)

    if sp is None:
        violations.append(f"Unknown space '{space}'.")
        return make_validation(violations, warnings, notes)

    if cp_cost < 0:
        violations.append("Invalid negative CP cost.")

    if clear and p in MAJOR_POWERS:
        in_space = any(u.get("owner") == p for u in sp.get("landUnits") or [])
        prot_home = (p == "Protestant" and sp.get("home") == "Protestant")
        adj_friendly = False
        adj_enemy = False
        for adj in sp.get("roads") or []:
            asp = (decoded or {}).get(adj)
            if not asp:
                continue
            for u in asp.get("landUnits") or []:
                if u.get("owner") == p:
                    adj_friendly = True
                elif u.get("owner") and u["owner"] != p:
                    adj_enemy = True
        if not in_space and not prot_home and not (adj_friendly and not adj_enemy):
            warnings.append(
                f"Rule 12.4: {p} has no land units in {sp['name']} or uncontested road-adjacent space — verify Event exception."
            )
        if sp.get("key"):
            notes.append(f"Rule 12.4: If {sp['name']} is a Key, also clear its Unrest marker on {sp['controller']}'s Power Card.")

    violations.extend(validate_cp_posthoc(runtime, p))
    if not violations and not notes:
        notes.append(f"Rule 12.4 unrest {'clear' if clear else 'add'} at {sp['name']}")
    return make_validation(violations, warnings, notes)
