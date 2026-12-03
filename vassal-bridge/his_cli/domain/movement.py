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
    MINOR_POWERS,
    POWERS,
    UNIT_SPEC_TOKEN_RE,
    _LEADER_OWNERS_NORM,
    _naval_piece_owner,
    _resolve_leader_owner,
    build_space_lookup,
    decode_spaces,
    infer_piece_owner,
    is_leader_piece,
    is_naval_piece,
    is_schmalkaldic_active,
    normalize_unit_kind,
    parse_unit_spec,
    piece_display_name,
    resolve_space_name,
    sea_zone_move_payload,
    space_is_fortified,
)
from .diplomacy import DiplomacyState, formation_command_cap, get_leader_rating
from .units import (
    _flip_cmd_for_kind,
    _pool_power_land_counters,
    _solve_exact_subset,
    build_pool_return_actions,
)
from .validation import make_validation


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


# ==================== March, Sail, Deploy & Intercept/Avoid Planners ====================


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

    # Rule 13.1: Entering territory controlled by a non-allied power requires a state of war
    if dst_is_enemy_ctrl:
        ctrl = dst_sp["controller"]
        if ctrl not in ("Independent", "None", ""):
            enemies = diplo.enemies_of(canon_p)
            ctrl_major = diplo.major_controller(ctrl)
            if ctrl not in enemies and (not ctrl_major or ctrl_major not in enemies):
                warnings.append(
                    f"Rule 13.1: Entering {dst} controlled by {ctrl} while {canon_p} is NOT at war with {ctrl} (and not allied)!"
                )
    for eu in dst_enemies:
        e_ow = eu["owner"]
        if e_ow not in ("Independent", "None", ""):
            enemies = diplo.enemies_of(canon_p)
            e_maj = diplo.major_controller(e_ow)
            if e_ow not in enemies and (not e_maj or e_maj not in enemies):
                msg = f"Rule 13.1: Entering {dst} containing {e_ow} units while {canon_p} is NOT at war with {e_ow}!"
                if msg not in warnings:
                    warnings.append(msg)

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
    diplo = DiplomacyState.from_map(live_map)
    if dst_sea == "Atlantic Ocean":
        if any(norm_key(l["name"]) in ("andrea doria", "doria") for l in chosen_leaders):
            warnings.append("Rule 16.1: Andrea Doria / Genoese / Venetian naval units may NEVER enter the Atlantic Ocean!")
    if dst_sp:
        ctrl = decoded[dst_sp]["controller"]
        if ctrl != canon_p and not diplo.are_allied(canon_p, ctrl):
            warnings.append(f"Rule 16.1: Sailing into port {dst_sp} controlled by non-allied power {ctrl}!")

    move_ids = [s["id"] for s in chosen_ships] + [l["id"] for l in chosen_leaders]
    if dst_sp:
        target_spec = {"map": "Map", "region": decoded[dst_sp]["vassalRegion"]}
    else:
        assert dst_sea is not None
        target_spec = sea_zone_move_payload(dst_sea, map_json)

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


def plan_deploy(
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
    winter: bool = False,
    spring_prep: bool = False,
    actor: Optional[str] = None,
    sl_active: Optional[bool] = True,
) -> dict:
    """
    Piece-ID-free multi-hop friendly move for Rule 10 Spring Deployment (default)
    or Rule 19.3 Winter Return to Home (`winter=True`), with auto counter-splitting
    and full post-hoc rule validation.
    """
    canon_p = normalize_power(power)
    if not canon_p or canon_p not in POWERS:
        raise ValueError(f"Unknown power '{power}'.")
    eff_actor = actor or canon_p

    decoded, sea_pieces = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    eff_sl = is_schmalkaldic_active(diplo=diplo) if sl_active is None else bool(sl_active)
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

    pre_actions: List[dict] = []
    move_ids: List[str] = []
    split_notes: List[str] = []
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
                raise ValueError(f"Cannot land-deploy naval unit kind '{kind}'; use `./his sail`.")
            ids, pre, snotes = _select_counters_or_split(
                own_units, pool_pieces, canon_p, kind, cnt, src_sp["vassalRegion"], eff_actor
            )
            move_ids.extend(ids)
            pre_actions.extend(pre)
            split_notes.extend(snotes)
            moving_counts[kind] = moving_counts.get(kind, 0) + cnt
    elif not chosen_leaders:
        raise ValueError("Specify `--all`, `--units <e.g. 2reg,3cav>`, and/or `--leaders <Name>`.")

    for l in chosen_leaders:
        move_ids.append(l["id"])

    moving_total = sum(moving_counts.values())
    leader_name_list = [l["name"] for l in chosen_leaders]
    cap = formation_command_cap(leader_name_list)

    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    path_spaces: List[str] = [src, dst]
    used_sea: Optional[str] = None
    allies = diplo.allies_of(canon_p)

    if not eff_sl:
        if canon_p == "Protestant":
            violations.append("Rule 21.6: Protestant cannot move military units prior to Schmalkaldic League.")
        elif dst_sp["electorate"]:
            violations.append(f"Rule 21.6: Cannot deploy into Electorate {dst} prior to Schmalkaldic League.")

    if not winter:
        caps = POWERS[canon_p].get("capitals") or []
        if canon_p == "Protestant" or not caps:
            violations.append(f"Rule 10: {canon_p} has no capital and cannot Spring Deploy.")
        elif src not in caps:
            violations.append(f"Rule 10: Spring Deployment must start in a friendly capital ({', '.join(caps)}), not {src}.")
        elif src_sp["controller"] != canon_p:
            violations.append(f"Rule 10: Capital {src} is controlled by {src_sp['controller']}, not {canon_p}.")

        if moving_total > cap:
            violations.append(
                f"Rule 10: Formation size {moving_total} exceeds command cap {cap} "
                f"({'leaders: ' + ', '.join(leader_name_list) if leader_name_list else 'no leader (max 4)'})."
            )

        if not spring_prep:
            st = compute_spring_targets(decoded, sea_pieces, map_json, canon_p, diplo)
            cap_info = next((c for c in (st.get("capitals") or []) if c["capital"] == src), None)
            if cap_info and cap_info.get("eligible"):
                if dst in cap_info["landTargets"]:
                    q: deque = deque([(src, [src])])
                    seen = {src}
                    while q:
                        cur, pth = q.popleft()
                        if cur == dst:
                            path_spaces = pth
                            break
                        for nxt in decoded[cur]["roads"]:
                            if nxt in decoded and nxt not in seen:
                                nsp = decoded[nxt]
                                n_en = any(u["owner"] not in allies for u in nsp["landUnits"])
                                if nsp["controller"] in allies and not nsp["unrest"] and not n_en:
                                    seen.add(nxt)
                                    q.append((nxt, pth + [nxt]))
                    notes.append(f"Rule 10 land path ({len(path_spaces) - 1} hops, {moving_total}/{cap} cap)")
                else:
                    sea_hit = next((x for x in cap_info["seaTargets"] if x["space"] == dst), None)
                    if sea_hit:
                        used_sea = sea_hit["sea"]
                        path_spaces = sea_hit["path"]
                        if moving_total > 5:
                            violations.append(
                                f"Rule 10: Max 5 land units may cross sea zone {used_sea} during Spring Deployment (moving {moving_total}; requires Spring Preparations)."
                            )
                        else:
                            notes.append(f"Rule 10 sea-crossing via [{used_sea}] ({moving_total}/5 sea cap, {moving_total}/{cap} cmd cap)")
                    else:
                        reason_extra = ""
                        if cap_info.get("blockedSeas"):
                            bs = "; ".join(f"{sz} ({','.join(bl)})" for sz, bl in sorted(cap_info["blockedSeas"].items()))
                            reason_extra = f" [blocked seas: {bs}]"
                        violations.append(
                            f"Rule 10: {dst} is NOT a legal Spring Deployment destination from {src}{reason_extra}."
                        )
        else:
            notes.append("Spring Preparations active (ignores passes, blocked seas, and 5-unit sea cap)")
            if dst_sp["controller"] not in allies or dst_sp["unrest"]:
                violations.append(f"Rule 10: Destination {dst} must be friendly-controlled and unrest-free.")
    else:
        if not space_is_fortified(dst_sp):
            violations.append(f"Rule 19.3: Winter return destination {dst} is NOT fortified.")
        if dst_sp["controller"] not in allies and not ((not eff_sl) and canon_p == "Protestant" and dst_sp["electorate"] and dst_sp["religion"] == "Protestant"):
            violations.append(f"Rule 19.3: Winter return destination {dst} is controlled by non-allied {dst_sp['controller']}.")
        dst_existing = sum(u["count"] for u in dst_sp["landUnits"])
        if not dst_sp["capital"] and (dst_existing + moving_total) > 4:
            violations.append(
                f"Rule 19.3 Overstack: {dst} (non-capital fort) will hold {dst_existing + moving_total} > 4 land units."
            )
        if not violations:
            notes.append(f"Rule 19.3 Winter return -> fortified {dst} ({dst_existing + moving_total} total)")

    move_actions = [
        {"op": "move", "pieceId": pid, "map": "Map", "region": dst_sp["vassalRegion"], "actor": eff_actor}
        for pid in move_ids
    ]
    return {
        "mode": "winter" if winter else "spring",
        "power": canon_p,
        "origin": src,
        "dest": dst,
        "path": path_spaces,
        "seaZone": used_sea,
        "movingCounts": moving_counts,
        "movingTotal": moving_total,
        "leaders": leader_name_list,
        "commandCap": cap,
        "splitNotes": split_notes,
        "validation": make_validation(violations, warnings, notes),
        "actions": pre_actions + move_actions,
    }


def _gather_naval_location(
    decoded: Dict[str, dict],
    sea_pieces: Dict[str, List[dict]],
    loc_name: str,
    is_sea: bool,
    owner_set: Optional[Set[str]] = None,
) -> Tuple[List[dict], List[dict]]:
    """Return `(ships, naval_leaders)` at a sea zone or port, optionally filtered to `owner_set`."""
    ships: List[dict] = []
    leaders: List[dict] = []
    if is_sea:
        for p in sea_pieces.get(loc_name) or []:
            disp = piece_display_name(p)
            if is_leader_piece(p):
                lname, lowner = _resolve_leader_owner(p, disp)
                lr = get_leader_rating(lname)
                if lr["type"] == "naval" and (owner_set is None or lowner in owner_set):
                    leaders.append({
                        "id": p["id"],
                        "name": lname,
                        "owner": lowner,
                        "battle": int(lr["battle"]),
                        "piracy": int(lr["piracy"]),
                    })
            elif is_naval_piece(p):
                owner = _naval_piece_owner(p)
                if owner and (owner_set is None or owner in owner_set):
                    kind = "corsair" if "corsair" in disp.lower() else "squadron"
                    ships.append({"id": p["id"], "owner": owner, "kind": kind, "name": disp})
    else:
        sp = decoded[loc_name]
        for n in sp["navalUnits"]:
            owner = n.get("owner")
            if owner_set is None or owner in owner_set:
                lbl = str(n.get("label") or n.get("name") or "")
                kind = "corsair" if "corsair" in lbl.lower() else "squadron"
                ships.append({"id": n["id"], "owner": owner, "kind": kind, "name": lbl})
        for l in sp["leaders"]:
            lr = get_leader_rating(l["name"])
            if lr["type"] == "naval" and (owner_set is None or l.get("owner") in owner_set):
                leaders.append({
                    "id": l["id"],
                    "name": l["name"],
                    "owner": l.get("owner"),
                    "battle": int(lr["battle"]),
                    "piracy": int(lr["piracy"]),
                })
    return ships, leaders


def _legal_naval_retreats(
    decoded: Dict[str, dict],
    sea_pieces: Dict[str, List[dict]],
    map_json: dict,
    diplo: DiplomacyState,
    power: str,
    loc_name: str,
    is_port: bool,
    *,
    has_med_only_unit: bool = False,
) -> List[str]:
    """Compute legal Rule 16.2 Step 9 retreat ports/sea zones for `power` from `loc_name`."""
    sea_zones_meta = map_json.get("seaZones") or {}
    enemies = diplo.enemies_of(power)
    enemy_owners = set(enemies) | {mp for mp in MINOR_POWERS if diplo.major_controller(mp) in enemies}
    retreats: List[str] = []

    if is_port:
        for sz_name in decoded[loc_name]["ports"]:
            en_ships, _ = _gather_naval_location(decoded, sea_pieces, sz_name, True, enemy_owners)
            if en_ships:
                continue
            if sz_name == "Atlantic Ocean" and has_med_only_unit:
                continue
            retreats.append(sz_name)
    else:
        sz = sea_zones_meta.get(loc_name) or {}
        for port_name in sz.get("ports") or []:
            psp = decoded.get(port_name)
            if not psp:
                continue
            ctrl = psp["controller"]
            if ctrl != power and diplo.major_controller(ctrl) != power:
                continue
            en_ships, _ = _gather_naval_location(decoded, sea_pieces, port_name, False, enemy_owners)
            if en_ships:
                continue
            retreats.append(port_name)
        for adj_sea in sz.get("adjacent") or []:
            en_ships, _ = _gather_naval_location(decoded, sea_pieces, adj_sea, True, enemy_owners)
            if en_ships:
                continue
            if adj_sea == "Atlantic Ocean" and has_med_only_unit:
                continue
            retreats.append(adj_sea)
    return sorted(set(retreats))


def plan_intercept_or_avoid(
    live_map: dict,
    pool_pieces: List[dict],
    map_json: dict,
    power: str,
    origin: str,
    dest: str,
    *,
    mode: str,
    unit_spec: Optional[str] = None,
    leader_names: Optional[List[str]] = None,
    move_all: bool = False,
    attacker_origin: Optional[str] = None,
    mod: int = 0,
    actor: Optional[str] = None,
) -> dict:
    """
    Plan & validate Rule 13.2/13.3 Land or Rule 16.1 Naval Interception (`mode='intercept'`)
    and Avoid Battle (`mode='avoid'`). Computes exact highest leader Battle Rating modifier,
    2d6 target (`9 - battleRating - mod`), and atomic move actions (using open-water
    coordinates for sea zone destinations).
    """
    canon_p = normalize_power(power)
    if not canon_p or canon_p not in POWERS:
        raise ValueError(f"Unknown power '{power}'.")
    eff_actor = actor or canon_p

    decoded, sea_pieces = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    sp_idx, sea_idx = build_space_lookup(map_json)
    src_sp, src_sea = resolve_space_name(origin, sp_idx, sea_idx)
    dst_sp, dst_sea = resolve_space_name(dest, sp_idx, sea_idx)
    if not src_sp and not src_sea:
        raise ValueError(f"Unknown origin space or sea zone '{origin}'.")
    if not dst_sp and not dst_sea:
        raise ValueError(f"Unknown destination space or sea zone '{dest}'.")
    src_canon = src_sp or src_sea
    dst_canon = dst_sp or dst_sea
    assert src_canon is not None and dst_canon is not None
    if src_canon == dst_canon:
        raise ValueError("Origin and destination are identical.")

    # Naval branch when either endpoint is a sea zone (or explicit naval unit_spec)
    is_naval = bool(src_sea or dst_sea)
    if not is_naval and unit_spec:
        spec_peek = parse_unit_spec(unit_spec)
        if any(k in ("squadron", "corsair") for k in spec_peek):
            raise ValueError("Naval units cannot intercept/avoid directly port-to-port; one endpoint must be a sea zone.")

    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []

    if is_naval:
        sea_zones_meta = map_json.get("seaZones") or {}
        if src_sp and dst_sea:
            adjacent_ok = dst_sea in decoded[src_sp]["ports"]
        elif src_sea and dst_sp:
            adjacent_ok = src_sea in decoded[dst_sp]["ports"]
        elif src_sea and dst_sea:
            adjacent_ok = dst_sea in ((sea_zones_meta.get(src_sea) or {}).get("adjacent") or [])
        else:
            adjacent_ok = False

        own_set = {canon_p} | {mp for mp in MINOR_POWERS if diplo.major_controller(mp) == canon_p}
        avail_ships, avail_leaders = _gather_naval_location(decoded, sea_pieces, src_canon, bool(src_sea), own_set)

        chosen_leaders: List[dict] = []
        if leader_names:
            for req in leader_names:
                rk = norm_key(req)
                m = next((l for l in avail_leaders if norm_key(l["name"]) == rk or rk in norm_key(l["name"])), None)
                if not m:
                    raise ValueError(f"Naval leader '{req}' owned by {canon_p} not found in {src_canon}.")
                if m["id"] not in {x["id"] for x in chosen_leaders}:
                    chosen_leaders.append(m)
        elif move_all or not unit_spec:
            chosen_leaders = list(avail_leaders)

        chosen_ships: List[dict] = []
        moving_counts: Dict[str, int] = {}
        if unit_spec:
            spec = parse_unit_spec(unit_spec)
            rem = list(avail_ships)
            for kind, cnt in spec.items():
                if kind not in ("squadron", "corsair"):
                    raise ValueError(f"Cannot naval-{mode} with land unit kind '{kind}'.")
                matching = [s for s in rem if s["kind"] == kind]
                if cnt > len(matching):
                    raise ValueError(f"Requested {cnt} {canon_p} {kind}(s) in {src_canon}, only {len(matching)} available.")
                picked = matching[:cnt]
                picked_ids = {s["id"] for s in picked}
                rem = [s for s in rem if s["id"] not in picked_ids]
                chosen_ships.extend(picked)
                moving_counts[kind] = moving_counts.get(kind, 0) + cnt
        else:
            chosen_ships = list(avail_ships)
            for s in chosen_ships:
                moving_counts[s["kind"]] = moving_counts.get(s["kind"], 0) + 1

        move_ids = [s["id"] for s in chosen_ships] + [l["id"] for l in chosen_leaders]
        moving_total = len(chosen_ships)
        leader_name_list = [l["name"] for l in chosen_leaders]
        best_battle = max((int(l["battle"]) for l in chosen_leaders), default=0)
        needed_2d6 = 9 - best_battle - int(mod)

        if not adjacent_ok:
            violations.append(f"Rule 16.1: {src_canon} and {dst_canon} are not adjacent naval locations.")
        if moving_total == 0:
            violations.append(f"Rule 16.1: No {canon_p} naval units selected in {src_canon} to {mode}.")
        if dst_sea == "Atlantic Ocean":
            if any(s["owner"] in ("Genoa", "Venice") for s in chosen_ships) or any(
                norm_key(n) in ("andrea doria", "doria") for n in leader_name_list
            ):
                violations.append("Rule 16.1: Andrea Doria / Genoese / Venetian naval units may NEVER enter the Atlantic Ocean.")

        enemies = diplo.enemies_of(canon_p)
        enemy_owners = set(enemies) | {mp for mp in MINOR_POWERS if diplo.major_controller(mp) in enemies}

        if mode == "intercept":
            if dst_sp:
                warnings.append("Rule 16.1 Step 4: Naval interception normally targets vertically oriented stacks in sea zones, not ports.")
            origin_enemies, _ = _gather_naval_location(decoded, sea_pieces, src_canon, bool(src_sea), enemy_owners)
            if origin_enemies:
                warnings.append(
                    f"Rule 16.1 Step 4: {src_canon} contains enemy naval units ({len(origin_enemies)}) — "
                    "interception may not be attempted if active power's ships are already present."
                )
            if not violations:
                notes.append(
                    f"Rule 16.1 naval interception: need {max(2, needed_2d6)}+ on 2d6 (+{best_battle} naval battle rating; Professional Rowers +/-2)"
                )
        else:
            if src_sp:
                violations.append(f"Rule 16.1 Step 5: Naval units in port {src_sp} may not attempt Avoid Battle (sea zones only).")
            if moving_total < len(avail_ships):
                violations.append(
                    f"Rule 16.1 Step 5: All {len(avail_ships)} {canon_p} naval units in {src_canon} must Avoid Battle together (selected {moving_total})."
                )
            if dst_sp:
                ctrl = decoded[dst_sp]["controller"]
                if ctrl != canon_p and diplo.major_controller(ctrl) != canon_p:
                    violations.append(
                        f"Rule 16.1 Step 5: Naval Avoid Battle port {dst_sp} must be controlled by {canon_p} (currently {ctrl})."
                    )
            elif dst_sea:
                dst_enemies, _ = _gather_naval_location(decoded, sea_pieces, dst_sea, True, enemy_owners)
                if dst_enemies:
                    violations.append(
                        f"Rule 16.1 Step 5: Cannot Avoid Battle into {dst_sea} containing naval units of an at-war enemy."
                    )
            if not violations:
                notes.append(
                    f"Rule 16.1 naval avoid battle: need {max(2, needed_2d6)}+ on 2d6 (+{best_battle} naval battle rating; Professional Rowers +/-2)"
                )

        target_spec = {"map": "Map", "region": decoded[dst_sp]["vassalRegion"]} if dst_sp else sea_zone_move_payload(dst_sea or "", map_json)
        move_actions = [{"op": "move", "pieceId": pid, "actor": eff_actor, **target_spec} for pid in move_ids]
        return {
            "mode": mode,
            "modeKind": "naval",
            "power": canon_p,
            "origin": src_canon,
            "dest": dst_canon,
            "movingCounts": moving_counts,
            "movingTotal": moving_total,
            "leaders": leader_name_list,
            "battleRating": best_battle,
            "mod": int(mod),
            "needed2d6": needed_2d6,
            "commandCap": None,
            "validation": make_validation(violations, warnings, notes),
            "actions": move_actions,
        }

    # Land branch (Rule 13.2 / 13.3)
    assert src_sp is not None and dst_sp is not None
    src_obj = decoded[src_sp]
    dst_obj = decoded[dst_sp]
    is_road = dst_sp in src_obj["roads"]
    is_pass = dst_sp in src_obj["passes"]

    own_units = [u for u in src_obj["landUnits"] if u["owner"] == canon_p]
    own_leaders = [l for l in src_obj["leaders"] if l.get("owner") == canon_p and get_leader_rating(l["name"])["type"] == "army"]

    chosen_leaders = []
    if leader_names:
        for req in leader_names:
            rk = norm_key(req)
            m = next((l for l in own_leaders if norm_key(l["name"]) == rk or rk in norm_key(l["name"])), None)
            if not m:
                raise ValueError(f"Army leader '{req}' owned by {canon_p} not found in {src_sp}.")
            if m["id"] not in {x["id"] for x in chosen_leaders}:
                chosen_leaders.append(m)
    elif move_all or not unit_spec:
        chosen_leaders = list(own_leaders)

    pre_actions: List[dict] = []
    move_ids = []
    moving_counts = {}
    if unit_spec:
        spec = parse_unit_spec(unit_spec)
        for kind, cnt in spec.items():
            if kind not in LAND_UNIT_KINDS:
                raise ValueError(f"Cannot {mode} with naval unit kind '{kind}'.")
            ids, pre, _ = _select_counters_or_split(own_units, pool_pieces, canon_p, kind, cnt, src_obj["vassalRegion"], eff_actor)
            move_ids.extend(ids)
            pre_actions.extend(pre)
            moving_counts[kind] = moving_counts.get(kind, 0) + cnt
    else:
        for u in own_units:
            move_ids.append(u["id"])
            k = normalize_unit_kind(u["kind"]) or "regular"
            moving_counts[k] = moving_counts.get(k, 0) + u["count"]

    for l in chosen_leaders:
        move_ids.append(l["id"])

    moving_total = sum(moving_counts.values())
    leader_name_list = [l["name"] for l in chosen_leaders]
    best_battle = max((int(get_leader_rating(n)["battle"]) for n in leader_name_list), default=0)
    cap = formation_command_cap(leader_name_list)
    needed_2d6 = 9 - best_battle - int(mod)

    allies = diplo.allies_of(canon_p)

    if mode == "intercept":
        if is_pass and not is_road:
            violations.append(f"Rule 13.2: Cannot intercept from {src_sp} to {dst_sp} across a mountain Pass (roads only).")
        elif not is_road:
            violations.append(f"Rule 13.2: {src_sp} and {dst_sp} are not connected by a road.")
        if moving_total == 0:
            violations.append(f"Rule 13.2: No {canon_p} land units selected in {src_sp} to intercept with.")
        if moving_total > cap:
            violations.append(f"Rule 13.2: Intercepting stack ({moving_total}) exceeds command cap {cap}.")
        if not violations:
            notes.append(f"Rule 13.2 road interception: need {max(2, needed_2d6)}+ on 2d6 (+{best_battle} battle rating)")
    else:
        if not is_road and not is_pass:
            violations.append(f"Rule 13.3: {src_sp} and {dst_sp} are not adjacent.")
        if attacker_origin:
            att_orig, _ = resolve_space_name(attacker_origin, sp_idx)
            if att_orig and att_orig == dst_sp:
                violations.append(f"Rule 13.3: Cannot Avoid Battle into {dst_sp} (the space the attacker moved from!).")
        if dst_obj["controller"] not in allies:
            violations.append(f"Rule 13.3: Avoid Battle destination {dst_sp} must be friendly-controlled (currently {dst_obj['controller']}).")
        dst_en = sum(u["count"] for u in dst_obj["landUnits"] if u["owner"] not in allies)
        if dst_en > 0:
            violations.append(f"Rule 13.3: Cannot Avoid Battle into {dst_sp} while {dst_en} enemy unit(s) occupy it.")
        if moving_total > cap:
            violations.append(f"Rule 13.3: Avoiding stack ({moving_total}) exceeds command cap {cap}.")
        if not violations:
            notes.append(f"Rule 13.3 avoid battle: need {max(2, needed_2d6)}+ on 2d6 (+{best_battle} battle rating)")

    move_actions = [
        {"op": "move", "pieceId": pid, "map": "Map", "region": dst_obj["vassalRegion"], "actor": eff_actor}
        for pid in move_ids
    ]
    return {
        "mode": mode,
        "modeKind": "land",
        "power": canon_p,
        "origin": src_sp,
        "dest": dst_sp,
        "movingCounts": moving_counts,
        "movingTotal": moving_total,
        "leaders": leader_name_list,
        "battleRating": best_battle,
        "mod": int(mod),
        "needed2d6": needed_2d6,
        "commandCap": cap,
        "validation": make_validation(violations, warnings, notes),
        "actions": pre_actions + move_actions,
    }


def plan_retreat(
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
    attacker_origin: Optional[str] = None,
    sl_active: Optional[bool] = False,
    actor: Optional[str] = None,
) -> dict:
    """
    Plan & validate post-battle Land Retreat (Rule 14.1) or Naval Retreat (Rule 16.2 Step 9).
    Supports counter splitting for land units, open-water sea-zone payloads for naval retreats,
    and full legality checks (unrest, enemy occupation, attacker_origin, pre-SL Electorate, leader capture).
    """
    canon_p = normalize_power(power)
    if not canon_p or canon_p not in POWERS:
        raise ValueError(f"Unknown power '{power}'.")
    eff_actor = actor or canon_p

    decoded, sea_pieces = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    eff_sl = is_schmalkaldic_active(diplo=diplo) if sl_active is None else bool(sl_active)
    sp_idx, sea_idx = build_space_lookup(map_json)
    src_sp, src_sea = resolve_space_name(origin, sp_idx, sea_idx)
    dst_sp, dst_sea = resolve_space_name(dest, sp_idx, sea_idx)
    if not src_sp and not src_sea:
        raise ValueError(f"Unknown retreat origin '{origin}'.")
    if not dst_sp and not dst_sea:
        raise ValueError(f"Unknown retreat destination '{dest}'.")
    src_canon = src_sp or src_sea
    dst_canon = dst_sp or dst_sea
    assert src_canon is not None and dst_canon is not None
    if src_canon == dst_canon:
        raise ValueError("Retreat origin and destination are identical.")

    is_naval = bool(src_sea or dst_sea)
    if not is_naval and unit_spec:
        spec_peek = parse_unit_spec(unit_spec)
        if any(k in ("squadron", "corsair") for k in spec_peek):
            raise ValueError("Naval units in port retreat to an adjacent sea zone, not a land space.")

    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    pre_actions: List[dict] = []
    split_notes: List[str] = []
    move_ids: List[str] = []
    moving_counts: Dict[str, int] = {}
    chosen_leaders: List[dict] = []

    if is_naval:
        own_set = {canon_p} | {mp for mp in MINOR_POWERS if diplo.major_controller(mp) == canon_p}
        avail_ships, avail_leaders = _gather_naval_location(decoded, sea_pieces, src_canon, bool(src_sea), own_set)

        if leader_names:
            for req in leader_names:
                rk = norm_key(req)
                m = next((l for l in avail_leaders if norm_key(l["name"]) == rk or rk in norm_key(l["name"])), None)
                if not m:
                    raise ValueError(f"Naval leader '{req}' owned by {canon_p} not found in {src_canon}.")
                if m["id"] not in {x["id"] for x in chosen_leaders}:
                    chosen_leaders.append(m)
        elif move_all or not unit_spec:
            chosen_leaders = list(avail_leaders)

        chosen_ships: List[dict] = []
        if unit_spec:
            spec = parse_unit_spec(unit_spec)
            rem = list(avail_ships)
            for kind, cnt in spec.items():
                if kind not in ("squadron", "corsair"):
                    raise ValueError(f"Cannot naval-retreat land unit kind '{kind}'.")
                matching = [s for s in rem if s["kind"] == kind]
                if cnt > len(matching):
                    raise ValueError(f"Requested {cnt} {canon_p} {kind}(s) in {src_canon}, only {len(matching)} available.")
                picked = matching[:cnt]
                picked_ids = {s["id"] for s in picked}
                rem = [s for s in rem if s["id"] not in picked_ids]
                chosen_ships.extend(picked)
                moving_counts[kind] = moving_counts.get(kind, 0) + cnt
        else:
            chosen_ships = list(avail_ships)
            for s in chosen_ships:
                moving_counts[s["kind"]] = moving_counts.get(s["kind"], 0) + 1

        move_ids = [s["id"] for s in chosen_ships] + [l["id"] for l in chosen_leaders]
        moving_total = len(chosen_ships)
        leader_name_list = [l["name"] for l in chosen_leaders]

        if moving_total == 0 and not leader_name_list:
            raise ValueError(f"No {canon_p} naval units or naval leaders found in {src_canon}.")

        has_med_only = any(s["owner"] in ("Genoa", "Venice") for s in chosen_ships) or any(
            norm_key(n) in ("andrea doria", "doria") for n in leader_name_list
        )
        legal_dests = _legal_naval_retreats(
            decoded, sea_pieces, map_json, diplo, canon_p, src_canon, bool(src_sp), has_med_only_unit=has_med_only
        )
        sea_zones_meta = map_json.get("seaZones") or {}
        enemies = diplo.enemies_of(canon_p)
        enemy_owners = set(enemies) | {mp for mp in MINOR_POWERS if diplo.major_controller(mp) in enemies}

        if src_sp and dst_sea:
            if dst_sea not in decoded[src_sp]["ports"]:
                violations.append(f"Rule 16.2: Port {src_sp} does not border sea zone {dst_sea}.")
        elif src_sea and dst_sp:
            if src_sea not in decoded[dst_sp]["ports"]:
                violations.append(f"Rule 16.2: Sea zone {src_sea} does not border port {dst_sp}.")
            ctrl = decoded[dst_sp]["controller"]
            if ctrl != canon_p and diplo.major_controller(ctrl) != canon_p:
                violations.append(f"Rule 16.2: Naval retreat port {dst_sp} must be controlled by {canon_p} (currently {ctrl}).")
        elif src_sea and dst_sea:
            if dst_sea not in ((sea_zones_meta.get(src_sea) or {}).get("adjacent") or []):
                violations.append(f"Rule 16.2: Sea zone {dst_sea} is not adjacent to {src_sea}.")
        else:
            violations.append("Rule 16.2: Naval retreat must move port<->sea zone or sea zone<->adjacent sea zone.")

        dst_enemies, _ = _gather_naval_location(decoded, sea_pieces, dst_canon, bool(dst_sea), enemy_owners)
        if dst_enemies:
            violations.append(f"Rule 16.2: Naval retreat destination {dst_canon} is not free of enemy naval units.")
        if dst_sea == "Atlantic Ocean" and has_med_only:
            violations.append("Rule 16.1: Andrea Doria / Genoese / Venetian naval units may NEVER enter the Atlantic Ocean.")

        if not legal_dests:
            warnings.append(
                f"Rule 16.2: No legal naval retreat destination from {src_canon} — remaining naval units are eliminated and naval leaders go to Next Turn Track!"
            )
        if not violations:
            notes.append(f"Rule 16.2 naval retreat: {src_canon} -> {dst_canon} ({moving_total} ship(s))")

        target_spec = {"map": "Map", "region": decoded[dst_sp]["vassalRegion"]} if dst_sp else sea_zone_move_payload(dst_sea or "", map_json)
        move_actions = [{"op": "move", "pieceId": pid, "actor": eff_actor, **target_spec} for pid in move_ids]
        return {
            "mode": "naval",
            "power": canon_p,
            "origin": src_canon,
            "dest": dst_canon,
            "movingTotal": moving_total,
            "movingCounts": moving_counts,
            "leaders": leader_name_list,
            "splitNotes": split_notes,
            "actions": move_actions,
            "validation": make_validation(violations, warnings, notes),
        }

    # Land Retreat (Rule 14.1)
    assert src_sp is not None and dst_sp is not None
    src_obj = decoded[src_sp]
    dst_obj = decoded[dst_sp]
    allies = diplo.allies_of(canon_p)

    own_units = [u for u in src_obj["landUnits"] if u["owner"] == canon_p]
    own_leaders = [l for l in src_obj["leaders"] if l.get("owner") == canon_p and get_leader_rating(l["name"])["type"] == "army"]

    if leader_names:
        for req in leader_names:
            rk = norm_key(req)
            m = next((l for l in own_leaders if norm_key(l["name"]) == rk or rk in norm_key(l["name"])), None)
            if not m:
                raise ValueError(f"Army leader '{req}' owned by {canon_p} not found in {src_sp}.")
            if m["id"] not in {x["id"] for x in chosen_leaders}:
                chosen_leaders.append(m)
    elif move_all or not unit_spec:
        chosen_leaders = list(own_leaders)

    if unit_spec:
        spec = parse_unit_spec(unit_spec)
        for kind, cnt in spec.items():
            if kind not in LAND_UNIT_KINDS:
                raise ValueError(f"Cannot land-retreat naval unit kind '{kind}'.")
            ids, pre, snotes = _select_counters_or_split(own_units, pool_pieces, canon_p, kind, cnt, src_obj["vassalRegion"], eff_actor)
            move_ids.extend(ids)
            pre_actions.extend(pre)
            split_notes.extend(snotes)
            moving_counts[kind] = moving_counts.get(kind, 0) + cnt
    else:
        for u in own_units:
            move_ids.append(u["id"])
            k = normalize_unit_kind(u["kind"]) or "regular"
            moving_counts[k] = moving_counts.get(k, 0) + u["count"]

    for l in chosen_leaders:
        move_ids.append(l["id"])

    moving_total = sum(moving_counts.values())
    leader_name_list = [l["name"] for l in chosen_leaders]
    if moving_total == 0 and not leader_name_list:
        raise ValueError(f"No {canon_p} land units or army leaders found in {src_sp}.")

    att_orig = resolve_space_name(attacker_origin, sp_idx)[0] if attacker_origin else None

    if dst_sp not in src_obj["roads"] and dst_sp not in src_obj["passes"]:
        violations.append(f"Rule 14.1: Retreat destination {dst_sp} is not adjacent to {src_sp}.")
    if att_orig and dst_sp == att_orig:
        violations.append(f"Rule 14.1: Defeated defender cannot retreat into attacker's origin space {dst_sp}.")
    if dst_obj["unrest"]:
        violations.append(f"Rule 14.1: Units may not retreat into {dst_sp} while it is in UNREST.")
    dst_enemies = sum(u["count"] for u in dst_obj["landUnits"] if u["owner"] not in allies)
    if dst_enemies > 0:
        violations.append(f"Rule 14.1: Units may not retreat into {dst_sp} containing {dst_enemies} enemy unit(s).")
    if dst_obj["controller"] not in allies:
        violations.append(
            f"Rule 14.1: Units may not retreat into {dst_sp} controlled by non-allied {dst_obj['controller']}."
        )
    if not eff_sl and dst_obj["electorate"] and canon_p != "Protestant":
        violations.append(f"Rule 21.6: Cannot retreat into Electorate {dst_sp} prior to Schmalkaldic League.")

    legal_land_retreats: List[str] = []
    for nxt in src_obj["roads"] + src_obj["passes"]:
        if nxt == att_orig or nxt not in decoded:
            continue
        nsp = decoded[nxt]
        if nsp["unrest"] or nsp["controller"] not in allies:
            continue
        if not eff_sl and nsp["electorate"] and canon_p != "Protestant":
            continue
        if any(u["owner"] not in allies for u in nsp["landUnits"]):
            continue
        legal_land_retreats.append(nxt)

    if not legal_land_retreats:
        warnings.append(
            f"Rule 14.1 LEADER CAPTURE / ELIMINATION: No legal land retreat space from {src_sp} — "
            "all remaining units are eliminated and army leaders present are captured!"
        )
    if not violations:
        notes.append(f"Rule 14.1 land retreat: {src_sp} -> {dst_sp} ({moving_total} unit(s))")

    move_actions = [
        {"op": "move", "pieceId": pid, "map": "Map", "region": dst_obj["vassalRegion"], "actor": eff_actor}
        for pid in move_ids
    ]
    return {
        "mode": "land",
        "power": canon_p,
        "origin": src_sp,
        "dest": dst_sp,
        "movingTotal": moving_total,
        "movingCounts": moving_counts,
        "leaders": leader_name_list,
        "splitNotes": split_notes,
        "actions": pre_actions + move_actions,
        "validation": make_validation(violations, warnings, notes),
    }
