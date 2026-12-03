#!/usr/bin/env python3
"""
Space filtering, reachability, land/friendly/LOC path tracing, Spring Deployment targets,
Rule 13.2 move reactions, and atomic March/Sail action planning.
"""

from __future__ import annotations

from collections import Counter, deque
import re
from typing import Callable, Dict, List, Optional, Set, Tuple

from bridge_common import MAJOR_POWERS, norm_key, normalize_power

from .data import (
    LAND_UNIT_KINDS,
    POWERS,
    _LEADER_OWNERS_NORM,
    _resolve_leader_owner,
    build_space_lookup,
    decode_spaces,
    infer_piece_owner,
    is_leader_piece,
    is_naval_piece,
    is_schmalkaldic_active,
    normalize_unit_kind,
    piece_display_name,
    resolve_space_name,
    space_is_fortified,
)
from .diplomacy import DiplomacyState, formation_command_cap, get_leader_rating
from .units import (
    _flip_cmd_for_kind,
    _pool_power_land_counters,
    _solve_exact_subset,
    build_pool_return_actions,
)


# ==================== Space Filters & Reachability ====================

def filter_spaces(
    decoded: Dict[str, dict],
    *,
    home: Optional[str] = None,
    controller: Optional[str] = None,
    religion: Optional[str] = None,
    unrest: Optional[bool] = None,
    fortified: Optional[bool] = None,
    key: Optional[bool] = None,
    electorate: Optional[bool] = None,
    language: Optional[str] = None,
    has_units: Optional[str] = None,
    port: Optional[bool] = None,
) -> List[dict]:
    home_c = normalize_power(home) if home else None
    ctrl_c = normalize_power(controller) if controller else None
    unit_c = normalize_power(has_units) if has_units else None
    rel_k = norm_key(religion) if religion else None
    lang_k = norm_key(language) if language else None

    out: List[dict] = []
    for sp_name in sorted(decoded.keys()):
        sp = decoded[sp_name]
        if home_c and sp["home"] != home_c:
            continue
        if ctrl_c and sp["controller"] != ctrl_c:
            continue
        if rel_k and norm_key(sp["religion"]) != rel_k:
            continue
        if unrest is not None and bool(sp["unrest"]) != unrest:
            continue
        if fortified is not None and bool(sp["fortified"]) != fortified:
            continue
        if key is not None and bool(sp["key"]) != key:
            continue
        if electorate is not None and bool(sp["electorate"]) != electorate:
            continue
        if lang_k and norm_key(sp["language"] or "") != lang_k:
            continue
        if port is not None and bool(sp["ports"]) != port:
            continue
        if unit_c:
            owners = (
                {u["owner"] for u in sp["landUnits"]}
                | {l["owner"] for l in sp["leaders"] if l.get("owner")}
                | {n["owner"] for n in sp["navalUnits"]}
            )
            if unit_c not in owners:
                continue
        out.append(sp)
    return out


def compute_reach(
    decoded: Dict[str, dict],
    origin: str,
    max_steps: int = 3,
    *,
    allow_passes: bool = True,
) -> Dict[int, List[dict]]:
    """
    Compute all spaces reachable from `origin` within `max_steps` moves (Dijkstra by CP cost,
    grouped by hop count and annotated with min CP cost).
    """
    if origin not in decoded:
        raise ValueError(f"Unknown space '{origin}'.")
    best: Dict[str, Tuple[int, int, List[str]]] = {origin: (0, 0, [origin])}
    q: deque = deque([(origin, 0, 0, [origin])])
    while q:
        cur, steps, cp, path = q.popleft()
        if steps >= max_steps:
            continue
        sp = decoded[cur]
        neighbors: List[Tuple[str, int]] = [(n, 1) for n in sp["roads"]]
        if allow_passes:
            neighbors.extend((n, 2) for n in sp["passes"])
        for nxt, edge_cp in neighbors:
            if nxt not in decoded:
                continue
            n_steps = steps + 1
            n_cp = cp + edge_cp
            prev = best.get(nxt)
            if prev is None or (n_steps, n_cp) < (prev[0], prev[1]):
                best[nxt] = (n_steps, n_cp, path + [nxt])
                q.append((nxt, n_steps, n_cp, path + [nxt]))

    by_steps: Dict[int, List[dict]] = {}
    for sp_name, (steps, cp, path) in sorted(best.items(), key=lambda kv: (kv[1][0], kv[1][1], kv[0])):
        if steps == 0:
            continue
        sp = decoded[sp_name]
        by_steps.setdefault(steps, []).append({
            "space": sp_name,
            "steps": steps,
            "minCp": cp,
            "path": path,
            "controller": sp["controller"],
            "fortified": sp["fortified"],
            "key": sp["key"],
            "unrest": sp["unrest"],
        })
    return by_steps


# ==================== Shared Path, Transit & LOC Helpers ====================

def find_shortest_land_path(
    decoded: Dict[str, dict],
    src: str,
    dst: str,
    *,
    allow_passes: bool = True,
) -> Tuple[Optional[List[str]], Optional[List[str]]]:
    """Return `(space_path, edge_types)` along the shortest land path from `src` to `dst`, or `(None, None)`."""
    if src not in decoded or dst not in decoded:
        return None, None
    q: deque = deque([(src, [src], [])])
    visited: Set[str] = {src}
    while q:
        cur, path, edges = q.popleft()
        if cur == dst:
            return path, edges
        sp = decoded[cur]
        for nxt in sp["roads"]:
            if nxt in decoded and nxt not in visited:
                visited.add(nxt)
                q.append((nxt, path + [nxt], edges + ["road"]))
        if allow_passes:
            for nxt in sp["passes"]:
                if nxt in decoded and nxt not in visited:
                    visited.add(nxt)
                    q.append((nxt, path + [nxt], edges + ["PASS"]))
    return None, None


def _friendly_power_predicate(canon_p: str, diplo: DiplomacyState) -> Callable[[Optional[str]], bool]:
    friendly = diplo.allies_of(canon_p)

    def _is_friendly(p: Optional[str]) -> bool:
        return bool(p and (p in friendly or diplo.are_allied(canon_p, p)))

    return _is_friendly


def _has_enemy_pieces_in_space(sp: dict, is_friendly: Callable[[Optional[str]], bool]) -> bool:
    for u in sp["landUnits"]:
        if not is_friendly(u["owner"]):
            return True
    for l in sp["leaders"]:
        if l.get("owner") and not is_friendly(l["owner"]):
            return True
    for n in sp["navalUnits"]:
        if not is_friendly(n["owner"]):
            return True
    return False


def _is_space_clear_for_transit(
    sp: dict,
    is_friendly: Callable[[Optional[str]], bool],
    *,
    allow_electorate: bool = True,
) -> bool:
    if sp["unrest"]:
        return False
    if not is_friendly(sp["controller"]):
        return False
    if _has_enemy_pieces_in_space(sp, is_friendly):
        return False
    if not allow_electorate and sp["electorate"]:
        return False
    return True


def _friendly_sea_zones(
    sea_pieces: Dict[str, List[dict]],
    is_friendly: Callable[[Optional[str]], bool],
) -> Set[str]:
    """Return sea zones containing any friendly/allied naval unit (squadron or corsair)."""
    sea_friendly: Set[str] = set()
    for sz, plist in sea_pieces.items():
        for p in plist:
            if not is_naval_piece(p):
                continue
            if is_friendly(infer_piece_owner(p)):
                sea_friendly.add(sz)
                break
    return sea_friendly


def _ports_by_sea_index(decoded: Dict[str, dict], map_json: dict) -> Dict[str, List[str]]:
    ports_by_sea: Dict[str, List[str]] = {}
    seen_pairs: Set[Tuple[str, str]] = set()
    for sz_name, sz_meta in (map_json.get("seaZones") or {}).items():
        for port_sp in sz_meta.get("ports") or []:
            if (sz_name, port_sp) not in seen_pairs:
                seen_pairs.add((sz_name, port_sp))
                ports_by_sea.setdefault(sz_name, []).append(port_sp)
    for sn, sp in decoded.items():
        for sz_name in sp["ports"]:
            if (sz_name, sn) not in seen_pairs:
                seen_pairs.add((sz_name, sn))
                ports_by_sea.setdefault(sz_name, []).append(sn)
    return ports_by_sea


def trace_friendly_path(
    decoded: Dict[str, dict],
    sea_pieces: Dict[str, List[dict]],
    map_json: dict,
    power: str,
    src: str,
    dst: str,
    diplo: DiplomacyState,
) -> Optional[List[Tuple[str, str]]]:
    """
    Find a friendly/allied land-and-sea path `[("sp"|"sea", name), ...]` from `src` to `dst`
    (matching `his.py:cmd_path` logic, allowing Electorate transit so callers can flag Rule 12.1).
    """
    if src not in decoded or dst not in decoded:
        return None
    if src == dst:
        return [("sp", src)]

    canon_p = normalize_power(power) or power
    is_friendly = _friendly_power_predicate(canon_p, diplo)
    sea_friendly = _friendly_sea_zones(sea_pieces, is_friendly)
    sea_zones_meta = map_json.get("seaZones") or {}
    ports_by_sea = _ports_by_sea_index(decoded, map_json)

    def _clear(name: str) -> bool:
        return _is_space_clear_for_transit(decoded[name], is_friendly, allow_electorate=True)

    start_node = ("sp", src)
    goal_node = ("sp", dst)
    q: deque = deque([(start_node, [start_node])])
    seen: Set[Tuple[str, str]] = {start_node}

    while q:
        cur, path = q.popleft()
        if cur == goal_node:
            return path
        kind, name = cur
        if kind == "sp":
            if cur != start_node and not _clear(name):
                continue
            sp = decoded[name]
            for nxt in sp["roads"] + sp["passes"]:
                if nxt not in decoded:
                    continue
                node = ("sp", nxt)
                if node not in seen and (node == goal_node or _clear(nxt)):
                    seen.add(node)
                    q.append((node, path + [node]))
            if _clear(name):
                for sea in sp["ports"]:
                    if sea in sea_friendly:
                        node = ("sea", sea)
                        if node not in seen:
                            seen.add(node)
                            q.append((node, path + [node]))
        else:
            sz = sea_zones_meta.get(name) or {}
            for adj_sea in sz.get("adjacent") or []:
                if adj_sea in sea_friendly:
                    node = ("sea", adj_sea)
                    if node not in seen:
                        seen.add(node)
                        q.append((node, path + [node]))
            for port_sp in ports_by_sea.get(name) or []:
                if port_sp not in decoded:
                    continue
                node = ("sp", port_sp)
                if node not in seen and (node == goal_node or _clear(port_sp)):
                    seen.add(node)
                    q.append((node, path + [node]))
    return None


def trace_loc(
    decoded: Dict[str, dict],
    sea_pieces: Dict[str, List[dict]],
    map_json: dict,
    power: str,
    target_space: str,
    diplo: DiplomacyState,
    *,
    schmalkaldic_active: bool = True,
) -> dict:
    """
    Rule 12.1 Line of Communication check:
    Trace from `target_space` back to a friendly/allied unrest-free fortified HOME space,
    through unrest-free friendly/allied spaces with NO enemy units (land, leaders, or ships)
    and no Electorates prior to Schmalkaldic League. Sea LOC uses friendly/allied naval units
    in each traversed sea zone via friendly ports.
    """
    canon_p = normalize_power(power) or power
    if target_space not in decoded:
        return {"hasLoc": False, "path": [], "reason": f"Unknown space '{target_space}'."}

    is_friendly = _friendly_power_predicate(canon_p, diplo)
    allow_elec = schmalkaldic_active or canon_p == "Protestant"

    def is_valid_loc_source(sp: dict) -> bool:
        if not sp["fortified"] or sp["unrest"]:
            return False
        if not is_friendly(sp["controller"]) or not is_friendly(sp["home"]):
            return False
        if _has_enemy_pieces_in_space(sp, is_friendly):
            return False
        return True

    def can_transit_space(sp: dict) -> bool:
        return _is_space_clear_for_transit(sp, is_friendly, allow_electorate=allow_elec)

    sea_friendly = _friendly_sea_zones(sea_pieces, is_friendly)
    sea_zones_meta = map_json.get("seaZones") or {}
    ports_by_sea = _ports_by_sea_index(decoded, map_json)

    visited_spaces: Set[str] = {target_space}
    visited_seas: Set[str] = set()
    q: deque = deque()

    t_sp = decoded[target_space]
    if is_valid_loc_source(t_sp):
        return {"hasLoc": True, "path": [target_space], "source": target_space}

    for nxt in t_sp["roads"] + t_sp["passes"]:
        if nxt in decoded and nxt not in visited_spaces and can_transit_space(decoded[nxt]):
            visited_spaces.add(nxt)
            q.append(("space", nxt, [target_space, nxt]))
    if is_friendly(t_sp["controller"]) and not t_sp["unrest"] and not _has_enemy_pieces_in_space(t_sp, is_friendly):
        for sz in t_sp["ports"]:
            if sz in sea_friendly and sz not in visited_seas:
                visited_seas.add(sz)
                q.append(("sea", sz, [target_space, f"[{sz}]"]))

    while q:
        kind, node, path = q.popleft()
        if kind == "space":
            sp = decoded[node]
            if is_valid_loc_source(sp):
                return {"hasLoc": True, "path": list(reversed(path)), "source": node}
            for nxt in sp["roads"] + sp["passes"]:
                if nxt in decoded and nxt not in visited_spaces and can_transit_space(decoded[nxt]):
                    visited_spaces.add(nxt)
                    q.append(("space", nxt, path + [nxt]))
            for sz in sp["ports"]:
                if sz in sea_friendly and sz not in visited_seas:
                    visited_seas.add(sz)
                    q.append(("sea", sz, path + [f"[{sz}]"]))
        else:
            for sz2 in (sea_zones_meta.get(node) or {}).get("adjacent") or []:
                if sz2 in sea_friendly and sz2 not in visited_seas:
                    visited_seas.add(sz2)
                    q.append(("sea", sz2, path + [f"[{sz2}]"]))
            for port_sp in ports_by_sea.get(node) or []:
                if port_sp in decoded and port_sp not in visited_spaces and can_transit_space(decoded[port_sp]):
                    visited_spaces.add(port_sp)
                    q.append(("space", port_sp, path + [port_sp]))

    return {"hasLoc": False, "path": [], "reason": f"No legal Rule 12.1 LOC found from {target_space} to any friendly fortified home space."}


# ==================== Spring Deployment ====================

def compute_spring_targets(
    decoded: Dict[str, dict],
    sea_pieces: Dict[str, List[dict]],
    map_json: dict,
    power: str,
    diplo: DiplomacyState,
) -> dict:
    """
    Rule 10 Spring Deployment legal destinations from friendly controlled capital(s):
    - Land path: road-only (never over a pass), unrest-free, friendly/allied spaces with no enemy units.
    - Sea crossing: up to 1 sea zone (max 5 units) between friendly ports, ONLY if NO OTHER major power
      (even an ally!) has naval units in that sea zone or any bordering port.
    """
    canon_p = normalize_power(power) or power
    caps = list((POWERS.get(canon_p) or {}).get("capitals") or [])
    if not caps:
        return {"power": canon_p, "capitals": [], "note": f"{canon_p} has no Spring Deployment capital."}

    is_friendly = _friendly_power_predicate(canon_p, diplo)

    def has_enemy_land(sp: dict) -> bool:
        return any(not is_friendly(u["owner"]) for u in sp["landUnits"]) or any(
            l.get("owner") and not is_friendly(l["owner"]) for l in sp["leaders"]
        )

    def can_use_space(sp: dict) -> bool:
        return is_friendly(sp["controller"]) and (not sp["unrest"]) and (not has_enemy_land(sp))

    sea_blockers: Dict[str, Set[str]] = {}
    ports_by_sea: Dict[str, List[str]] = {}
    for sn, sp in decoded.items():
        for sz in sp["ports"]:
            ports_by_sea.setdefault(sz, []).append(sn)
            for n in sp["navalUnits"]:
                if n["owner"] in MAJOR_POWERS and n["owner"] != canon_p:
                    sea_blockers.setdefault(sz, set()).add(f"{n['owner']}@{sn}")
    for sz, plist in sea_pieces.items():
        for p in plist:
            if not is_naval_piece(p):
                continue
            mp = infer_piece_owner(p)
            if mp and mp in MAJOR_POWERS and mp != canon_p:
                sea_blockers.setdefault(sz, set()).add(f"{mp}@{sz}")

    cap_results = []
    for cap in caps:
        if cap not in decoded:
            continue
        csp = decoded[cap]
        if not can_use_space(csp):
            cap_results.append({
                "capital": cap,
                "eligible": False,
                "reason": f"Capital {cap} is controlled by {csp['controller']} / unrest={csp['unrest']} / contested.",
                "landTargets": [],
                "seaTargets": [],
                "blockedSeas": {},
            })
            continue

        visited: Dict[str, List[str]] = {cap: [cap]}
        q: deque = deque([cap])
        while q:
            cur = q.popleft()
            for nxt in decoded[cur]["roads"]:
                if nxt in decoded and nxt not in visited and can_use_space(decoded[nxt]):
                    visited[nxt] = visited[cur] + [nxt]
                    q.append(nxt)

        sea_targets: Dict[str, dict] = {}
        blocked_seas: Dict[str, List[str]] = {}
        for port_sp in list(visited.keys()):
            for sz in decoded[port_sp]["ports"]:
                blockers = sorted(sea_blockers.get(sz) or set())
                if blockers:
                    blocked_seas[sz] = blockers
                    continue
                for far_port in ports_by_sea.get(sz) or []:
                    if far_port in visited or not can_use_space(decoded[far_port]):
                        continue
                    q2: deque = deque([(far_port, visited[port_sp] + [f"[{sz}]", far_port])])
                    seen_far: Set[str] = {far_port}
                    while q2:
                        fcur, fpath = q2.popleft()
                        if fcur not in visited and (fcur not in sea_targets or len(fpath) < len(sea_targets[fcur]["path"])):
                            sea_targets[fcur] = {"space": fcur, "sea": sz, "path": fpath, "maxUnits": 5}
                        for nxt in decoded[fcur]["roads"]:
                            if nxt in decoded and nxt not in visited and nxt not in seen_far and can_use_space(decoded[nxt]):
                                seen_far.add(nxt)
                                q2.append((nxt, fpath + [nxt]))

        units_here = sum(u["count"] for u in csp["landUnits"] if u["owner"] == canon_p)
        leaders_here = [l["name"] for l in csp["leaders"] if l.get("owner") == canon_p]
        cap_results.append({
            "capital": cap,
            "eligible": True,
            "unitsInCapital": units_here,
            "leadersInCapital": leaders_here,
            "landTargets": sorted(k for k in visited if k != cap),
            "seaTargets": [sea_targets[k] for k in sorted(sea_targets.keys())],
            "blockedSeas": blocked_seas,
        })

    return {"power": canon_p, "capitals": cap_results}


# ==================== Tactical Reactions ====================

def compute_move_reactors(
    live_map: dict,
    map_json: dict,
    mover: str,
    dest: str,
    origin: Optional[str] = None,
    *,
    schmalkaldic_active: Optional[bool] = None,
) -> dict:
    """
    Compute Rule 13.2 legal interceptors and Rule 13.3/13.4 defenders in `dest` for a land move by `mover`.
    Returns structured dict with `allTargetPowers` in Impulse Order (Major Powers only, excluding `mover`).
    """
    decoded, _seas = decode_spaces(live_map, map_json)
    space_idx, _ = build_space_lookup(map_json)
    dest_name, _ = resolve_space_name(dest, space_idx)
    if not dest_name:
        raise ValueError(f"Unknown destination space '{dest}'")
    origin_name = resolve_space_name(origin, space_idx)[0] if origin else None

    diplo = DiplomacyState.from_map(live_map)
    mover_canon = normalize_power(mover) or mover
    mover_allies = diplo.allies_of(mover_canon)
    mover_enemies = diplo.enemies_of(mover_canon)

    sp = decoded[dest_name]
    ctrl = sp["controller"]
    fortified = space_is_fortified(sp)

    defenders_by_power: Dict[str, dict] = {}
    has_enemy_units = False
    has_friendly_units = False
    for u in sp["landUnits"]:
        owner = u["owner"]
        maj = diplo.major_controller(owner)
        if owner in mover_allies or maj in mover_allies:
            has_friendly_units = True
            continue
        has_enemy_units = True
        rec = defenders_by_power.setdefault(maj, {"power": maj, "units": 0, "leaders": [], "hasCavalry": False})
        rec["units"] += int(u["count"])
        if "cavalry" in u["kind"]:
            rec["hasCavalry"] = True

    unit_defender_powers = set(defenders_by_power.keys())

    for ldr in sp["leaders"]:
        ldr_name = ldr["name"]
        raw_owner = ldr.get("owner")
        if raw_owner is None:
            raw_owner = _LEADER_OWNERS_NORM.get(norm_key(ldr_name))
        if raw_owner is not None:
            ldr_maj = diplo.major_controller(raw_owner)
            if raw_owner in mover_allies or ldr_maj in mover_allies:
                continue
            if ldr_maj in defenders_by_power:
                defenders_by_power[ldr_maj]["leaders"].append(ldr_name)
                continue
            ldr_allies = diplo.allies_of(ldr_maj)
            ally_defs = [dp for dp in unit_defender_powers if dp in ldr_allies]
            if len(ally_defs) == 1:
                defenders_by_power[ally_defs[0]]["leaders"].append(ldr_name)
            elif ldr_maj in MAJOR_POWERS and (ldr_maj in mover_enemies or ctrl in mover_enemies):
                rec = defenders_by_power.setdefault(ldr_maj, {"power": ldr_maj, "units": 0, "leaders": [], "hasCavalry": False})
                rec["leaders"].append(ldr_name)
        else:
            if len(unit_defender_powers) == 1:
                only_def = next(iter(unit_defender_powers))
                defenders_by_power[only_def]["leaders"].append(ldr_name)
            elif not unit_defender_powers and ctrl in mover_enemies:
                ctrl_maj = diplo.major_controller(ctrl)
                if ctrl_maj in MAJOR_POWERS and ctrl_maj != mover_canon:
                    rec = defenders_by_power.setdefault(ctrl_maj, {"power": ctrl_maj, "units": 0, "leaders": [], "hasCavalry": False})
                    rec["leaders"].append(ldr_name)

    is_besieged_hint = has_friendly_units and has_enemy_units
    is_friendly_fortified_unbesieged = fortified and (ctrl in mover_allies) and not has_enemy_units

    defenders_list: List[dict] = []
    for maj, rec in defenders_by_power.items():
        rec["canAvoid"] = not is_besieged_hint
        rec["canWithdraw"] = fortified and (ctrl in diplo.allies_of(maj)) and rec["units"] <= 4
        defenders_list.append(rec)

    empty_enemy_fort_controller: Optional[str] = None
    if fortified and not has_enemy_units and (ctrl in mover_enemies):
        maj_ctrl = diplo.major_controller(ctrl)
        if maj_ctrl in MAJOR_POWERS and maj_ctrl != mover_canon:
            empty_enemy_fort_controller = maj_ctrl

    interceptors: List[dict] = []
    if not is_friendly_fortified_unbesieged and not is_besieged_hint:
        for adj_name in sp["roads"]:
            if origin_name and adj_name == origin_name:
                continue
            adj = decoded.get(adj_name)
            if not adj or not adj["landUnits"]:
                continue
            by_maj: Dict[str, dict] = {}
            for u in adj["landUnits"]:
                owner = u["owner"]
                maj = diplo.major_controller(owner)
                if maj == mover_canon or maj not in MAJOR_POWERS:
                    continue
                if (maj not in mover_enemies) and (owner not in mover_enemies):
                    continue
                rec = by_maj.setdefault(maj, {"power": maj, "fromSpace": adj_name, "units": 0, "hasCavalry": False})
                rec["units"] += int(u["count"])
                if "cavalry" in u["kind"]:
                    rec["hasCavalry"] = True

            for maj, rec in by_maj.items():
                maj_allies = diplo.allies_of(maj)
                maj_enemies = diplo.enemies_of(maj)
                if unit_defender_powers and not any(dp in maj_allies for dp in unit_defender_powers):
                    continue
                if fortified and not unit_defender_powers and (ctrl not in maj_allies):
                    continue
                if ctrl not in ("Independent", maj) and (ctrl not in maj_allies) and (ctrl not in maj_enemies):
                    continue
                rec["leaders"] = [
                    l["name"]
                    for l in adj["leaders"]
                    if l.get("owner") is None or diplo.major_controller(l["owner"]) in maj_allies
                ]
                interceptors.append(rec)

    target_set: Set[str] = set()
    for d in defenders_list:
        if d["power"] in MAJOR_POWERS and d["power"] != mover_canon:
            target_set.add(d["power"])
    for it in interceptors:
        if it["power"] in MAJOR_POWERS and it["power"] != mover_canon:
            target_set.add(it["power"])
    if empty_enemy_fort_controller:
        target_set.add(empty_enemy_fort_controller)

    ordered_targets = [p for p in MAJOR_POWERS if p in target_set]
    sl_active = schmalkaldic_active if schmalkaldic_active is not None else is_schmalkaldic_active(diplo=diplo)
    pre_sl_electorate_blocked = bool(sp["electorate"] and not sl_active and mover_canon != "Protestant")
    return {
        "mover": mover_canon,
        "origin": origin_name,
        "dest": dest_name,
        "controller": ctrl,
        "fortified": fortified,
        "friendlyFortifiedBlocked": is_friendly_fortified_unbesieged,
        "preSLElectorateBlocked": pre_sl_electorate_blocked,
        "emptyEnemyFortController": empty_enemy_fort_controller,
        "defenders": defenders_list,
        "interceptors": interceptors,
        "allTargetPowers": ordered_targets,
    }


def compute_battle_react_facts(
    live_map: dict,
    map_json: dict,
    actor: str,
    dest: Optional[str] = None,
    origin: Optional[str] = None,
) -> dict:
    """
    Inspect `dest` (and optionally `origin`) to infer public board facts for `/api/reactions/eligible`:
    - `hasMercs`: whether any stack at `dest`/`origin` contains mercenary land units
    - `hasHapsburgRegulars3`: whether Hapsburgs have >=3 regulars at `dest`/`origin`
    """
    if not dest and not origin:
        return {"hasMercs": True, "hasHapsburgRegulars3": True}
    decoded, _ = decode_spaces(live_map, map_json)
    sp_idx, _ = build_space_lookup(map_json)
    spaces_to_check: List[str] = []
    for raw in (dest, origin):
        if raw:
            sp_name, _ = resolve_space_name(raw, sp_idx)
            if sp_name and sp_name not in spaces_to_check:
                spaces_to_check.append(sp_name)
    if not spaces_to_check:
        return {"hasMercs": True, "hasHapsburgRegulars3": True}

    has_mercs = False
    haps_regs = 0
    for sp_name in spaces_to_check:
        sp = decoded[sp_name]
        for u in sp["landUnits"]:
            if "merc" in u["kind"]:
                has_mercs = True
            if u["owner"] == "Hapsburgs" and "regular" in u["kind"]:
                haps_regs += int(u["count"])
    return {
        "hasMercs": has_mercs,
        "hasHapsburgRegulars3": haps_regs >= 3,
    }


# ==================== March & Sail Planners ====================

UNIT_SPEC_TOKEN_RE = re.compile(
    r"^(?P<count>\d+)\s*(?P<kind>reg(?:ulars?)?|merc(?:enar(?:y|ies)|s)?|cav(?:alry)?|sq(?:uadron)?s?|cor(?:sair)?s?)$",
    re.IGNORECASE,
)


def parse_unit_spec(raw: str) -> Dict[str, int]:
    """Parse specs like '4reg,2merc,1cav' or '3 regular, 1 cavalry' into {'regular': 4, 'mercenary': 2, 'cavalry': 1}."""
    totals: Dict[str, int] = {}
    for tok in re.split(r"[,;\s]+", (raw or "").strip()):
        if not tok:
            continue
        m = UNIT_SPEC_TOKEN_RE.match(tok)
        if not m:
            raise ValueError(f"Invalid unit spec token '{tok}'. Use e.g. '4reg,2merc,1cav' or '2sq,1cor'.")
        cnt = int(m.group("count"))
        kind = normalize_unit_kind(m.group("kind"))
        if not kind or cnt <= 0:
            raise ValueError(f"Invalid unit spec token '{tok}'.")
        totals[kind] = totals.get(kind, 0) + cnt
    return totals


def _select_counters_or_split(
    origin_pieces: List[dict],
    pool_pieces: List[dict],
    power: str,
    kind: str,
    want_count: int,
    origin_region: str,
    actor: str,
) -> Tuple[List[str], List[dict], List[str]]:
    """
    Pick existing counters of `(power, kind)` in `origin` summing to `want_count`.
    If no exact subset exists (e.g. a 6-regular counter when marching 4 and leaving 2),
    generate making-change actions via `pool_pieces` so `want_count` can be moved cleanly!
    Returns (piece_ids_to_move, pre_move_actions, notes).
    """
    matching = [u for u in origin_pieces if u["owner"] == power and normalize_unit_kind(u["kind"]) == kind]
    total_avail = sum(u["count"] for u in matching)
    if want_count > total_avail:
        raise ValueError(f"Requested {want_count} {power} {kind}, but only {total_avail} available in origin.")
    if want_count == 0:
        return [], [], []

    items = [{"id": u["id"], "count": u["count"]} for u in matching]
    exact = _solve_exact_subset(items, want_count)
    if exact is not None:
        return [x["id"] for x in exact], [], []

    leave_count = total_avail - want_count
    pool_counters = _pool_power_land_counters(pool_pieces, power)
    combined = [{"id": u["id"], "count": u["count"], "fromPool": False, "cmds": []} for u in matching] + [
        {"id": c["id"], "count": c["count"], "fromPool": True, "cmds": c.get("cmds") or []} for c in pool_counters
    ]

    move_pick = _solve_exact_subset(combined, want_count)
    if move_pick is None:
        raise ValueError(f"Cannot form exact {want_count} {power} {kind} even with force pool making-change.")
    used_ids = {x["id"] for x in move_pick}
    rem_pool = [c for c in combined if c["id"] not in used_ids]
    leave_pick = _solve_exact_subset(rem_pool, leave_count) if leave_count > 0 else []
    if leave_pick is None:
        raise ValueError(
            f"Cannot split {total_avail} {power} {kind} into {want_count} moving + {leave_count} garrison with current pool counters."
        )

    keep_on_map_ids = {x["id"] for x in move_pick} | {x["id"] for x in leave_pick}
    pre_actions: List[dict] = []
    notes: List[str] = []

    for u in matching:
        if u["id"] not in keep_on_map_ids:
            pre_actions.extend(build_pool_return_actions(u["id"], u["count"], kind, actor, snap=False))
            notes.append(f"Split: return {u['count']} {power} {kind} ({u['id']}) -> pool")

    for x in move_pick + leave_pick:
        if x["fromPool"]:
            pre_actions.append({"op": "move", "pieceId": x["id"], "map": "Map", "region": origin_region, "actor": actor})
            if kind != "regular":
                fcmd = _flip_cmd_for_kind(x["count"], kind, x.get("cmds"))
                if fcmd:
                    pre_actions.append({"op": "command", "pieceId": x["id"], "command": fcmd, "actor": actor})
            notes.append(f"Split: draw {x['count']} {power} {kind} ({x['id']}) from pool")

    return [x["id"] for x in move_pick], pre_actions, notes


def plan_march(
    live_map: dict,
    pool_pieces: List[dict],
    map_json: dict,
    power: str,
    origin: str,
    dest: str,
    *,
    unit_spec: Optional[str] = None,
    leader_names: Optional[List[str]] = None,
    move_all: bool = False,
    actor: Optional[str] = None,
    schmalkaldic_active: Optional[bool] = None,
) -> dict:
    """
    Validate and build atomic move/split actions for a 1-step land march (`origin -> dest`).
    Checks adjacency (road=1 CP, pass=2 CP), formation command cap, Rule 13.4 fort bounce,
    Rule 15.3 breaking an active siege, Rule 21.6 pre-SL restrictions, and solo-leader auto-capture.
    """
    canon_p = normalize_power(power)
    if not canon_p:
        raise ValueError(f"Unknown power '{power}'.")
    eff_actor = actor or canon_p

    decoded, _ = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    sp_idx, _ = build_space_lookup(map_json)
    src, _ = resolve_space_name(origin, sp_idx)
    dst, _ = resolve_space_name(dest, sp_idx)
    if not src:
        raise ValueError(f"Unknown origin space '{origin}'.")
    if not dst:
        raise ValueError(f"Unknown destination space '{dest}'.")
    if src == dst:
        raise ValueError("Origin and destination spaces are identical.")

    src_sp = decoded[src]
    dst_sp = decoded[dst]
    if dst in src_sp["roads"]:
        edge_type = "road"
        cp_cost = 1
    elif dst in src_sp["passes"]:
        edge_type = "pass"
        cp_cost = 2
    else:
        raise ValueError(f"{src} and {dst} are not adjacent by road or pass (check `./his path {src} {dst}`).")

    own_units = [u for u in src_sp["landUnits"] if u["owner"] == canon_p]
    own_leaders = [l for l in src_sp["leaders"] if l.get("owner") == canon_p]

    chosen_leaders: List[dict] = []
    if move_all and not leader_names:
        chosen_leaders = [l for l in own_leaders if get_leader_rating(l["name"])["type"] == "army"]
    elif leader_names:
        for req in leader_names:
            rk = norm_key(req)
            match = next((l for l in own_leaders if norm_key(l["name"]) == rk or rk in norm_key(l["name"])), None)
            if not match:
                raise ValueError(f"Leader '{req}' owned by {canon_p} not found in {src}.")
            if match["id"] not in {x["id"] for x in chosen_leaders}:
                chosen_leaders.append(match)

    move_ids: List[str] = []
    pre_actions: List[dict] = []
    notes: List[str] = []
    moving_counts: Dict[str, int] = {}

    if move_all and not unit_spec:
        for u in own_units:
            move_ids.append(u["id"])
            k = normalize_unit_kind(u["kind"]) or "regular"
            moving_counts[k] = moving_counts.get(k, 0) + u["count"]
    elif unit_spec:
        spec = parse_unit_spec(unit_spec)
        for kind, cnt in spec.items():
            if kind not in LAND_UNIT_KINDS:
                raise ValueError(f"Cannot march naval unit kind '{kind}'; use `./his sail`.")
            ids, pre, split_notes = _select_counters_or_split(
                own_units, pool_pieces, canon_p, kind, cnt, src_sp["vassalRegion"], eff_actor
            )
            move_ids.extend(ids)
            pre_actions.extend(pre)
            notes.extend(split_notes)
            moving_counts[kind] = moving_counts.get(kind, 0) + cnt
    elif not chosen_leaders:
        raise ValueError("Specify `--all`, `--units <e.g. 4reg,2merc>`, and/or `--leaders <Name>`.")

    for l in chosen_leaders:
        move_ids.append(l["id"])

    moving_total = sum(moving_counts.values())
    leader_name_list = [l["name"] for l in chosen_leaders]
    cap = formation_command_cap(leader_name_list)

    warnings: List[str] = []
    blockers: List[str] = []

    if moving_total > cap:
        msg = (
            f"Formation size {moving_total} exceeds command cap {cap} "
            f"({'leaders: ' + ', '.join(leader_name_list) if leader_name_list else 'no army leader (max 4)'}) — Rule 13.1!"
        )
        blockers.append(msg)
        warnings.append(msg)

    src_enemies = sum(u["count"] for u in src_sp["landUnits"] if u["owner"] != canon_p and not diplo.are_allied(canon_p, u["owner"]))
    src_own_total = sum(u["count"] for u in own_units)
    leaving_own = src_own_total - moving_total
    if src_sp["fortified"] and src_sp["controller"] != canon_p and not diplo.are_allied(canon_p, src_sp["controller"]):
        if (src_enemies > 0 and leaving_own <= src_enemies) or (src_enemies == 0 and leaving_own == 0):
            warnings.append(
                f"Leaving {src} with {leaving_own} unit(s) vs {src_enemies} garrison BREAKS the siege (Rule 15.3)!"
            )

    dst_enemies = [u for u in dst_sp["landUnits"] if u["owner"] != canon_p and not diplo.are_allied(canon_p, u["owner"])]
    dst_enemy_total = sum(u["count"] for u in dst_enemies)
    dst_own_existing = sum(u["count"] for u in dst_sp["landUnits"] if u["owner"] == canon_p)
    dst_is_enemy_ctrl = dst_sp["controller"] != canon_p and not diplo.are_allied(canon_p, dst_sp["controller"])

    if moving_total == 0 and chosen_leaders and dst_enemy_total > 0:
        msg = f"Solo leader(s) ({', '.join(leader_name_list)}) entering enemy-occupied {dst} would be AUTO-CAPTURED (Rule 13.1)!"
        blockers.append(msg)
        warnings.append(msg)

    sl_active = schmalkaldic_active if schmalkaldic_active is not None else is_schmalkaldic_active(diplo=diplo)
    if not sl_active:
        if canon_p == "Protestant":
            msg = "Rule 21.6: Protestant cannot move military units prior to Schmalkaldic League!"
            blockers.append(msg)
            warnings.append(msg)
        elif dst_sp["electorate"]:
            msg = f"Rule 21.6: Units may not move into Electorate {dst} prior to Schmalkaldic League!"
            blockers.append(msg)
            warnings.append(msg)

    outcome = "friendly_move"
    starts_siege = False
    if dst_enemy_total > 0:
        if dst_sp["fortified"] and dst_is_enemy_ctrl:
            combined_att = moving_total + dst_own_existing
            if dst_enemy_total <= 4 and combined_att <= dst_enemy_total:
                warnings.append(
                    f"Rule 13.4 Fort Bounce risk: {dst} is an enemy fort with {dst_enemy_total} defender(s); "
                    f"entering with {combined_att} does NOT outnumber them (they may withdraw inside and bounce you out)!"
                )
            outcome = "contested_fort"
            if combined_att > dst_enemy_total:
                starts_siege = True
        else:
            outcome = "field_battle"
    elif dst_is_enemy_ctrl:
        if dst_sp["fortified"]:
            outcome = "siege_empty_fort"
            starts_siege = True
        else:
            outcome = "unfortified_capture"

    move_actions = [
        {"op": "move", "pieceId": pid, "map": "Map", "region": dst_sp["vassalRegion"], "actor": eff_actor}
        for pid in move_ids
    ]

    return {
        "power": canon_p,
        "origin": src,
        "dest": dst,
        "edgeType": edge_type,
        "cpCost": cp_cost,
        "movingCounts": moving_counts,
        "movingTotal": moving_total,
        "leaders": leader_name_list,
        "commandCap": cap,
        "outcome": outcome,
        "startsSiege": starts_siege,
        "dstEnemyUnits": dst_enemy_total,
        "dstController": dst_sp["controller"],
        "dstFortified": dst_sp["fortified"],
        "warnings": warnings,
        "blockers": blockers,
        "notes": notes,
        "actions": pre_actions + move_actions,
    }


def plan_sail(
    live_map: dict,
    map_json: dict,
    power: str,
    origin: str,
    dest: str,
    *,
    count: Optional[int] = None,
    unit_type: Optional[str] = None,
    leader_names: Optional[List[str]] = None,
    move_all: bool = False,
    actor: Optional[str] = None,
) -> dict:
    """
    Validate and plan a 1-step naval move (Port <-> Sea Zone or Sea Zone <-> Adjacent Sea Zone).
    Catches HIS non-adjacent sea pairs (Ionian<->Tyrrhenian, Barbary Coast<->Atlantic, Black Sea<->Aegean).
    """
    canon_p = normalize_power(power)
    if not canon_p:
        raise ValueError(f"Unknown power '{power}'.")
    eff_actor = actor or canon_p

    decoded, sea_pieces = decode_spaces(live_map, map_json)
    sp_idx, sea_idx = build_space_lookup(map_json)
    src_sp, src_sea = resolve_space_name(origin, sp_idx, sea_idx)
    dst_sp, dst_sea = resolve_space_name(dest, sp_idx, sea_idx)
    if not src_sp and not src_sea:
        raise ValueError(f"Unknown naval origin '{origin}'.")
    if not dst_sp and not dst_sea:
        raise ValueError(f"Unknown naval destination '{dest}'.")

    sea_zones_meta = map_json.get("seaZones") or {}
    if src_sp and dst_sea:
        if dst_sea not in decoded[src_sp]["ports"]:
            raise ValueError(f"Port {src_sp} does not border sea zone {dst_sea} (borders: {decoded[src_sp]['ports']}).")
    elif src_sea and dst_sp:
        if src_sea not in decoded[dst_sp]["ports"]:
            raise ValueError(f"Sea zone {src_sea} does not border port {dst_sp} (borders: {decoded[dst_sp]['ports']}).")
    elif src_sea and dst_sea:
        adj_seas = list((sea_zones_meta.get(src_sea) or {}).get("adjacent") or [])
        if dst_sea not in adj_seas:
            raise ValueError(
                f"Sea zones {src_sea} and {dst_sea} are NOT directly adjacent! "
                f"({src_sea} borders: {', '.join(adj_seas)})."
            )
    else:
        raise ValueError("Naval units cannot sail directly port-to-port without moving through a sea zone.")

    avail_ships: List[dict] = []
    avail_leaders: List[dict] = []
    if src_sp:
        for n in decoded[src_sp]["navalUnits"]:
            if n["owner"] == canon_p:
                lbl = str(n.get("label") or n.get("name") or "")
                n_kind = "corsair" if "corsair" in lbl.lower() else "squadron"
                avail_ships.append({"id": n["id"], "owner": n["owner"], "kind": n_kind, "name": lbl})
        for l in decoded[src_sp]["leaders"]:
            if l.get("owner") == canon_p and get_leader_rating(l["name"])["type"] == "naval":
                avail_leaders.append(l)
    else:
        assert src_sea is not None
        for p in sea_pieces.get(src_sea) or []:
            disp = piece_display_name(p)
            low = disp.lower()
            if is_leader_piece(p):
                lname, lowner = _resolve_leader_owner(p, disp)
                if lowner == canon_p and get_leader_rating(lname)["type"] == "naval":
                    avail_leaders.append({"id": p["id"], "name": lname, "owner": lowner})
            elif is_naval_piece(p):
                pname = infer_piece_owner(p)
                if pname == canon_p:
                    kind = "corsair" if "corsair" in low else "squadron"
                    avail_ships.append({"id": p["id"], "owner": pname, "kind": kind, "name": disp})

    want_kind = normalize_unit_kind(unit_type) if unit_type else None
    filtered_ships = [s for s in avail_ships if (not want_kind or normalize_unit_kind(s["kind"]) == want_kind)]

    chosen_ships: List[dict] = []
    if move_all and count is None:
        chosen_ships = list(filtered_ships)
    elif count is not None:
        if count > len(filtered_ships):
            raise ValueError(f"Requested {count} {canon_p} {want_kind or 'naval unit'}(s) in {origin}, only {len(filtered_ships)} available.")
        chosen_ships = filtered_ships[:count]
    elif not leader_names:
        chosen_ships = list(filtered_ships)

    chosen_leaders: List[dict] = []
    if move_all and not leader_names:
        chosen_leaders = list(avail_leaders)
    elif leader_names:
        for req in leader_names:
            rk = norm_key(req)
            m = next((l for l in avail_leaders if norm_key(l["name"]) == rk or rk in norm_key(l["name"])), None)
            if not m:
                raise ValueError(f"Naval leader '{req}' owned by {canon_p} not found in {origin}.")
            chosen_leaders.append(m)

    if not chosen_ships and not chosen_leaders:
        raise ValueError(f"No matching {canon_p} naval units/leaders found in {origin}.")

    warnings: List[str] = []
    if dst_sea == "Atlantic Ocean":
        if any(norm_key(l["name"]) in ("andrea doria", "doria") for l in chosen_leaders):
            warnings.append("Rule 16.1: Andrea Doria / Genoese / Venetian naval units may NEVER enter the Atlantic Ocean!")

    move_ids = [s["id"] for s in chosen_ships] + [l["id"] for l in chosen_leaders]
    if dst_sp:
        target_spec = {"map": "Map", "region": decoded[dst_sp]["vassalRegion"]}
    else:
        assert dst_sea is not None
        target_spec = {"map": "Map", "zone": dst_sea}

    actions = [{"op": "move", "pieceId": pid, "actor": eff_actor, **target_spec} for pid in move_ids]
    return {
        "power": canon_p,
        "origin": src_sp or src_sea,
        "dest": dst_sp or dst_sea,
        "shipsMoved": len(chosen_ships),
        "shipKinds": dict(Counter(s["kind"] for s in chosen_ships)),
        "leadersMoved": [l["name"] for l in chosen_leaders],
        "warnings": warnings,
        "actions": actions,
    }
