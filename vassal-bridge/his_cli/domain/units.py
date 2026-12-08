#!/usr/bin/env python3
"""
Unit force aggregation, pool making-change & adjustments, Key marker transfers,
and Winter Phase 19.3-19.8 checks and cleanup planning.
"""

from __future__ import annotations

from collections import Counter
import math
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from his_cli.infra import MAJOR_POWERS, norm_key, normalize_power

from .data import (
    KEY_POWER_ZONES,
    LAND_UNIT_RE,
    NAVAL_UNIT_KINDS,
    POOL_RETURN_COORDS,
    POWERS,
    _LEADER_OWNERS_NORM,
    build_space_lookup,
    decode_spaces,
    infer_piece_owner,
    is_naval_piece,
    is_schmalkaldic_active,
    is_unrest_prop,
    normalize_unit_kind,
    parse_unit_spec,
    piece_display_name,
    resolve_pool_return_coords,
    resolve_space_name,
    space_is_fortified,
)
from .diplomacy import DiplomacyState, format_leader_badge
from .validation import UNIT_BUILD_COSTS, make_validation, validate_build


# ==================== Space / Sea Force & Siege Aggregation ====================

def _space_hostility_status(sp: dict, owner: str, diplo: DiplomacyState) -> Tuple[List[dict], bool, Set[str]]:
    """
    Shared hostility & siege predicate for `compute_power_forces` and `compute_all_forces`.
    Returns `(other_hostile_land_units, controller_is_hostile, friendly_powers)`.
    """
    maj_ow = diplo.major_controller(owner)
    allies = diplo.allies_of(owner) | diplo.allies_of(maj_ow)
    enemies = diplo.enemies_of(owner) | diplo.enemies_of(maj_ow)
    other_land = [
        u for u in sp["landUnits"]
        if (u["owner"] not in allies and diplo.major_controller(u["owner"]) not in allies)
        and (
            u["owner"] in enemies
            or diplo.major_controller(u["owner"]) in enemies
            or owner == "Independent"
            or u["owner"] == "Independent"
        )
    ]
    ctrl = sp["controller"]
    ctrl_hostile = (
        (ctrl not in allies and diplo.major_controller(ctrl) not in allies)
        and (
            ctrl in enemies
            or diplo.major_controller(ctrl) in enemies
            or (ctrl == "Independent" and owner != "Independent")
        )
    )
    return other_land, ctrl_hostile, allies


def _naval_kind_short(label: str) -> str:
    return "cors" if "corsair" in label.lower() else "sq"


def compute_power_forces(
    decoded: Dict[str, dict],
    sea_pieces: Dict[str, List[dict]],
    power: str,
    diplo: DiplomacyState,
    pool_pieces: Optional[List[dict]] = None,
) -> dict:
    """Summarize a major power's on-map forces, leaders, fleets, sieges, unrest, and pool counts."""
    p = normalize_power(power) or power
    armies: List[dict] = []
    naval_ports: List[dict] = []
    naval_seas: List[dict] = []
    unrest_spaces: List[str] = []
    sieges: List[str] = []

    for sp_name, sp in sorted(decoded.items()):
        own_land = [u for u in sp["landUnits"] if u["owner"] == p or diplo.major_controller(u["owner"]) == p]
        own_ldrs = [l for l in sp["leaders"] if l.get("owner") == p or (l.get("owner") and diplo.major_controller(l["owner"]) == p)]
        own_nav = [u for u in sp["navalUnits"] if u["owner"] == p or diplo.major_controller(u["owner"]) == p]
        other_land, ctrl_is_hostile, _allies = _space_hostility_status(sp, p, diplo)

        if sp["controller"] == p and sp["unrest"]:
            unrest_spaces.append(sp_name)

        if own_land or own_ldrs:
            by_kind: Dict[str, int] = {}
            for u in own_land:
                k = "merc" if u["kind"] == "mercenary" else ("cav" if "cav" in u["kind"] else "reg")
                label_k = f"{u['owner']} {k}" if u["owner"] != p else k
                by_kind[label_k] = by_kind.get(label_k, 0) + int(u["count"])
            armies.append({
                "space": sp_name,
                "controller": sp["controller"],
                "fortified": space_is_fortified(sp),
                "units": by_kind,
                "total": sum(int(u["count"]) for u in own_land),
                "leaders": [l["name"] for l in own_ldrs],
            })
            if other_land or (space_is_fortified(sp) and ctrl_is_hostile and bool(own_land)):
                sieges.append(f"{sp_name} (ctrl={sp['controller']})")
        elif sp["controller"] == p and other_land:
            sieges.append(f"{sp_name} (besieged by {', '.join(sorted({u['owner'] for u in other_land}))})")

        if own_nav:
            naval_ports.append({
                "space": sp_name,
                "units": [u["label"] for u in own_nav],
                "count": len(own_nav),
            })

    for sea_name, pieces in sorted(sea_pieces.items()):
        own_sea = []
        for pc in pieces:
            if not is_naval_piece(pc):
                continue
            ow = infer_piece_owner(pc)
            if ow == p or (ow and diplo.major_controller(ow) == p):
                own_sea.append(piece_display_name(pc))
        if own_sea:
            naval_seas.append({"seaZone": sea_name, "units": own_sea, "count": len(own_sea)})

    pool_summary: Dict[str, Any] = {}
    if pool_pieces is not None:
        land_denoms: Dict[int, int] = {}
        ships = 0
        for pc in pool_pieces:
            disp = piece_display_name(pc)
            m_land = LAND_UNIT_RE.match(disp)
            if m_land:
                ow = infer_piece_owner(pc) or normalize_power(m_land.group("owner"))
                if ow == p:
                    cnt = int(m_land.group("count"))
                    land_denoms[cnt] = land_denoms.get(cnt, 0) + 1
            elif is_naval_piece(pc):
                if infer_piece_owner(pc) == p:
                    ships += 1
        pool_summary = {
            "landStrength": sum(k * v for k, v in land_denoms.items()),
            "landCounters": {str(k): v for k, v in sorted(land_denoms.items())},
            "squadrons": ships,
        }

    return {
        "power": p,
        "armies": armies,
        "navalPorts": naval_ports,
        "navalSeas": naval_seas,
        "unrestSpaces": unrest_spaces,
        "sieges": sieges,
        "pool": pool_summary,
    }


def compute_all_forces(
    decoded: Dict[str, dict],
    sea_pieces: Dict[str, List[dict]],
    diplo: DiplomacyState,
) -> Dict[str, dict]:
    """
    Compact global board overview of all on-map military & naval forces grouped by owner.
    Covers Major Powers in Impulse Order plus active/inactive Minor Powers & Independent.
    """
    order: List[str] = list(MAJOR_POWERS) + ["Hungary", "Scotland", "Venice", "Genoa", "Independent"]
    by_power: Dict[str, dict] = {
        pw: {"power": pw, "armies": [], "navalPorts": [], "navalSeas": [], "sieges": []}
        for pw in order
    }

    def _ensure_power(ow: str) -> dict:
        if ow not in by_power:
            by_power[ow] = {"power": ow, "armies": [], "navalPorts": [], "navalSeas": [], "sieges": []}
        return by_power[ow]

    for sp_name, sp in sorted(decoded.items()):
        land_by_owner: Dict[str, Dict[str, int]] = {}
        for u in sp["landUnits"]:
            ow = u["owner"]
            _ensure_power(ow)
            k = "m" if u["kind"] == "mercenary" else ("c" if "cav" in u["kind"] else "r")
            land_by_owner.setdefault(ow, {})
            land_by_owner[ow][k] = land_by_owner[ow].get(k, 0) + int(u["count"])

        leaders_by_owner: Dict[str, List[str]] = {}
        for ldr in sp["leaders"]:
            ow = ldr.get("owner") or _LEADER_OWNERS_NORM.get(norm_key(ldr["name"]))
            if not ow:
                continue
            _ensure_power(ow)
            leaders_by_owner.setdefault(ow, []).append(ldr["name"])

        owners_here = sorted(set(land_by_owner.keys()) | set(leaders_by_owner.keys()))
        for ow in owners_here:
            other_land, ctrl_hostile, allies = _space_hostility_status(sp, ow, diplo)
            fortified = space_is_fortified(sp)
            is_besieging = fortified and ctrl_hostile and bool(land_by_owner.get(ow))
            is_besieged = (
                fortified
                and (sp["controller"] in allies or diplo.major_controller(sp["controller"]) in allies)
                and bool(other_land)
            )
            rec = {
                "space": sp_name,
                "controller": sp["controller"],
                "units": land_by_owner.get(ow, {}),
                "total": sum(land_by_owner.get(ow, {}).values()),
                "leaders": leaders_by_owner.get(ow, []),
                "besieging": is_besieging,
                "besieged": is_besieged,
            }
            by_power[ow]["armies"].append(rec)
            if is_besieging:
                by_power[ow]["sieges"].append(f"besieging {sp_name}")
            elif is_besieged:
                by_power[ow]["sieges"].append(f"besieged@{sp_name}")

        nav_by_owner: Dict[str, Dict[str, int]] = {}
        for nu in sp["navalUnits"]:
            ow = nu["owner"]
            _ensure_power(ow)
            nk = _naval_kind_short(nu["label"])
            nav_by_owner.setdefault(ow, {})
            nav_by_owner[ow][nk] = nav_by_owner[ow].get(nk, 0) + 1
        for ow, counts in sorted(nav_by_owner.items()):
            by_power[ow]["navalPorts"].append({"space": sp_name, "counts": counts, "count": sum(counts.values())})

    for sea_name, pieces in sorted(sea_pieces.items()):
        sea_by_owner: Dict[str, Dict[str, int]] = {}
        for pc in pieces:
            if not is_naval_piece(pc):
                continue
            ow = infer_piece_owner(pc)
            if not ow:
                continue
            _ensure_power(ow)
            nk = _naval_kind_short(piece_display_name(pc))
            sea_by_owner.setdefault(ow, {})
            sea_by_owner[ow][nk] = sea_by_owner[ow].get(nk, 0) + 1
        for ow, counts in sorted(sea_by_owner.items()):
            by_power[ow]["navalSeas"].append({"seaZone": sea_name, "counts": counts, "count": sum(counts.values())})

    return by_power


def _fmt_unit_counts(counts: Dict[str, int]) -> str:
    parts = []
    for k in ("r", "m", "c"):
        if counts.get(k):
            parts.append(f"{counts[k]}{k}")
    for k, v in counts.items():
        if k not in ("r", "m", "c") and v:
            parts.append(f"{v}{k}")
    return "+".join(parts)


def _fmt_naval_counts(counts: Dict[str, int]) -> str:
    parts = []
    if counts.get("sq"):
        parts.append(f"{counts['sq']}s")
    if counts.get("cors"):
        parts.append(f"{counts['cors']}c")
    return "+".join(parts) or str(sum(counts.values()))


def format_all_forces_lines(
    all_forces: Dict[str, dict],
    exclude_power: Optional[str] = None,
) -> List[str]:
    """Render a compact 1-line-per-power summary of land stacks, leaders, sieges, and fleets."""
    excl = normalize_power(exclude_power) if exclude_power else None
    lines: List[str] = []
    minor_bits: List[str] = []

    ordered = list(MAJOR_POWERS) + [k for k in all_forces if k not in MAJOR_POWERS]
    for pw in ordered:
        if pw == excl:
            continue
        rec = all_forces.get(pw)
        if not rec:
            continue
        army_strs: List[str] = []
        for a in rec["armies"]:
            u_s = _fmt_unit_counts(a["units"])
            l_s = f"({','.join(format_leader_badge(x) for x in a['leaders'])})" if a["leaders"] else ""
            st = "[siege]" if a["besieging"] else ("[sieged]" if a["besieged"] else "")
            army_strs.append(f"{a['space']}:{u_s}{l_s}{st}")
        nav_strs: List[str] = []
        for ns in rec["navalSeas"]:
            nav_strs.append(f"[{ns['seaZone']}]:{_fmt_naval_counts(ns['counts'])}")
        for np in rec["navalPorts"]:
            nav_strs.append(f"{np['space']}:{_fmt_naval_counts(np['counts'])}")
        if not army_strs and not nav_strs:
            continue
        segs: List[str] = []
        if army_strs:
            segs.append(", ".join(army_strs))
        if nav_strs:
            segs.append("Nav: " + ", ".join(nav_strs))
        summary = " | ".join(segs)
        if pw in MAJOR_POWERS:
            lines.append(f"  {pw:<11} {summary}")
        else:
            minor_bits.append(f"{pw}({summary})")

    if minor_bits:
        lines.append("  Minors/Ind: " + " ; ".join(minor_bits))
    return lines


# ==================== Force Pool Making-Change & Unit Adjustments ====================

def _flip_cmd_for_kind(count: int, target_kind: str, available_cmds: Optional[List[str]] = None) -> Optional[str]:
    if available_cmds:
        needle = {
            "regular": "regular",
            "mercenary": "mercenar",
            "cavalry": "cavalry",
            "corsair": "corsair",
            "squadron": "squadron",
        }.get(target_kind)
        if needle:
            for c in available_cmds:
                if needle in c.lower():
                    return c
    if target_kind == "regular":
        return "Regular" if count == 1 else "Regulars"
    if target_kind == "mercenary":
        return "Mercenary" if count == 1 else "Mercenaries"
    if target_kind == "cavalry":
        return "Cavalry"
    if target_kind == "corsair":
        return "Corsair"
    if target_kind == "squadron":
        return "Squadron"
    return None


_FLIP_DENOM_RE = re.compile(r"\b(\d+)/(\d+)\s*$")


def _flip_alt_count(basic_name: str, cur_count: int) -> Optional[int]:
    """For 2-sided minor/independent counters like 'Hungary 2/4' or 'Scotland 1/2', return the flipped strength."""
    m = _FLIP_DENOM_RE.search(str(basic_name or ""))
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    if cur_count == a and b != a:
        return b
    if cur_count == b and a != b:
        return a
    return None


def _pool_power_land_counters(pool_pieces: List[dict], power: str) -> List[dict]:
    """Return all available land counters in `Land/Naval Units` belonging to `power`."""
    out: List[dict] = []
    for pc in pool_pieces:
        disp = piece_display_name(pc)
        m = LAND_UNIT_RE.match(disp)
        if not m:
            continue
        ow = infer_piece_owner(pc) or normalize_power(m.group("owner"))
        if ow != power:
            continue
        cnt = int(m.group("count"))
        cur_kind = normalize_unit_kind(m.group("kind")) or "regular"
        cmds = [str(c.get("name") or "") for c in (pc.get("commands") or []) if c.get("name")]
        out.append({
            "id": pc["id"],
            "count": cnt,
            "altCount": _flip_alt_count(str(pc.get("basicName") or ""), cnt),
            "kind": cur_kind,
            "label": disp,
            "cmds": cmds,
        })
    return out


def _solve_exact_subset(items: List[dict], target: int, *, allow_flip: bool = False) -> Optional[List[dict]]:
    """
    Exact subset-sum minimizing:
      1. Number of board mutations (items with `inSpace=True` cost 0 to keep, 1 to flip or remove;
         items with `inSpace=False` cost 1 to add, 2 to add+flip, 0 to skip).
      2. Total counter count in the final stack.
    Returns the chosen subset summing to `target` (each item annotated with `flipped=bool`), or None.
    """
    if target == 0:
        return []
    ordered = sorted(items, key=lambda x: (-x["count"], 0 if x.get("inSpace") else 1, x["id"]))
    max_sum = sum(max(x["count"], x.get("altCount") or 0) if allow_flip else x["count"] for x in ordered)
    if target < 0 or target > max_sum:
        return None

    dp: Dict[int, Tuple[int, int, Tuple[Tuple[int, bool], ...]]] = {0: (0, 0, ())}
    for idx, item in enumerate(ordered):
        in_sp = bool(item.get("inSpace"))
        opts: List[Tuple[int, int, bool]] = [(item["count"], -1 if in_sp else 1, False)]
        alt = item.get("altCount")
        if allow_flip and alt is not None and alt > 0:
            # Flipping an in-space piece avoids removing it (-1) and adds 1 Flip (+1) => net 0 vs removal (+1 vs keep)
            opts.append((int(alt), 0 if in_sp else 2, True))
        next_dp = dict(dp)
        for s, (mc, pc_cnt, chosen) in dp.items():
            for w, mut_delta, is_flipped in opts:
                ns = s + w
                if ns > target:
                    continue
                cand = (mc + mut_delta, pc_cnt + 1, chosen + ((idx, is_flipped),))
                cur = next_dp.get(ns)
                if cur is None or (cand[0], cand[1]) < (cur[0], cur[1]):
                    next_dp[ns] = cand
        dp = next_dp

    ans = dp.get(target)
    if ans is None:
        return None
    return [dict(ordered[i], flipped=fl) for i, fl in ans[2]]


def _consolidate_map_counters_for_change(
    decoded_map: Optional[Dict[str, dict]],
    pool_land: List[dict],
    power: str,
    *,
    exclude_space: Optional[str] = None,
    exclude_spaces: Optional[Set[str]] = None,
    exclude_kind: Optional[str] = None,
    excluded_ids: Optional[Set[str]] = None,
    actor: str = "GM",
    commands_by_id: Optional[Dict[str, List[str]]] = None,
    try_solve: Callable[[List[dict]], Any],
) -> Tuple[Any, List[dict], List[str], Set[str]]:
    """
    Fallback making-change when `Land/Naval Units` has enough total strength (e.g. 4s/6s)
    but lacks small denominations (1s/2s): greedily consolidate small counters in OTHER
    spaces of the same `(power, kind)` into larger pool counters (preserving exact space
    totals and kinds) until `try_solve(cur_pool)` succeeds.
    Returns `(solution_or_None, pre_actions, notes, touched_piece_ids)`.
    """
    if not decoded_map:
        return None, [], [], set()
    cmds_map = commands_by_id or {}
    excl_ids = set(excluded_ids or ())
    excl_spaces = set(exclude_spaces or ())
    if exclude_space:
        excl_spaces.add(exclude_space)
    cur_pool: List[dict] = [dict(x, inSpace=False) for x in pool_land]

    groups: Dict[Tuple[str, str], List[dict]] = {}
    regions: Dict[str, str] = {}
    for sp_name, sp in sorted(decoded_map.items()):
        regions[sp_name] = sp.get("vassalRegion") or sp_name
        for u in sp.get("landUnits") or []:
            if u.get("owner") != power or u.get("id") in excl_ids:
                continue
            uk = normalize_unit_kind(u.get("kind") or "") or "regular"
            if sp_name in excl_spaces and (exclude_kind is None or uk == exclude_kind):
                continue
            cnt = int(u.get("count") or 0)
            if cnt <= 0 or _flip_alt_count(str(u.get("basicName") or ""), cnt) is not None:
                continue
            groups.setdefault((sp_name, uk), []).append({
                "id": u["id"],
                "count": cnt,
                "kind": uk,
                "label": u.get("label") or f"{cnt} {power} {uk}",
            })

    pre_actions: List[dict] = []
    notes: List[str] = []
    touched_ids: Set[str] = set()

    for _step in range(12):
        # Collect one representative pool counter per denomination >= 2 (major-power non-flippable)
        big_by_denom: Dict[int, dict] = {}
        for c in cur_pool:
            if c.get("altCount") is not None or c["count"] < 2:
                continue
            big_by_denom.setdefault(int(c["count"]), c)
        if not big_by_denom:
            break

        best: Optional[Tuple[tuple, str, str, dict, List[dict]]] = None
        for (sp_name, uk), grp in groups.items():
            if len(grp) < 2:
                continue
            for denom, p_big in sorted(big_by_denom.items()):
                smaller = [g for g in grp if g["count"] < denom]
                if len(smaller) < 2 or sum(g["count"] for g in smaller) < denom:
                    continue
                # Find subset of `smaller` summing to `denom`, preferring subsets that free 1s then 2s
                dp: Dict[int, Tuple[Tuple[int, int, int], Tuple[int, ...]]] = {0: ((0, 0, 0), ())}
                for idx, g in enumerate(smaller):
                    w = g["count"]
                    nxt_dp = dict(dp)
                    for s, ((neg1, neg2, cnt_p), picked) in dp.items():
                        ns = s + w
                        if ns > denom:
                            continue
                        cand_score = (neg1 - (1 if w == 1 else 0), neg2 - (1 if w == 2 else 0), cnt_p + 1)
                        cur = nxt_dp.get(ns)
                        if cur is None or cand_score < cur[0]:
                            nxt_dp[ns] = (cand_score, picked + (idx,))
                    dp = nxt_dp
                hit = dp.get(denom)
                if not hit or len(hit[1]) < 2:
                    continue
                subset = [smaller[i] for i in hit[1]]
                rank = (
                    min(x["count"] for x in subset),
                    -sum(1 for x in subset if x["count"] == 1),
                    -sum(1 for x in subset if x["count"] == 2),
                    len(subset),
                    sp_name,
                    uk,
                )
                if best is None or rank < best[0]:
                    best = (rank, sp_name, uk, p_big, subset)

        if best is None:
            break

        _, sp_name, uk, p_big, subset = best
        sub_ids = {x["id"] for x in subset}
        for u in subset:
            pre_actions.extend(
                build_pool_return_actions(
                    u["id"],
                    u["count"],
                    uk,
                    actor,
                    power=power,
                    available_cmds=cmds_map.get(u["id"]),
                    snap=False,
                )
            )
            touched_ids.add(u["id"])
        if p_big["kind"] != uk:
            fcmd = _flip_cmd_for_kind(p_big["count"], uk, cmds_map.get(p_big["id"]) or p_big.get("cmds"))
            if fcmd:
                pre_actions.append({"op": "command", "pieceId": p_big["id"], "command": fcmd, "actor": actor})
        pre_actions.append({"op": "move", "pieceId": p_big["id"], "map": "Map", "region": regions[sp_name], "actor": actor})
        touched_ids.add(p_big["id"])

        cur_pool = [c for c in cur_pool if c["id"] != p_big["id"]]
        for u in subset:
            cur_pool.append({
                "id": u["id"],
                "count": u["count"],
                "altCount": None,
                "kind": "regular",
                "label": u["label"],
                "cmds": [],
                "inSpace": False,
            })

        grp_now = [g for g in groups[(sp_name, uk)] if g["id"] not in sub_ids]
        grp_now.append({
            "id": p_big["id"],
            "count": p_big["count"],
            "kind": uk,
            "label": p_big.get("label") or f"{p_big['count']} {power} {uk}",
        })
        groups[(sp_name, uk)] = grp_now

        denoms_str = "+".join(str(x["count"]) for x in subset)
        notes.append(f"Change: consolidated {denoms_str} {power} {uk} -> {p_big['count']} in {sp_name}")

        sol = try_solve(cur_pool)
        if sol is not None:
            return sol, pre_actions, notes, touched_ids

    return None, [], [], set()


def build_pool_return_actions(
    piece_id: str,
    count: int,
    kind: str,
    actor: str,
    *,
    power: Optional[str] = None,
    piece: Optional[dict] = None,
    available_cmds: Optional[List[str]] = None,
    snap: Optional[bool] = None,
) -> List[dict]:
    """
    Build reset-command + move actions returning a land or naval counter back to its
    canonical stack on `Land/Naval Units` (or VASSAL `Eliminate` for minor 2-sided counters).
    Falls back to `POOL_RETURN_COORDS = (200, 200)` when `power`/`piece` are omitted
    (which the live bridge also routes to the counter's canonical Force Pool slot).
    """
    # Use VASSAL's native `Eliminate` only for 2-sided minor/independent counters that lack
    # major-power Regular/Mercenary/Cavalry/Squadron/Corsair flip commands (major counters
    # reset to Regulars/Squadron and return to Land/Naval Units).
    major_flip_tokens = ("regular", "mercenar", "cavalry", "squadron", "corsair")
    if (
        available_cmds
        and "Eliminate" in available_cmds
        and not any(tok in c.lower() for c in available_cmds for tok in major_flip_tokens)
    ):
        return [{"op": "command", "pieceId": piece_id, "command": "Eliminate", "actor": actor}]
    actions: List[dict] = []
    if kind in ("mercenary", "cavalry"):
        reg_cmd = _flip_cmd_for_kind(count, "regular", available_cmds)
        if reg_cmd:
            actions.append({"op": "command", "pieceId": piece_id, "command": reg_cmd, "actor": actor})
    elif kind == "corsair":
        sq_cmd = _flip_cmd_for_kind(1, "squadron", available_cmds) or "Squadron"
        actions.append({"op": "command", "pieceId": piece_id, "command": sq_cmd, "actor": actor})
    px, py = (
        resolve_pool_return_coords(power, count, kind, piece=piece)
        if (power or piece is not None)
        else POOL_RETURN_COORDS
    )
    move_act: Dict[str, Any] = {
        "op": "move",
        "pieceId": piece_id,
        "map": "Land/Naval Units",
        "x": px,
        "y": py,
        "actor": actor,
    }
    if snap is not None:
        move_act["snap"] = snap
    actions.append(move_act)
    return actions


def plan_unit_adjustment(
    space_decoded: Optional[dict],
    sea_pieces: Optional[List[dict]],
    pool_pieces: List[dict],
    power: str,
    kind: str,
    delta: int,
    *,
    dest_payload: Dict[str, Any],
    actor: str,
    eliminated_ships: bool = False,
    commands_by_id: Optional[Dict[str, List[str]]] = None,
    decoded_map: Optional[Dict[str, dict]] = None,
    excluded_map_ids: Optional[Set[str]] = None,
) -> dict:
    """
    Build an atomic `/api/batch` action plan to add (`delta > 0`) or remove (`delta < 0`)
    units of `(power, kind)` at a land space or sea zone, automatically making denomination
    change (1/2/4/6) and flipping Regular/Mercenary/Cavalry/Corsair as needed.
    """
    p = normalize_power(power)
    if not p:
        raise ValueError(f"Unknown power '{power}'")
    k = normalize_unit_kind(kind)
    if not k:
        raise ValueError(f"Unknown unit type '{kind}'. Use: regular, merc, cavalry, squadron, corsair.")
    if delta == 0:
        raise ValueError("Delta/count cannot be 0.")

    if k == "mercenary" and p == "Ottoman":
        raise ValueError("Ottomans cannot build mercenaries (use --type cavalry or --type regular).")
    if k in ("cavalry", "corsair") and p != "Ottoman":
        raise ValueError(f"Only Ottoman has {k} units.")

    cmds_map = commands_by_id or {}

    if k in NAVAL_UNIT_KINDS:
        actions: List[dict] = []
        if delta > 0:
            avail_ships = []
            for pc in pool_pieces:
                if not is_naval_piece(pc):
                    continue
                if infer_piece_owner(pc) != p:
                    continue
                disp = piece_display_name(pc)
                is_cors = "corsair" in disp.lower()
                avail_ships.append({"id": pc["id"], "label": disp, "isCorsair": is_cors})
            avail_ships.sort(key=lambda x: (0 if x["isCorsair"] == (k == "corsair") else 1, x["id"]))
            if len(avail_ships) < delta:
                raise ValueError(f"Force pool only has {len(avail_ships)} {p} naval counter(s); need {delta}.")
            picked = avail_ships[:delta]
            for item in picked:
                if k == "corsair" and not item["isCorsair"]:
                    actions.append({"op": "command", "pieceId": item["id"], "command": "Corsair", "actor": actor})
                elif k == "squadron" and item["isCorsair"]:
                    actions.append({"op": "command", "pieceId": item["id"], "command": "Squadron", "actor": actor})
                actions.append({"op": "move", "pieceId": item["id"], "actor": actor, **dest_payload})
            return {
                "power": p,
                "kind": k,
                "delta": delta,
                "added": [x["label"] for x in picked],
                "removed": [],
                "actions": actions,
            }
        else:
            need = abs(delta)
            present: List[dict] = []
            if space_decoded is not None:
                for nu in space_decoded["navalUnits"]:
                    if nu["owner"] != p:
                        continue
                    is_cors = "corsair" in nu["label"].lower()
                    if is_cors == (k == "corsair"):
                        present.append(nu)
            elif sea_pieces is not None:
                for pc in sea_pieces:
                    if not is_naval_piece(pc):
                        continue
                    if infer_piece_owner(pc) != p:
                        continue
                    disp = piece_display_name(pc)
                    is_cors = "corsair" in disp.lower()
                    if is_cors == (k == "corsair"):
                        present.append({"id": pc["id"], "label": disp, "piece": pc})
            if len(present) < need:
                loan_hints: List[str] = []
                if space_decoded is not None:
                    for nu in space_decoded["navalUnits"]:
                        lbl = str(nu.get("label") or "")
                        if nu["owner"] != p and "[loaned->" in lbl.lower():
                            base_ow = normalize_power(lbl.split()[0]) if lbl.split() else None
                            if base_ow == p:
                                loan_hints.append(f"{lbl} (use --power {nu['owner']})")
                elif sea_pieces is not None:
                    for pc in sea_pieces:
                        if not is_naval_piece(pc):
                            continue
                        cur_ow = infer_piece_owner(pc)
                        if cur_ow and cur_ow != p:
                            ship_type = str((pc.get("properties") or {}).get("ShipType") or "").strip()
                            base_ow = normalize_power(ship_type.split()[0]) if ship_type else None
                            if base_ow == p:
                                loan_hints.append(f"{piece_display_name(pc)} (use --power {cur_ow})")
                hint_s = f" Hint: loaned unit(s) present: {', '.join(loan_hints)}." if loan_hints else ""
                raise ValueError(f"Only {len(present)} {p} {k}(s) present; cannot remove {need}.{hint_s}")
            dropped = present[:need]
            for item in dropped:
                if eliminated_ships:
                    actions.append({"op": "command", "pieceId": item["id"], "command": "Eliminated", "actor": actor})
                else:
                    lbl_toks = str(item.get("label") or "").split()
                    native_ship_pwr = normalize_power(lbl_toks[0]) if lbl_toks else None
                    actions.extend(
                        build_pool_return_actions(
                            item["id"],
                            1,
                            k,
                            actor,
                            power=native_ship_pwr or p,
                            piece=item.get("piece"),
                            available_cmds=cmds_map.get(item["id"]),
                        )
                    )
            return {
                "power": p,
                "kind": k,
                "delta": delta,
                "added": [],
                "removed": [x["label"] for x in dropped],
                "actions": actions,
            }

    # Land units (regular / mercenary / cavalry)
    if space_decoded is None:
        raise ValueError("Land unit adjustments require a land space (not a sea zone).")

    in_space: List[dict] = []
    for u in space_decoded["landUnits"]:
        if u["owner"] != p:
            continue
        uk = normalize_unit_kind(u["kind"]) or "regular"
        if uk == k:
            cnt = int(u["count"])
            in_space.append({
                "id": u["id"],
                "count": cnt,
                "altCount": _flip_alt_count(str(u.get("basicName") or ""), cnt),
                "kind": uk,
                "label": u["label"],
                "inSpace": True,
            })

    cur_total = sum(x["count"] for x in in_space)
    target_total = cur_total + delta
    if target_total < 0:
        raise ValueError(
            f"Cannot remove {abs(delta)} {p} {k}(s) from {space_decoded['name']}; only {cur_total} present."
        )

    pool_land = [dict(x, inSpace=False) for x in _pool_power_land_counters(pool_pieces, p)]

    chosen_add: Optional[List[dict]] = None
    chosen_remove: Optional[List[dict]] = None
    chosen_flip: List[dict] = []
    if delta > 0:
        pure_add = _solve_exact_subset(pool_land, delta)
        if pure_add is not None:
            chosen_add = pure_add
            chosen_remove = []
    elif delta < 0:
        pure_rem = _solve_exact_subset(in_space, abs(delta))
        if pure_rem is not None:
            chosen_add = []
            chosen_remove = pure_rem

    change_pre_actions: List[dict] = []
    change_notes: List[str] = []
    change_touched_ids: Set[str] = set()

    if chosen_add is None or chosen_remove is None:
        combined = in_space + pool_land
        final_stack = _solve_exact_subset(combined, target_total, allow_flip=True)
        if final_stack is None and decoded_map:
            sol, c_acts, c_notes, c_ids = _consolidate_map_counters_for_change(
                decoded_map,
                pool_land,
                p,
                exclude_space=space_decoded["name"],
                exclude_kind=k,
                excluded_ids=excluded_map_ids,
                actor=actor,
                commands_by_id=cmds_map,
                try_solve=lambda pl: _solve_exact_subset(in_space + pl, target_total, allow_flip=True),
            )
            if sol is not None:
                final_stack = sol
                change_pre_actions = c_acts
                change_notes = c_notes
                change_touched_ids = c_ids
        if final_stack is None:
            pool_sum = sum(x["count"] for x in pool_land)
            raise ValueError(
                f"Cannot form exact {target_total} {p} {k}(s) in {space_decoded['name']} "
                f"(currently {cur_total}, pool strength available: {pool_sum})."
            )
        final_ids = {x["id"] for x in final_stack}
        chosen_remove = [x for x in in_space if x["id"] not in final_ids]
        chosen_add = [x for x in final_stack if not x.get("inSpace")]
        chosen_flip = [x for x in final_stack if x.get("inSpace") and x.get("flipped")]

    actions = list(change_pre_actions)
    for flp in chosen_flip:
        actions.append({"op": "command", "pieceId": flp["id"], "command": "Flip", "actor": actor})

    for rem in chosen_remove:
        actions.extend(
            build_pool_return_actions(
                rem["id"],
                rem["count"],
                rem["kind"],
                actor,
                power=p,
                available_cmds=cmds_map.get(rem["id"]),
            )
        )

    for add in chosen_add:
        if add["kind"] != k:
            flip_to = _flip_cmd_for_kind(add["count"], k, cmds_map.get(add["id"]) or add.get("cmds"))
            if flip_to:
                actions.append({"op": "command", "pieceId": add["id"], "command": flip_to, "actor": actor})
        if add.get("flipped"):
            actions.append({"op": "command", "pieceId": add["id"], "command": "Flip", "actor": actor})
        actions.append({"op": "move", "pieceId": add["id"], "actor": actor, **dest_payload})

    return {
        "power": p,
        "kind": k,
        "space": space_decoded["name"],
        "currentTotal": cur_total,
        "targetTotal": target_total,
        "delta": delta,
        "removed": [f"{x['count']} ({x['id']})" for x in chosen_remove],
        "added": [f"{x['altCount'] if x.get('flipped') else x['count']} ({x['id']})" for x in chosen_add],
        "flipped": [f"{x['count']}->{x['altCount']} ({x['id']})" for x in chosen_flip],
        "changeNotes": change_notes,
        "touchedMapIds": sorted(change_touched_ids),
        "actions": actions,
    }


# ==================== Key Capture & Power Card KeyUnrest ====================

def inspect_power_card_key_slots(power_cards_map: dict, power: str) -> dict:
    """
    Inspect `Power Cards` key slots (`KeyBoxUnrest` pieces) and unused Key markers
    for a Key-owning major power (`Ottoman`, `Hapsburgs`, `England`, `France`, `Papacy`).
    Slots are sorted left-to-right, top-to-bottom (matching the Power Card grid).
    """
    if power not in KEY_POWER_ZONES:
        return {"power": power, "zone": None, "slots": [], "keysOnCard": []}
    zone_name, key_basic = KEY_POWER_ZONES[power]
    pieces = (power_cards_map or {}).get("pieces") or []
    raw_slot_pieces: List[dict] = []
    raw_keys: List[dict] = []
    for pc in pieces:
        if str(pc.get("zone") or "") != zone_name:
            continue
        bn = str(pc.get("basicName") or "")
        if bn == "":
            raw_slot_pieces.append(pc)
        elif bn == key_basic or "Key" in bn:
            raw_keys.append(pc)

    raw_slot_pieces.sort(key=lambda pc: (round(int(pc.get("y") or 0) / 30), int(pc.get("x") or 0)))

    slots: List[dict] = []
    for idx, spc in enumerate(raw_slot_pieces):
        props = spc.get("properties") or {}
        try:
            unrest_lvl = int(props.get("KeyUnrest_Level") or 0)
        except (TypeError, ValueError):
            unrest_lvl = 0
        slots.append({
            "slotIdx": idx,
            "id": spc.get("id"),
            "x": int(spc.get("x") or 0),
            "y": int(spc.get("y") or 0),
            "unrest": unrest_lvl >= 1,
            "hasKey": False,
            "keyIds": [],
            "piece": spc,
        })

    keys_on_card: List[dict] = []
    for kpc in raw_keys:
        kx, ky = int(kpc.get("x") or 0), int(kpc.get("y") or 0)
        best_idx = 0
        best_d = 10**9
        for s in slots:
            d = math.hypot(kx - s["x"], ky - s["y"])
            if d < best_d:
                best_d = d
                best_idx = s["slotIdx"]
        if slots:
            slots[best_idx]["hasKey"] = True
            slots[best_idx]["keyIds"].append(kpc["id"])
        keys_on_card.append({"id": kpc["id"], "x": kx, "y": ky, "slotIdx": best_idx, "piece": kpc})
    keys_on_card.sort(key=lambda item: (item["slotIdx"], item["x"]))
    return {
        "power": power,
        "zone": zone_name,
        "slots": slots,
        "keysOnCard": keys_on_card,
    }


def _power_card_key_slots(power_cards_map: dict, power: str) -> Tuple[List[Tuple[int, int]], List[dict]]:
    """
    Return `(ordered_slots, keys_on_card)` for a Key-owning major power on `Power Cards`.
    `ordered_slots` is a list of `(x, y)` coordinates ordered left-to-right, top-to-bottom.
    `keys_on_card` is a list of `{id, x, y, slotIdx, piece}` sorted by `slotIdx` ascending.
    """
    info = inspect_power_card_key_slots(power_cards_map, power)
    return [(s["x"], s["y"]) for s in info["slots"]], info["keysOnCard"]


def plan_power_card_key_unrest_sync(
    live_map: dict,
    power_cards_map: dict,
    map_json: dict,
    *,
    powers: Optional[Iterable[str]] = None,
    unrest_count_overrides: Optional[Dict[str, int]] = None,
    occupied_slot_overrides: Optional[Dict[str, Set[int]]] = None,
    actor: str = "GM",
    decoded: Optional[Dict[str, dict]] = None,
) -> dict:
    """
    Build `/api/batch` `ToggleUnrest` actions reconciling `Power Cards` `KeyBoxUnrest` overlays
    with unrested Keys on `Map` (Rule 12.4 / Rule 6.2 / Rule 23.2).

    Invariant for each Key-owning major power:
      - Unused Key markers occupy `occupied_by_key` slots.
      - The rightmost `U` unoccupied-by-key slots have `KeyUnrest_Level >= 1` (`Unrest.svg`),
        where `U` is the number of controlled Keys currently in unrest on `Map`.
      - All other slots (including any slot holding a Key marker) have `KeyUnrest_Level == 0`.
    """
    target_powers = [
        p for p in (powers if powers is not None else KEY_POWER_ZONES.keys())
        if p in KEY_POWER_ZONES
    ]
    need_decode = decoded is None and any(
        (unrest_count_overrides is None or p not in unrest_count_overrides)
        for p in target_powers
    )
    if need_decode:
        decoded, _ = decode_spaces(live_map, map_json)

    unrest_keys_by_power: Dict[str, List[str]] = {p: [] for p in target_powers}
    if decoded is not None:
        for sp_name, sp in sorted(decoded.items()):
            if sp.get("key") and sp.get("unrest") and sp.get("controller") in unrest_keys_by_power:
                unrest_keys_by_power[sp["controller"]].append(sp_name)

    actions: List[dict] = []
    notes: List[str] = []
    by_power: Dict[str, dict] = {}
    drifts: List[str] = []

    for p in target_powers:
        info = inspect_power_card_key_slots(power_cards_map, p)
        slots = info["slots"]
        if not slots:
            continue
        if occupied_slot_overrides is not None and p in occupied_slot_overrides:
            occ_idxs = set(occupied_slot_overrides[p])
        else:
            occ_idxs = {s["slotIdx"] for s in slots if s["hasKey"]}
        empty_idxs = [s["slotIdx"] for s in slots if s["slotIdx"] not in occ_idxs]

        if unrest_count_overrides is not None and p in unrest_count_overrides:
            unrest_count = max(0, int(unrest_count_overrides[p]))
        else:
            unrest_count = len(unrest_keys_by_power[p])

        eff_count = min(unrest_count, len(empty_idxs))
        desired_idxs = set(empty_idxs[-eff_count:]) if eff_count > 0 else set()
        current_idxs = {s["slotIdx"] for s in slots if s["unrest"]}

        to_clear = sorted(current_idxs - desired_idxs)
        to_cover = sorted(desired_idxs - current_idxs)

        for idx in to_clear:
            sid = slots[idx]["id"]
            if sid:
                actions.append({"op": "command", "pieceId": sid, "command": "ToggleUnrest", "actor": actor})
                notes.append(f"Clear {p} Power Card KeyUnrest slot #{idx + 1} ({sid})")
        for idx in to_cover:
            sid = slots[idx]["id"]
            if sid:
                actions.append({"op": "command", "pieceId": sid, "command": "ToggleUnrest", "actor": actor})
                notes.append(f"Cover {p} Power Card KeyUnrest slot #{idx + 1} ({sid})")

        in_sync = (current_idxs == desired_idxs)
        if not in_sync:
            cur_lbl = [i + 1 for i in sorted(current_idxs)]
            des_lbl = [i + 1 for i in sorted(desired_idxs)]
            u_names = unrest_keys_by_power.get(p) or []
            u_note = f" [{', '.join(u_names)}]" if u_names else ""
            drifts.append(
                f"{p} Power Card KeyUnrest: {len(current_idxs)} slot(s) covered ({cur_lbl}) "
                f"vs {unrest_count} key(s) in unrest{u_note} (expected slots {des_lbl})"
            )

        by_power[p] = {
            "unrestKeyCount": unrest_count,
            "unrestKeys": list(unrest_keys_by_power.get(p) or []),
            "occupiedKeySlots": sorted(occ_idxs),
            "currentUnrestSlots": sorted(current_idxs),
            "desiredUnrestSlots": sorted(desired_idxs),
            "toClear": to_clear,
            "toCover": to_cover,
            "inSync": in_sync,
        }

    return {
        "actions": actions,
        "notes": notes,
        "drifts": drifts,
        "byPower": by_power,
        "inSync": len(drifts) == 0,
    }


def plan_key_capture(
    live_map: dict,
    power_cards_map: dict,
    map_json: dict,
    space_name: str,
    new_power: str,
    *,
    actor: str,
    sync_card_unrest: bool = True,
) -> dict:
    """
    Build an atomic `/api/batch` plan to transfer a Key space to `new_power`:
      - Returns any existing Major Power Key marker from `space_name` to the rightmost
        empty slot on its `Power Cards` Keys box (resetting Protestant/Unrest on the returning marker).
      - Moves the leftmost available Key marker from `new_power`'s `Power Cards` Keys box
        to `space_name` (if `new_power` is a Key-owning major power), preserving Religion & Unrest.
      - Reconciles `Power Cards` `KeyBoxUnrest` overlays for affected powers (Rule 12.4) when
        `sync_card_unrest=True`.
    """
    decoded, _ = decode_spaces(live_map, map_json)
    sp_idx, _ = build_space_lookup(map_json)
    canon_sp, _ = resolve_space_name(space_name, sp_idx)
    if not canon_sp:
        raise ValueError(f"Unknown space '{space_name}'.")
    sp = decoded[canon_sp]
    if not sp["key"]:
        raise ValueError(f"{canon_sp} is NOT a Key space — use `./his flip {canon_sp} --controller {new_power}` instead.")

    target_power = normalize_power(new_power)
    if not target_power:
        raise ValueError(f"Unknown power '{new_power}'.")
    if sp["controller"] == target_power:
        return {
            "space": canon_sp,
            "oldController": sp["controller"],
            "newController": target_power,
            "alreadyControlled": True,
            "oldKeyOwner": None,
            "returnedSlotIdx": None,
            "takenSlotIdx": None,
            "keyHadUnrest": bool(sp["unrest"]),
            "notes": [],
            "actions": [],
        }

    live_by_id = {p["id"]: p for p in (live_map.get("pieces") or [])}
    old_key_piece = live_by_id.get(sp["keyMarkerId"]) if sp["keyMarkerId"] else None
    hex_piece = live_by_id.get(sp["hexMarkerId"]) if sp["hexMarkerId"] else None

    old_ctrl = sp["controller"]
    actions: List[dict] = []
    notes: List[str] = []

    key_was_protestant = False
    key_had_unrest = False
    hex_already_protestant = False
    hex_had_unrest = False
    if hex_piece:
        hp = hex_piece.get("properties") or {}
        try:
            hex_already_protestant = int(str(hp.get("Status") or "1")) >= 11
        except ValueError:
            hex_already_protestant = False
        hex_had_unrest = is_unrest_prop(hp.get("Unrest"))

    old_key_owner: Optional[str] = None
    returned_slot_idx: Optional[int] = None
    taken_slot_idx: Optional[int] = None
    post_occupied: Dict[str, Set[int]] = {}
    post_unrest: Dict[str, int] = {}

    unrest_counts_before: Counter = Counter()
    for d_sp in decoded.values():
        if d_sp.get("key") and d_sp.get("unrest"):
            unrest_counts_before[d_sp["controller"]] += 1

    if old_key_piece is not None:
        kp = old_key_piece.get("properties") or {}
        raw_old = kp.get("Power") or str(old_key_piece.get("basicName") or "").replace(" Key", "")
        old_key_owner = infer_piece_owner(old_key_piece) or normalize_power(str(raw_old)) or old_ctrl
        key_was_protestant = sp["christian"] and (str(kp.get("Religion")) == "2" or str(kp.get("Control")) == "Protestant")
        key_had_unrest = is_unrest_prop(kp.get("Unrest"))

        if key_was_protestant:
            actions.append({"op": "command", "pieceId": old_key_piece["id"], "command": "Convert to Catholic", "actor": actor})
        if key_had_unrest:
            actions.append({"op": "command", "pieceId": old_key_piece["id"], "command": "Remove Unrest", "actor": actor})

        slots, keys_on_card = _power_card_key_slots(power_cards_map, old_key_owner)
        if not slots:
            raise ValueError(f"Could not find Key slots on Power Cards for {old_key_owner}.")
        occupied_idxs = {k["slotIdx"] for k in keys_on_card}
        empty_idxs = [i for i in range(len(slots)) if i not in occupied_idxs]
        if not empty_idxs:
            raise ValueError(f"No empty Key slot found on Power Cards for {old_key_owner}.")
        return_idx = max(empty_idxs)
        returned_slot_idx = return_idx
        rx, ry = slots[return_idx]
        actions.append({
            "op": "move",
            "pieceId": old_key_piece["id"],
            "map": "Power Cards",
            "x": rx,
            "y": ry,
            "snap": False,
            "actor": actor,
        })
        notes.append(f"Return {old_key_owner} Key ({old_key_piece['id']}) -> Power Cards slot #{return_idx + 1} ({rx},{ry})")
        if old_key_owner in KEY_POWER_ZONES:
            post_occupied[old_key_owner] = occupied_idxs | {return_idx}
            post_unrest[old_key_owner] = max(0, unrest_counts_before[old_key_owner] - (1 if sp["unrest"] else 0))

    effective_had_unrest = key_had_unrest or hex_had_unrest

    if target_power in KEY_POWER_ZONES:
        slots, keys_on_card = _power_card_key_slots(power_cards_map, target_power)
        if not keys_on_card:
            raise ValueError(f"No unused {target_power} Key markers remaining on Power Cards!")
        chosen = keys_on_card[0]
        taken_slot_idx = chosen["slotIdx"]

        # If transferring an Independent/Minor key that had Unrest on its base IndKey marker,
        # clear Unrest off the base marker so Unrest lives on the Major Power Key marker
        # (ensuring VASSAL's KeyVP and ProtestantSpaces macros stay balanced).
        moved_hex_protestant = False
        if old_key_piece is None and hex_piece is not None and hex_had_unrest:
            actions.append({"op": "command", "pieceId": hex_piece["id"], "command": "Remove Unrest", "actor": actor})
            if hex_already_protestant:
                actions.append({"op": "command", "pieceId": hex_piece["id"], "command": "Convert to Catholic", "actor": actor})
                moved_hex_protestant = True

        actions.append({
            "op": "move",
            "pieceId": chosen["id"],
            "map": "Map",
            "region": sp["vassalRegion"],
            "actor": actor,
        })
        notes.append(f"Place {target_power} Key ({chosen['id']}) from slot #{chosen['slotIdx'] + 1} -> {canon_sp}")
        if (key_was_protestant and not hex_already_protestant) or moved_hex_protestant:
            actions.append({"op": "command", "pieceId": chosen["id"], "command": "Convert to Protestant", "actor": actor})
            notes.append("Preserved Protestant religion on new Key")
        if effective_had_unrest:
            actions.append({"op": "command", "pieceId": chosen["id"], "command": "Unrest", "actor": actor})
            notes.append("Preserved Unrest on new Key")

        target_occ = {k["slotIdx"] for k in keys_on_card}
        target_occ.discard(taken_slot_idx)
        post_occupied[target_power] = target_occ
        post_unrest[target_power] = unrest_counts_before[target_power] + (1 if effective_had_unrest else 0)
    else:
        if hex_piece is not None:
            ctrl_cmd = (POWERS.get(target_power) or {}).get("controlCommand")
            # Key-space underlying markers (e.g. Metz/Milan/Florence) are religion/unrest-only
            # markers with no 'Independent' control command: returning the occupying Major Power
            # Key marker already reverts control to sp["home"].
            if ctrl_cmd and target_power != sp["home"]:
                actions.append({"op": "command", "pieceId": hex_piece["id"], "command": ctrl_cmd, "actor": actor})
                notes.append(f"Set base hex marker ({hex_piece['id']}) -> {target_power}")
            if key_was_protestant and not hex_already_protestant:
                actions.append({"op": "command", "pieceId": hex_piece["id"], "command": "Convert to Protestant", "actor": actor})
                notes.append("Preserved Protestant religion on base hex marker")
            if key_had_unrest and not hex_had_unrest:
                actions.append({"op": "command", "pieceId": hex_piece["id"], "command": "Unrest", "actor": actor})
                notes.append("Preserved Unrest on base hex marker")
        elif target_power != sp["home"]:
            raise ValueError(
                f"{canon_sp} has no underlying hex marker for non-Key power '{target_power}'. "
                "Only Key-owning major powers (Ottoman/Hapsburgs/England/France/Papacy) or the space's home power can hold it directly."
            )

    if sync_card_unrest and post_occupied:
        sync_plan = plan_power_card_key_unrest_sync(
            live_map,
            power_cards_map,
            map_json,
            powers=list(post_occupied.keys()),
            unrest_count_overrides=post_unrest,
            occupied_slot_overrides=post_occupied,
            actor=actor,
            decoded=decoded,
        )
        actions.extend(sync_plan["actions"])
        notes.extend(sync_plan["notes"])

    return {
        "space": canon_sp,
        "oldController": old_ctrl,
        "newController": target_power,
        "alreadyControlled": False,
        "oldKeyOwner": old_key_owner,
        "returnedSlotIdx": returned_slot_idx,
        "takenSlotIdx": taken_slot_idx,
        "keyHadUnrest": effective_had_unrest,
        "notes": notes,
        "actions": actions,
    }


# ==================== Winter Phase (Rules 19.3 - 19.8) ====================

def check_winter_violations(
    decoded: Dict[str, dict],
    sea_pieces: Dict[str, List[dict]],
    diplo: DiplomacyState,
    *,
    sl_active: bool = False,
) -> List[str]:
    """Audit board for Rule 19.3 Winter violations (sea units, unfortified stacks, overstacks, hostile occupants)."""
    violations: List[str] = []
    for sea_name, pieces in sorted(sea_pieces.items()):
        nav = [piece_display_name(p) for p in pieces if is_naval_piece(p)]
        if nav:
            violations.append(f"SEA ZONE {sea_name}: naval unit(s) still at sea -> {', '.join(nav)}")

    for sp_name, sp in sorted(decoded.items()):
        if not sp["landUnits"]:
            continue
        total = sum(u["count"] for u in sp["landUnits"])
        owners: Counter = Counter()
        for u in sp["landUnits"]:
            owners[u["owner"]] += u["count"]
        u_desc = ", ".join(f"{k}:{v}" for k, v in sorted(owners.items()))
        fortified = space_is_fortified(sp)
        if not fortified:
            violations.append(f"UNFORTIFIED {sp_name} [{sp['controller']}]: {total} unit(s) ({u_desc}) must return home")
        else:
            if not sp["capital"] and total > 4:
                violations.append(f"OVERSTACK {sp_name} [{sp['controller']}]: {total} > 4 unit(s) ({u_desc}) in non-capital fort")
            ctrl_allies = diplo.allies_of(sp["controller"])
            non_friendly = []
            for k in owners:
                if k in ctrl_allies or diplo.major_controller(k) in ctrl_allies:
                    continue
                # Rule 21.6: Prior to the Schmalkaldic League, Protestant Electorate regulars
                # legally garrison Protestant-religion Electorates despite Hapsburg political control.
                if (not sl_active) and k == "Protestant" and sp["electorate"] and sp["religion"] == "Protestant":
                    continue
                non_friendly.append(k)
            if non_friendly:
                violations.append(f"HOSTILE OCCUPANTS {sp_name} [ctrl={sp['controller']}]: enemy units ({u_desc}) must withdraw")
    return violations


def plan_winter_cleanup(
    live_map: dict,
    pool_pieces: List[dict],
    map_json: dict,
) -> dict:
    """
    Build an atomic Winter Phase 19.5-19.8 cleanup plan:
      - Remove all Major Power Alliance markers (`MajorPowerDiplomacy`) and sea-zone Piracy markers
      - Add +1 regular to every controlled capital (reusing `plan_unit_adjustment(..., delta=+1)`
        while tracking `used_pool` across multiple capitals like Hapsburgs Vienna + Valladolid).
    """
    decoded, _seas = decode_spaces(live_map, map_json)

    major_allies: List[dict] = []
    piracy_markers: List[dict] = []
    loaned_ships: List[dict] = []
    for p in live_map.get("pieces") or []:
        if p.get("deck"):
            continue
        zn = str(p.get("zone") or "")
        bn = str(p.get("basicName") or "")
        nm = str(p.get("name") or "")
        props = p.get("properties") or {}
        if zn == "MajorPowerDiplomacy" and ("Allied" in bn or "Allied" in nm):
            major_allies.append(p)
        elif ("piracy" in bn.lower() or "piracy" in nm.lower()) and zn not in ("Ottoman Piracy",):
            piracy_markers.append(p)
        elif is_naval_piece(p):
            loan_raw = str(props.get("Loan") or "").strip()
            if loan_raw and loan_raw.lower() not in ("none", "0", "false"):
                loaned_ships.append(p)

    del_ids = [p["id"] for p in major_allies]
    returned_piracy_ids = [p["id"] for p in piracy_markers]
    actions: List[dict] = [{"op": "delete", "pieceId": pid, "actor": "GM"} for pid in del_ids]
    for p in loaned_ships:
        actions.append({"op": "command", "pieceId": p["id"], "command": "Remove Loan", "actor": "GM"})
    for pid in returned_piracy_ids:
        actions.append({
            "op": "move",
            "pieceId": pid,
            "map": "Power Cards",
            "x": 720,
            "y": 430,
            "snap": False,
            "actor": "GM",
        })

    cap_adds: List[dict] = []
    cap_skips: List[str] = []
    used_pool: Set[str] = set()
    spaces_meta = map_json.get("spaces") or {}

    for power, pmeta in POWERS.items():
        caps = pmeta.get("capitals") or []
        if not caps:
            continue
        adj = str(pmeta["adjective"]).lower()
        for cap in caps:
            sp = decoded.get(cap)
            if not sp or sp["controller"] != power:
                cap_skips.append(f"{cap} (controlled by {sp['controller'] if sp else '?'})")
                continue
            reg = (spaces_meta.get(cap) or {}).get("vassalRegion") or sp["vassalRegion"]
            avail_pool = [pp for pp in pool_pieces if pp.get("id") not in used_pool]
            try:
                adj_plan = plan_unit_adjustment(
                    sp,
                    None,
                    avail_pool,
                    power,
                    "regular",
                    1,
                    dest_payload={"map": "Map", "region": reg},
                    actor=power,
                    decoded_map=decoded,
                    excluded_map_ids=used_pool,
                )
            except ValueError:
                cap_skips.append(f"{cap} (no 1-{adj} regular free or making-change swap available — make change manually)")
                continue

            for act in adj_plan["actions"]:
                if act.get("op") == "move" and act.get("map") == "Map":
                    used_pool.add(act["pieceId"])
            for tid in adj_plan.get("touchedMapIds") or ():
                used_pool.add(tid)
            actions.extend(adj_plan["actions"])
            cap_adds.append({
                "power": power,
                "capital": cap,
                "region": reg,
                "added": adj_plan["added"],
                "removed": adj_plan["removed"],
                "actions": adj_plan["actions"],
            })

    return {
        "majorAlliances": [{"id": p["id"], "location": str(p.get("location") or "?")} for p in major_allies],
        "piracyMarkers": [{"id": p["id"], "location": str(p.get("location") or "?")} for p in piracy_markers],
        "loanRemovals": [
            {
                "id": p["id"],
                "label": piece_display_name(p),
                "location": str(p.get("location") or p.get("zone") or "?"),
            }
            for p in loaned_ships
        ],
        "deleteIds": del_ids,
        "returnedPiracyIds": returned_piracy_ids,
        "capitalAdds": cap_adds,
        "capitalSkips": cap_skips,
        "actions": actions,
    }


def plan_multi_unit_adjustment(
    space_decoded: Optional[dict],
    sea_pieces: Optional[List[dict]],
    pool_pieces: List[dict],
    power: str,
    deltas: Dict[str, int],
    *,
    dest_payload: Dict[str, Any],
    actor: str,
    eliminated_ships: bool = False,
    commands_by_id: Optional[Dict[str, List[str]]] = None,
    decoded_map: Optional[Dict[str, dict]] = None,
    excluded_map_ids: Optional[Set[str]] = None,
) -> dict:
    """
    Plan an atomic batch of unit adjustments across multiple unit kinds (`{kind: delta}`),
    threading remaining force-pool pieces and touched map-change IDs across kinds so no
    counter is ever double-allocated.
    """
    target_map = dest_payload.get("map") or "Map"
    rem_pool = list(pool_pieces)
    used_map_ids: Set[str] = set(excluded_map_ids or ())
    all_actions: List[dict] = []
    all_change_notes: List[str] = []
    plans: List[dict] = []

    for kind, dv in deltas.items():
        plan = plan_unit_adjustment(
            space_decoded,
            sea_pieces,
            rem_pool,
            power,
            kind,
            dv,
            dest_payload=dest_payload,
            actor=actor,
            eliminated_ships=eliminated_ships,
            commands_by_id=commands_by_id,
            decoded_map=decoded_map,
            excluded_map_ids=used_map_ids,
        )
        used_pool_ids = {
            a["pieceId"]
            for a in plan["actions"]
            if a.get("op") == "move" and a.get("map") == target_map and a.get("pieceId")
        }
        used_map_ids.update(plan.get("touchedMapIds") or ())
        rem_pool = [pc for pc in rem_pool if pc.get("id") not in used_pool_ids]
        all_actions.extend(plan["actions"])
        for cn in plan.get("changeNotes") or ():
            if cn not in all_change_notes:
                all_change_notes.append(cn)
        plans.append(plan)

    return {
        "plans": plans,
        "actions": all_actions,
        "changeNotes": all_change_notes,
        "touchedMapIds": used_map_ids,
        "remainingPool": rem_pool,
    }


def plan_build(
    live_map: dict,
    pool_pieces: List[dict],
    map_json: dict,
    power: str,
    space_name: str,
    unit_spec: str,
    *,
    actor: Optional[str] = None,
    commands_by_id: Optional[Dict[str, List[str]]] = None,
    sl_active: Optional[bool] = True,
    global_props: Optional[dict] = None,
    runtime: Optional[dict] = None,
    foreign_wars: Optional[List[dict]] = None,
) -> dict:
    """
    CP-aware recruitment planner supporting multi-type unit specs (e.g. `2reg,1merc` or `1sqdn`).
    Tracks pool IDs across types so no counter is double-allocated, computes Rule 12 CP cost,
    and attaches Rule 12 build validation.
    """
    canon_p = normalize_power(power)
    if not canon_p or canon_p not in POWERS:
        raise ValueError(f"Unknown power '{power}'.")
    eff_actor = actor or canon_p

    decoded, _ = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    eff_sl = is_schmalkaldic_active(diplo=diplo) if sl_active is None else bool(sl_active)
    sp_idx, _ = build_space_lookup(map_json)
    canon_sp, _ = resolve_space_name(space_name, sp_idx)
    if not canon_sp:
        raise ValueError(f"Unknown space '{space_name}'.")
    sp = decoded[canon_sp]
    spec = parse_unit_spec(unit_spec)
    if not spec:
        raise ValueError("Provide --units e.g. '2reg,1merc' or '1sqdn'.")

    all_violations: List[str] = []
    all_warnings: List[str] = []
    for kind, cnt in spec.items():
        val = validate_build(
            sp,
            canon_p,
            kind,
            cnt,
            diplo=diplo,
            runtime=runtime,
            sl_active=eff_sl,
            global_props=global_props,
            foreign_wars=foreign_wars,
        )
        for v in val["violations"]:
            if v not in all_violations:
                all_violations.append(v)
        for w in val["warnings"]:
            if w not in all_warnings:
                all_warnings.append(w)

    multi = plan_multi_unit_adjustment(
        sp,
        None,
        pool_pieces,
        canon_p,
        spec,
        dest_payload={"map": "Map", "region": sp["vassalRegion"]},
        actor=eff_actor,
        commands_by_id=commands_by_id,
        decoded_map=decoded,
    )
    all_notes: List[str] = list(multi["changeNotes"])
    built_items: List[dict] = []
    total_cp = 0
    for (kind, cnt), plan in zip(spec.items(), multi["plans"]):
        cp_cost = UNIT_BUILD_COSTS.get(kind, 2) * cnt
        total_cp += cp_cost
        built_items.append({"kind": kind, "count": cnt, "cpCost": cp_cost, "added": plan["added"], "removed": plan["removed"]})

    if not all_violations:
        all_notes.append(f"Rule 12 legal build at {canon_sp} ({total_cp} CP)")

    return {
        "power": canon_p,
        "space": canon_sp,
        "items": built_items,
        "cpCost": total_cp,
        "validation": make_validation(all_violations, all_warnings, all_notes),
        "actions": multi["actions"],
    }
