"""Non-military gameplay action subcommands (cards, religion, diplomacy, tracks, primitives)."""

from __future__ import annotations

import argparse
import json
import re
import secrets
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

from his_cli.domain import (
    LEADER_OWNERS,
    MINOR_POWERS,
    NAVAL_LEADERS,
    POWERS,
    TRANSLATION_DEBATERS,
    DiplomacyState,
    compute_chateau_plan,
    compute_pregnancy_plan,
    decode_spaces,
    diplomacy_region_name,
    evaluate_chateau_roll,
    evaluate_pregnancy_roll,
    extract_active_debaters,
    extract_rulers,
    get_space_lookup,
    is_leader_piece,
    is_schmalkaldic_active,
    load_map_json,
    lookup_dow_cost,
    make_validation,
    minor_power_spaces,
    piece_display_name,
    plan_key_capture,
    resolve_space_name,
    space_has_jesuit,
    space_is_fortified,
    validate_activate_minor_posthoc,
    validate_capture_key_posthoc,
    validate_debate_posthoc,
    validate_diplo_mark_posthoc,
    validate_flip_posthoc,
    validate_move_posthoc,
    validate_play_posthoc,
    validate_track_posthoc,
    validate_unrest_posthoc,
)
from his_cli.infra import (
    MAJOR_POWERS,
    default_impulse_ledger,
    http_get_json,
    http_post_json,
    http_request_status,
    norm_key,
    normalize_power,
    normalize_role,
    post_act_silent,
    record_combat_card,
    record_impulse_card,
    record_impulse_cp,
    roll_vassal_dice,
    split_csv_args,
    update_impulse_runtime,
)

from .context import (
    CliContext,
    SubparserAdder,
    build_destination_payload,
    check_cp_precondition,
    check_phase_and_turn_block,
    deploy_electorate_if_needed,
    emit_override_audit,
    enforce_power_ownership,
    fetch_commands_by_id,
    format_cp_summary,
    is_gm_caller,
    load_runtime_optional,
    match_hand_card,
    post_batch,
    print_blockers_and_fail,
    print_validation_lines,
    resolve_actor,
    resolve_override,
    resolve_override_values,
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


# ==================== Card Play & Hand Actions ====================

def _card_play_effects(info: dict, mode: str, side: str) -> dict:
    """Derive scoped CDG event effects, allowed phases, refo attempts, and deck draw budget from card metadata."""
    title_k = norm_key(info.get("title") or "")
    text_raw = str(info.get("text") or "")
    text_l = text_raw.lower()

    event_effects: List[str] = []
    refo_attempts = 0
    refo_zone: Optional[str] = None
    refo_bonus_dice = 0
    draw_allowed = 0
    allowed_phases: Tuple[str, ...] = ("action",)
    turn_event_key: Optional[str] = None

    if mode in ("event", "mandatory"):
        if "patron of the arts" in title_k:
            event_effects.append("patron_of_the_arts")
        elif "six wives" in title_k:
            event_effects.append("six_wives")
        elif "holy roman emperor" in title_k:
            event_effects.append("holy_roman_emperor")
        elif "leipzig debate" in title_k:
            event_effects.append("leipzig_debate")
        elif "papal bull" in title_k:
            event_effects.append("papal_bull")
            allowed_phases = ("diplomacy", "action")
        elif "here i stand" in title_k:
            event_effects.append("here_i_stand")
            draw_allowed = 1
        elif "spring preparations" in title_k:
            event_effects.append("spring_preparations")
            allowed_phases = ("spring", "action")
            turn_event_key = "springPreparations"
        elif "venetian informant" in title_k:
            event_effects.append("venetian_informant")
            allowed_phases = ("spring", "action")
        elif "augsburg confession" in title_k:
            event_effects.append("augsburg_confession")
            turn_event_key = "augsburgConfession"
        elif "smallpox" in title_k:
            event_effects.append("smallpox")
        elif "mercator" in title_k:
            event_effects.append("mercator")
        elif "sebastian cabot" in title_k:
            event_effects.append("sebastian_cabot")
        elif "95 theses" in title_k:
            event_effects.append("95_theses")
            refo_attempts = 5
            refo_zone = "German"
            refo_bonus_dice = 1
        elif "calvin" in title_k and "institute" in title_k:
            refo_attempts = 5
            refo_zone = "French"
            refo_bonus_dice = 1
        elif "defender of the faith" in title_k:
            refo_attempts = 3
            refo_zone = "All"
            if side == "England":
                draw_allowed = 1
        elif "dissolution of the monasteries" in title_k:
            refo_attempts = 3
            refo_zone = "English"
            if side == "England":
                draw_allowed = 2
        elif any(k in title_k for k in ("papal inquisition", "spanish inquisition", "anabaptists")):
            event_effects.append("direct_religion_flip")

        if refo_attempts == 0:
            m_refo = re.search(
                r"makes?\s+(\d+)\s+(?:Counter[\s-]Reformation|Reformation)\s+attempts?",
                text_raw,
                re.IGNORECASE,
            )
            if m_refo:
                refo_attempts = int(m_refo.group(1))
                if "german language zone" in text_l:
                    refo_zone = "German"
                elif "french language zone" in text_l:
                    refo_zone = "French"
                elif "english language zone" in text_l or "english home spaces" in text_l:
                    refo_zone = "English"
                elif "all language zones" in text_l:
                    refo_zone = "All"

        if draw_allowed == 0:
            m_dr = re.search(r"draw\s+(\d+)\s+(?:extra\s+)?cards?\s+from\s+(?:the\s+)?deck", text_raw, re.IGNORECASE)
            if m_dr:
                draw_allowed = min(2, int(m_dr.group(1)))
            elif re.search(r"draw\s+(?:a|1)\s+(?:extra\s+)?card\s+from\s+(?:the\s+)?deck", text_raw, re.IGNORECASE):
                draw_allowed = 1
            elif "draw 2 cards" in text_l:
                draw_allowed = 2
            elif "draw 1 card" in text_l or "draw a card" in text_l:
                draw_allowed = 1
    elif mode == "response":
        if "wartburg" in title_k:
            event_effects.append("the_wartburg")
            turn_event_key = "wartburgBlockedDebates"
        elif "here i stand" in title_k:
            event_effects.append("here_i_stand")
            draw_allowed = 1
        elif "professional rowers" in title_k:
            event_effects.append("professional_rowers")
        elif "foul weather" in title_k:
            event_effects.append("foul_weather")
        elif "gout" in title_k:
            event_effects.append("gout")
        elif "halley" in title_k:
            event_effects.append("halleys_comet")

    return {
        "eventEffects": event_effects,
        "refoAttempts": refo_attempts,
        "refoZone": refo_zone,
        "refoBonusDice": refo_bonus_dice,
        "drawAllowed": draw_allowed,
        "allowedPhases": allowed_phases,
        "turnEventKey": turn_event_key,
    }


def _apply_turn_event_flag(rt: dict, turn_event_key: Optional[str], side: str) -> None:
    """Persist turn-scoped event flags into `runtime['turnEvents']`."""
    if not turn_event_key:
        return
    te = rt.setdefault("turnEvents", {})
    if turn_event_key == "springPreparations":
        lst = list(te.get("springPreparations") or [])
        if side not in lst:
            lst.append(side)
        te["springPreparations"] = lst
    else:
        te[turn_event_key] = True


def _auto_commit_luther_for_wartburg(ctx: CliContext) -> Optional[str]:
    """If Luther is active & uncommitted on Religion, commit him for `#37 The Wartburg`."""
    try:
        rel_map = http_get_json(ctx.base_url, "/api/map", {"name": "Religion", "viewer": ctx.viewer, "includeCommands": "true"})
    except Exception:
        return None
    for pc in rel_map.get("pieces") or []:
        props = pc.get("properties") or {}
        if "DebateVal" not in props:
            continue
        dname = str(pc.get("basicName") or pc.get("name") or "")
        if norm_key(dname) != "luther":
            continue
        loc = str(pc.get("location") or "")
        if loc == "offboard" or "excomm" in loc.lower() or "burn" in loc.lower():
            return None
        comm = str(props.get("Commitment") or pc.get("name") or "")
        if comm.lower().startswith("comm"):
            return "Luther already committed"
        cmds = [str(c.get("name") or "") for c in (pc.get("commands") or []) if c.get("name")]
        commit_cmd = next((c for c in cmds if norm_key(c) == "commit"), "Commit")
        http_post_json(
            ctx.base_url,
            "/api/pieces/command",
            {"pieceId": pc["id"], "command": commit_cmd, "actor": "Protestant", "viewer": ctx.viewer},
        )
        return "Committed Luther on Religion board (The Wartburg)"
    return None


def _place_dow_war_marker(ctx: CliContext, a: str, b: str, actor: str) -> Optional[str]:
    """Place an `At War` marker between `a` and `b` on the Diplomacy grid (clearing prior markers)."""
    region, _zone = diplomacy_region_name(a, b)
    if not region:
        return None
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    actions: List[dict] = []
    for p in live_map.get("pieces") or []:
        if str(p.get("location") or "") == region:
            bn = str(p.get("basicName") or p.get("name") or "")
            if bn in ("At War", "Allied"):
                actions.append({"op": "delete", "pieceId": p["id"], "actor": actor})
    actions.append({"op": "spawn", "slot": "At War", "map": "Map", "region": region, "actor": actor})
    post_batch(ctx, actions, actor=actor)
    return region


def execute_play_card(
    ctx: CliContext,
    *,
    card: str,
    mode: Optional[str] = None,
    give: Optional[str] = None,
    dow: Optional[str] = None,
    react: bool = False,
    announce: str = "",
    to: Optional[List[str]] = None,
    label: str = "",
    include_halleys: bool = False,
    explicit_actor: Optional[str] = None,
    override: Optional[str] = None,
    force: bool = False,
    dry_run: bool = False,
) -> Tuple[int, Optional[dict]]:
    """Core card-play handler shared by `./his play` and `./his respond --card`."""
    eff_force, _free, override_reason = resolve_override_values(ctx, override=override, force=force)
    actor = (
        (normalize_role(explicit_actor) or normalize_power(explicit_actor) or str(explicit_actor))
        if explicit_actor
        else (ctx.actor or ctx.caller_role or "GM")
    )
    side = ctx.caller_role if (ctx.caller_role in MAJOR_POWERS) else (actor if actor in MAJOR_POWERS else (ctx.viewer if ctx.viewer in MAJOR_POWERS else None))
    if not side or side not in MAJOR_POWERS:
        print("ERROR: Specify a Major Power via HIS_ROLE or --actor <Power>.", file=sys.stderr)
        return 2, None
    if not is_gm_caller(ctx) and explicit_actor:
        exp_p = normalize_role(explicit_actor) or explicit_actor
        if exp_p != ctx.caller_role:
            raise PermissionError(
                f"Fog-of-war guardrail: {ctx.caller_role} cannot play cards from {exp_p}'s private hand "
                "(use `./his transfer-random` for blind random steals/discards)."
            )

    hand_resp = http_get_json(ctx.base_url, "/api/hand", {"side": side, "viewer": ctx.viewer})
    pieces = hand_resp.get("pieces") or []
    matched = match_hand_card(card, pieces)
    info = matched["info"]
    pc = matched["piece"]
    cmds = info["commands"]
    rt_pre = load_runtime_optional(ctx, ignore_errors=True)

    if give:
        target_p = normalize_role(give)
        if not target_p or target_p not in MAJOR_POWERS:
            print(f"ERROR: Unknown --give power '{give}'.", file=sys.stderr)
            return 2, None
        if target_p == side:
            print(f"ERROR: {side} cannot give a card to itself.", file=sys.stderr)
            return 2, None
        give_cmd = next((c for c in cmds if "give" in c.lower() and target_p.lower()[:4] in c.lower()), None)
        if not give_cmd:
            print(f"ERROR: No 'Give to {target_p}' command enabled on {info['title']} (available: {cmds}).", file=sys.stderr)
            return 2, None
        if dry_run:
            print(f"[DRY-RUN] {side}: {give_cmd} on #{info['number']} {info['title']} ({pc['id']})")
            return 0, {"side": side, "mode": "give", "info": info, "piece": pc, "dryRun": True}
        if not is_gm_caller(ctx) and not eff_force:
            give_blockers: List[str] = []
            if rt_pre is not None and not rt_pre.get("diplomacyOpen"):
                give_blockers.append(
                    "Rule 9.1: Cards may only be given during an open Diplomacy Negotiation Segment "
                    "(diplomacyOpen=true; pass --override \"<reason>\" if authorized by an event)."
                )
            if norm_key(info.get("category") or "") == "home":
                give_blockers.append(f"Rule 9.1: Home Card '{info['title']}' cannot be given to another power.")
            if give_blockers:
                return print_blockers_and_fail(give_blockers), None
        resp = http_post_json(
            ctx.base_url,
            "/api/pieces/command",
            {"pieceId": pc["id"], "command": give_cmd, "actor": side, "viewer": ctx.viewer},
        )
        emit_override_audit(ctx, "play --give", override_reason, power=side, dry_run=bool(dry_run))
        rt = load_runtime_optional(ctx)
        val = validate_play_posthoc(side, info, "give", pieces, runtime=rt)
        if ctx.as_json:
            print(json.dumps({**resp, "validation": val}, indent=2))
        else:
            print(f"{side} gave #{info['number']} {info['title']} -> {target_p} via '{give_cmd}'")
            print_validation_lines(val)
        return 0, {"side": side, "mode": "give", "info": info, "piece": pc, "target": target_p, "response": resp}

    eff_mode = (mode or "").strip().lower()
    if not eff_mode:
        print("ERROR: Specify --as <cp|event|mandatory|combat|response|discard> or --give <Power>.", file=sys.stderr)
        return 2, None

    if eff_mode == "discard":
        disc_cmd = next((c for c in cmds if "discard" in c.lower()), None)
        if dry_run:
            print(f"[DRY-RUN] {side}: discard #{info['number']} {info['title']} ({pc['id']})")
            return 0, {"side": side, "mode": "discard", "info": info, "piece": pc, "dryRun": True}
        pre_val = validate_play_posthoc(side, info, eff_mode, pieces, runtime=rt_pre)
        if not eff_force and not is_gm_caller(ctx) and pre_val["violations"]:
            return print_blockers_and_fail(pre_val["violations"], pre_val["warnings"]), None
        if disc_cmd:
            resp = http_post_json(
                ctx.base_url,
                "/api/pieces/command",
                {"pieceId": pc["id"], "command": disc_cmd, "actor": side, "viewer": ctx.viewer},
            )
        else:
            resp = http_post_json(
                ctx.base_url,
                "/api/pieces/move",
                {"pieceId": pc["id"], "deck": "Discard Pile", "actor": side, "viewer": ctx.viewer},
            )
        emit_override_audit(ctx, "play --as discard", override_reason, power=side, dry_run=bool(dry_run))
        rt = load_runtime_optional(ctx)
        val = validate_play_posthoc(side, info, eff_mode, pieces, runtime=rt)
        if ctx.as_json:
            print(json.dumps({**resp, "validation": val}, indent=2))
        else:
            print(f"{side} discarded #{info['number']} {info['title']} ({info['cp']} CP)")
            print_validation_lines(val)
        return 0, {"side": side, "mode": "discard", "info": info, "piece": pc, "response": resp}

    def find_cmd(needles: Tuple[str, ...]) -> Optional[str]:
        for nd in needles:
            for c in cmds:
                if nd in c.lower():
                    return c
        return None

    chosen_cmd: Optional[str] = None
    if eff_mode == "cp":
        chosen_cmd = find_cmd(("play for cp", "cp"))
    elif eff_mode == "mandatory":
        chosen_cmd = find_cmd(("play mandatory", "mandatory"))
    elif eff_mode == "event":
        chosen_cmd = find_cmd(("play as event", "play mandatory", "event"))
    elif eff_mode == "combat":
        chosen_cmd = find_cmd(("play as combat", "combat"))
    elif eff_mode == "response":
        chosen_cmd = find_cmd(("play as response", "response"))
    else:
        print(f"ERROR: Unknown --as mode '{eff_mode}'. Choose: cp, event, mandatory, combat, response, discard.", file=sys.stderr)
        return 2, None

    if not chosen_cmd:
        print(
            f"ERROR: Command for --as {eff_mode} not enabled on #{info['number']} {info['title']} (available: {cmds}).",
            file=sys.stderr,
        )
        return 2, None

    effects = _card_play_effects(info, eff_mode, side)
    dow_target: Optional[str] = None
    if dow:
        dow_target = normalize_power(dow)
        if not dow_target:
            print(f"ERROR: Unknown --dow power '{dow}'.", file=sys.stderr)
            return 2, None
        if eff_mode != "event":
            print("ERROR: `--dow <Power>` is only valid with `--as event` (e.g. `#3 Six Wives of Henry VIII`).", file=sys.stderr)
            return 2, None
        if "six_wives" in effects["eventEffects"] and not eff_force:
            if dow_target not in ("France", "Hapsburgs", "Scotland"):
                return print_blockers_and_fail([
                    f"Card #3 (Six Wives of Henry VIII): --dow target must be France, Hapsburgs, or Scotland (got '{dow_target}')."
                ]), None
        elif "six_wives" not in effects["eventEffects"] and not eff_force:
            return print_blockers_and_fail([
                f"`--dow` is built for '#3 Six Wives of Henry VIII' (not '{info['title']}'; pass --override \"<reason>\" to force)."
            ]), None

    if dry_run and not react:
        dow_s = f", DOW {dow_target} + 5 CP" if dow_target else ""
        print(f"[DRY-RUN] {side}: '{chosen_cmd}' on #{info['number']} {info['title']} ({info['cp']} CP{dow_s}, id={pc['id']})")
        return 0, {"side": side, "mode": eff_mode, "info": info, "piece": pc, "chosenCmd": chosen_cmd, "dryRun": True}

    pre_val = validate_play_posthoc(side, info, eff_mode, pieces, runtime=rt_pre)
    if not dry_run and not is_gm_caller(ctx) and not eff_force:
        pre_blockers: List[str] = list(pre_val["violations"])
        if eff_mode in ("cp", "event", "mandatory"):
            cur_phase = str((rt_pre or {}).get("phase") or "action").strip().lower()
            ph_blk = check_phase_and_turn_block(
                ctx,
                rt_pre,
                allowed_phases=effects["allowedPhases"],
                require_active=(cur_phase == "action"),
                what=f"play '{info['title']}' (--as {eff_mode})",
                force=eff_force,
            )
            if ph_blk:
                pre_blockers.append(ph_blk)
            if rt_pre is not None and cur_phase == "action":
                imp_pre = rt_pre.get("impulse") or {}
                if imp_pre.get("power") == side and imp_pre.get("card"):
                    pre_blockers.append(
                        f"Rule 11: {side} already played '{imp_pre['card']}' this impulse "
                        "(max 1 impulse card per impulse; use --as combat/response, finish with `./his next`, or pass --override)."
                    )
        if pre_blockers:
            return print_blockers_and_fail(pre_blockers, pre_val["warnings"]), None

    cat_norm = norm_key(info.get("category") or "")
    is_mandatory = (eff_mode == "mandatory") or (cat_norm == "mandatory")
    is_non_papal_home = (cat_norm == "home") and (side != "Papacy")
    already_cleared = bool(rt_pre and (rt_pre.get("impulse") or {}).get("eventReactCleared") == info["title"])
    need_auto_react = (
        (not is_gm_caller(ctx))
        and (not dry_run)
        and (eff_mode == "event")
        and (not is_mandatory)
        and (not is_non_papal_home)
        and (side != "Protestant")
        and bool(ctx.session_path and ctx.session)
        and (not already_cleared)
    )

    if (react and eff_mode in ("event", "mandatory")) or need_auto_react:
        announce_txt = announce or f"{side} plays {info['title']} as {'Mandatory Event' if is_mandatory else 'Event'}."
        react_label = label or f"{side} {info['title']}"
        rc_react, outcome = check_reactions(
            ctx,
            sender=side,
            trigger="event",
            to=list(to or []),
            mandatory=is_mandatory,
            non_papal_home=is_non_papal_home,
            include_halleys=bool(include_halleys),
            no_auto_targets=True,
            label=react_label,
            announce=announce_txt,
            dry_run=bool(dry_run),
            event_card=info["title"],
        )
        if rc_react != 0:
            return rc_react, None
        if dry_run:
            print(
                f"[DRY-RUN] {side}: after reaction gate (mandatory={is_mandatory}, nonPapalHome={is_non_papal_home}), "
                f"would execute '{chosen_cmd}' on #{info['number']} {info['title']} ({info['cp']} CP, id={pc['id']})"
            )
            return 0, {"side": side, "mode": eff_mode, "info": info, "piece": pc, "dryRun": True}
        if outcome in ("waiting", "escalated"):
            print(
                f"[HOLD] #{info['number']} '{info['title']}' NOT yet executed in VASSAL while reaction check resolves. "
                f"Once cleared, run: `./his play \"{info['title']}\" --as {eff_mode}` (or `--as discard` if canceled by The Wartburg)."
            )
            return 0, {"side": side, "mode": eff_mode, "info": info, "piece": pc, "held": True, "outcome": outcome}
    elif announce and not dry_run:
        ann = str(announce).strip()
        chat_msg = ann if ann.upper().startswith(("[ACT]", "[INFO]", "[LOG]")) else f"[ACT] {ann}"
        try:
            http_post_json(ctx.base_url, "/api/chat", {"actor": side, "message": chat_msg})
        except Exception as e:
            print(f"WARN: Could not post [ACT] VASSAL chat announcement: {e}", file=sys.stderr)

    resp = http_post_json(
        ctx.base_url,
        "/api/pieces/command",
        {"pieceId": pc["id"], "command": chosen_cmd, "actor": side, "viewer": ctx.viewer},
    )
    emit_override_audit(ctx, f"play --as {eff_mode}", override_reason, power=side, dry_run=bool(dry_run))

    # Home cards that grant 5 CP after their special Event effect
    event_seeded_cp: Optional[int] = None
    dow_region: Optional[str] = None
    luther_note: Optional[str] = None

    if eff_mode == "event":
        if "holy_roman_emperor" in effects["eventEffects"]:
            event_seeded_cp = 5
        elif "six_wives" in effects["eventEffects"] and dow_target:
            event_seeded_cp = 5
            dow_region = _place_dow_war_marker(ctx, side, dow_target, actor=side)
    elif eff_mode == "response" and "the_wartburg" in effects["eventEffects"]:
        luther_note = _auto_commit_luther_for_wartburg(ctx)

    if eff_mode in ("cp", "mandatory"):
        cp_val = int(info["cp"]) if info["cp"] is not None and str(info["cp"]).isdigit() else None

        def _rec_cp_card(rt: dict) -> dict:
            imp = record_impulse_card(
                rt,
                side,
                info["title"],
                cp_val,
                card_mode=eff_mode,
                event_effects=effects["eventEffects"],
                refo_attempts=effects["refoAttempts"],
                refo_zone=effects["refoZone"],
                refo_bonus_dice=effects["refoBonusDice"],
                draw_allowed=effects["drawAllowed"],
            )
            _apply_turn_event_flag(rt, effects["turnEventKey"], side)
            return imp

        update_impulse_runtime(ctx.session_path, ctx.session, _rec_cp_card)
    elif eff_mode == "event":
        def _rec_ev_card(rt: dict) -> dict:
            imp = record_impulse_card(
                rt,
                side,
                info["title"],
                event_seeded_cp,
                card_mode="event",
                event_effects=effects["eventEffects"],
                refo_attempts=effects["refoAttempts"],
                refo_zone=effects["refoZone"],
                refo_bonus_dice=effects["refoBonusDice"],
                draw_allowed=effects["drawAllowed"],
            )
            _apply_turn_event_flag(rt, effects["turnEventKey"], side)
            return imp

        update_impulse_runtime(ctx.session_path, ctx.session, _rec_ev_card)
    elif eff_mode in ("combat", "response"):
        def _rec_combat_card(rt: dict) -> dict:
            imp = record_combat_card(
                rt,
                side,
                info["title"],
                event_effects=effects["eventEffects"],
                draw_allowed=effects["drawAllowed"],
            )
            _apply_turn_event_flag(rt, effects["turnEventKey"], side)
            return imp

        update_impulse_runtime(ctx.session_path, ctx.session, _rec_combat_card)

    rt = load_runtime_optional(ctx)
    val = validate_play_posthoc(side, info, eff_mode, pieces, runtime=rt)
    res_obj = {
        "side": side,
        "mode": eff_mode,
        "info": info,
        "piece": pc,
        "chosenCmd": chosen_cmd,
        "response": resp,
        "seededCp": event_seeded_cp,
        "dowTarget": dow_target,
        "dowRegion": dow_region,
        "lutherNote": luther_note,
        "validation": val,
    }

    if ctx.as_json:
        print(json.dumps({**resp, "seededCp": event_seeded_cp, "dowTarget": dow_target, "lutherNote": luther_note, "validation": val}, indent=2))
        return 0, res_obj
    print(f"{side} executed '{chosen_cmd}' on #{info['number']} {info['title']} ({info['cp']} CP, logSeq=#{resp.get('logSeq', '?')})")
    if eff_mode in ("cp", "mandatory") and info["cp"] is not None:
        print(f"  Impulse CP budget initialized: {info['cp']} CP")
    elif event_seeded_cp is not None:
        if "holy_roman_emperor" in effects["eventEffects"]:
            print(f"  Impulse CP budget initialized: {event_seeded_cp} CP (relocate Charles V via `./his leader \"Charles V\" --to <space> [--with Alva]`)")
        elif dow_target:
            reg_s = f" in '{dow_region}'" if dow_region else ""
            print(f"  Declared war on {dow_target} (placed At War marker{reg_s}) & initialized {event_seeded_cp} CP budget!")
        else:
            print(f"  Impulse CP budget initialized: {event_seeded_cp} CP")
    if luther_note:
        print(f"  {luther_note}")
    if effects["refoAttempts"] > 0:
        z_s = f" in {effects['refoZone']} zone" if effects["refoZone"] else ""
        b_s = f" (+{effects['refoBonusDice']}d6)" if effects["refoBonusDice"] else ""
        print(f"  Event unlocked: {effects['refoAttempts']} free Reformation/CR attempt(s){z_s}{b_s}")
    for ln in resp.get("newLogLines") or []:
        print(f"  {ln}")
    print_validation_lines(val)
    return 0, res_obj


def cmd_play(args: argparse.Namespace, ctx: CliContext) -> int:
    rc, _res = execute_play_card(
        ctx,
        card=args.card,
        mode=getattr(args, "mode", None),
        give=getattr(args, "give", None),
        dow=getattr(args, "dow", None),
        react=bool(getattr(args, "react", False)),
        announce=str(getattr(args, "announce", "") or ""),
        to=list(getattr(args, "to", None) or []),
        label=str(getattr(args, "label", "") or ""),
        include_halleys=bool(getattr(args, "include_halleys", False)),
        explicit_actor=getattr(args, "actor", None),
        override=getattr(args, "override", None),
        force=bool(getattr(args, "force", False)),
        dry_run=bool(getattr(args, "dry_run", False)),
    )
    return rc


def cmd_draw(args: argparse.Namespace, ctx: CliContext) -> int:
    caller = ctx.caller_role
    is_gm = (caller == "GM") or (caller is None and norm_key(ctx.viewer) in ("gm", "omni"))
    force, _free, override_reason = resolve_override(args, ctx)

    target = normalize_role(args.to) if args.to else (caller if caller in MAJOR_POWERS else (ctx.viewer if ctx.viewer in MAJOR_POWERS else None))
    if not target or target not in MAJOR_POWERS:
        print("ERROR: Specify --to <MajorPower> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    if int(args.count) < 1:
        print("ERROR: Draw count must be >= 1.", file=sys.stderr)
        return 2

    if not is_gm and not force:
        if caller and target != caller:
            print(
                f"ERROR: Draw guardrail: {caller} may only draw cards into its own hand by default (pass --override \"<reason>\" if an event draws for {target}).",
                file=sys.stderr,
            )
            return 2
        if args.count > 2:
            print("ERROR: Standard Event draws are 1–2 cards (pass --override \"<reason>\" for larger event draws).", file=sys.stderr)
            return 2
        if norm_key(args.deck) != "cards":
            print("ERROR: Standard draws pull from the main 'Cards' deck (pass --override \"<reason>\" to override).", file=sys.stderr)
            return 2
        rt_pre = load_runtime_optional(ctx, ignore_errors=True)
        if rt_pre is not None and str(rt_pre.get("phase") or "action").strip().lower() == "action":
            imp = rt_pre.get("impulse") or {}
            allowed_n = int(imp.get("drawAllowed") or 0)
            card_mode = imp.get("cardMode")
            has_resp = any(c.get("power") == target for c in (imp.get("combatCards") or []))
            if not (allowed_n >= int(args.count) or card_mode in ("event", "mandatory", "response") or has_resp):
                return print_blockers_and_fail([
                    f"Rule 11 draw guardrail: {target} cannot self-draw {args.count} card(s) without an active card-draw Event/Chateau/Response effect this impulse (pass --override \"<reason>\")."
                ])

    actor = resolve_actor(args, ctx) if getattr(args, "actor", None) else (caller or target)
    res = http_post_json(
        ctx.base_url,
        "/api/decks/draw",
        {"deck": args.deck, "count": int(args.count), "toSide": target, "actor": actor, "viewer": ctx.viewer},
    )
    emit_override_audit(ctx, "draw", override_reason, power=caller or target)
    if not is_gm:
        def _dec_draw(rt: dict) -> None:
            imp = rt.get("impulse") or {}
            if int(imp.get("drawAllowed") or 0) > 0:
                imp["drawAllowed"] = max(0, int(imp["drawAllowed"]) - int(args.count))
                rt["impulse"] = imp

        update_impulse_runtime(ctx.session_path, ctx.session, _dec_draw)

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
    print_validation_lines(val)
    return 0


def cmd_retrieve(args: argparse.Namespace, ctx: CliContext) -> int:
    """Piece-ID-free retrieval of a card from `Discard Pile` into a player's hand (e.g. `#7 Here I Stand`)."""
    force, _free, override_reason = resolve_override(args, ctx)
    actor = resolve_actor(args, ctx)
    target = normalize_role(args.to) if getattr(args, "to", None) else (
        ctx.caller_role if ctx.caller_role in MAJOR_POWERS else (actor if actor in MAJOR_POWERS else None)
    )
    if not target or target not in MAJOR_POWERS:
        print("ERROR: Specify --to <MajorPower> (or run inside a Power AI pane).", file=sys.stderr)
        return 2
    if not is_gm_caller(ctx) and not force and target != ctx.caller_role:
        raise PermissionError(
            f"Fog-of-war guardrail: {ctx.caller_role} cannot retrieve cards directly into {target}'s hand."
        )

    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map"})
    discard_pieces: List[dict] = []
    for d in state.get("decks") or []:
        if str(d.get("name") or "") == "Discard Pile":
            discard_pieces = list(d.get("pieces") or [])
            break
    if not discard_pieces:
        print("ERROR: Discard Pile is empty (no cards available to retrieve).", file=sys.stderr)
        return 2

    try:
        matched = match_hand_card(args.card, discard_pieces)
    except ValueError as e:
        print(f"ERROR: {str(e).replace('in hand', 'in Discard Pile')}", file=sys.stderr)
        return 2
    info = matched["info"]
    pc = matched["piece"]

    if args.dry_run:
        if ctx.as_json:
            print(json.dumps({"dryRun": True, "card": info, "to": target, "pieceId": pc["id"]}, indent=2))
        else:
            print(f"[DRY-RUN] Retrieve #{info['number']} {info['title']} from Discard Pile -> {target} hand ({pc['id']})")
        return 0

    if not is_gm_caller(ctx) and not force:
        rt_pre = load_runtime_optional(ctx, ignore_errors=True)
        if rt_pre is not None and str(rt_pre.get("phase") or "action").strip().lower() == "action":
            imp = rt_pre.get("impulse") or {}
            effects = set(imp.get("eventEffects") or [])
            has_resp = any(c.get("power") == target for c in (imp.get("combatCards") or []))
            if not ("here_i_stand" in effects or imp.get("cardMode") in ("event", "mandatory", "response") or has_resp):
                return print_blockers_and_fail([
                    f"Rule 11 / Here I Stand guardrail: {target} cannot retrieve from Discard Pile without an active retrieval event "
                    "(e.g. 'Here I Stand') or `--override \"<reason>\"`."
                ])

    resp = http_post_json(
        ctx.base_url,
        "/api/pieces/move",
        {"pieceId": pc["id"], "map": target, "actor": actor, "viewer": ctx.viewer},
    )
    emit_override_audit(ctx, "retrieve", override_reason, power=target)
    post_act_silent(ctx.base_url, actor, f"{target} retrieved #{info['number']} {info['title']} from Discard Pile.")
    if ctx.as_json:
        print(json.dumps({"retrieved": info, "to": target, "response": resp}, indent=2))
        return 0
    print(f"Retrieved #{info['number']} {info['title']} ({info['cp']} CP) from Discard Pile -> {target} hand (logSeq=#{resp.get('logSeq', '?')}).")
    return 0


# ==================== Keys, Flips, Diplomacy, Minors, Tracks ====================

def cmd_capture_key(args: argparse.Namespace, ctx: CliContext) -> int:
    actor = resolve_actor(args, ctx)
    target_p = normalize_power(args.by) if args.by else (actor if actor in MAJOR_POWERS else None)
    if not target_p:
        print("ERROR: Specify --by <Power>.", file=sys.stderr)
        return 2

    force, _free, override_reason = resolve_override(args, ctx)
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    pc_map = (state.get("maps") or {}).get("Power Cards") or {}
    diplo = DiplomacyState.from_map(live_map)
    enforce_power_ownership(
        ctx, target_p, what="capture-key", diplo=diplo, allow_allied_minor=True,
        force=force, explicit_actor=getattr(args, "actor", None),
    )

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
        print_validation_lines(val)
        return 0

    if not is_gm_caller(ctx) and not force:
        rt_pre = load_runtime_optional(ctx, ignore_errors=True)
        pre_blockers: List[str] = []
        ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="capture-key", force=force)
        if ph_blk:
            pre_blockers.append(ph_blk)
        if val.get("violations"):
            pre_blockers.extend(val["violations"])
        sp_obj = decoded[plan["space"]]
        allies = diplo.allies_of(target_p)
        has_friendly = any(u["owner"] in allies for u in sp_obj["landUnits"])
        has_enemy = any(u["owner"] not in allies for u in sp_obj["landUnits"])
        if has_enemy:
            pre_blockers.append(f"Rule 15/12: Cannot capture Key {plan['space']} while enemy land units remain in the space (pass --override for events/treaties).")
        if not has_friendly:
            pre_blockers.append(f"Rule 15/12: Cannot capture Key {plan['space']} without friendly land units occupying the space (pass --override for events/treaties).")
        if pre_blockers:
            return print_blockers_and_fail(pre_blockers, val.get("warnings"))

    resp = post_batch(ctx, plan["actions"], actor=actor)
    emit_override_audit(ctx, "capture-key", override_reason, power=actor)
    if ctx.as_json:
        print(json.dumps({"plan": plan, "response": resp, "validation": val}, indent=2))
        return 0
    print(f"Captured Key {plan['space']}: {plan['oldController']} -> {plan['newController']} (logSeq=#{resp.get('logSeq', '?')})")
    for n in plan.get("notes") or []:
        print(f"  - {n}")
    print_validation_lines(val)
    return 0


def cmd_flip(args: argparse.Namespace, ctx: CliContext) -> int:
    force, is_free, override_reason = resolve_override(args, ctx)
    map_json = load_map_json()
    maps_req = "Map,Power Cards" if args.controller else "Map"
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": maps_req})
    live_map = (state.get("maps") or {}).get("Map") or {}
    pc_map = (state.get("maps") or {}).get("Power Cards") or {}
    gp = state.get("globalProperties") or {}
    decoded, _ = decode_spaces(live_map, map_json)
    space_idx, _ = get_space_lookup()

    sp_name, _ = resolve_space_name(args.space, space_idx)
    if not sp_name:
        print(f"ERROR: Unknown space '{args.space}'.", file=sys.stderr)
        return 2
    sp = decoded[sp_name]
    actor = resolve_actor(args, ctx)
    diplo = DiplomacyState.from_map(live_map)
    sl_active = is_schmalkaldic_active(gp, diplo)

    want_rel_val: Optional[str] = None
    want_ctrl_val: Optional[str] = None
    want_unrest_val: Optional[bool] = None
    ctrl_cmd: Optional[str] = None
    is_key_ctrl_transfer = False

    if args.religion:
        want_rel_val = (
            "Catholic" if norm_key(args.religion).startswith("cat") else (
                "Protestant" if norm_key(args.religion).startswith("prot") else None
            )
        )
        if not want_rel_val:
            print(f"ERROR: --religion must be Catholic or Protestant (got '{args.religion}').", file=sys.stderr)
            return 2

    if args.controller:
        want_ctrl_val = normalize_power(args.controller)
        ctrl_cmd = (POWERS.get(want_ctrl_val) or {}).get("controlCommand") if want_ctrl_val else None
        if not want_ctrl_val or (not ctrl_cmd and not sp["key"]):
            print(f"ERROR: Unknown controller '{args.controller}'.", file=sys.stderr)
            return 2
        if sp["controller"] != want_ctrl_val and sp["key"]:
            is_key_ctrl_transfer = True

    if args.unrest:
        unrest_low = args.unrest.strip().lower()
        if unrest_low in ("on", "true", "yes", "1", "add"):
            want_unrest_val = True
        elif unrest_low in ("off", "false", "no", "0", "clear", "remove"):
            want_unrest_val = False
        else:
            print(f"ERROR: --unrest must be on, off, or clear (got '{args.unrest}').", file=sys.stderr)
            return 2

    if want_rel_val is None and want_ctrl_val is None and want_unrest_val is None:
        print("ERROR: Specify at least one of --religion, --controller, or --unrest.", file=sys.stderr)
        return 2

    # Pre-execution validation & mistake-catching checks (overridable via --override / --force / --free)
    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    imp_pre = (rt_pre.get("impulse") or {}) if rt_pre else {}
    has_active_event = imp_pre.get("cardMode") in ("event", "mandatory")
    ctrl_cp_cost = 0
    consume_debate_flip = False

    if want_rel_val is not None and sp["religion"] != want_rel_val and rt_pre is not None:
        rem_flips = int(imp_pre.get("debateFlipsRemaining") or 0)
        flips_pwr = imp_pre.get("debateFlipsPower")
        flips_zone = imp_pre.get("debateFlipsZone")
        if rem_flips > 0 and (is_gm_caller(ctx) or flips_pwr == ctx.caller_role):
            if not flips_zone or norm_key(sp.get("language")) == norm_key(flips_zone):
                consume_debate_flip = True

    key_val: Optional[dict] = None
    if is_key_ctrl_transfer and want_ctrl_val is not None:
        enforce_power_ownership(
            ctx, want_ctrl_val, what="flip --controller (key)", diplo=diplo, allow_allied_minor=True,
            force=force, explicit_actor=getattr(args, "actor", None),
        )
        key_val = validate_capture_key_posthoc(decoded, sp_name, want_ctrl_val)

    if not is_gm_caller(ctx) and not force:
        pre_blockers: List[str] = []
        base_val = validate_flip_posthoc(
            sp,
            want_rel=want_rel_val,
            want_ctrl=(None if is_key_ctrl_transfer else want_ctrl_val),
            want_unrest=want_unrest_val,
            sl_active=sl_active,
        )
        pre_blockers.extend(base_val.get("violations") or [])

        if want_unrest_val is True and not has_active_event:
            pre_blockers.append(
                "Unrest placement guardrail: placing unrest (`--unrest on`) requires an active Event card or `--override`."
            )
        if want_unrest_val is False and sp["unrest"]:
            ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="clear unrest", force=force)
            if ph_blk:
                pre_blockers.append(ph_blk)
            ctrl_maj = diplo.major_controller(sp["controller"])
            if sp["controller"] != ctx.caller_role and ctrl_maj != ctx.caller_role:
                pre_blockers.append(
                    f"Rule 12.4: {ctx.caller_role} does not control {sp_name} (controlled by {sp['controller']}; pass --override for events)."
                )
            un_pre = validate_unrest_posthoc(decoded, sp_name, actor, clear=True, cp_cost=(0 if is_free else 2), runtime=rt_pre)
            pre_blockers.extend(un_pre.get("violations") or [])
            pre_blockers.extend(w for w in (un_pre.get("warnings") or []) if "Rule 12.4:" in w)
            cp_blk = check_cp_precondition(ctx, rt_pre, actor, 2, free=is_free, force=force)
            if cp_blk:
                pre_blockers.append(cp_blk)

        if want_ctrl_val is not None and sp["controller"] != want_ctrl_val:
            if is_key_ctrl_transfer:
                ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="capture key", force=force)
                if ph_blk:
                    pre_blockers.append(ph_blk)
                if key_val and key_val.get("violations"):
                    pre_blockers.extend(key_val["violations"])
                allies = diplo.allies_of(want_ctrl_val)
                has_friendly = any(u["owner"] in allies for u in sp["landUnits"])
                has_enemy = any(u["owner"] not in allies for u in sp["landUnits"])
                if has_enemy:
                    pre_blockers.append(f"Rule 15/12: Cannot capture Key {sp_name} while enemy land units remain in the space (pass --override for events/treaties).")
                if not has_friendly:
                    pre_blockers.append(f"Rule 15/12: Cannot capture Key {sp_name} without friendly land units occupying the space (pass --override for events/treaties).")
            else:
                enforce_power_ownership(
                    ctx, want_ctrl_val, what="flip --controller", diplo=diplo, allow_allied_minor=True,
                    force=force, explicit_actor=getattr(args, "actor", None),
                )
                ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="control unfortified space", force=force)
                if ph_blk:
                    pre_blockers.append(ph_blk)
                if space_is_fortified(sp):
                    pre_blockers.append(
                        f"Rule 12.2: {sp_name} is fortified — cannot flip control via `./his flip` (besiege & assault, or pass --override for events/treaties)."
                    )
                allies = diplo.allies_of(want_ctrl_val)
                has_enemy = any(u["owner"] not in allies for u in sp["landUnits"])
                if has_enemy:
                    pre_blockers.append(f"Rule 12.2: Cannot control {sp_name} while enemy land units are present (pass --override for events/treaties).")
                has_friendly_in = any(u["owner"] in allies for u in sp["landUnits"])
                if not has_friendly_in:
                    adj_friendly = any(
                        any(u["owner"] in allies for u in decoded[adj]["landUnits"])
                        for adj in sp["roads"]
                        if adj in decoded
                    )
                    if not adj_friendly:
                        pre_blockers.append(
                            f"Rule 12.2: {want_ctrl_val} has no friendly land units in or road-adjacent to {sp_name} (pass --override for events/treaties)."
                        )
                    elif not is_free:
                        ctrl_cp_cost = 1
                        cp_power = diplo.major_controller(want_ctrl_val) if want_ctrl_val not in MAJOR_POWERS else want_ctrl_val
                        cp_blk = check_cp_precondition(ctx, rt_pre, cp_power, 1, free=is_free, force=force)
                        if cp_blk:
                            pre_blockers.append(cp_blk)

        if want_rel_val is not None and sp["religion"] != want_rel_val:
            if not has_active_event:
                if want_rel_val == "Catholic" and ctx.caller_role != "Papacy":
                    raise PermissionError(
                        f"Rule 18 guardrail: Only Papacy may flip spaces to Catholic without an active Event (caller={ctx.caller_role}; pass --override to force)."
                    )
                if want_rel_val == "Protestant" and ctx.caller_role not in ("Protestant", "England"):
                    raise PermissionError(
                        f"Rule 18 guardrail: Only Protestant/England may flip spaces to Protestant without an active Event (caller={ctx.caller_role}; pass --override to force)."
                    )
            if rt_pre is not None and str(rt_pre.get("phase") or "action").strip().lower() == "action":
                rem_flips = int(imp_pre.get("debateFlipsRemaining") or 0)
                flips_pwr = imp_pre.get("debateFlipsPower")
                flips_zone = imp_pre.get("debateFlipsZone")
                if rem_flips > 0 and flips_pwr == ctx.caller_role:
                    if flips_zone and norm_key(sp.get("language")) != norm_key(flips_zone):
                        pre_blockers.append(
                            f"Rule 18.5: Debate flips must be in the {flips_zone} language zone ({sp_name} is {sp.get('language') or 'None'}; pass --override to force)."
                        )
                elif not has_active_event:
                    pre_blockers.append(
                        "Rule 18 guardrail: Cannot arbitrarily flip space religion via `./his flip --religion` "
                        "without winning a Theological Debate (`./his debate`), playing a religious Event card, or passing `--override` "
                        "(for Reformation/CR attempts, use `./his refo --roll`)."
                    )

        if pre_blockers:
            return print_blockers_and_fail(pre_blockers, (key_val or {}).get("warnings"))

    actions_done: List[str] = []
    unrest_val: Optional[dict] = None
    cp_summary = ""
    rel_or_unrest_mutated = False

    if want_rel_val is not None:
        if sp["religion"] == want_rel_val:
            actions_done.append(f"religion already {want_rel_val}")
        else:
            marker_id = sp["keyMarkerId"] or sp["hexMarkerId"]
            if not marker_id:
                print(f"ERROR: No religious marker found in {sp_name}.", file=sys.stderr)
                return 1
            cmd_name = f"Convert to {want_rel_val}"
            http_post_json(
                ctx.base_url,
                "/api/pieces/command",
                {"pieceId": marker_id, "command": cmd_name, "actor": actor, "viewer": ctx.viewer},
            )
            rel_or_unrest_mutated = True
            actions_done.append(f"religion -> {want_rel_val} (piece {marker_id})")
            if consume_debate_flip:
                def _dec_flip(rt: dict) -> None:
                    imp = rt.get("impulse") or {}
                    imp["debateFlipsRemaining"] = max(0, int(imp.get("debateFlipsRemaining") or 0) - 1)
                    rt["impulse"] = imp

                update_impulse_runtime(ctx.session_path, ctx.session, _dec_flip)
            if want_rel_val == "Protestant" and sp.get("electorate"):
                deployed, note = deploy_electorate_if_needed(ctx.base_url, live_map, sp, sl_active)
                if deployed:
                    actions_done.append(f"deployed Electorate troops ({', '.join(deployed)}) -> {sp_name}")
                elif note:
                    actions_done.append(note)

    if want_unrest_val is not None:
        if sp["unrest"] == want_unrest_val:
            actions_done.append(f"unrest already {'ON' if want_unrest_val else 'OFF'}")
        else:
            marker_id = sp["keyMarkerId"] or sp["hexMarkerId"]
            if not marker_id:
                print(f"ERROR: No marker found in {sp_name} for unrest toggle.", file=sys.stderr)
                return 1
            detail = http_get_json(ctx.base_url, "/api/piece", {"id": marker_id, "viewer": ctx.viewer})
            cmds = [c.get("name", "") for c in ((detail.get("piece") or detail).get("commands") or [])]
            cmd_name = next((c for c in cmds if "unrest" in c.lower()), "Unrest")
            http_post_json(
                ctx.base_url,
                "/api/pieces/command",
                {"pieceId": marker_id, "command": cmd_name, "actor": actor, "viewer": ctx.viewer},
            )
            rel_or_unrest_mutated = True
            actions_done.append(f"unrest -> {'ON' if want_unrest_val else 'OFF'} via '{cmd_name}'")
            if not want_unrest_val:
                unrest_cp = 0 if is_free else 2
                if not is_free:
                    upd_res = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: record_impulse_cp(rt, actor, 2))
                    if upd_res:
                        imp, _ = upd_res
                        cp_summary = format_cp_summary(imp)
                rt = load_runtime_optional(ctx)
                unrest_val = validate_unrest_posthoc(
                    decoded,
                    sp_name,
                    actor,
                    clear=True,
                    cp_cost=unrest_cp,
                    runtime=rt,
                )

    if want_ctrl_val is not None:
        if sp["controller"] == want_ctrl_val:
            actions_done.append(f"controller already {want_ctrl_val}")
        elif is_key_ctrl_transfer:
            cur_live_map = live_map
            cur_pc_map = pc_map
            if rel_or_unrest_mutated:
                st2 = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
                cur_live_map = (st2.get("maps") or {}).get("Map") or live_map
                cur_pc_map = (st2.get("maps") or {}).get("Power Cards") or pc_map
            key_plan = plan_key_capture(cur_live_map, cur_pc_map, map_json, sp_name, want_ctrl_val, actor=actor)
            if key_plan.get("alreadyControlled"):
                actions_done.append(f"Key controller already {want_ctrl_val}")
            else:
                post_batch(ctx, key_plan["actions"], actor=actor)
                actions_done.append(f"captured Key -> {want_ctrl_val} ({len(key_plan['actions'])} op(s))")
                for kn in key_plan.get("notes") or []:
                    actions_done.append(kn)
        else:
            marker_id = sp["hexMarkerId"]
            if not marker_id:
                print(f"ERROR: No control hex marker found in {sp_name}.", file=sys.stderr)
                return 1
            assert ctrl_cmd is not None
            http_post_json(
                ctx.base_url,
                "/api/pieces/command",
                {"pieceId": marker_id, "command": ctrl_cmd, "actor": actor, "viewer": ctx.viewer},
            )
            actions_done.append(f"controller -> {want_ctrl_val} (piece {marker_id})")
            if ctrl_cp_cost > 0:
                cp_power = diplo.major_controller(want_ctrl_val) if want_ctrl_val not in MAJOR_POWERS else want_ctrl_val
                upd_res = update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: record_impulse_cp(rt, cp_power, ctrl_cp_cost))
                if upd_res:
                    imp, _ = upd_res
                    cp_summary = format_cp_summary(imp)

    emit_override_audit(ctx, "flip", override_reason, power=actor)
    val = validate_flip_posthoc(
        sp,
        want_rel=want_rel_val,
        want_ctrl=(None if is_key_ctrl_transfer else want_ctrl_val),
        want_unrest=want_unrest_val,
        sl_active=sl_active,
    )
    if key_val is not None:
        val = make_validation(
            list(val.get("violations") or []) + list(key_val.get("violations") or []),
            list(val.get("warnings") or []) + list(key_val.get("warnings") or []),
            list(val.get("notes") or []) + list(key_val.get("notes") or []),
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
    print_validation_lines(val)
    return 0


def cmd_diplo_mark(args: argparse.Namespace, ctx: CliContext) -> int:
    force, _free, override_reason = resolve_override(args, ctx)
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

    if not is_gm_caller(ctx) and not force and not getattr(args, "actor", None) and ctx.caller_role not in (a, b):
        raise PermissionError(
            f"Power ownership guardrail: {ctx.caller_role} cannot modify diplomacy status between {a} and {b} "
            "(pass --override or --actor if authorized by an event)."
        )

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
            if bn in ("At War", "Allied") or (force and bn in ("HapsProtWar", "PapacyProtWar")):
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
            print_validation_lines(val)
        return 0

    if not is_gm_caller(ctx) and not force:
        rt_pre = load_runtime_optional(ctx, ignore_errors=True)
        pre_blockers: List[str] = list(val.get("violations") or [])
        if rt_pre is not None:
            cur_phase = str(rt_pre.get("phase") or "action").strip().lower()
            imp_pre = rt_pre.get("impulse") or {}
            has_ev = imp_pre.get("cardMode") in ("event", "mandatory")
            if mode == "war":
                if cur_phase != "dow" and not (cur_phase == "action" and has_ev):
                    pre_blockers.append(
                        f"Phase guardrail: DOW (`--war`) is only allowed in the 'dow' phase or via an Action Phase Event (current phase: '{cur_phase}'; pass --override to force)."
                    )
            else:
                if cur_phase != "diplomacy" and not rt_pre.get("diplomacyOpen") and not (cur_phase == "action" and has_ev):
                    pre_blockers.append(
                        f"Phase guardrail: `--{mode}` is only allowed during Diplomacy or via an Action Phase Event (current phase: '{cur_phase}'; pass --override to force)."
                    )
        if pre_blockers:
            return print_blockers_and_fail(pre_blockers, val.get("warnings"))

    if actions:
        res = post_batch(ctx, actions, actor=actor)
        emit_override_audit(ctx, "diplo-mark", override_reason, power=actor)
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
    print_validation_lines(val)
    return 0


def cmd_activate_minor(args: argparse.Namespace, ctx: CliContext) -> int:
    force, _free, override_reason = resolve_override(args, ctx)
    minor = normalize_power(args.minor)
    if not minor or minor not in MINOR_POWERS:
        print(f"ERROR: Minor power must be one of {', '.join(sorted(MINOR_POWERS))} (got '{args.minor}').", file=sys.stderr)
        return 2
    by_power = normalize_power(args.by)
    if not by_power or by_power not in MAJOR_POWERS:
        print(f"ERROR: --by must be a Major Power (got '{args.by}').", file=sys.stderr)
        return 2
    enforce_power_ownership(
        ctx, by_power, what="activate-minor",
        force=force, explicit_actor=getattr(args, "actor", None),
    )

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
            print_validation_lines(val)
        return 0

    if not force and not is_gm_caller(ctx) and val.get("violations"):
        return print_blockers_and_fail(val["violations"], val.get("warnings"))

    if actions:
        post_batch(ctx, actions, actor=actor)
    emit_override_audit(ctx, "activate-minor", override_reason, power=actor)
    if ctx.as_json:
        print(json.dumps({"minor": minor, "by": by_power, "prevAllies": prev_allies, "deactivate": bool(args.deactivate), "notes": notes, "actions": actions, "validation": val}, indent=2))
        return 0
    verb = "Deactivated" if args.deactivate else "Activated"
    prev_s = f" (transferred from {', '.join(prev_allies)})" if prev_allies and not args.deactivate else ""
    print(f"{verb} {minor} for {by_power}{prev_s} ({len(actions)} op(s)):")
    for n in notes:
        print(f"  - {n}")
    print_validation_lines(val)
    if not args.quiet:
        post_act_silent(ctx.base_url, actor, f"{verb} {minor} as {by_power} ally ({', '.join(key_spaces + non_key_spaces)}).")
    return 0


def plan_st_peters_cp_advance(
    state: dict,
    change: int,
    *,
    is_abs: bool = False,
    actor: str = "Papacy",
) -> dict:
    """Compute St. Peter's CP advance (handling Rule 18.7 5-CP -> +1 StPetersVP rollover) and batch ops."""
    gp = state.get("globalProperties") or {}
    pc_pieces = ((state.get("maps") or {}).get("Power Cards") or {}).get("pieces") or []
    spec = TRACK_SPECS["stpeters-cp"]
    piece = next((p for p in pc_pieces if norm_key(str(p.get("basicName") or "")) == norm_key(spec["piece"])), None)

    cur_val = int(gp.get(spec["prop"]) or 0)
    cur_vp = int(gp.get("StPetersVP") or 0)
    raw_target = int(change) if is_abs else (cur_val + int(change))

    new_vp = cur_vp
    vp_gain = 0
    if raw_target >= 5:
        rollovers = raw_target // 5
        vp_room = max(0, 5 - cur_vp)
        vp_gain = min(rollovers, vp_room)
        new_vp = cur_vp + vp_gain
        new_val = (raw_target % 5) if vp_room > 0 else 5
        cp_spent_delta = int(change) if not is_abs else max(0, raw_target - cur_val)
    else:
        new_val = max(spec["min"], min(spec["max"], raw_target))
        cp_spent_delta = max(0, new_val - cur_val)

    delta = new_val - cur_val
    actions: List[dict] = []
    if vp_gain > 0:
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
    elif piece is not None and delta != 0:
        cmd_name = spec["inc"] if delta > 0 else spec["dec"]
        for _ in range(abs(delta)):
            actions.append({"op": "command", "pieceId": piece["id"], "command": cmd_name, "actor": actor})
    elif piece is None and delta != 0:
        actions.append({"op": "property", "name": spec["prop"], "value": new_val, "actor": actor})

    return {
        "curVal": cur_val,
        "newVal": new_val,
        "delta": delta,
        "curVP": cur_vp,
        "newVP": new_vp,
        "vpGain": vp_gain,
        "cpSpentDelta": cp_spent_delta,
        "actions": actions,
    }


def advance_st_peters_cp(ctx: CliContext, state: dict, delta: int, *, actor: str = "Papacy") -> dict:
    """Execute a St. Peter's CP advance (+rollover to StPetersVP) via `/api/batch` (shared by `track` and Tetzel `refo`)."""
    plan = plan_st_peters_cp_advance(state, delta, is_abs=False, actor=actor)
    if plan["actions"]:
        post_batch(ctx, plan["actions"], actor=actor)
    return plan


def cmd_track(args: argparse.Namespace, ctx: CliContext) -> int:
    force, is_free, override_reason = resolve_override(args, ctx)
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

    if not is_gm_caller(ctx) and not force:
        if is_abs or num <= 0:
            raise PermissionError(
                "Track guardrail: advancing tracks uses a positive +N delta by default (pass --override for -N / =N adjustments)."
            )
        enforce_power_ownership(
            ctx, spec["power"], what=f"track {key}",
            force=force, explicit_actor=getattr(args, "actor", None),
        )

    actor = resolve_actor(args, ctx)
    deb_bonus_raw = getattr(args, "debater_bonus", None)
    maps_req = "Power Cards,Religion" if deb_bonus_raw else "Power Cards"
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": maps_req})
    gp = state.get("globalProperties") or {}
    cur_val = int(gp.get(spec["prop"]) or 0)
    raw_target = num if is_abs else (cur_val + num)

    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    imp_pre = (rt_pre.get("impulse") or {}) if rt_pre else {}

    committed_deb: Optional[dict] = None
    deb_blockers: List[str] = []
    if deb_bonus_raw:
        if spec.get("kindLabel") not in ("nt", "bible"):
            deb_blockers.append(f"Rule 18.1: `--debater-bonus` on `./his track` is only valid for Scripture translation tracks, not '{key}'.")
        else:
            dk = norm_key(deb_bonus_raw)
            deb_lang = TRANSLATION_DEBATERS.get(dk)
            if not deb_lang:
                deb_blockers.append(
                    f"Rule 18.1: '{deb_bonus_raw}' is not a Scripture translation debater "
                    "(valid: Luther, Melanchthon, Tyndale, Coverdale, Olivetan)."
                )
            elif norm_key(deb_lang) != norm_key(spec.get("lang")):
                deb_blockers.append(
                    f"Rule 18.1: {deb_bonus_raw} translates {deb_lang} Scripture, not {spec.get('lang')}."
                )
            else:
                if imp_pre.get("power") == "Protestant" and (imp_pre.get("translationBonusUsed") or imp_pre.get("debaterBonusUsed")):
                    deb_blockers.append("Rule 18.2: A debater bonus was already used this impulse (max 1/impulse).")
                debs = extract_active_debaters(state.get("maps") or {}, include_offboard=False, include_excomm_luther=False)
                match_deb = next((d for d in debs if d.get("status") == "active" and norm_key(d["name"]) == dk), None)
                if match_deb is None:
                    deb_blockers.append(f"Rule 18.1: Debater '{deb_bonus_raw}' is not active on the Religion board.")
                elif match_deb.get("committed"):
                    deb_blockers.append(f"Rule 18.1: Debater '{match_deb['name']}' is already committed.")
                else:
                    committed_deb = match_deb

    pc_pieces = (state["maps"].get("Power Cards") or {}).get("pieces") or []
    piece = next((p for p in pc_pieces if norm_key(str(p.get("basicName") or "")) == norm_key(spec["piece"])), None)

    cur_vp = int(gp.get("StPetersVP") or 0)
    new_vp = cur_vp
    vp_gain = 0
    cp_spent_delta = 0
    actions: List[dict] = []

    if key == "stpeters-cp":
        stp = plan_st_peters_cp_advance(state, num, is_abs=is_abs, actor=actor)
        new_val = stp["newVal"]
        delta = stp["delta"]
        cur_vp = stp["curVP"]
        new_vp = stp["newVP"]
        vp_gain = stp["vpGain"]
        cp_spent_delta = stp["cpSpentDelta"]
        actions.extend(stp["actions"])
    else:
        new_val = max(spec["min"], min(spec["max"], raw_target))
        cp_spent_delta = max(0, new_val - cur_val)
        delta = new_val - cur_val
        if spec["kind"] == "cmd" and piece is not None and delta != 0:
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

    if committed_deb is not None:
        actions.append({"op": "command", "pieceId": committed_deb["id"], "command": "Commit", "actor": "Protestant"})

    eff_power = actor if actor in MAJOR_POWERS else spec["power"]
    free_discount = 1 if committed_deb is not None else 0
    raw_charge_cp = max(0, cp_spent_delta - free_discount) if (spec.get("cpTrack") and cp_spent_delta > 0) else 0
    charge_cp = 0 if is_free else raw_charge_cp

    completion_banner: Optional[str] = None
    nt_completed = bool(spec.get("kindLabel") == "nt" and new_val == 6 and cur_val < 6)
    bible_completed = bool(spec.get("kindLabel") == "bible" and new_val == 10 and cur_val < 10)
    if nt_completed:
        completion_banner = f"*** {spec['lang']} New Testament COMPLETE (6/6)! Immediately execute 6 Reformation attempts in the {spec['lang']} language zone (Rule 18.1). ***"
    elif bible_completed:
        completion_banner = f"*** {spec['lang']} Full Bible COMPLETE (10/10)! Immediately execute 6 Reformation attempts in the {spec['lang']} language zone (+1 Protestant die roll modifier from now on) AND award +1 Bonus VP to Protestant (Rule 18.1)! ***"

    rollover_banner: Optional[str] = None
    if vp_gain > 0:
        rollover_banner = f"*** ST. PETER'S ROLLOVER (Rule 18.7): +{cp_spent_delta} CP rolled over +{vp_gain} StPetersVP ({cur_vp} -> {new_vp}/5 VP; StPetersCP {cur_val} -> {new_val})! ***"

    pre_val = validate_track_posthoc(key, cur_val, new_val, eff_power, global_props=gp, cp_cost=charge_cp, runtime=rt_pre)
    if deb_blockers:
        pre_val = make_validation(
            violations=list(pre_val.get("violations") or []) + deb_blockers,
            warnings=list(pre_val.get("warnings") or []),
            notes=list(pre_val.get("notes") or []),
        )

    if args.dry_run:
        if ctx.as_json:
            print(json.dumps({
                "dryRun": True,
                "track": key,
                "prop": spec["prop"],
                "curVal": cur_val,
                "newVal": new_val,
                "delta": delta,
                "cpCost": charge_cp,
                "committedDebater": committed_deb["name"] if committed_deb else None,
                "rollover": {"vpGain": vp_gain, "curVP": cur_vp, "newVP": new_vp} if key == "stpeters-cp" else None,
                "actions": actions,
                "validation": pre_val,
            }, indent=2))
            return 0
        deb_s = f", debater={committed_deb['name']} (-1 CP)" if committed_deb else ""
        print(f"[DRY-RUN] track {key}: {cur_val} -> {new_val} (delta={delta:+d}, cp={charge_cp}{deb_s}, {len(actions)} op(s))")
        if rollover_banner:
            print(f"  {rollover_banner}")
        if completion_banner:
            print(f"  {completion_banner}")
        print_validation_lines(pre_val)
        return 0

    if not is_gm_caller(ctx) and not force:
        pre_blockers: List[str] = list(deb_blockers)
        if spec.get("cpTrack"):
            ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what=f"advance track '{key}'", force=force)
            if ph_blk:
                pre_blockers.append(ph_blk)
        for v in pre_val.get("violations") or []:
            if v not in pre_blockers:
                pre_blockers.append(v)
        cp_blk = check_cp_precondition(ctx, rt_pre, eff_power, charge_cp, free=is_free, force=force)
        if cp_blk:
            pre_blockers.append(cp_blk)
        if pre_blockers:
            return print_blockers_and_fail(pre_blockers, pre_val.get("warnings"))
    elif deb_blockers and not force:
        return print_blockers_and_fail(deb_blockers)

    res = post_batch(ctx, actions, actor=actor) if actions else {"ok": True, "noop": True}
    emit_override_audit(ctx, f"track {key}", override_reason, power=eff_power)
    rt_for_val: Optional[dict] = None
    cp_warn: Optional[str] = None
    cp_summary = ""

    def _upd_track_rt(rt: dict) -> Tuple[dict, Optional[str], dict]:
        w: Optional[str] = None
        if charge_cp > 0:
            imp, w = record_impulse_cp(rt, eff_power, charge_cp)
        else:
            imp = rt.get("impulse")
            if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != eff_power):
                imp = default_impulse_ledger(eff_power)
            imp["power"] = eff_power
        if committed_deb is not None:
            imp["translationBonusUsed"] = True
            imp["debaterBonusUsed"] = True
        if nt_completed or bible_completed:
            imp["refoAttemptsRemaining"] = int(imp.get("refoAttemptsRemaining") or 0) + 6
            imp["refoTargetZone"] = spec.get("lang")
            if bible_completed:
                imp["refoBonusDice"] = max(int(imp.get("refoBonusDice") or 0), 1)
        rt["impulse"] = imp
        return imp, w, dict(rt)

    if charge_cp > 0 or committed_deb is not None or nt_completed or bible_completed:
        upd = update_impulse_runtime(ctx.session_path, ctx.session, _upd_track_rt)
        if upd:
            imp, cp_warn, rt_for_val = upd
            cp_summary = format_cp_summary(imp)
    else:
        rt_for_val = load_runtime_optional(ctx, ignore_errors=True)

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
            "committedDebater": committed_deb["name"] if committed_deb else None,
            "rollover": {"vpGain": vp_gain, "curVP": cur_vp, "newVP": new_vp} if key == "stpeters-cp" else None,
            "actions": actions,
            "result": res,
            "validation": val,
        }, indent=2))
        return 0

    deb_s = f" (committed {committed_deb['name']} for +1 free space)" if committed_deb else ""
    print(f"Track '{key}' ({spec['prop']}): {cur_val} -> {new_val} (delta={delta:+d}){deb_s}{cp_summary}.")
    if rollover_banner:
        print(f"  {rollover_banner}")
    if completion_banner:
        print(f"  {completion_banner}")
    print_validation_lines(val)
    return 0


def cmd_jesuit(args: argparse.Namespace, ctx: CliContext) -> int:
    """Rule 18.7 Found Jesuit University (Papacy: 3 CP, or 2 CP committing Loyola, or --free) in a Catholic space."""
    force, is_free, override_reason = resolve_override(args, ctx)
    enforce_power_ownership(
        ctx, "Papacy", what="jesuit", allowed_powers=("Papacy",),
        force=force, explicit_actor=getattr(args, "actor", None),
    )
    actor = resolve_actor(args, ctx)
    map_json = load_map_json()
    deb_raw = getattr(args, "debater_bonus", None)
    maps_req = "Map,Religion" if deb_raw else "Map"
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": maps_req})
    live_map = (state.get("maps") or {}).get("Map") or {}
    decoded, _ = decode_spaces(live_map, map_json)
    space_idx, _ = get_space_lookup()

    sp_name, _ = resolve_space_name(args.space, space_idx)
    if not sp_name:
        print(f"ERROR: Unknown space '{args.space}'.", file=sys.stderr)
        return 2
    sp = decoded[sp_name]

    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    imp_pre = (rt_pre.get("impulse") or {}) if rt_pre else {}
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []

    if not sp.get("christian") or sp.get("religion") != "Catholic":
        violations.append(
            f"Rule 18.7: Jesuit University can only be founded in a Catholic Christian space "
            f"({sp_name} is {sp.get('religion')})."
        )
    if space_has_jesuit(sp):
        violations.append(f"Rule 18.7: {sp_name} already contains a Jesuit University.")

    cp_cost = 3
    loyola_deb: Optional[dict] = None
    if deb_raw:
        dk = norm_key(deb_raw)
        if dk not in ("loyola", "ignatius loyola"):
            violations.append(f"Rule 18.7: Only Loyola provides a Found Jesuit University discount (got '{deb_raw}').")
        else:
            if imp_pre.get("power") == "Papacy" and imp_pre.get("debaterBonusUsed"):
                violations.append("Rule 18.2: A debater bonus was already used this impulse (max 1/impulse).")
            debs = extract_active_debaters(state.get("maps") or {}, include_offboard=False, include_excomm_luther=False)
            match_deb = next((d for d in debs if d.get("status") == "active" and norm_key(d["name"]) == "loyola"), None)
            if match_deb is None:
                violations.append("Rule 18.7: Loyola is not active on the Religion board.")
            elif match_deb.get("committed"):
                violations.append("Rule 18.7: Loyola is already committed this turn.")
            else:
                loyola_deb = match_deb
                cp_cost = 2
                notes.append("Committed Loyola -> 2 CP (instead of 3 CP)")
    if is_free:
        cp_cost = 0
        notes.append("Free placement (--free/--override)")

    actions: List[dict] = [
        {"op": "spawn", "slot": "Jesuit University", "map": "Map", "region": sp["vassalRegion"], "actor": actor}
    ]
    if loyola_deb is not None:
        actions.append({"op": "command", "pieceId": loyola_deb["id"], "command": "Commit", "actor": "Papacy"})

    val = make_validation(violations, warnings, notes or [f"Found Jesuit University in {sp_name} ({cp_cost} CP)"])
    if args.dry_run:
        if ctx.as_json:
            print(json.dumps({"dryRun": True, "space": sp_name, "cpCost": cp_cost, "committedDebater": loyola_deb["name"] if loyola_deb else None, "actions": actions, "validation": val}, indent=2))
        else:
            loy_s = " (committing Loyola)" if loyola_deb else ""
            print(f"[DRY-RUN] Found Jesuit University in {sp_name} ({cp_cost} CP{loy_s})")
            print_validation_lines(val)
        return 0

    if not force:
        pre_blockers: List[str] = list(violations)
        ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="found Jesuit University", force=force)
        if ph_blk:
            pre_blockers.append(ph_blk)
        cp_blk = check_cp_precondition(ctx, rt_pre, "Papacy", cp_cost, free=is_free, force=force)
        if cp_blk:
            pre_blockers.append(cp_blk)
        if pre_blockers and not is_gm_caller(ctx):
            return print_blockers_and_fail(pre_blockers, warnings)
        if violations and is_gm_caller(ctx):
            return print_blockers_and_fail(violations, warnings)

    resp = post_batch(ctx, actions, actor=actor)
    emit_override_audit(ctx, "jesuit", override_reason, power="Papacy")
    cp_summary = ""
    cp_warn: Optional[str] = None

    def _upd_jesuit(rt: dict) -> Tuple[dict, Optional[str]]:
        w: Optional[str] = None
        if cp_cost > 0:
            imp, w = record_impulse_cp(rt, "Papacy", cp_cost)
        else:
            imp = rt.get("impulse")
            if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != "Papacy"):
                imp = default_impulse_ledger("Papacy")
            imp["power"] = "Papacy"
        if loyola_deb is not None:
            imp["debaterBonusUsed"] = True
        rt["impulse"] = imp
        return imp, w

    if cp_cost > 0 or loyola_deb is not None:
        upd = update_impulse_runtime(ctx.session_path, ctx.session, _upd_jesuit)
        if upd:
            imp, cp_warn = upd
            cp_summary = format_cp_summary(imp)
    if cp_warn:
        val = make_validation(list(val.get("violations") or []) + [cp_warn], warnings, notes)

    if ctx.as_json:
        print(json.dumps({"space": sp_name, "cpCost": cp_cost, "committedDebater": loyola_deb["name"] if loyola_deb else None, "response": resp, "validation": val}, indent=2))
        return 0
    loy_s = " (committed Loyola)" if loyola_deb else ""
    print(f"Founded Jesuit University in {sp_name} ({cp_cost} CP{loy_s}){cp_summary} (logSeq=#{resp.get('logSeq', '?')})")
    print_validation_lines(val)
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
    resp = http_post_json(ctx.base_url, "/api/pieces/command", {"pieceIds": piece_ids, "command": cmd_name, "actor": actor, "viewer": ctx.viewer})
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
    if not is_gm_caller(ctx):
        dest_map_role = normalize_role(str(dest_payload.get("map") or ""))
        if dest_map_role in MAJOR_POWERS and dest_map_role != ctx.caller_role:
            raise PermissionError(
                f"Fog-of-war guardrail: {ctx.caller_role} cannot move pieces directly into {dest_map_role}'s private hand "
                "(use `./his play --give` or `./his transfer-random`)."
            )
    payload: Dict[str, Any] = {"pieceIds": piece_ids, "actor": actor, "viewer": ctx.viewer, **dest_payload}

    # Snapshot board before moving so we can emit post-hoc rule validation on Map moves
    pre_state: Optional[dict] = None
    dest_space: Optional[str] = None
    dest_sea: Optional[str] = None
    map_json: Optional[dict] = None
    if not args.deck and dest_payload.get("map") == "Map" and actor in POWERS:
        try:
            map_json = load_map_json()
            sp_idx, sea_idx = get_space_lookup()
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
            rt = load_runtime_optional(ctx)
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
            print_validation_lines(val)
    return 0


def cmd_spawn(args: argparse.Namespace, ctx: CliContext) -> int:
    actor = resolve_actor(args, ctx)
    dest_raw = args.to.strip()
    dest_payload = build_destination_payload(dest_raw, args.map, args.zone)
    payload: Dict[str, Any] = {"slot": args.slot, "actor": actor, "viewer": ctx.viewer, **dest_payload}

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
    resp = http_post_json(ctx.base_url, "/api/pieces/delete", {"pieceIds": piece_ids, "actor": actor, "viewer": ctx.viewer})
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
        resp = roll_vassal_dice(ctx.base_url, count=count, actor=actor, label=roll_label or None)
        dice = resp["dice"]
        lines = resp["newLogLines"]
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
    if not is_gm_caller(ctx) and actor != ctx.caller_role:
        raise PermissionError(f"Role mismatch: '{ctx.caller_role}' cannot post VASSAL chat as --actor '{actor}'.")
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
    force, is_free_ov, override_reason = resolve_override(args, ctx)
    human_power = normalize_role(ctx.session.get("humanPower"))
    if ctx.caller_role and ctx.caller_role != "GM" and not force:
        if ctx.caller_role not in ("Papacy", "Protestant"):
            print(f"ERROR: Only GM, Papacy, or Protestant may invoke `./his debate` by default (detected role: {ctx.caller_role}; pass --override for event debates).", file=sys.stderr)
            return 2
        if human_power in ("Papacy", "Protestant"):
            print(
                f"PAUSE: Human plays {human_power} — pause and notify GM via `./his send --to GM \"[PAUSE] ...\"` to resolve this Theological Debate (or pass --override).",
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
    default_side = ctx.caller_role if ctx.caller_role in ("Papacy", "Protestant") else "Papacy"
    att_side = normalize_power(args.side) if args.side else default_side
    if att_side not in ("Papacy", "Protestant"):
        print(f"ERROR: --side must be Papacy or Protestant (got '{args.side}').", file=sys.stderr)
        return 2
    if not is_gm_caller(ctx) and not force and att_side != ctx.caller_role:
        raise PermissionError(f"Power ownership guardrail: {ctx.caller_role} cannot call a debate as {att_side} (pass --override to force).")
    def_side = "Protestant" if att_side == "Papacy" else "Papacy"

    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    imp_pre = (rt_pre.get("impulse") or {}) if rt_pre else {}
    effects_set = set(imp_pre.get("eventEffects") or [])
    turn_events = (rt_pre.get("turnEvents") or {}) if rt_pre else {}
    is_leipzig = "leipzig_debate" in effects_set
    is_papal_bull = "papal_bull" in effects_set
    is_here_i_stand = "here_i_stand" in effects_set
    is_free = is_free_ov
    is_round2 = bool(getattr(args, "round2", False))

    excluded = {norm_key(x) for x in split_csv_args(args.exclude)}
    pending = imp_pre.get("pendingDebate")
    pending_matches = (
        isinstance(pending, dict)
        and pending.get("attSide") == att_side
        and pending.get("zone") == lang_zone
        and bool(pending.get("round2", False)) == is_round2
    )

    req_att = args.attacker
    req_def = args.defender

    if not args.dry_run:
        if not force:
            pre_blockers: List[str] = []
            ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="debate", force=force)
            if ph_blk:
                pre_blockers.append(ph_blk)
            if not is_gm_caller(ctx) and att_side == "Protestant" and turn_events.get("wartburgBlockedDebates"):
                pre_blockers.append(
                    "Event guardrail (The Wartburg): Protestant cannot initiate a Theological Debate for the rest of this turn (pass --force to override)."
                )
            if pre_blockers:
                return print_blockers_and_fail(pre_blockers)

        if not is_gm_caller(ctx) and not force:
            if args.draw:
                if pending_matches:
                    return print_blockers_and_fail([
                        f"Rule 18.5: Debaters were already drawn this impulse ({pending.get('attacker')} vs {pending.get('defender')}) — "
                        "run `--resolve` instead of re-drawing (or pass --force)."
                    ])
                if req_att and not (
                    (is_leipzig and att_side == "Papacy")
                    or (is_round2 and att_side == "Protestant" and norm_key(req_att) == "bullinger")
                ):
                    raise PermissionError(
                        "Rule 18.5: Debate attacker is drawn randomly (explicit --attacker requires Leipzig Debate, Round 2 Bullinger, or --force)."
                    )
                if req_def and not (
                    (is_here_i_stand and lang_zone == "German" and norm_key(req_def) == "luther")
                    or (is_round2 and def_side == "Protestant" and norm_key(req_def) == "bullinger")
                ):
                    raise PermissionError(
                        "Rule 18.5: Debate defender is drawn randomly (explicit --defender requires Here I Stand Luther, Round 2 Bullinger, or --force)."
                    )
                if excluded and not (is_leipzig and att_side == "Papacy" and len(excluded) == 1):
                    raise PermissionError(
                        "Rule 18.5: --exclude is only permitted for Papacy during Leipzig Debate (or pass --force)."
                    )
            else:
                if pending_matches:
                    if not req_att:
                        req_att = pending.get("attacker")
                    elif norm_key(req_att) != norm_key(pending.get("attacker")):
                        if not (
                            (is_here_i_stand and lang_zone == "German" and att_side == "Protestant" and norm_key(req_att) == "luther")
                            or (is_round2 and att_side == "Protestant" and norm_key(req_att) == "bullinger")
                        ):
                            raise PermissionError(
                                f"Rule 18.5: Must resolve drawn attacker '{pending.get('attacker')}', not '{req_att}' (or pass --force)."
                            )
                    if not req_def:
                        req_def = pending.get("defender")
                    elif norm_key(req_def) != norm_key(pending.get("defender")):
                        if not (
                            (is_here_i_stand and lang_zone == "German" and def_side == "Protestant" and norm_key(req_def) == "luther")
                            or (is_round2 and def_side == "Protestant" and norm_key(req_def) == "bullinger")
                        ):
                            raise PermissionError(
                                f"Rule 18.5: Must resolve drawn defender '{pending.get('defender')}', not '{req_def}' (or pass --force)."
                            )
                else:
                    if req_att and not (
                        (is_leipzig and att_side == "Papacy")
                        or (is_round2 and att_side == "Protestant" and norm_key(req_att) == "bullinger")
                    ):
                        raise PermissionError(
                            "Rule 18.5: Debate attacker is drawn randomly (run `--draw` first; explicit --attacker requires Leipzig Debate, Round 2 Bullinger, or --force)."
                        )
                    if req_def and not (
                        (is_here_i_stand and lang_zone == "German" and norm_key(req_def) == "luther")
                        or (is_round2 and def_side == "Protestant" and norm_key(req_def) == "bullinger")
                    ):
                        raise PermissionError(
                            "Rule 18.5: Debate defender is drawn randomly (run `--draw` first; explicit --defender requires Here I Stand Luther, Round 2 Bullinger, or --force)."
                        )
                    if excluded and not (is_leipzig and att_side == "Papacy" and len(excluded) == 1):
                        raise PermissionError(
                            "Rule 18.5: --exclude is only permitted for Papacy during Leipzig Debate (or pass --force)."
                        )
        elif not args.draw and pending_matches:
            if not req_att:
                req_att = pending.get("attacker")
            if not req_def:
                req_def = pending.get("defender")

    eff_cp = 0 if (args.dry_run or is_free or is_round2 or is_leipzig or is_papal_bull) else 3
    if not args.dry_run and eff_cp > 0 and not force:
        draw_charged = (rt_pre or {}).get("debateDrawCharged")
        already_charged = (
            not args.draw
            and isinstance(draw_charged, dict)
            and draw_charged.get("power") == att_side
            and imp_pre.get("power") == att_side
            and int(imp_pre.get("cpSpent") or 0) >= 3
        )
        if not already_charged:
            cp_blk = check_cp_precondition(ctx, rt_pre, att_side, eff_cp, free=is_free, force=force)
            if cp_blk:
                return print_blockers_and_fail([cp_blk])

    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Religion,Map,Power Cards"})
    all_debaters = extract_active_debaters(
        state.get("maps") or {},
        include_offboard=False,
        include_excomm_luther=True,
    )
    debaters = [
        d for d in all_debaters
        if d.get("status") in ("active", "excommunicated") and (d.get("map") == "Religion" or d.get("excommunicated"))
    ]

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

    attacker = pick_debater(att_pool, req_att, "attacker")
    defender = pick_debater(def_pool, req_def, "defender")

    rulers = extract_rulers((state.get("maps") or {}).get("Power Cards") or {})
    mary_i_active = "mary" in str(rulers.get("England") or "").lower()
    map_pieces = ((state.get("maps") or {}).get("Map") or {}).get("pieces") or []
    augsburg_active = bool(turn_events.get("augsburgConfession")) or any(
        "augsburg" in str(p.get("basicName") or p.get("name") or "").lower()
        for p in map_pieces
        if not p.get("deck")
    )

    notes: List[str] = []
    att_val = int(attacker["val"])
    def_val = int(defender["val"])
    if mary_i_active and lang_zone == "English":
        if att_side == "Papacy":
            att_val *= 2
        else:
            def_val *= 2
        notes.append("Mary I doubles Papal debater value in English zone (Rule 18.5)")

    att_dice = att_val + 3
    def_dice = def_val + (1 if defender["committed"] else 2)

    if augsburg_active and att_side == "Papacy":
        att_dice -= 1
        notes.append("-1d6 Augsburg Confession active (Papal debate initiation)")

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
        notes.append("Campeggio active (auto-rolls 1d6 if Papacy loses; 5-6 ignores result!)")
    if defender.get("excommunicated"):
        notes.append(f"{defender['name']} is excommunicated (substituted via Here I Stand -> committed dice)")

    att_dice = max(1, att_dice)
    def_dice = max(1, def_dice)
    campeggio_active = bool(att_eff.get("ignoreLossOn56") or def_eff.get("ignoreLossOn56"))

    if args.draw or args.dry_run:
        sub_check: Optional[dict] = None
        if lang_zone == "German" and not args.dry_run:
            code, resp = http_request_status("POST", ctx.base_url, "/api/reactions/eligible", payload={"trigger": "debate_german", "actor": att_side})
            if code == 200 and resp.get("ok"):
                sub_check = resp

        cp_summary = ""
        if not args.dry_run:
            def _record_debate_draw(rt: dict) -> Tuple[dict, Optional[str]]:
                w: Optional[str] = None
                imp = rt.get("impulse")
                if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != att_side):
                    imp = default_impulse_ledger(att_side)
                imp["power"] = att_side
                if eff_cp > 0:
                    prev_ch = rt.get("debateDrawCharged")
                    if not (
                        isinstance(prev_ch, dict)
                        and prev_ch.get("power") == att_side
                        and prev_ch.get("zone") == lang_zone
                        and int(imp.get("cpSpent") or 0) >= 3
                    ):
                        imp, w = record_impulse_cp(rt, att_side, eff_cp)
                        rt["debateDrawCharged"] = {"power": att_side, "zone": lang_zone, "card": imp.get("card")}
                imp["pendingDebate"] = {
                    "zone": lang_zone,
                    "attSide": att_side,
                    "target": args.target,
                    "attacker": attacker["name"],
                    "defender": defender["name"],
                    "round2": is_round2,
                }
                rt["impulse"] = imp
                return imp, w

            upd_res = update_impulse_runtime(ctx.session_path, ctx.session, _record_debate_draw)
            if upd_res:
                imp, _ = upd_res
                cp_summary = format_cp_summary(imp)

        post_rt = load_runtime_optional(ctx)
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
        r2_s = " --round2" if is_round2 else ""
        print(f"  Next:     `./his debate --zone {lang_zone} --target {args.target}{r2_s} --resolve`")
        print_validation_lines(val)
        return 0

    lbl = f"{lang_zone} Debate: {attacker['name']} ({att_dice}d6) vs {defender['name']} ({def_dice}d6)"
    d_att = roll_vassal_dice(ctx.base_url, count=att_dice, actor=att_side, label=f"{lbl} — {att_side}")["dice"]
    d_def = roll_vassal_dice(ctx.base_url, count=def_dice, actor=def_side, label=f"{lbl} — {def_side}")["dice"]
    h_att = sum(1 for x in d_att if x >= 5)
    h_def = sum(1 for x in d_def if x >= 5)

    for deb, side_owner in ((attacker, att_side), (defender, def_side)):
        if not deb["committed"]:
            http_post_json(
                ctx.base_url,
                "/api/pieces/command",
                {"pieceId": deb["id"], "command": "Commit", "actor": side_owner, "viewer": ctx.viewer},
            )

    fate_applied = False
    winner = None
    loser_deb = None
    margin = abs(h_att - h_def)
    flips = margin + bonus_flip
    fatal = False
    campeggio_roll: Optional[int] = None
    campeggio_ignored = False
    do_apply = not bool(getattr(args, "no_apply", False))

    if h_att != h_def:
        winner = att_side if h_att > h_def else def_side
        loser_deb = defender if h_att > h_def else attacker
        fatal = margin > loser_deb["val"]
        if campeggio_active and winner != "Papacy":
            cdice = roll_vassal_dice(
                ctx.base_url,
                count=1,
                actor="Papacy",
                label=f"Campeggio Debate Loss Check ({lang_zone})",
            )["dice"]
            campeggio_roll = cdice[0] if cdice else 1
            if campeggio_roll >= 5:
                campeggio_ignored = True
                flips = 0
                fatal = False
        if fatal and do_apply and not campeggio_ignored:
            fate_cmd = "Burned at the Stake!" if winner == "Papacy" else "Disgraced!"
            http_post_json(
                ctx.base_url,
                "/api/pieces/command",
                {"pieceId": loser_deb["id"], "command": fate_cmd, "actor": winner, "viewer": ctx.viewer},
            )
            fate_applied = True

    emit_override_audit(ctx, "debate", override_reason, power=att_side)

    cp_summary = ""

    def _finish_debate_rt(rt: dict) -> Tuple[dict, Optional[str]]:
        w: Optional[str] = None
        imp = rt.get("impulse")
        if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != att_side):
            imp = default_impulse_ledger(att_side)
        imp["power"] = att_side
        prev_ch = rt.pop("debateDrawCharged", None)
        if eff_cp > 0:
            if not (
                isinstance(prev_ch, dict)
                and prev_ch.get("power") == att_side
                and int(imp.get("cpSpent") or 0) >= 3
            ):
                imp, w = record_impulse_cp(rt, att_side, eff_cp)
        imp["pendingDebate"] = None
        if winner and flips > 0 and not campeggio_ignored:
            imp["debateFlipsRemaining"] = int(imp.get("debateFlipsRemaining") or 0) + int(flips)
            imp["debateFlipsPower"] = winner
            imp["debateFlipsZone"] = lang_zone
        rt["impulse"] = imp
        return imp, w

    upd_res = update_impulse_runtime(ctx.session_path, ctx.session, _finish_debate_rt)
    if upd_res:
        imp, _ = upd_res
        cp_summary = format_cp_summary(imp)

    campeggio_check = bool(campeggio_active and winner is not None and winner != "Papacy")
    post_rt = load_runtime_optional(ctx)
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
            "campeggioRoll": campeggio_roll,
            "campeggioIgnored": campeggio_ignored,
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
    elif campeggio_ignored:
        print(f"  Campeggio: 1d6=[{campeggio_roll}] (5-6) -> DEBATE LOSS IGNORED! No spaces flipped and no debater disgraced.")
    else:
        assert winner is not None and loser_deb is not None
        if campeggio_roll is not None:
            print(f"  Campeggio: 1d6=[{campeggio_roll}] (1-4) -> Papal loss stands.")
        fate = ("BURNED AT THE STAKE!" if winner == "Papacy" else "DISGRACED!") if fatal else f"survives ({margin} <= {loser_deb['val']})"
        app_s = " [APPLIED in VASSAL]" if fate_applied else (" (pass `--apply` to burn/disgrace)" if fatal else "")
        print(f"  Result:    {winner} WINS by {margin} -> flip {flips} space(s) in {lang_zone} zone! {loser_deb['name']} {fate}{app_s}")
    print_validation_lines(val)
    return 0


def cmd_sort_stacks(args: argparse.Namespace, ctx: CliContext) -> int:
    """Sort and consolidate mixed map stacks cleanly bottom-to-top via `POST /api/map/sort-stacks`."""
    map_name = (args.map or "Map").strip() or "Map"
    raw_spaces = split_csv_args(args.spaces)
    spaces: List[str] = []
    if raw_spaces:
        if norm_key(map_name) == "map":
            space_idx, sea_idx = get_space_lookup()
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

    force, _free, override_reason = resolve_override(args, ctx)
    if not is_gm_caller(ctx) and not force and not getattr(args, "actor", None):
        rt_deb = load_runtime_optional(ctx, ignore_errors=True)
        has_ev = bool(rt_deb and (rt_deb.get("impulse") or {}).get("cardMode") in ("event", "mandatory"))
        if want_action == "commit":
            if ctx.caller_role not in ("Papacy", "Protestant", "England"):
                raise PermissionError(
                    f"Power ownership guardrail: {ctx.caller_role} cannot commit debaters without --override."
                )
            if ctx.caller_role == "Papacy" and rel != "Catholic":
                raise PermissionError(
                    f"Power ownership guardrail: Papacy cannot commit non-Catholic debater {dname} ({rel}; pass --override for event effects)."
                )
            if ctx.caller_role in ("Protestant", "England") and rel == "Catholic":
                raise PermissionError(
                    f"Power ownership guardrail: {ctx.caller_role} cannot commit Catholic debater {dname} (pass --override for event effects)."
                )
        elif not has_ev and ctx.caller_role not in ("Papacy", "Protestant", "England"):
            raise PermissionError(
                f"Power ownership guardrail: {ctx.caller_role} cannot execute --{want_action.replace('_', '-')} without an active Event or --override."
            )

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
    comm_str = str(props.get("Commitment") or pc.get("name") or "")
    if loc == "offboard" and want_action != "return_pool":
        violations.append(f"Debater {dname} is offboard (EntryTurn={props.get('EntryTurn')}) — cannot {want_action}.")
    if want_action == "commit" and comm_str.lower().startswith("comm"):
        violations.append(f"Rule 18.2: Debater {dname} is already committed.")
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
            print_validation_lines(val)
        return 0

    if violations and not is_gm_caller(ctx) and not force:
        return print_blockers_and_fail(violations)

    http_post_json(
        ctx.base_url,
        "/api/pieces/command",
        {"pieceId": pc["id"], "command": chosen_cmd, "actor": actor, "viewer": ctx.viewer},
    )
    emit_override_audit(ctx, f"debater --{want_action.replace('_', '-')}", override_reason, power=actor)
    if ctx.as_json:
        print(json.dumps({"debater": dname, "id": pc["id"], "command": chosen_cmd, "validation": val}, indent=2))
        return 0
    print(f"Debater {dname} ({pc['id']}): executed '{chosen_cmd}'.")
    print_validation_lines(val)
    return 0


def _find_leader_in_state(state: dict, query: str) -> Tuple[dict, str]:
    """Locate a unique Army/Naval Leader piece on `Map` or `Power Cards` by exact or substring name."""
    q = norm_key(query)
    if not q:
        raise ValueError("Provide a leader name (e.g. 'Charles V', 'Suleiman', 'Alva', 'Barbarossa').")
    leader_keys = {norm_key(k) for k in LEADER_OWNERS}
    candidates: List[Tuple[dict, str]] = []
    for map_name in ("Map", "Power Cards"):
        for pc in ((state.get("maps") or {}).get(map_name) or {}).get("pieces") or []:
            dname = piece_display_name(pc)
            bn_k = norm_key(str(pc.get("basicName") or dname))
            if not (is_leader_piece(pc) or bn_k in leader_keys):
                continue
            if norm_key(dname) == q or bn_k == q or q in norm_key(dname) or q in bn_k:
                candidates.append((pc, map_name))
    if not candidates:
        raise ValueError(f"Leader '{query}' not found on Map or Power Cards.")
    if len(candidates) > 1:
        exact = [(pc, m) for pc, m in candidates if norm_key(piece_display_name(pc)) == q or norm_key(str(pc.get("basicName") or "")) == q]
        if len(exact) == 1:
            return exact[0]
        on_map = [(pc, m) for pc, m in candidates if m == "Map"]
        if len(on_map) == 1:
            return on_map[0]
        names = ", ".join(f"{piece_display_name(pc)}@{m}/{pc.get('location')}" for pc, m in candidates)
        raise ValueError(f"Ambiguous leader '{query}': {names}")
    return candidates[0]


def _leader_owner(pc: dict) -> Optional[str]:
    bn = str(pc.get("basicName") or piece_display_name(pc) or "")
    for name, owner in LEADER_OWNERS.items():
        if norm_key(name) == norm_key(bn):
            return owner
    for name, owner in LEADER_OWNERS.items():
        if norm_key(name) in norm_key(bn):
            return owner
    return None


def _piece_commands(ctx: CliContext, pc: dict) -> List[str]:
    cmds = [str(c.get("name") or "") for c in (pc.get("commands") or []) if c.get("name")]
    if cmds:
        return cmds
    try:
        detail = http_get_json(ctx.base_url, "/api/piece", {"id": pc["id"], "viewer": ctx.viewer})
        inner = detail.get("piece") or detail
        return [str(c.get("name") or "") for c in (inner.get("commands") or []) if c.get("name")]
    except Exception:
        return []


def cmd_leader(args: argparse.Namespace, ctx: CliContext) -> int:
    """Piece-ID-free Army/Naval Leader management (`--to`, `--capture`, `--ransom`, `--eliminate`, `--excommunicate`)."""
    force, _free, override_reason = resolve_override(args, ctx)
    actor = resolve_actor(args, ctx)
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    decoded, _ = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    space_idx, sea_idx = get_space_lookup()

    try:
        pc, pc_map = _find_leader_in_state(state, args.name)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    lname = piece_display_name(pc)
    owner = _leader_owner(pc)
    props = pc.get("properties") or {}
    captured = str(props.get("Captured") or "").strip().lower() == "true" or pc_map == "Power Cards"

    want_to = getattr(args, "to", None)
    want_capture = getattr(args, "capture", None)
    want_ransom = getattr(args, "ransom", None)
    want_elim = bool(getattr(args, "eliminate", False))
    want_excomm = bool(getattr(args, "excommunicate", False))

    if not any((want_to, want_capture, want_ransom is not None, want_elim, want_excomm)):
        cmds = _piece_commands(ctx, pc)
        if ctx.as_json:
            print(json.dumps({"leader": lname, "owner": owner, "map": pc_map, "location": pc.get("location"), "captured": captured, "id": pc["id"], "commands": cmds}, indent=2))
            return 0
        cap_s = " [CAPTURED]" if captured else ""
        print(f"Leader {lname} ({owner or '?'}){cap_s} @ {pc_map}/{pc.get('location') or '?'}")
        if is_gm_caller(ctx):
            print(f"  id={pc['id']} | cmds={cmds}")
        return 0

    actions: List[dict] = []
    notes: List[str] = []

    if want_to:
        sp_dest, sea_dest = resolve_space_name(want_to, space_idx, sea_idx)
        if not sp_dest and not sea_dest:
            print(f"ERROR: Unknown destination '{want_to}'.", file=sys.stderr)
            return 2
        leaders_to_move: List[Tuple[dict, str]] = [(pc, lname)]
        if getattr(args, "with_leader", None):
            try:
                pc2, _ = _find_leader_in_state(state, args.with_leader)
            except ValueError as e:
                print(f"ERROR: --with {e}", file=sys.stderr)
                return 2
            leaders_to_move.append((pc2, piece_display_name(pc2)))

        if not is_gm_caller(ctx) and not force:
            for lpc, ln in leaders_to_move:
                lown = _leader_owner(lpc)
                if lown:
                    enforce_power_ownership(
                        ctx, lown, what=f"relocate leader {ln}", diplo=diplo,
                        force=force, explicit_actor=getattr(args, "actor", None),
                    )
            if sp_dest:
                dest_sp = decoded[sp_dest]
                check_owner = owner or ctx.caller_role or actor
                allies = diplo.allies_of(check_owner)
                blockers: List[str] = []
                if dest_sp["controller"] not in allies:
                    blockers.append(f"Leader relocation guardrail: {sp_dest} is controlled by {dest_sp['controller']}, not {check_owner} (pass --override to force).")
                if dest_sp["unrest"]:
                    blockers.append(f"Leader relocation guardrail: {sp_dest} is in Unrest (pass --override to force).")
                if any(u["owner"] not in allies for u in dest_sp["landUnits"]):
                    blockers.append(f"Leader relocation guardrail: {sp_dest} contains enemy land units (pass --override to force).")
                if blockers:
                    return print_blockers_and_fail(blockers)

        dest_pay = build_destination_payload(sp_dest or sea_dest or want_to, "Map", bool(sea_dest))
        for lpc, ln in leaders_to_move:
            actions.append({"op": "move", "pieceId": lpc["id"], "actor": actor, **dest_pay})
            notes.append(f"Relocated {ln} -> {sp_dest or sea_dest}")

    elif want_capture:
        cap_power = normalize_power(want_capture)
        if not cap_power or cap_power not in MAJOR_POWERS:
            print(f"ERROR: --capture requires a Major Power (got '{want_capture}').", file=sys.stderr)
            return 2
        if not is_gm_caller(ctx) and not force:
            if ctx.caller_role not in (cap_power, owner):
                raise PermissionError(
                    f"Power ownership guardrail: {ctx.caller_role} cannot mark {lname} captured by {cap_power} (pass --override to force)."
                )
        cmds = _piece_commands(ctx, pc)
        cap_cmd = next(
            (c for c in cmds if "captured" in c.lower() and cap_power.lower()[:4] in c.lower()),
            None,
        )
        if not cap_cmd:
            print(f"ERROR: No 'Captured by {cap_power}' command available on {lname} (available: {cmds}).", file=sys.stderr)
            return 2
        actions.append({"op": "command", "pieceId": pc["id"], "command": cap_cmd, "actor": actor})
        notes.append(f"{lname} -> '{cap_cmd}'")

    elif want_ransom is not None:
        if not is_gm_caller(ctx) and not force and owner:
            enforce_power_ownership(
                ctx, owner, what=f"ransom leader {lname}", diplo=diplo,
                force=force, explicit_actor=getattr(args, "actor", None),
            )
        cmds = _piece_commands(ctx, pc)
        ransom_cmd = next((c for c in cmds if "ransom" in c.lower()), None)
        if ransom_cmd:
            actions.append({"op": "command", "pieceId": pc["id"], "command": ransom_cmd, "actor": actor})
            notes.append(f"{lname} -> '{ransom_cmd}'")
        if str(want_ransom).strip():
            sp_dest, _ = resolve_space_name(str(want_ransom), space_idx)
            if not sp_dest:
                print(f"ERROR: Unknown ransom destination '{want_ransom}'.", file=sys.stderr)
                return 2
            if not is_gm_caller(ctx) and not force and owner:
                allies = diplo.allies_of(owner)
                if decoded[sp_dest]["controller"] not in allies:
                    return print_blockers_and_fail([
                        f"Rule 9.1/14: Ransom destination {sp_dest} is controlled by {decoded[sp_dest]['controller']}, not {owner} (pass --override to force)."
                    ])
            actions.append({"op": "move", "pieceId": pc["id"], "map": "Map", "region": decoded[sp_dest]["vassalRegion"], "actor": actor})
            notes.append(f"Placed {lname} -> {sp_dest}")
        elif not ransom_cmd:
            print(f"ERROR: No 'Ransom' command available on {lname} and no destination space provided (available: {cmds}).", file=sys.stderr)
            return 2

    elif want_elim:
        cmds = _piece_commands(ctx, pc)
        elim_cmd = next((c for c in cmds if "eliminat" in c.lower()), None)
        if not elim_cmd:
            print(f"ERROR: No 'Eliminate' command available on {lname} (available: {cmds}).", file=sys.stderr)
            return 2
        actions.append({"op": "command", "pieceId": pc["id"], "command": elim_cmd, "actor": actor})
        notes.append(f"{lname} -> '{elim_cmd}'")

    elif want_excomm:
        if not is_gm_caller(ctx) and not force and ctx.caller_role != "Papacy":
            raise PermissionError(f"Power ownership guardrail: Only Papacy may excommunicate {lname} (pass --override to force).")
        cmds = _piece_commands(ctx, pc)
        ex_cmd = next((c for c in cmds if "excommunicat" in c.lower()), None)
        if not ex_cmd:
            print(f"ERROR: No 'Excommunicate' command available on {lname} (available: {cmds}).", file=sys.stderr)
            return 2
        actions.append({"op": "command", "pieceId": pc["id"], "command": ex_cmd, "actor": actor})
        notes.append(f"{lname} -> '{ex_cmd}'")

    if args.dry_run:
        if ctx.as_json:
            print(json.dumps({"dryRun": True, "leader": lname, "actions": actions, "notes": notes}, indent=2))
        else:
            print(f"[DRY-RUN] Leader {lname}: " + "; ".join(notes))
        return 0

    resp = post_batch(ctx, actions, actor=actor)
    emit_override_audit(ctx, "leader", override_reason, power=actor)
    if ctx.as_json:
        print(json.dumps({"leader": lname, "notes": notes, "response": resp}, indent=2))
        return 0
    print(f"Leader {lname}: " + "; ".join(notes) + f" (logSeq=#{resp.get('logSeq', '?')})")
    return 0


def cmd_chateau(args: argparse.Namespace, ctx: CliContext) -> int:
    """Compute (and optionally --roll) France's Patron of the Arts Chateau Table (auto-applies VP + card draw)."""
    force, _free, override_reason = resolve_override(args, ctx)
    enforce_power_ownership(
        ctx, "France", what="chateau", allowed_powers=("France",),
        force=force, explicit_actor=getattr(args, "actor", None),
    )

    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Power Cards"})
    plan = compute_chateau_plan(state, map_json, tournament=bool(args.tournament))
    extra_mod = int(args.mod)
    total_mod = plan["totalMod"] + extra_mod

    roll_res: Optional[dict] = None
    want_roll = bool(args.roll or args.apply)
    do_apply = want_roll and not bool(getattr(args, "no_apply", False))
    if want_roll:
        if not is_gm_caller(ctx) and not force:
            rt_pre = load_runtime_optional(ctx, ignore_errors=True)
            pre_blockers: List[str] = list(plan["validation"].get("violations") or [])
            ph_blk = check_phase_and_turn_block(ctx, rt_pre, allowed_phases=("action",), require_active=True, what="chateau", force=force)
            if ph_blk:
                pre_blockers.append(ph_blk)
            if rt_pre is not None and rt_pre.get("activePower") == "France":
                imp_pre = rt_pre.get("impulse") or {}
                if "patron_of_the_arts" not in (imp_pre.get("eventEffects") or []):
                    pre_blockers.append(
                        "Event guardrail: France must play 'Patron of the Arts' (`./his play \"Patron of the Arts\" --as event`) before rolling on the Chateau Table (or pass --override)."
                    )
            if pre_blockers:
                return print_blockers_and_fail(pre_blockers, plan["validation"].get("warnings"))

        dice = roll_vassal_dice(ctx.base_url, count=1, actor="France", label="Patron of the Arts — Chateau Table")["dice"]
        raw = dice[0] if dice else 0
        total = raw + total_mod
        ev = evaluate_chateau_roll(total)
        vp_applied = False
        if do_apply and ev["vp"] > 0:
            pc_pieces = (state["maps"].get("Power Cards") or {}).get("pieces") or []
            ch_pc = next((p for p in pc_pieces if norm_key(str(p.get("basicName") or "")) == "chateaux vp"), None)
            if ch_pc:
                for _ in range(ev["vp"]):
                    http_post_json(
                        ctx.base_url,
                        "/api/pieces/command",
                        {"pieceId": ch_pc["id"], "command": "Add VP", "actor": "France", "viewer": ctx.viewer},
                    )
                vp_applied = True
        cards_txt = str(ev.get("cards") or "").lower()
        m_draw = re.search(r"draw\s+(\d+)", cards_txt)
        grant_draw = int(m_draw.group(1)) if m_draw else (1 if "draw a card" in cards_txt or "draw 1" in cards_txt else 0)
        needs_discard = "discard" in cards_txt
        cards_drawn = 0
        if grant_draw > 0:
            if do_apply:
                http_post_json(
                    ctx.base_url,
                    "/api/decks/draw",
                    {"deck": "Cards", "count": grant_draw, "toSide": "France", "actor": "France", "viewer": ctx.viewer},
                )
                cards_drawn = grant_draw
                post_act_silent(ctx.base_url, "France", f"Chateau Table: France drew {grant_draw} card(s).")
            else:
                def _grant_ch_draw(rt: dict) -> None:
                    imp = rt.get("impulse")
                    if not isinstance(imp, dict) or (imp.get("power") and imp.get("power") != "France"):
                        imp = default_impulse_ledger("France")
                    imp["power"] = "France"
                    imp["drawAllowed"] = int(imp.get("drawAllowed") or 0) + grant_draw
                    rt["impulse"] = imp

                update_impulse_runtime(ctx.session_path, ctx.session, _grant_ch_draw)
        emit_override_audit(ctx, "chateau", override_reason, power="France")
        roll_res = {
            "die": raw,
            "totalMod": total_mod,
            "total": total,
            **ev,
            "vpApplied": vp_applied,
            "cardsDrawn": cards_drawn,
            "needsDiscard": needs_discard,
        }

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
        tags: List[str] = []
        if roll_res["vpApplied"]:
            tags.append("ChateauxVP UPDATED")
        if roll_res["cardsDrawn"] > 0:
            tags.append(f"DREW {roll_res['cardsDrawn']} CARD(S)")
        app_s = "".join(f" [{t}]" for t in tags) if tags else (" (--no-apply: VP/draw skipped)" if (roll_res["vp"] > 0 or roll_res["cards"]) else "")
        print(f"  Roll:  1d6=[{roll_res['die']}] + ({roll_res['totalMod']:+d}) = {roll_res['total']} -> +{roll_res['vp']} VP | Cards: {roll_res['cards']}{app_s}")
        if roll_res["needsDiscard"]:
            print("  Action required: Discard 1 card via `./his play \"<card>\" --as discard`.")
    else:
        print("  Tip:   Pass `--roll` to roll 1d6, increment ChateauxVP, and draw card(s) automatically (use `--no-apply` to roll only).")
    print_validation_lines(plan["validation"])
    return 0


def cmd_pregnancy(args: argparse.Namespace, ctx: CliContext) -> int:
    """Compute (and optionally --roll) England's Henry's Wives Pregnancy Chart (Rule 21.3)."""
    force, _free, override_reason = resolve_override(args, ctx)
    enforce_power_ownership(
        ctx, "England", what="pregnancy", allowed_powers=("England",),
        force=force, explicit_actor=getattr(args, "actor", None),
    )

    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Power Cards"})
    cmds_by_id = fetch_commands_by_id(ctx.base_url, "Power Cards", ctx.viewer)

    plan = compute_pregnancy_plan(state, wife_override=args.wife, commands_by_id=cmds_by_id)
    want_roll = bool(args.roll or args.apply)
    do_apply = want_roll and not bool(getattr(args, "no_apply", False))
    roll_res: Optional[dict] = None
    if want_roll:
        if not force and not is_gm_caller(ctx) and plan["validation"].get("violations"):
            return print_blockers_and_fail(plan["validation"]["violations"], plan["validation"].get("warnings"))
        dice = roll_vassal_dice(
            ctx.base_url,
            count=1,
            actor="England",
            label=f"Henry's Wives Pregnancy Chart ({plan['wifeName']})",
        )["dice"]
        raw = dice[0] if dice else 1
        ev = evaluate_pregnancy_roll(raw, plan, mod=int(args.mod))
        applied = False
        if do_apply and ev.get("pieceId") and ev.get("command"):
            http_post_json(
                ctx.base_url,
                "/api/pieces/command",
                {"pieceId": ev["pieceId"], "command": ev["command"], "actor": "England", "viewer": ctx.viewer},
            )
            applied = True
        emit_override_audit(ctx, "pregnancy", override_reason, power="England")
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
        print("  Tip:      Pass `--roll` to roll 1d6, bump past occupied lines, and place the wife marker automatically (use `--no-apply` to roll only).")
    print_validation_lines(plan["validation"])
    return 0


# ==================== Subparser Registration ====================

def register_action_subcommands(add_sub: SubparserAdder) -> None:
    """Register non-military gameplay action subcommands."""
    p_play = add_sub("play", help="Play/discard/give a card from your hand by title or number (supports --react & --dow).")
    p_play.add_argument("card", help="Card title, unique substring, card #, or piece ID")
    p_play.add_argument("--as", dest="mode", default=None, choices=["cp", "event", "mandatory", "combat", "response", "discard"], help="How to play the card")
    p_play.add_argument("--give", default=None, help="Give card to another major power (e.g. --give France)")
    p_play.add_argument("--dow", default=None, help="DOW target power for `#3 Six Wives of Henry VIII --as event` (places At War & seeds 5 CP)")
    p_play.add_argument("--react", action="store_true", help="Run zero-leak event reaction check (auto-setting mandatory/non-papal-home) BEFORE executing Play as Event")
    p_play.add_argument("--announce", default="", help="Silent [ACT] narration posted to VASSAL chat (forwarded to --react if set)")
    p_play.add_argument("--to", action="append", default=[], help="Explicit board/intervention target power(s) for --react (e.g. --to France)")
    p_play.add_argument("--label", default="", help="Custom label for --react barrier")
    p_play.add_argument("--include-halleys", action="store_true", help="Also gate Halley's Comet during --react")
    p_play.add_argument("--actor", default=None, help="Power playing the card (auto-detected via HIS_ROLE)")
    p_play.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force/--free)")
    p_play.add_argument("--force", action="store_true", help="Override phase / turn-order / Diplomacy-give guardrails")
    p_play.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL")
    p_play.set_defaults(func=cmd_play)

    p_ret = add_sub("retrieve", help="Retrieve a card by title/# from Discard Pile into your hand (e.g. `#7 Here I Stand`).")
    p_ret.add_argument("card", help="Card title, unique substring, or card # in Discard Pile")
    p_ret.add_argument("--to", default=None, help="Target Major Power hand (defaults to own role)")
    p_ret.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_ret.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force)")
    p_ret.add_argument("--force", action="store_true", help="Override active-event retrieval guardrail")
    p_ret.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL")
    p_ret.set_defaults(func=cmd_retrieve)

    p_ldr = add_sub("leader", help="Piece-ID-free leader actions (--to [--with], --capture, --ransom, --eliminate, --excommunicate).")
    p_ldr.add_argument("name", help="Leader name (e.g. 'Charles V', 'Suleiman', 'Alva', 'Barbarossa')")
    ldr_g = p_ldr.add_mutually_exclusive_group()
    ldr_g.add_argument("--to", default=None, help="Relocate leader to a controlled, unrest-free, enemy-free space (e.g. Holy Roman Emperor)")
    ldr_g.add_argument("--capture", default=None, help="Mark leader captured by a Major Power (e.g. --capture Hapsburgs)")
    ldr_g.add_argument("--ransom", nargs="?", const="", default=None, help="Ransom captured leader (optionally specify destination space)")
    ldr_g.add_argument("--eliminate", action="store_true", help="Eliminate naval leader (e.g. Barbarossa/Doria)")
    ldr_g.add_argument("--excommunicate", action="store_true", help="Excommunicate ruler (Papal Bull)")
    p_ldr.add_argument("--with", dest="with_leader", default=None, help="Second leader to relocate together with --to (e.g. --with Alva)")
    p_ldr.add_argument("--actor", default=None, help="Actor attribution / override (auto-detected via HIS_ROLE)")
    p_ldr.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force)")
    p_ldr.add_argument("--force", action="store_true", help="Override ownership / destination guardrails")
    p_ldr.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL")
    p_ldr.set_defaults(func=cmd_leader)

    p_ck = add_sub("capture-key", help="Transfer a Key space cleanly (alias of `./his flip <Key> --controller <Power>`).")
    p_ck.add_argument("space", help="Key space name (accent-insensitive)")
    p_ck.add_argument("--by", required=True, help="Capturing power (e.g. France, Hapsburgs, Ottoman, England, Papacy, Protestant)")
    p_ck.add_argument("--actor", default=None, help="Actor attribution / override (auto-detected via HIS_ROLE)")
    p_ck.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force)")
    p_ck.add_argument("--force", action="store_true", help="Override occupancy / phase / ownership guardrails (e.g. events or peace treaties)")
    p_ck.add_argument("--dry-run", action="store_true", help="Preview Key swap without mutating")
    p_ck.set_defaults(func=cmd_capture_key)

    p_flip = add_sub("flip", help="Flip space religion (auto-deploying Electorate regulars), control (Key or non-Key), or unrest.")
    p_flip.add_argument("space", help="Space name (accent-insensitive)")
    p_flip.add_argument("--religion", default=None, help="Catholic or Protestant")
    p_flip.add_argument("--controller", "--control", dest="controller", default=None, help="New controller (handles both Key and non-Key spaces)")
    p_flip.add_argument("--unrest", default=None, help="clear/off or on")
    p_flip.add_argument("--free", action="store_true", help="Do not charge CP to impulse ledger when clearing unrest or flipping control")
    p_flip.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force/--free)")
    p_flip.add_argument("--force", action="store_true", help="Override religion / fortified / phase / ownership guardrails (e.g. events or treaties)")
    p_flip.add_argument("--actor", default=None, help="Actor attribution / override (auto-detected via HIS_ROLE)")
    p_flip.set_defaults(func=cmd_flip)

    p_cmd = add_sub("command", help="Invoke a right-click command on 1+ visible piece IDs (e.g. `./his command <id> Commit`).")
    p_cmd.add_argument("piece_ids", nargs="+", help="Piece ID(s) followed by the command name as the last argument — OR pass --cmd")
    p_cmd.add_argument("--cmd", dest="cmd_name", default=None, help="Exact right-click command name (if omitted, last positional arg is used)")
    p_cmd.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_cmd.set_defaults(func=cmd_command)

    p_mv = add_sub("move", help="Move one or more visible piece IDs to a space, sea zone, pool, or deck.")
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

    p_del = add_sub("delete", help="Delete 1+ visible piece IDs (e.g. temporary markers).")
    p_del.add_argument("piece_ids", nargs="+", help="Piece ID(s), space- or comma-separated")
    p_del.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_del.set_defaults(func=cmd_delete)

    p_pr = add_sub("prop", help="Set a GlobalProperty (e.g. `./his prop StPetersCP 3`).")
    p_pr.add_argument("name", help="GlobalProperty name")
    p_pr.add_argument("value", help="New value")
    p_pr.add_argument("--actor", default=None, help="Actor attribution (auto-detected via HIS_ROLE)")
    p_pr.set_defaults(func=cmd_prop)

    p_roll = add_sub("roll", help="Roll native VASSAL dice (e.g. `./his roll England:5 France:4 --label 'Edinburgh'`).")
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
    p_dm.add_argument("--actor", default=None, help="Acting power / override (auto-detected).")
    p_dm.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force).")
    p_dm.add_argument("--force", action="store_true", help="Override phase / ownership / permanent religious war guardrails.")
    p_dm.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_dm.set_defaults(func=cmd_diplo_mark)

    p_am = add_sub("activate-minor", help="Atomically activate or --deactivate Venice/Scotland/Hungary/Genoa for a Major Power.")
    p_am.add_argument("minor", help="Minor power: Venice, Scotland, Hungary, or Genoa.")
    p_am.add_argument("--by", required=True, help="Activating Major Power.")
    p_am.add_argument("--from", dest="from_power", default=None, help="Previous major ally whose control markers on minor spaces should transfer (auto-detected if omitted).")
    p_am.add_argument("--deactivate", action="store_true", help="Deactivate minor alliance and return minor spaces.")
    p_am.add_argument("--actor", default=None, help="Acting power / override (auto-detected).")
    p_am.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force).")
    p_am.add_argument("--force", action="store_true", help="Override ownership / validation guardrails.")
    p_am.add_argument("--quiet", action="store_true", help="Skip silent [ACT] narration.")
    p_am.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_am.set_defaults(func=cmd_activate_minor)

    p_dr = add_sub("draw", help="Draw cards from a deck into a hand (fog-of-war safe; pass --override for >2 or cross-power event draws).")
    p_dr.add_argument("count", nargs="?", type=int, default=1, help="Number of cards to draw (default: 1).")
    p_dr.add_argument("--to", default=None, help="Target Major Power (defaults to own role; cross-power draws remain redacted).")
    p_dr.add_argument("--deck", default="Cards", help="Source deck (default: Cards).")
    p_dr.add_argument("--actor", default=None, help="Actor attribution.")
    p_dr.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force).")
    p_dr.add_argument("--force", action="store_true", help="Override 1-2 card / active-event / self-only draw guardrails.")
    p_dr.set_defaults(func=cmd_draw)

    p_tr = add_sub("track", help="Advance Power Card CP tracks (stpeters-cp, *-nt, *-bible) or adjust VP tracks (chateaux, piracy, stpeters-vp).")
    p_tr.add_argument("name", help="Track name: stpeters-cp, german/english/french-nt, german/english/french-bible, chateaux, piracy, stpeters-vp.")
    p_tr.add_argument("change", help="Delta (+N, or -N / =N with --override/--force).")
    p_tr.add_argument("--debater-bonus", default=None, help="Commit eligible Scripture translation debater (Luther, Melanchthon, Tyndale, Coverdale, Olivetan) for +1 free space.")
    p_tr.add_argument("--actor", default=None, help="Acting power / override (auto-detected).")
    p_tr.add_argument("--free", action="store_true", help="Do not debit impulse CP ledger.")
    p_tr.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force/--free).")
    p_tr.add_argument("--force", action="store_true", help="Override phase / ownership / -N / =N guardrails.")
    p_tr.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_tr.set_defaults(func=cmd_track)

    p_jes = add_sub("jesuit", help="Rule 18.7 Found Jesuit University in a Catholic space (Papacy: 3 CP, 2 CP with --debater-bonus Loyola, or --free).")
    p_jes.add_argument("space", help="Catholic Christian space without an existing Jesuit University.")
    p_jes.add_argument("--debater-bonus", default=None, help="Commit Loyola to found for 2 CP instead of 3 CP.")
    p_jes.add_argument("--actor", default=None, help="Actor attribution / override (auto-detected).")
    p_jes.add_argument("--free", action="store_true", help="Do not charge CP to impulse ledger (e.g. Society of Jesus).")
    p_jes.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force/--free).")
    p_jes.add_argument("--force", action="store_true", help="Override phase / ownership / eligibility guardrails.")
    p_jes.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_jes.set_defaults(func=cmd_jesuit)

    p_dbt = add_sub("debate", help="Draw (`--draw`) or resolve (`--resolve`, auto-applies burn/disgrace) a Theological Debate.")
    p_dbt.add_argument("--zone", required=True, help="Language zone (German, French, English)")
    p_dbt.add_argument("--target", default="uncommitted", choices=["uncommitted", "committed"], help="Defender commitment pool")
    p_dbt.add_argument("--side", default=None, help="Attacking power (Papacy or Protestant; defaults to own role)")
    p_dbt.add_argument("--attacker", default=None, help="Named attacker debater (Leipzig Debate, Round 2 Bullinger, or --override)")
    p_dbt.add_argument("--defender", default=None, help="Named defender debater (Here I Stand Luther, Round 2 Bullinger, or --override)")
    p_dbt.add_argument("--exclude", action="append", default=[], help="Excluded debater name(s) (Leipzig Debate or --override)")
    p_dbt.add_argument("--papal-mod", type=int, default=0, help="Manual modifier to Papal dice")
    p_dbt.add_argument("--prot-mod", type=int, default=0, help="Manual modifier to Protestant dice")
    p_dbt.add_argument("--draw", action="store_true", help="Stage 1: randomly draw & lock debaters, check Here I Stand eligibility without rolling")
    p_dbt.add_argument("--resolve", action="store_true", help="Stage 2: roll dice, auto-roll Campeggio, commit debaters, and burn/disgrace if fatal (default when --draw omitted)")
    p_dbt.add_argument("--apply", action="store_true", help="(Default on --resolve; retained for compatibility)")
    p_dbt.add_argument("--no-apply", action="store_true", help="Skip auto burn/disgrace on fatal margin")
    p_dbt.add_argument("--free", action="store_true", help="Do not charge 3 CP to attacker's impulse ledger")
    p_dbt.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force/--free)")
    p_dbt.add_argument("--force", action="store_true", help="Override debater-selection / phase / turn-order / pause guardrails")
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

    p_db = add_sub("debater", help="Piece-ID-free debater management (--commit, --uncommit, --burn, --disgrace, --return-pool, or [GM] --turn-setup N).")
    p_db.add_argument("name", nargs="?", default=None, help="Debater name (e.g. Bucer, Eck, Contarini).")
    db_g = p_db.add_mutually_exclusive_group()
    db_g.add_argument("--commit", action="store_true", help="Commit uncommitted debater.")
    db_g.add_argument("--uncommit", action="store_true", help="Uncommit debater.")
    db_g.add_argument("--burn", action="store_true", help="Burn Protestant debater at the stake.")
    db_g.add_argument("--disgrace", action="store_true", help="Disgrace Catholic debater.")
    db_g.add_argument("--return-pool", action="store_true", help="Return debater to its Religion pool (e.g. from offboard).")
    db_g.add_argument("--turn-setup", type=int, default=None, help="[GM] Uncommit all debaters & add Turn N debaters onto Religion.")
    p_db.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_db.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force).")
    p_db.add_argument("--force", action="store_true", help="Override ownership / validation guardrails.")
    p_db.add_argument("--dry-run", action="store_true", help="Preview without mutating VASSAL.")
    p_db.set_defaults(func=cmd_debater)

    p_ch = add_sub("chateau", help="France's Patron of the Arts Chateau Table (`--roll` auto-updates ChateauxVP and draws card(s)).")
    p_ch.add_argument("--roll", action="store_true", help="Roll native VASSAL 1d6, increment ChateauxVP, and draw card(s) automatically.")
    p_ch.add_argument("--apply", action="store_true", help="(Default on --roll; retained for compatibility)")
    p_ch.add_argument("--no-apply", action="store_true", help="Roll only without mutating ChateauxVP or drawing cards.")
    p_ch.add_argument("--tournament", action="store_true", help="Include +1 Tournament Scenario modifier.")
    p_ch.add_argument("--mod", type=int, default=0, help="Extra manual die modifier.")
    p_ch.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_ch.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force).")
    p_ch.add_argument("--force", action="store_true", help="Override phase / played-card guardrails.")
    p_ch.set_defaults(func=cmd_chateau)

    p_pr = add_sub("pregnancy", help="England's Henry's Wives Pregnancy Chart (`--roll` auto-bumps and applies the Wife marker).")
    p_pr.add_argument("--roll", action="store_true", help="Roll native VASSAL 1d6, auto-bump past occupied lines, and apply marker.")
    p_pr.add_argument("--apply", action="store_true", help="(Default on --roll; retained for compatibility)")
    p_pr.add_argument("--no-apply", action="store_true", help="Roll only without mutating the Wife marker.")
    p_pr.add_argument("--wife", default=None, help="Override current wife name (auto-detected from Henry's Marital Status).")
    p_pr.add_argument("--mod", type=int, default=0, help="Extra manual die modifier.")
    p_pr.add_argument("--actor", default=None, help="Actor attribution / override.")
    p_pr.add_argument("--override", default=None, help="Audited card/rule override reason (implies --force).")
    p_pr.add_argument("--force", action="store_true", help="Override ownership / validation guardrails.")
    p_pr.set_defaults(func=cmd_pregnancy)
