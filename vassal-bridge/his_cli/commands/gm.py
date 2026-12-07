"""Game Master (GM) lifecycle, deck/card administration, Winter, and New World subcommands."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

from his_cli.domain import (
    COLONY_OWNER_MAP,
    compute_new_world_plan,
    compute_new_world_riches_plan,
    compute_turn_draw_counts,
    evaluate_raider_roll,
    evaluate_riches_roll,
    load_map_json,
    load_tables_json,
    make_validation,
    pick_open_colony_slot,
    plan_winter_cleanup,
    resolve_new_world_outcome,
)
from his_cli.infra import (
    MAJOR_POWERS,
    auto_checkpoint_save,
    clear_sitrep_snapshot,
    http_get_json,
    http_post_json,
    norm_key,
    normalize_power,
    normalize_role,
    roll_vassal_dice,
    split_csv_args,
    transition_runtime_phase,
    update_impulse_runtime,
)

from .context import (
    CliContext,
    SubparserAdder,
    add_override_flags,
    check_cp_precondition,
    check_phase_and_turn_block,
    debit_impulse_cp,
    emit_override_audit,
    enforce_power_ownership,
    fetch_commands_by_id,
    is_gm_caller,
    load_runtime_optional,
    post_batch,
    print_blockers_and_fail,
    print_validation_lines,
    resolve_actor,
    resolve_checkpoint_path,
    resolve_override,
    run_debater_turn_setup,
)
from .orchestration import reset_panes


# ==================== Shared Card Deal Helpers ====================

def prepare_turn_deal_plan(
    base_url: str,
    viewer: str,
    *,
    overrides: Optional[Dict[str, int]] = None,
    state: Optional[dict] = None,
) -> Tuple[dict, dict]:
    """Fetch state (if omitted) and compute Phase 2 Card Draw counts with optional overrides."""
    map_json = load_map_json()
    tables_json = load_tables_json()
    if state is None:
        state = http_get_json(base_url, "/api/state", {"viewer": viewer, "maps": "Map,Power Cards"})
    live_map = (state.get("maps") or {}).get("Map") or {}
    pc_map = (state.get("maps") or {}).get("Power Cards") or {}
    calc = compute_turn_draw_counts(live_map, pc_map, map_json, tables_json)
    if overrides:
        for row in calc["draws"]:
            if row["power"] in overrides:
                row["totalDraw"] = overrides[row["power"]]
                row["overridden"] = True
    return state, calc


def execute_turn_deal(
    base_url: str,
    viewer: str,
    actor: str,
    *,
    deck: str = "Cards",
    overrides: Optional[Dict[str, int]] = None,
    state: Optional[dict] = None,
    calc: Optional[dict] = None,
    purge: bool = True,
) -> Tuple[dict, Optional[dict], List[dict]]:
    """
    Optionally purge stray 2-player `(D)` cards and deal Phase 2 Card Draw counts
    from `deck` to each Major Power. Returns `(calc, purge_resp, dealt)`.
    """
    if calc is None:
        _st, calc = prepare_turn_deal_plan(base_url, viewer, overrides=overrides, state=state)
    purge_resp: Optional[dict] = None
    if purge:
        purge_resp = http_post_json(base_url, "/api/decks/purge-diplomacy", {"deck": deck, "actor": actor})
    dealt: List[dict] = []
    for row in calc["draws"]:
        cnt = int(row["totalDraw"])
        if cnt <= 0:
            continue
        resp = http_post_json(
            base_url,
            "/api/decks/draw",
            {"deck": deck, "count": cnt, "toSide": row["power"], "actor": actor},
        )
        dealt.append({
            "power": row["power"],
            "count": resp.get("drawnCount", 0),
            "remaining": resp.get("remainingInDeck"),
        })
    return calc, purge_resp, dealt


# ==================== Card Dealing, Deck & Hand Management ====================

def cmd_deal(args: argparse.Namespace, ctx: CliContext) -> int:
    actor = resolve_actor(args, ctx)
    results = []
    for spec in args.specs:
        if ":" not in spec:
            print(f"ERROR: Expected Power:Count (e.g. Ottoman:5), got '{spec}'.", file=sys.stderr)
            return 2
        raw_p, raw_c = spec.split(":", 1)
        power = normalize_power(raw_p)
        if not power or power not in MAJOR_POWERS:
            print(f"ERROR: Unknown major power '{raw_p}'.", file=sys.stderr)
            return 2
        count = int(raw_c)
        if count <= 0:
            continue
        resp = http_post_json(ctx.base_url, "/api/decks/draw", {"deck": args.deck, "count": count, "toSide": power, "actor": actor})
        results.append({"power": power, "count": resp.get("drawnCount", 0), "remaining": resp.get("remainingInDeck")})
    if ctx.as_json:
        print(json.dumps(results, indent=2))
    else:
        summary = " | ".join(f"{r['power']} +{r['count']}" for r in results)
        rem = results[-1]["remaining"] if results else "?"
        print(f"Dealt from {args.deck}: {summary} (remaining={rem})")
    return 0


def cmd_deal_turn(args: argparse.Namespace, ctx: CliContext) -> int:
    overrides: Dict[str, int] = {}
    for spec in split_csv_args(args.override):
        if ":" not in spec:
            print(f"ERROR: Expected --override Power:Count (e.g. Ottoman:6), got '{spec}'.", file=sys.stderr)
            return 2
        rp, rc = spec.split(":", 1)
        p = normalize_power(rp)
        if not p or p not in MAJOR_POWERS:
            print(f"ERROR: Unknown power '{rp}' in --override.", file=sys.stderr)
            return 2
        overrides[p] = int(rc)

    state, calc = prepare_turn_deal_plan(ctx.base_url, ctx.viewer, overrides=overrides)

    if ctx.as_json and args.dry_run:
        print(json.dumps(calc, indent=2))
        return 0

    print("=== Phase 2 Card Draw Calculation ===")
    for row in calc["draws"]:
        rb = f" +{row['rulerBonus']} ({row['ruler']})" if row["rulerBonus"] else f" ({row['ruler']})"
        mods = f" mods={row['cardModifiers']}" if row["cardModifiers"] else ""
        unr = f" [UNREST skipped: {','.join(row['unrestSkipped'])}]" if row["unrestSkipped"] else ""
        ovr = " [OVERRIDE]" if row.get("overridden") else ""
        print(f"  {row['power']:<11} -> {row['totalDraw']} card(s)  [{row['basis']} -> {row['baseCards']}{rb}{mods}{unr}]{ovr}")

    if calc["unreturnedHomes"]:
        print("WARN: Unreturned played Home Cards on Power Cards: " + ", ".join(calc["unreturnedHomes"]))
        if not args.dry_run and not args.force:
            print("Refusing to deal while Home Cards remain unreturned (pass --force or return them first).", file=sys.stderr)
            return 1

    if args.dry_run:
        print("[DRY-RUN] Re-run without --dry-run to purge stray (D) cards and deal.")
        return 0

    if not getattr(args, "no_checkpoint", False):
        cur_turn = (state.get("turn") or {}).get("turn", "x")
        auto_checkpoint_save(ctx.base_url, f"t{cur_turn}-pre-deal", ctx.session_path)

    actor = resolve_actor(args, ctx)
    calc, purge_resp, dealt = execute_turn_deal(
        ctx.base_url,
        ctx.viewer,
        actor,
        deck=args.deck,
        calc=calc,
        purge=True,
    )
    if purge_resp and purge_resp.get("purgedCount"):
        print(f"Purged {purge_resp['purgedCount']} stray (D) card(s) back to Diplomacy Deck.")

    if ctx.as_json:
        print(json.dumps({"calc": calc, "dealt": dealt}, indent=2))
        return 0
    rem = dealt[-1]["remaining"] if dealt else "?"
    print("Dealt: " + " | ".join(f"{r['power']} +{r['count']}" for r in dealt) + f" (Cards remaining={rem})")
    return 0


def cmd_transfer_random(args: argparse.Namespace, ctx: CliContext) -> int:
    from_p = normalize_power(args.from_power)
    if not from_p or from_p not in MAJOR_POWERS:
        print(f"ERROR: Unknown --from power '{args.from_power}'.", file=sys.stderr)
        return 2
    actor = resolve_actor(args, ctx)
    payload: Dict[str, Any] = {
        "fromSide": from_p,
        "count": int(args.count),
        "excludeHome": not args.allow_home,
        "excludeMandatory": bool(args.exclude_mandatory),
        "actor": actor,
    }
    to_low = norm_key(args.to)
    if to_low in ("discard", "discard pile"):
        payload["toDeck"] = "Discard Pile"
    elif to_low in ("removed", "removed from game"):
        payload["toDeck"] = "Removed From Game"
    else:
        to_p = normalize_power(args.to)
        if not to_p or to_p not in MAJOR_POWERS:
            print(f"ERROR: Unknown --to power or deck '{args.to}'.", file=sys.stderr)
            return 2
        payload["toSide"] = to_p

    resp = http_post_json(ctx.base_url, "/api/hands/transfer-random", payload)
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
        return 0
    if resp.get("cards"):
        c_str = ", ".join(f"{c['name']} ({c.get('cp', '?')} CP)" for c in resp["cards"])
        print(f"Randomly discarded from {from_p} -> {resp.get('toDeck')}: {c_str} ({from_p} hand now {resp.get('fromRemainingCount')})")
    else:
        print(f"Transferred {resp.get('transferredCount')} random card(s): {from_p} -> {resp.get('toSide')} ({from_p} hand now {resp.get('fromRemainingCount')})")
    return 0


def cmd_purge_diplomacy(args: argparse.Namespace, ctx: CliContext) -> int:
    actor = resolve_actor(args, ctx)
    resp = http_post_json(ctx.base_url, "/api/decks/purge-diplomacy", {"deck": args.deck, "actor": actor})
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
    else:
        print(
            f"Purged {resp.get('purgedCount', 0)} stray (D) card(s) from {resp.get('deck')} -> Diplomacy Deck "
            f"(Cards={resp.get('remainingCount')}, Diplomacy Deck={resp.get('diplomacyDeckCount', '?')})"
        )
    return 0


def cmd_deck(args: argparse.Namespace, ctx: CliContext) -> int:
    actor = resolve_actor(args, ctx)
    if args.deck_action == "shuffle":
        resp = http_post_json(ctx.base_url, "/api/decks/shuffle", {"deck": args.name, "actor": actor})
        if ctx.as_json:
            print(json.dumps(resp, indent=2))
        else:
            print(f"Shuffled deck '{args.name}' (logSeq=#{resp.get('logSeq', '?')})")
        return 0
    if args.deck_action == "extract":
        if ctx.caller_role and ctx.caller_role != "GM":
            print("ERROR: `deck extract` is a GM-only command (Rule 19.8 due-date events / deck admin).", file=sys.stderr)
            return 2
        src_deck = getattr(args, "from_deck", None) or "Cards"
        payload = {
            "deck": src_deck,
            "card": args.name,
            "actor": actor,
            "viewer": ctx.viewer,
            "shuffle": not bool(getattr(args, "no_shuffle", False)),
            "dryRun": bool(getattr(args, "dry_run", False)),
        }
        cmd_str = getattr(args, "command", None)
        if cmd_str:
            payload["command"] = cmd_str
        if args.to:
            to_p = normalize_power(args.to)
            if to_p and to_p in MAJOR_POWERS:
                payload["toSide"] = to_p
            else:
                payload["toDeck"] = args.to
        resp = http_post_json(ctx.base_url, "/api/decks/extract", payload)
        if ctx.as_json:
            print(json.dumps(resp, indent=2))
            return 0
        if not resp.get("found"):
            print(f"Card '{args.name}' not found in deck '{resp.get('deck', src_deck)}' (count={resp.get('remainingCount', '?')}).")
            return 0
        prefix = "[DRY-RUN] " if resp.get("dryRun") else ""
        cnum = f"#{resp['cardNumber']} " if (resp.get("cardNumber") or -1) > 0 else ""
        if resp.get("dryRun"):
            print(
                f"{prefix}Found {cnum}'{resp.get('name')}' (id={resp.get('id')}) in '{resp.get('deck')}' "
                f"| commands={resp.get('commands')}"
            )
        elif resp.get("commandExecuted"):
            print(
                f"Extracted {cnum}'{resp.get('name')}' from '{resp.get('deck')}' -> executed '{resp.get('commandExecuted')}' "
                f"(deck now {resp.get('remainingCount')}, logSeq=#{resp.get('logSeq', '?')})"
            )
        else:
            print(
                f"Extracted {cnum}'{resp.get('name')}' from '{resp.get('deck')}' -> {resp.get('map')}/{resp.get('location')} "
                f"(deck now {resp.get('remainingCount')}, logSeq=#{resp.get('logSeq', '?')})"
            )
        return 0
    payload: Dict[str, Any] = {"deck": args.name, "actor": actor}
    if args.to:
        payload["toDeck"] = args.to
    if args.force:
        payload["force"] = True
    resp = http_post_json(ctx.base_url, "/api/decks/send", payload)
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
    else:
        print(f"Sent deck '{args.name}' -> '{resp.get('targetDeck', resp.get('toDeck', args.to or 'target'))}' (moved={resp.get('movedCount', '?')})")
    return 0


# Rule 19.8 Mandatory Events with Turn Winter due dates
RULE_19_8_DUE_EVENTS: List[Tuple[int, str]] = [
    (2, "Clement VII"),
    (3, "Barbary Pirates"),
    (4, "Schmalkaldic League"),
    (4, "Paul III"),
]


def _check_rule_19_8_due_events(ctx: CliContext, cur_turn: int) -> List[dict]:
    """Probe `Cards` deck (GM dry-run) for any Rule 19.8 Mandatory Events due by `cur_turn` Winter."""
    due_found: List[dict] = []
    for due_turn, card_title in RULE_19_8_DUE_EVENTS:
        if cur_turn < due_turn:
            continue
        try:
            probe = http_post_json(
                ctx.base_url,
                "/api/decks/extract",
                {"deck": "Cards", "card": card_title, "viewer": ctx.viewer, "dryRun": True},
            )
            if probe.get("found"):
                due_found.append({
                    "dueTurn": due_turn,
                    "title": probe.get("name") or card_title,
                    "cardNumber": probe.get("cardNumber"),
                    "id": probe.get("id"),
                    "commands": probe.get("commands") or [],
                })
        except Exception:
            pass
    return due_found


# ==================== Winter Cleanup & New World ====================

def cmd_winter_cleanup(args: argparse.Namespace, ctx: CliContext) -> int:
    map_json = load_map_json()
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map,Land/Naval Units"})
    live_map = state["maps"]["Map"]
    pool_pieces = (state["maps"].get("Land/Naval Units") or {}).get("pieces") or []

    plan = plan_winter_cleanup(live_map, pool_pieces, map_json)
    major_allies = plan["majorAlliances"]
    piracy_markers = plan["piracyMarkers"]
    loan_removals = plan.get("loanRemovals") or []
    cap_adds = plan["capitalAdds"]
    cap_skips = plan["capitalSkips"]
    cur_turn = int(((state.get("turn") or {}).get("turn")) or 1)
    due_events = [] if getattr(args, "no_due_events", False) else _check_rule_19_8_due_events(ctx, cur_turn)

    if args.dry_run:
        if ctx.as_json:
            print(json.dumps({"dryRun": True, **plan, "dueMandatoryEvents": due_events}, indent=2))
            return 0
        print("[DRY-RUN] Winter Cleanup (Rules 19.1, 19.5-19.8):")
        print(f"  Remove Loaned Markers  ({len(loan_removals)}): " + (", ".join(f"{m['label']}@{m['location']}" for m in loan_removals) or "(none)"))
        print(f"  Remove Major Alliances ({len(major_allies)}): " + (", ".join(m["location"] for m in major_allies) or "(none)"))
        print(f"  Return Piracy Markers  ({len(piracy_markers)}): " + (", ".join(m["location"] for m in piracy_markers) or "(none)"))
        cap_desc = ", ".join(
            f"{c['capital']} ({', '.join(c['added'])}{' swap ' + ','.join(c['removed']) if c['removed'] else ''})"
            for c in cap_adds
        )
        print(f"  Add +1 Capital Regular ({len(cap_adds)}): " + (cap_desc or "(none)"))
        if cap_skips:
            print("  Skipped capitals:      " + "; ".join(cap_skips))
        if due_events:
            print(
                f"  Rule 19.8 Due Events   ({len(due_events)}): "
                + ", ".join(f"#{e.get('cardNumber', '?')} {e['title']} (due Turn {e['dueTurn']})" for e in due_events)
            )
        return 0

    if not getattr(args, "no_checkpoint", False):
        auto_checkpoint_save(ctx.base_url, f"t{cur_turn}-pre-winter-cleanup", ctx.session_path)

    if plan["actions"]:
        post_batch(ctx, plan["actions"], actor="GM")

    resolved_due: List[dict] = []
    for ev in due_events:
        ev_cmds = ev.get("commands") or []
        ev_cmd = next((c for c in ev_cmds if "mandatory" in c.lower()), None) or next(
            (c for c in ev_cmds if "event" in c.lower()), "Play Mandatory Event"
        )
        res_ev = http_post_json(
            ctx.base_url,
            "/api/decks/extract",
            {
                "deck": "Cards",
                "card": ev["title"],
                "command": ev_cmd,
                "actor": "GM",
                "viewer": ctx.viewer,
                "shuffle": True,
            },
        )
        resolved_due.append(res_ev)

    update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: transition_runtime_phase(rt, "winter"))

    if ctx.as_json:
        print(json.dumps({**plan, "dueMandatoryEvents": resolved_due}, indent=2))
        return 0

    print("Winter Cleanup Complete:")
    loan_s = f", removed {len(loan_removals)} loan marker(s)" if loan_removals else ""
    print(f"  Removed {len(major_allies)} major alliance(s), returned {len(piracy_markers)} piracy marker(s) to Power Cards{loan_s}.")
    print(f"  Placed +1 regular in: {', '.join(c['capital'] for c in cap_adds) or '(none)'}.")
    if cap_skips:
        print(f"  Notes/Skipped: {'; '.join(cap_skips)}")
    if resolved_due:
        print(
            "  Rule 19.8 Due Events resolved (no 2 CP): "
            + ", ".join(f"#{r.get('cardNumber', '?')} {r.get('name')} ({r.get('commandExecuted')})" for r in resolved_due)
        )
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


def _new_world_launch(
    args: argparse.Namespace,
    ctx: CliContext,
    state: dict,
    plan: dict,
    launch_kind: str,
) -> int:
    """Handle Action-Phase `--launch explore|colonize|conquer` New World actions."""
    if launch_kind not in ("explore", "colonize", "conquer"):
        print("ERROR: --launch must be one of: explore, colonize, conquer.", file=sys.stderr)
        return 2
    force, is_free, override_reason = resolve_override(args, ctx)

    pwr = normalize_role(args.power) if getattr(args, "power", None) else resolve_actor(args, ctx)
    if pwr not in ("Hapsburgs", "England", "France"):
        print("ERROR: Only Hapsburgs, England, or France can launch New World actions (pass --power).", file=sys.stderr)
        return 2
    enforce_power_ownership(
        ctx,
        pwr,
        what=f"new-world --launch {launch_kind}",
        allowed_powers=("Hapsburgs", "England", "France"),
        force=force,
        explicit_actor=getattr(args, "actor", None),
    )

    rt_pre = load_runtime_optional(ctx, ignore_errors=True)
    actor = resolve_actor(args, ctx) if getattr(args, "actor", None) else (ctx.caller_role or pwr)
    live_pieces = (state.get("maps") or {}).get("Map", {}).get("pieces") or []
    spawner = next((p for p in live_pieces if norm_key(str(p.get("basicName") or "")) == "crossing atlantic"), None)
    adj = {"Hapsburgs": "Hapsburg", "England": "English", "France": "French"}[pwr]
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    action_desc = ""
    cp_cost = 0
    op_call: Optional[Tuple[str, dict]] = None

    if launch_kind == "explore":
        is_cabot = bool(getattr(args, "cabot", False))
        cp_cost = 0 if (is_free or is_cabot or bool(getattr(args, "mercator", False))) else 2
        avail = plan.get("availableExplorers", {}).get(pwr) or []
        if not is_cabot and not avail:
            violations.append(f"Rule 20.2: {pwr} has 0 remaining explorers in pool.")
        if not is_cabot and any(e["power"] == pwr and not e.get("isCabot") for e in plan["explorations"]):
            violations.append(f"Rule 20.2: {pwr} already has an Exploration underway in Crossing Atlantic this turn.")
        if is_cabot:
            cab = (plan.get("cabotPieces") or {}).get(pwr)
            if not cab:
                print(f"ERROR: Could not find Cabot ({adj}) counter in Corunna.", file=sys.stderr)
                return 1
            op_call = ("/api/pieces/move", {"pieceId": cab["id"], "map": "Map", "zone": "Crossing Atlantic", "actor": actor, "viewer": ctx.viewer})
            action_desc = f"Moved {cab['displayName']} ({cab['id']}) -> Crossing Atlantic"
            notes.append("Sebastian Cabot does not count against 1/turn explore limit")
        else:
            start_counts = {"Hapsburgs": 6, "England": 3, "France": 3}
            already_explored = (
                any(normalize_power(str(v)) == pwr for v in plan["claimedDiscoveries"].values())
                or len(avail) < start_counts[pwr]
            )
            if getattr(args, "charted", False):
                is_uncharted = False
            elif getattr(args, "uncharted", False):
                is_uncharted = True
            else:
                is_uncharted = not already_explored
            if not spawner:
                print("ERROR: Could not find 'Crossing Atlantic' spawner piece on Map.", file=sys.stderr)
                return 1
            cmd_name = f"{adj} Exploration ({'Uncharted' if is_uncharted else 'Charted'})"
            op_call = ("/api/pieces/command", {"pieceId": spawner["id"], "command": cmd_name, "actor": actor, "viewer": ctx.viewer})
            action_desc = f"Placed {cmd_name} in Crossing Atlantic (spawner {spawner['id']})"
            notes.append(f"{'Uncharted (-1)' if is_uncharted else 'Charts Available (0)'} | {len(avail)} explorer(s) in pool")

    elif launch_kind == "conquer":
        cp_cost = 0 if (is_free or bool(getattr(args, "smallpox", False))) else 4
        avail = plan.get("availableConquistadors", {}).get(pwr) or []
        if not avail:
            violations.append(f"Rule 20.3: {pwr} has 0 remaining conquistadors/conquest counters in pool.")
        if any(c["power"] == pwr for c in plan["conquests"]):
            violations.append(f"Rule 20.3: {pwr} already has a Conquest underway in Crossing Atlantic this turn.")
        if pwr == "Hapsburgs":
            if not spawner:
                print("ERROR: Could not find 'Crossing Atlantic' spawner piece on Map.", file=sys.stderr)
                return 1
            op_call = ("/api/pieces/command", {"pieceId": spawner["id"], "command": "Hapsburg Conquest", "actor": actor, "viewer": ctx.viewer})
            action_desc = f"Placed Hapsburg Conquest in Crossing Atlantic (spawner {spawner['id']})"
        else:
            if not avail:
                print(f"ERROR: No available {adj} Conquest counter in Corunna.", file=sys.stderr)
                return 1
            pick = avail[0]
            op_call = ("/api/pieces/move", {"pieceId": pick["id"], "map": "Map", "zone": "Crossing Atlantic", "actor": actor, "viewer": ctx.viewer})
            action_desc = f"Moved {pick['displayName']} ({pick['id']}) -> Crossing Atlantic"
        notes.append(f"{len(avail)} conquest counter(s)/conquistador(s) available")

    else:  # colonize
        cp_cost = 0 if is_free else (2 if pwr == "Hapsburgs" else 3)
        colony_names = tuple(k for k, v in COLONY_OWNER_MAP.items() if v == pwr and k != "potosi")
        col_cap = 3 if pwr == "Hapsburgs" else 2
        pool_cols = [
            p for p in live_pieces
            if str(p.get("location") or "") in ("Seville", "Corunna")
            and norm_key(str(p.get("basicName") or "")) in colony_names
        ]
        crossing_cols = [
            p for p in live_pieces
            if (str(p.get("zone") or "") == "Crossing Atlantic" or str(p.get("location") or "") == "Crossing Atlantic")
            and norm_key(str(p.get("basicName") or "")) in colony_names
        ]
        active_cols = [
            c for c in plan["colonies"]
            if norm_key(c["basicName"]) in colony_names
            or (norm_key(c["basicName"]) == "potosi" and c.get("power") == pwr)
        ]
        if crossing_cols:
            violations.append(f"Rule 20.1: {pwr} already launched a Colony this turn ({crossing_cols[0].get('name')}).")
        if len(active_cols) + len(crossing_cols) >= col_cap:
            violations.append(f"Rule 20.1: {pwr} is already at maximum colony limit ({col_cap}).")
        if not pool_cols:
            print(f"ERROR: No available {pwr} colony markers remaining in Seville/Corunna.", file=sys.stderr)
            return 1
        pick_col = pool_cols[0]
        op_call = ("/api/pieces/move", {"pieceId": pick_col["id"], "map": "Map", "zone": "Crossing Atlantic", "actor": actor, "viewer": ctx.viewer})
        action_desc = f"Moved Colony '{pick_col.get('name')}' ({pick_col['id']}) -> Crossing Atlantic"
        notes.append(f"{len(active_cols) + 1}/{col_cap} colonies")

    if getattr(args, "dry_run", False):
        val = make_validation(violations, warnings, notes)
        if ctx.as_json:
            print(json.dumps({"dryRun": True, "launch": launch_kind, "power": pwr, "cpCost": cp_cost, "action": action_desc, "validation": val}, indent=2))
        else:
            print(f"[DRY-RUN] New World Launch ({launch_kind.upper()}) for {pwr} ({cp_cost} CP): {action_desc}")
            print_validation_lines(val)
        return 0

    if not is_gm_caller(ctx) and not force:
        check_phase_and_turn_block(
            ctx,
            rt_pre,
            allowed_phases=("action",),
            require_active=True,
            what=f"new-world --launch {launch_kind}",
            force=force,
        )
        check_cp_precondition(ctx, rt_pre, pwr, cp_cost, free=is_free, force=force)
        if violations:
            return print_blockers_and_fail(violations, warnings)

    assert op_call is not None
    http_post_json(ctx.base_url, op_call[0], op_call[1])
    emit_override_audit(ctx, f"new-world --launch {launch_kind}", override_reason, power=pwr)
    _, cp_warn, cp_summary = debit_impulse_cp(ctx, pwr, cp_cost)
    if cp_warn:
        violations.append(cp_warn)
    val = make_validation(violations, warnings, notes)
    if ctx.as_json:
        print(json.dumps({"launch": launch_kind, "power": pwr, "cpCost": cp_cost, "action": action_desc, "validation": val}, indent=2))
        return 0
    print(f"Launched {pwr} {launch_kind.upper()} ({cp_cost} CP){cp_summary}: {action_desc}")
    print_validation_lines(val)
    return 0


def _new_world_riches(
    args: argparse.Namespace,
    ctx: CliContext,
    state: dict,
    commands_by_id: Dict[str, List[str]],
    nw_tbl: dict,
) -> int:
    """Handle Phase 2 Card Draw `--riches [--apply] [--dry-run]` New World Riches + Raider rolls."""
    riches_cmds: Dict[str, List[str]] = dict(commands_by_id)
    riches_cmds.update(
        fetch_commands_by_id(ctx.base_url, "Map", ctx.viewer, locations="New World Conquests,Colonies")
    )
    rplan = compute_new_world_riches_plan(state, commands_by_id=riches_cmds)
    is_dry = bool(getattr(args, "dry_run", False))
    rolls_out: List[dict] = []
    active_raiders = list(rplan["raiders"])
    galleon_set = set(rplan["galleons"])
    plant_set = set(rplan["plantations"])
    gov_set = set(rplan["colonialGovernors"])
    up_set = set(rplan["nativeUprisings"])

    if is_dry:
        preview_entries: List[dict] = []
        for ent in rplan["entries"]:
            pwr = ent["power"]
            mod = int(args.mod) + (1 if (ent["isColony"] and pwr in plant_set) else 0)
            exc = (
                "Native Uprising -> Elim"
                if pwr in up_set
                else ("Colonial Governor -> Card" if pwr in gov_set else None)
            )
            preview_entries.append({
                "entry": ent,
                "mod": mod,
                "hasGalleons": pwr in galleon_set,
                "exception": exc,
            })
        if ctx.as_json:
            print(json.dumps({**rplan, "tables": None, "dryRun": True, "preview": preview_entries}, indent=2))
            return 0
        print("=== [DRY-RUN] Phase 2: New World Riches (Rule 20.4) ===")
        if not preview_entries:
            print("  No active Colonies or Conquests on New World display.")
            return 0
        for pr in preview_entries:
            ent = pr["entry"]
            g_s = " | Galleons" if pr["hasGalleons"] else ""
            if pr["exception"]:
                print(f"  [{ent['column']}] {ent['power']} {ent['name']} (id={ent['id']}): {pr['exception']}{g_s}")
            else:
                print(f"  [{ent['column']}] {ent['power']} {ent['name']} (id={ent['id']}): 2d6 + mod({pr['mod']:+d}){g_s}")
        if active_raiders:
            print("  Active Raiders: " + ", ".join(f"{r['power']} (id={r['id']})" for r in active_raiders))
        return 0

    for ent in rplan["entries"]:
        pwr = ent["power"]
        mod = int(args.mod) + (1 if (ent["isColony"] and pwr in plant_set) else 0)
        if pwr in up_set:
            ev = {"raw": "Elim (Native Uprising)", "card": False, "depleted": False, "eliminated": True, "note": "Native Uprising exception -> Elim"}
            dice: List[int] = []
            total = 0
        elif pwr in gov_set:
            ev = {"raw": "Card (Colonial Governor)", "card": True, "depleted": False, "eliminated": False, "note": "Colonial Governor exception -> Card"}
            dice = []
            total = 0
        else:
            dice = roll_vassal_dice(
                ctx.base_url,
                count=2,
                actor=pwr if pwr in MAJOR_POWERS else "GM",
                label=f"New World Riches — {pwr} ({ent['name']})",
            )["dice"]
            total = sum(dice[:2]) + mod
            ev = evaluate_riches_roll(ent["column"], total, has_galleons=(pwr in galleon_set), tables={"newWorld": nw_tbl})

        dep_cmd = next((c for c in ent["commands"] if "deplet" in c.lower()), "Depleted" if not ent["isColony"] else None)
        applied_cmd: Optional[str] = None
        if getattr(args, "apply", False) and (ev["depleted"] or (ev["eliminated"] and not ent["isColony"])) and dep_cmd:
            http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": ent["id"], "command": dep_cmd, "actor": "GM"})
            applied_cmd = dep_cmd

        raider_results: List[dict] = []
        card_recipient = pwr if ev["card"] else None
        if ev["card"] and pwr == "Hapsburgs" and active_raiders:
            surviving_raiders: List[dict] = []
            stolen = False
            for rd in active_raiders:
                if stolen:
                    surviving_raiders.append(rd)
                    continue
                rdice = roll_vassal_dice(
                    ctx.base_url,
                    count=1,
                    actor=rd["power"] if rd["power"] in MAJOR_POWERS else "GM",
                    label=f"Raider ({rd['power']}) vs Hapsburg {ent['name']}",
                )["dice"]
                dval = rdice[0] if rdice else 3
                rev = evaluate_raider_roll(dval, has_galleons=("Hapsburgs" in galleon_set))
                raider_results.append({"raider": rd["power"], "id": rd["id"], "die": dval, **rev})
                if rev["stolen"]:
                    card_recipient = rd["power"]
                    stolen = True
                if not rev["eliminated"]:
                    surviving_raiders.append(rd)
            active_raiders = surviving_raiders

        rolls_out.append({
            "entry": ent,
            "dice": dice[:2],
            "mod": mod,
            "total": total,
            "eval": ev,
            "cardRecipient": card_recipient,
            "depCmd": dep_cmd,
            "appliedCmd": applied_cmd,
            "raiders": raider_results,
        })

    if ctx.as_json:
        print(json.dumps({**rplan, "tables": None, "results": rolls_out}, indent=2))
        return 0
    print("=== Phase 2: New World Riches (Rule 20.4) ===")
    if not rolls_out:
        print("  No active Colonies or Conquests on New World display.")
        return 0
    for ro in rolls_out:
        ent = ro["entry"]
        ev = ro["eval"]
        roll_s = f"2d6={ro['dice']} + mod({ro['mod']:+d}) = {ro['total']}" if ro["dice"] else "(exception override)"
        print(f"  [{ent['column']}] {ent['power']} {ent['name']} (id={ent['id']}): {roll_s} -> {ev['raw']} ({ev['note']})")
        for rd in ro["raiders"]:
            print(f"    Raider ({rd['raider']}, id={rd['id']}): 1d6=[{rd['die']}] -> {rd['note']}")
        if ro["cardRecipient"]:
            print(f"    Card draw: `./his draw 1 --to {ro['cardRecipient']}`")
        if ro["appliedCmd"]:
            print(f"    Applied:   `{ro['appliedCmd']}` on {ent['id']}")
        elif (ev["depleted"] or ev["eliminated"]) and ro["depCmd"]:
            print(f"    Apply:     `./his command {ent['id']} \"{ro['depCmd']}\"`")
    return 0


def _new_world_circumnavigate(
    args: argparse.Namespace,
    ctx: CliContext,
    plan: dict,
    nw_tbl: dict,
    circ_spec: str,
    *,
    has_mercator: bool,
) -> int:
    """Handle `--circumnavigate [Power=]Explorer` roll and command hint."""
    is_dry = bool(getattr(args, "dry_run", False))
    if not is_dry:
        update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: transition_runtime_phase(rt, "newworld"))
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
                detail = http_get_json(ctx.base_url, "/api/piece", {"id": piece_id, "viewer": ctx.viewer})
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
    if is_dry:
        res = {
            "type": "circumnavigation",
            "dryRun": True,
            "power": pwr or "?",
            "leader": exp_name,
            "pieceId": piece_id,
            "rating": rating,
            "mod": mod,
        }
        if ctx.as_json:
            print(json.dumps(res, indent=2))
            return 0
        print("=== [DRY-RUN] Circumnavigation Roll (Rule 20.2; never includes -1 Uncharted) ===")
        print(f"  [CIRCUMNAV] {res['power']} ({exp_name}): 2d6 + rating({rating:+d}) + mod({mod:+d})")
        return 0
    dice = roll_vassal_dice(
        ctx.base_url,
        count=2,
        actor=pwr if pwr in MAJOR_POWERS else "GM",
        label=f"Circumnavigation — {pwr or '?'} ({exp_name})",
    )["dice"]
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
    if ctx.as_json:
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


def _new_world_roll(
    args: argparse.Namespace,
    ctx: CliContext,
    plan: dict,
    nw_tbl: dict,
    assigned_exps: List[dict],
    assigned_conqs: List[dict],
    *,
    has_mercator: bool,
    has_smallpox: bool,
) -> List[dict]:
    """Roll native VASSAL 2d6 for assigned Phase 8 Exploration and Conquest voyages."""
    roll_outputs: List[dict] = []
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
        dice = roll_vassal_dice(
            ctx.base_url,
            count=2,
            actor=pwr if pwr in MAJOR_POWERS else "GM",
            label=f"New World Exploration — {pwr} ({leader_lbl})",
        )["dice"]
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
        dice = roll_vassal_dice(
            ctx.base_url,
            count=2,
            actor=pwr if pwr in MAJOR_POWERS else "GM",
            label=f"New World Conquest — {pwr} ({leader_lbl})",
        )["dice"]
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

    return roll_outputs


def _print_new_world_status(
    plan: dict,
    assigned_exps: List[dict],
    assigned_conqs: List[dict],
    roll_outputs: List[dict],
    *,
    do_draw: bool,
    do_roll: bool,
) -> None:
    """Format human-readable Phase 8 New World status, draw order, or voyage roll outputs."""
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
    print(
        "  Active Colonies:       "
        + (
            ", ".join(
                f"{c.get('power') or c['location']}:{c['name']}"
                for c in plan["colonies"]
            )
            or "(none)"
        )
    )
    if plan["modifiers"]:
        print("  Active Modifiers:      " + ", ".join(plan["modifiers"]))
    if plan["claimedDiscoveries"]:
        print("  Claimed Discoveries:   " + ", ".join(f"{k}={v}" for k, v in plan["claimedDiscoveries"].items()))
    if plan["claimedConquests"]:
        print("  Claimed Conquests:     " + ", ".join(f"{k}={v}" for k, v in plan["claimedConquests"].items()))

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


def _new_world_status(
    args: argparse.Namespace,
    ctx: CliContext,
    plan: dict,
    nw_tbl: dict,
    *,
    has_mercator: bool,
    has_smallpox: bool,
) -> int:
    """Handle Phase 8 New World status, `--draw`, and `--roll` modes."""
    exp_by_p, exp_bare = _parse_nw_assignments(getattr(args, "explorer", None))
    conq_by_p, conq_bare = _parse_nw_assignments(getattr(args, "conquistador", None))
    do_draw = bool(getattr(args, "draw", False))
    do_roll = bool(args.roll)

    if do_roll:
        rt_cur = load_runtime_optional(ctx, ignore_errors=True)
        pending_nw = (rt_cur or {}).get("pendingNewWorldDraw")
        if isinstance(pending_nw, dict):
            for p_k, nm_v in (pending_nw.get("explorers") or {}).items():
                if p_k not in exp_by_p and not exp_bare:
                    exp_by_p[p_k] = nm_v
            for p_k, nm_v in (pending_nw.get("conquistadors") or {}).items():
                if p_k not in conq_by_p and not conq_bare:
                    conq_by_p[p_k] = nm_v

    is_dry = bool(getattr(args, "dry_run", False))
    if (do_draw or do_roll) and not is_dry:
        update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: transition_runtime_phase(rt, "newworld"))

    assigned_exps: List[dict] = []
    assigned_conqs: List[dict] = []
    roll_outputs: List[dict] = []

    if do_draw or do_roll:
        assigned_exps, assigned_conqs = _assign_nw_voyages(
            plan, exp_by_p, exp_bare, conq_by_p, conq_bare, auto_draw=True
        )

    if is_dry and (do_draw or do_roll):
        if ctx.as_json:
            print(
                json.dumps(
                    {
                        **plan,
                        "tables": None,
                        "dryRun": True,
                        "drawnExplorations": assigned_exps,
                        "drawnConquests": assigned_conqs,
                    },
                    indent=2,
                )
            )
            return 0
        print("=== [DRY-RUN] Phase 8: New World Voyages ===")
        for idx, e in enumerate(assigned_exps, start=1):
            un_s = "-1 Uncharted" if e["uncharted"] else "0 Charts Available"
            print(f"  {idx}. [EXPLORATION] {e['power']:<10} {e['leader']} ({e['rating']:+d}) | {un_s} | marker={e['id']}")
        for idx, c in enumerate(assigned_conqs, start=1):
            print(f"  {idx}. [CONQUEST]    {c['power']:<10} {c['leader']} ({c['rating']:+d}) | marker={c['id']}")
        return 0

    if do_draw and not do_roll:
        saved_draw = {
            "explorers": {e["power"]: e["leader"] for e in assigned_exps if not e.get("isCabot")},
            "conquistadors": {c["power"]: c["leader"] for c in assigned_conqs},
        }

        def _save_nw_draw(rt: dict) -> None:
            rt["pendingNewWorldDraw"] = saved_draw

        update_impulse_runtime(ctx.session_path, ctx.session, _save_nw_draw)

    if do_roll:
        roll_outputs = _new_world_roll(
            args,
            ctx,
            plan,
            nw_tbl,
            assigned_exps,
            assigned_conqs,
            has_mercator=has_mercator,
            has_smallpox=has_smallpox,
        )

        def _clear_nw_draw(rt: dict) -> None:
            rt["pendingNewWorldDraw"] = None

        update_impulse_runtime(ctx.session_path, ctx.session, _clear_nw_draw)

    if ctx.as_json:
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

    _print_new_world_status(
        plan,
        assigned_exps,
        assigned_conqs,
        roll_outputs,
        do_draw=do_draw,
        do_roll=do_roll,
    )
    return 0


def _new_world_marker(
    args: argparse.Namespace,
    ctx: CliContext,
    state: dict,
    marker_kind: str,
) -> int:
    """Place or remove New World display markers (`galleons`, `plantations`, `potosi`, `governor`, `uprising`, `raider`)."""
    actor = resolve_actor(args, ctx)
    raw_pwr = getattr(args, "power", None) or actor
    pwr = normalize_power(raw_pwr) or ""
    if marker_kind == "raider":
        if pwr not in ("England", "France", "Protestant"):
            print("ERROR: `--marker raider` requires `--power England|France|Protestant`.", file=sys.stderr)
            return 2
    else:
        if pwr not in ("Hapsburgs", "England", "France"):
            print(f"ERROR: `--marker {marker_kind}` requires `--power Hapsburgs|England|France`.", file=sys.stderr)
            return 2

    galleons_region_by_power = {"Hapsburgs": "Hapsburg", "England": "English", "France": "French"}
    colonies_region_by_power = {"Hapsburgs": "Hapsburg", "England": "England", "France": "France"}
    raider_slot = {"England": "English Raider", "France": "French Raider", "Protestant": "Protestant Raider"}
    slot_map = {
        "galleons": ("Galleons", "Galleons", galleons_region_by_power.get(pwr, "Hapsburg"), "galleon"),
        "plantations": ("Plantations", "Galleons", galleons_region_by_power.get(pwr, "Hapsburg"), "plantation"),
        "potosi": ("Potosi", "Colonies", colonies_region_by_power.get(pwr, "Hapsburg"), "potosi"),
        "governor": ("Colonial Governor/Native Uprising", "Galleons", galleons_region_by_power.get(pwr, "Hapsburg"), "colonial governor"),
        "uprising": ("Colonial Governor/Native Uprising", "Galleons", galleons_region_by_power.get(pwr, "Hapsburg"), "native uprising"),
        "raider": (raider_slot.get(pwr, "French Raider"), "Galleons", "Hapsburg", "raider"),
    }
    slot_name, zone_name, region_name, match_kw = slot_map[marker_kind]
    is_dry = bool(getattr(args, "dry_run", False))
    do_remove = bool(getattr(args, "remove", False))

    if do_remove:
        live_map = (state.get("maps") or {}).get("Map") or {}
        target_ids: List[str] = []
        for p in live_map.get("pieces") or []:
            if p.get("deck"):
                continue
            zn = str(p.get("zone") or "")
            if zn not in ("Colonies", "New World Conquests", "Galleons", "NewWorld", "Crossing Atlantic"):
                continue
            nm_low = str(p.get("name") or "").lower()
            txt = f"{p.get('basicName') or ''} {p.get('name') or ''}".lower()
            if marker_kind in ("governor", "uprising"):
                if "colonial governor" in nm_low and "native uprising" not in nm_low:
                    if marker_kind != "governor":
                        continue
                elif "native uprising" in nm_low and "colonial governor" not in nm_low:
                    if marker_kind != "uprising":
                        continue
                elif match_kw not in txt:
                    continue
            elif match_kw not in txt:
                continue
            p_loc = normalize_power(str(p.get("location") or ""))
            p_own = normalize_power(str((p.get("properties") or {}).get("Owner") or (p.get("properties") or {}).get("Nationality") or ""))
            if marker_kind == "raider":
                expected_slot = raider_slot.get(pwr, "").lower()
                if expected_slot not in txt and pwr.lower().rstrip("s") not in txt and p_own != pwr:
                    continue
            else:
                if p_own and p_own != pwr:
                    continue
                if not p_own and p_loc and p_loc != pwr:
                    continue
            target_ids.append(p["id"])
        if not target_ids:
            print(f"No matching '{marker_kind}' marker found for {pwr} on the New World display.")
            return 0
        if is_dry:
            print(f"[DRY-RUN] Would remove {len(target_ids)} '{marker_kind}' marker(s) for {pwr}: {target_ids}")
            return 0
        http_post_json(ctx.base_url, "/api/pieces/delete", {"pieceIds": target_ids, "actor": actor, "viewer": ctx.viewer})
        print(f"Removed {len(target_ids)} '{marker_kind}' marker(s) for {pwr}: {target_ids}")
        return 0

    live_map = (state.get("maps") or {}).get("Map") or {}
    payload: Dict[str, Any] = {
        "slot": slot_name,
        "map": "Map",
        "zone": zone_name,
        "region": region_name,
        "actor": actor,
        "viewer": ctx.viewer,
    }
    slot_info: Optional[Tuple[int, int, int]] = None
    if marker_kind == "potosi":
        slot_info = pick_open_colony_slot(live_map, pwr)
        if slot_info is not None:
            payload["x"] = slot_info[1]
            payload["y"] = slot_info[2]
    box_note = f" box #{slot_info[0] + 1} ({slot_info[1]}, {slot_info[2]})" if slot_info is not None else ""
    if is_dry:
        if ctx.as_json:
            print(json.dumps({"dryRun": True, "marker": marker_kind, "power": pwr, "spawn": payload}, indent=2))
            return 0
        flip_note = " (+ flip to Native Uprising)" if marker_kind == "uprising" else ""
        print(f"[DRY-RUN] Spawn '{slot_name}' -> Map/{zone_name}/{region_name}{box_note} for {pwr}{flip_note}")
        return 0

    resp = http_post_json(ctx.base_url, "/api/pieces/spawn", payload)
    pid = str((resp.get("piece") or {}).get("id") or resp.get("pieceId") or "")
    flipped = False
    if marker_kind == "uprising" and pid:
        detail = http_get_json(ctx.base_url, "/api/piece", {"id": pid, "viewer": ctx.viewer})
        cmds = [str(c.get("name") or "") for c in ((detail.get("piece") or detail).get("commands") or []) if isinstance(c, dict)]
        flip_cmd = next((c for c in cmds if "uprising" in c.lower() or "flip" in c.lower()), None)
        if flip_cmd:
            http_post_json(ctx.base_url, "/api/pieces/command", {"pieceId": pid, "command": flip_cmd, "actor": actor, "viewer": ctx.viewer})
            flipped = True
    if ctx.as_json:
        out_obj: Dict[str, Any] = {"marker": marker_kind, "power": pwr, "pieceId": pid, "zone": zone_name, "region": region_name, "flipped": flipped}
        if slot_info is not None:
            out_obj["slotIndex"] = slot_info[0] + 1
            out_obj["x"] = slot_info[1]
            out_obj["y"] = slot_info[2]
        print(json.dumps(out_obj, indent=2))
        return 0
    print(f"Placed New World marker '{marker_kind}' ({slot_name}, id={pid}) -> Map/{zone_name}/{region_name}{box_note} for {pwr}.")
    return 0


def _new_world_settle(
    args: argparse.Namespace,
    ctx: CliContext,
    state: dict,
) -> int:
    """Move Crossing Atlantic colonies into each power's next open national box inside Map/Colonies."""
    actor = resolve_actor(args, ctx)
    is_dry = bool(getattr(args, "dry_run", False))
    live_map = (state.get("maps") or {}).get("Map") or {}
    power_order = {"England": 0, "France": 1, "Hapsburgs": 2}
    to_settle: List[dict] = []
    for p in live_map.get("pieces") or []:
        if p.get("deck"):
            continue
        if str(p.get("zone") or "") != "Crossing Atlantic" and str(p.get("location") or "") != "Crossing Atlantic":
            continue
        nk = norm_key(str(p.get("basicName") or p.get("name") or ""))
        pwr = COLONY_OWNER_MAP.get(nk)
        if pwr:
            reg = "Hapsburg" if pwr == "Hapsburgs" else pwr
            to_settle.append({"id": p["id"], "name": p.get("name") or p.get("basicName"), "power": pwr, "region": reg})
    if not to_settle:
        print("No colonies currently in Crossing Atlantic to settle.")
        return 0
    to_settle.sort(key=lambda c: (power_order.get(c["power"], 9), str(c["name"]), str(c["id"])))

    extra_occupied: List[Tuple[int, int]] = []
    for c in to_settle:
        slot_info = pick_open_colony_slot(
            live_map,
            c["power"],
            extra_occupied=extra_occupied,
            exclude_piece_ids={str(c["id"])},
        )
        if slot_info is not None:
            c["slotIndex"] = slot_info[0] + 1
            c["x"] = slot_info[1]
            c["y"] = slot_info[2]
            extra_occupied.append((slot_info[1], slot_info[2]))

    if is_dry:
        if ctx.as_json:
            print(json.dumps({"dryRun": True, "settled": to_settle}, indent=2))
            return 0
        print("=== [DRY-RUN] Settle Crossing Atlantic Colonies ===")
        for c in to_settle:
            box_s = f" box #{c['slotIndex']} ({c['x']}, {c['y']})" if "slotIndex" in c else ""
            print(f"  {c['power']}:{c['name']} (id={c['id']}) -> Map/Colonies/{c['region']}{box_s}")
        return 0
    for c in to_settle:
        move_payload: Dict[str, Any] = {
            "pieceId": c["id"],
            "map": "Map",
            "zone": "Colonies",
            "region": c["region"],
            "actor": actor,
            "viewer": ctx.viewer,
        }
        if "x" in c and "y" in c:
            move_payload["x"] = c["x"]
            move_payload["y"] = c["y"]
        http_post_json(ctx.base_url, "/api/pieces/move", move_payload)
    if ctx.as_json:
        print(json.dumps({"settled": to_settle}, indent=2))
        return 0
    print(
        "Settled colonies into Map/Colonies: "
        + ", ".join(
            f"{c['power']}:{c['name']} -> {c['region']}"
            + (f"#{c['slotIndex']}" if "slotIndex" in c else "")
            for c in to_settle
        )
    )
    return 0


def cmd_new_world(args: argparse.Namespace, ctx: CliContext) -> int:
    """Inspect New World state or execute `--launch`, `--marker`, `--settle`, `--riches`, `--circumnavigate`, `--draw`, or `--roll`."""
    state = http_get_json(ctx.base_url, "/api/state", {"viewer": ctx.viewer, "maps": "Map"})
    commands_by_id = fetch_commands_by_id(
        ctx.base_url,
        "Map",
        ctx.viewer,
        locations="Crossing Atlantic,Seville,Corunna",
    )

    plan = compute_new_world_plan(state, commands_by_id=commands_by_id)
    nw_tbl = plan["tables"]
    has_smallpox = any("smallpox" in m.lower() for m in plan["modifiers"])
    has_mercator = any("mercator" in m.lower() for m in plan["modifiers"]) or bool(getattr(args, "mercator", False))

    launch_kind = (getattr(args, "launch", None) or "").strip().lower()
    if launch_kind:
        return _new_world_launch(args, ctx, state, plan, launch_kind)
    marker_kind = (getattr(args, "marker", None) or "").strip().lower()
    if marker_kind:
        return _new_world_marker(args, ctx, state, marker_kind)
    if getattr(args, "settle", False):
        return _new_world_settle(args, ctx, state)
    if getattr(args, "riches", False):
        return _new_world_riches(args, ctx, state, commands_by_id, nw_tbl)
    circ_spec = getattr(args, "circumnavigate", None)
    if circ_spec:
        return _new_world_circumnavigate(args, ctx, plan, nw_tbl, circ_spec, has_mercator=has_mercator)
    return _new_world_status(args, ctx, plan, nw_tbl, has_mercator=has_mercator, has_smallpox=has_smallpox)


# ==================== Turn Control, Undo & Checkpoints ====================

def cmd_turn(args: argparse.Namespace, ctx: CliContext) -> int:
    actor = resolve_actor(args, ctx)
    if args.turn_action == "next" and not getattr(args, "no_checkpoint", False):
        auto_checkpoint_save(ctx.base_url, "pre-turn-next", ctx.session_path)
    payload: Dict[str, Any] = {"action": args.turn_action, "actor": actor}
    if args.value is not None:
        payload["state"] = str(args.value)
    resp = http_post_json(ctx.base_url, "/api/turn", payload)
    if args.turn_action == "next":
        update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: transition_runtime_phase(rt, "card_draw"))
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
        return 0
    t_info = resp.get("turn") or {}
    print(f"Turn action '{args.turn_action}' complete -> Turn {t_info.get('turn', '?')} (logSeq=#{resp.get('logSeq', '?')})")
    return 0


def cmd_turn_advance(args: argparse.Namespace, ctx: CliContext) -> int:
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
    state, draw_calc = prepare_turn_deal_plan(ctx.base_url, ctx.viewer)
    cur_turn = int(((state.get("turn") or {}).get("turn")) or 1)
    decks = {d["name"]: int(d.get("count") or 0) for d in (state.get("decks") or [])}
    turn_deck_name = f"Turn {target_turn}"
    turn_deck_count = decks.get(turn_deck_name, 0)
    draw_counts = {row["power"]: int(row["totalDraw"]) for row in draw_calc["draws"]}

    deb_preview = run_debater_turn_setup(ctx.base_url, ctx.viewer, target_turn, dry_run=True) if not getattr(args, "no_debaters", False) else None
    deb_step = (
        f"2b. Debater setup: uncommit {len(deb_preview['uncommitted'])}, add Turn {target_turn} debaters ({', '.join(deb_preview['entered']) or 'none'})"
        if deb_preview is not None
        else "2b. (Skipped debater setup: --no-debaters)"
    )

    steps = [
        f"1. Save checkpoint: saves/auto-t{cur_turn}-end.vsav",
        f"2. Advance TurnTracker: Turn {cur_turn} -> Turn {target_turn}",
        deb_step,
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
        saved = auto_checkpoint_save(ctx.base_url, f"t{cur_turn}-end", ctx.session_path)
        print(f"  [1] Checkpoint saved: {saved or '(skipped)'}")

    http_post_json(ctx.base_url, "/api/turn", {"action": "next", "actor": "GM"})
    update_impulse_runtime(ctx.session_path, ctx.session, lambda rt: transition_runtime_phase(rt, "card_draw"))
    print(f"  [2] TurnTracker advanced -> Turn {target_turn}.")

    if not getattr(args, "no_debaters", False):
        deb_done = run_debater_turn_setup(ctx.base_url, ctx.viewer, target_turn, dry_run=False)
        print(f"  [2b] Debaters: uncommitted {len(deb_done['uncommitted'])}, entered {', '.join(deb_done['entered']) or '(none)'}.")
        if deb_done["skippedConditional"]:
            print("       Held conditional: " + ", ".join(deb_done["skippedConditional"]))

    if turn_deck_count > 0:
        http_post_json(ctx.base_url, "/api/decks/send", {"deck": turn_deck_name, "actor": "GM"})
        http_post_json(ctx.base_url, "/api/decks/shuffle", {"deck": "Cards", "actor": "GM"})
        print(f"  [3] Sent '{turn_deck_name}' ({turn_deck_count} card(s)) -> Cards & shuffled.")
    else:
        print(f"  [3] No '{turn_deck_name}' deck cards to add.")

    purge = http_post_json(ctx.base_url, "/api/decks/purge-diplomacy", {"deck": "Cards", "actor": "GM"})
    print(f"  [4] Purged {purge.get('purgedCount', 0)} stray (D) card(s).")

    fresh_calc, _purge, _dealt = execute_turn_deal(ctx.base_url, ctx.viewer, "GM", purge=False)
    fresh_counts = {row["power"]: int(row["totalDraw"]) for row in fresh_calc["draws"]}
    print("  [5] Dealt Turn Card Draw: " + ", ".join(f"{p}:{fresh_counts.get(p, 0)}" for p in MAJOR_POWERS))

    if not args.no_reset:
        rc = reset_panes(
            ctx,
            turn=target_turn,
            note=args.summary or f"Turn {target_turn} cards dealt",
            with_strategy=True,
        )
        print(f"  [6] Pane reset + Turn {target_turn} strategy update launched (rc={rc}).")
        return rc

    return 0


def cmd_undo(args: argparse.Namespace, ctx: CliContext) -> int:
    resp = http_post_json(ctx.base_url, "/api/undo", {"count": int(args.count)})
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
        return 0
    print(f"Undid {resp.get('undoneCount', resp.get('undone', args.count))} VASSAL command(s) (logSeq=#{resp.get('logSeq', '?')})")
    return 0


def cmd_save(args: argparse.Namespace, ctx: CliContext) -> int:
    out_path = resolve_checkpoint_path(args.name, ctx)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    resp = http_post_json(ctx.base_url, "/api/game/save", {"path": out_path})
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
    else:
        print(f"Saved checkpoint: {out_path}")
    return 0


def cmd_load(args: argparse.Namespace, ctx: CliContext) -> int:
    in_path = resolve_checkpoint_path(args.name, ctx)
    payload: Dict[str, Any] = {"path": in_path}
    if args.side:
        payload["side"] = normalize_role(args.side) or args.side
    resp = http_post_json(ctx.base_url, "/api/game/load", payload)

    def _reset_on_load(rt: dict) -> None:
        raw_phase = getattr(args, "phase", None)
        transition_runtime_phase(
            rt,
            phase=(str(raw_phase).strip().lower() if raw_phase else None),
            clear_passes=True,
            clear_impulse=True,
            clear_active=True,
            clear_history=True,
        )
        rt["barriers"] = {}
        rt["pendingNewWorldDraw"] = None

    update_impulse_runtime(ctx.session_path, ctx.session, _reset_on_load)
    for mp in MAJOR_POWERS:
        clear_sitrep_snapshot(mp, ctx.session_path)
    clear_sitrep_snapshot("GM", ctx.session_path)
    if ctx.as_json:
        print(json.dumps(resp, indent=2))
        return 0
    print(f"Loaded checkpoint: {in_path} (logSeq=#{resp.get('logSeq', '?')})")
    return 0


# ==================== Subparser Registration ====================

def register_gm_subcommands(add_sub: SubparserAdder) -> None:
    """Register all GM bookkeeping, card-deal, turn-lifecycle, and checkpoint subcommands."""
    p_dl = add_sub("deal", help="[GM] Deal cards to 1+ powers (e.g. `./his deal Ottoman:5 Hapsburgs:7`).")
    p_dl.add_argument("specs", nargs="+", help="Power:Count specs")
    p_dl.add_argument("--deck", default="Cards", help="Source deck (default: Cards)")
    p_dl.add_argument("--actor", default=None, help="Actor attribution (default: GM)")
    p_dl.set_defaults(func=cmd_deal)

    p_dlt = add_sub("deal-turn", help="[GM] Auto-calculate Phase 2 Card Draw counts (keys+rulers+mods), purge (D), and deal.")
    p_dlt.add_argument("--deck", default="Cards", help="Source deck (default: Cards)")
    p_dlt.add_argument("--override", action="append", default=[], help="Override Power:Count (e.g. --override France:5)")
    p_dlt.add_argument("--force", action="store_true", help="Deal even if played Home Cards are still on Power Cards")
    p_dlt.add_argument("--no-checkpoint", action="store_true", help="Skip rolling auto-checkpoint before dealing")
    p_dlt.add_argument("--dry-run", action="store_true", help="Preview calculation without mutating VASSAL")
    p_dlt.add_argument("--actor", default=None, help="Actor attribution (default: GM)")
    p_dlt.set_defaults(func=cmd_deal_turn)

    p_tr = add_sub("transfer-random", help="Transfer/discard random non-Home card(s) cleanly (fog-of-war safe).")
    p_tr.add_argument("--from", dest="from_power", required=True, help="Source major power")
    p_tr.add_argument("--to", required=True, help="Destination major power, 'Discard Pile', or 'Removed From Game'")
    p_tr.add_argument("--count", type=int, default=1, help="Number of cards (default: 1)")
    p_tr.add_argument("--allow-home", action="store_true", help="Allow Home Cards to be picked")
    p_tr.add_argument("--exclude-mandatory", action="store_true", help="Exclude Mandatory Events from pool")
    p_tr.add_argument("--actor", default=None, help="Actor attribution (auto-detected)")
    p_tr.set_defaults(func=cmd_transfer_random)

    p_pg = add_sub("purge-diplomacy", help="[GM] Purge stray 2-player (D) cards from Cards back to Diplomacy Deck.")
    p_pg.add_argument("--deck", default="Cards", help="Deck to purge (default: Cards)")
    p_pg.add_argument("--actor", default=None, help="Actor attribution (default: GM)")
    p_pg.set_defaults(func=cmd_purge_diplomacy)

    p_dk = add_sub("deck", help="Shuffle (`deck shuffle Cards`), bulk-send (`deck send 'Turn 3'`), or [GM] extract (`deck extract 'Clement VII' --command 'Play as Event'`).")
    p_dk.add_argument("deck_action", choices=["shuffle", "send", "extract"], help="shuffle, send, or extract (GM-only)")
    p_dk.add_argument("name", help="Source deck name (for shuffle/send) or card title/# (for extract)")
    p_dk.add_argument("--from", dest="from_deck", default="Cards", help="Source deck for `extract` (default: Cards)")
    p_dk.add_argument("--command", default=None, help="With `extract`: execute this right-click command on the card (e.g. 'Play as Event')")
    p_dk.add_argument("--to", default=None, help="Explicit target deck/power for `send` or `extract`")
    p_dk.add_argument("--no-shuffle", action="store_true", help="With `extract`: do not reshuffle the source deck afterwards")
    p_dk.add_argument("--dry-run", action="store_true", help="With `extract`: check presence & commands without mutating")
    p_dk.add_argument("--force", action="store_true", help="Allow sending 2P Diplomacy decks")
    p_dk.add_argument("--actor", default=None, help="Actor attribution (auto-detected)")
    p_dk.set_defaults(func=cmd_deck)

    p_wcl = add_sub("winter-cleanup", help="[GM] Execute Rules 19.5-19.8 Winter cleanup (clear alliances/piracy, +1 capital regulars, Rule 19.8 due events).")
    p_wcl.add_argument("--no-checkpoint", action="store_true", help="Skip rolling auto-checkpoint before cleanup")
    p_wcl.add_argument("--no-due-events", action="store_true", help="Skip Rule 19.8 Mandatory Event due-date auto-extraction")
    p_wcl.add_argument("--dry-run", action="store_true", help="Preview cleanup actions without mutating VASSAL")
    p_wcl.set_defaults(func=cmd_winter_cleanup)

    p_nw = add_sub("new-world", help="New World: status, `--launch`, `--marker`, `--settle`, `--draw`, `--roll`, `--circumnavigate`, `--riches`.")
    p_nw.add_argument("--launch", choices=("explore", "colonize", "conquer"), default=None, help="Action Phase launch: place Exploration/Colony/Conquest in Crossing Atlantic & charge CP.")
    p_nw.add_argument("--marker", choices=("galleons", "plantations", "potosi", "governor", "uprising", "raider"), default=None, help="Place (or with `--remove`, delete) a New World display marker for `--power`.")
    p_nw.add_argument("--remove", action="store_true", help="With `--marker`: remove matching New World marker(s) for `--power`.")
    p_nw.add_argument("--settle", action="store_true", help="Phase 8: move Crossing Atlantic colonies into each power's national box inside Map/Colonies.")
    p_nw.add_argument("--power", default=None, help="Power launching a New World action (auto-detected).")
    p_nw.add_argument("--cabot", action="store_true", help="With --launch explore: launch Sebastian Cabot (0 CP).")
    p_nw.add_argument("--smallpox", action="store_true", help="With --launch conquer: free launch via Smallpox event (0 CP).")
    p_nw.add_argument("--charted", action="store_true", help="With --launch explore: force '0: Charts Available' side.")
    p_nw.add_argument("--uncharted", action="store_true", help="With --launch explore: force '-1: Uncharted' side.")
    add_override_flags(
        p_nw,
        with_free=True,
        with_dry_run=True,
        free_help="With --launch: do not charge impulse CP ledger.",
        force_help="With --launch: override phase / 1-per-turn / event guardrails.",
        dry_run_help="Preview without rolling VASSAL dice or mutating state.",
    )
    p_nw.add_argument("--riches", action="store_true", help="Phase 2 Card Draw: roll New World Riches (Rule 20.4) + Raiders.")
    p_nw.add_argument("--apply", action="store_true", help="With --riches: automatically execute 'Depleted' on depleted conquests.")
    p_nw.add_argument("--draw", action="store_true", help="Randomly draw & persist available Explorers/Conquistadors in Rule 20.2/20.3 order.")
    p_nw.add_argument("--roll", action="store_true", help="Roll native VASSAL 2d6 for underway voyages (consumes persisted `--draw` leaders).")
    p_nw.add_argument("--circumnavigate", default=None, help="Roll Circumnavigation Table for '[Power=]Explorer' (never includes -1 Uncharted).")
    p_nw.add_argument("--explorer", action="append", default=[], help="Explorer override: 'Power=Name' or 'Name'.")
    p_nw.add_argument("--conquistador", action="append", default=[], help="Conquistador override: 'Power=Name' or 'Name'.")
    p_nw.add_argument("--mercator", action="store_true", help="Apply +2 Mercator's Map modifier (and 0 CP on --launch explore).")
    p_nw.add_argument("--mod", type=int, default=0, help="Extra manual die modifier.")
    p_nw.set_defaults(func=cmd_new_world)

    p_trn = add_sub("turn", help="[GM] Advance/retreat/set VASSAL TurnTracker (note: `next` fires End Turn automatically!).")
    p_trn.add_argument("turn_action", choices=["next", "prev", "set"], help="next, prev, or set")
    p_trn.add_argument("--value", default=None, help="Target turn number when using `set`")
    p_trn.add_argument("--no-checkpoint", action="store_true", help="Skip rolling auto-checkpoint before `turn next`")
    p_trn.add_argument("--actor", default=None, help="Actor attribution (default: GM)")
    p_trn.set_defaults(func=cmd_turn)

    p_ta = add_sub("turn-advance", help="[GM] Guided Turn N -> N+1 pipeline (save, turn next, debaters, turn deck, purge, deal-turn, reset).")
    p_ta.add_argument("--to", type=int, required=True, help="Target new turn number (e.g. 2).")
    p_ta.add_argument("--execute", action="store_true", help="Execute live (default is dry-run preview).")
    p_ta.add_argument("--no-debaters", action="store_true", help="Skip uncommitting debaters & deploying Turn N debaters.")
    p_ta.add_argument("--no-reset", action="store_true", help="Skip AI pane reset & strategy update.")
    p_ta.add_argument("--no-checkpoint", action="store_true", help="Skip auto-checkpoint save.")
    p_ta.add_argument("--summary", default="", help="Optional summary passed to Turn N+1 reset brief.")
    p_ta.set_defaults(func=cmd_turn_advance)

    p_und = add_sub("undo", help="Undo the last 1..20 VASSAL commands.")
    p_und.add_argument("count", nargs="?", type=int, default=1, help="Number of commands to undo (default: 1)")
    p_und.set_defaults(func=cmd_undo)

    p_save = add_sub("save", help="[GM] Save a .vsav checkpoint into savesDir (e.g. `./his save t3-action`).")
    p_save.add_argument("name", help="Checkpoint name (saved to <savesDir>/<name>.vsav) or explicit path")
    p_save.set_defaults(func=cmd_save)

    p_load = add_sub("load", help="[GM] Load a .vsav checkpoint from savesDir (e.g. `./his load t3-action`).")
    p_load.add_argument("name", help="Checkpoint name or explicit path")
    p_load.add_argument("--side", default=None, help="Seated side to assume on load")
    p_load.add_argument("--phase", default=None, help="Optional phase to set in .his-runtime.json after load (e.g. action, spring, winter)")
    p_load.set_defaults(func=cmd_load)
