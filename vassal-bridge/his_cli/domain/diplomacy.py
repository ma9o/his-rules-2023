#!/usr/bin/env python3
"""
Diplomatic state, active rulers, leader ratings, DOW costs, and minor power registries.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Set, Tuple

from his_cli.infra import MAJOR_POWERS, norm_key, normalize_power

from .data import MINOR_POWERS, _LEADER_OWNERS_NORM, load_tables_json


# VASSAL permanent invisible SendToLocation anchor pieces on MajorPowerDiplomacy
# (the actual Schmalkaldic League wars spawn separate "At War" markers onto these coordinates).
DIPLO_ANCHOR_NAMES: Set[str] = {"hapsprotwar", "papacyprotwar"}


def extract_rulers(power_cards_map: Optional[dict]) -> Dict[str, str]:
    rulers: Dict[str, str] = {}
    if not power_cards_map:
        return rulers
    for p in power_cards_map.get("pieces") or []:
        bn = str(p.get("basicName") or "")
        nm = str(p.get("name") or "")
        props = p.get("properties") or {}
        if bn == "EngRuler":
            rulers["England"] = nm or str(props.get("EngRuler") or "Henry VIII")
        elif bn == "FrRuler":
            rulers["France"] = nm or str(props.get("FrRuler") or "Francis I")
        elif bn == "ProtRuler":
            rulers["Protestant"] = nm or str(props.get("ProtRuler") or "Luther")
        elif bn == "Pope":
            rulers["Papacy"] = str(props.get("CurrentPope") or nm or "Leo X")
    return rulers


def extract_diplomacy(live_map: dict) -> Tuple[List[str], List[str]]:
    wars: List[str] = []
    allies: List[str] = []
    for p in live_map.get("pieces") or []:
        zone = str(p.get("zone") or "")
        if zone not in ("MajorPowerDiplomacy", "Diplomatic Status"):
            continue
        loc = str(p.get("location") or "")
        bn = str(p.get("basicName") or "")
        nm = str(p.get("name") or "")
        if norm_key(bn) in DIPLO_ANCHOR_NAMES or norm_key(nm) in DIPLO_ANCHOR_NAMES:
            continue
        bn_low = bn.lower()
        nm_low = nm.lower()
        if "at war" in bn_low or "at war" in nm_low:
            wars.append(loc)
        elif "allied" in bn_low or "allied" in nm_low:
            allies.append(loc)
    return sorted(set(wars)), sorted(set(allies))


def _parse_diplo_pair(loc: str) -> List[str]:
    tokens = [normalize_power(tok) for tok in re.split(r"\band\b|\bthe\b", loc.lower()) if tok.strip()]
    return [t for t in tokens if t]


class DiplomacyState:
    """Cached diplomatic state extracted once per live map snapshot."""

    def __init__(self, wars: List[str], allies: List[str]) -> None:
        self.wars: List[str] = list(wars)
        self.allies: List[str] = list(allies)
        self._war_pairs: List[List[str]] = [_parse_diplo_pair(w) for w in self.wars]
        self._ally_pairs: List[List[str]] = [_parse_diplo_pair(a) for a in self.allies]
        self._allies_cache: Dict[str, Set[str]] = {}
        self._enemies_cache: Dict[str, Set[str]] = {}
        self._controller_cache: Dict[str, str] = {}
        self.scotland_allied_england: bool = "Scotland" in self.allies_of("England")

    @classmethod
    def from_map(cls, live_map: dict) -> "DiplomacyState":
        wars, allies = extract_diplomacy(live_map)
        return cls(wars, allies)

    def allies_of(self, power: str) -> Set[str]:
        p = normalize_power(power) or power
        cached = self._allies_cache.get(p)
        if cached is not None:
            return cached
        friendly: Set[str] = {p}
        for found in self._ally_pairs:
            if p in found:
                friendly.update(found)
        self._allies_cache[p] = friendly
        return friendly

    def are_allied(self, p1: Optional[str], p2: Optional[str]) -> bool:
        if not p1 or not p2:
            return False
        c1 = normalize_power(p1) or p1
        c2 = normalize_power(p2) or p2
        return c2 in self.allies_of(c1)

    def are_at_war(self, p1: Optional[str], p2: Optional[str]) -> bool:
        if not p1 or not p2:
            return False
        c1 = normalize_power(p1) or p1
        c2 = normalize_power(p2) or p2
        return c2 in self.enemies_of(c1)

    def enemies_of(self, power: str) -> Set[str]:
        p = normalize_power(power) or power
        cached = self._enemies_cache.get(p)
        if cached is not None:
            return cached
        enemies: Set[str] = set()
        for found in self._war_pairs:
            if p in found:
                for other in found:
                    if other != p:
                        enemies.add(other)
        for found in self._ally_pairs:
            if any(e in found for e in list(enemies)):
                for other in found:
                    if other in MINOR_POWERS:
                        enemies.add(other)
        self._enemies_cache[p] = enemies
        return enemies

    def major_controller(self, owner: str) -> str:
        p = normalize_power(owner) or owner
        cached = self._controller_cache.get(p)
        if cached is not None:
            return cached
        if p in MAJOR_POWERS:
            self._controller_cache[p] = p
            return p
        allies = self.allies_of(p)
        for maj in MAJOR_POWERS:
            if maj in allies:
                self._controller_cache[p] = maj
                return maj
        self._controller_cache[p] = p
        return p


LEADER_RATINGS: Dict[str, dict] = {
    "Suleiman": {"battle": 2, "command": 12, "piracy": 0, "type": "army", "owner": "Ottoman"},
    "Ibrahim": {"battle": 1, "command": 6, "piracy": 0, "type": "army", "owner": "Ottoman"},
    "Barbarossa": {"battle": 2, "command": 0, "piracy": 1, "type": "naval", "owner": "Ottoman"},
    "Dragut": {"battle": 1, "command": 0, "piracy": 2, "type": "naval", "owner": "Ottoman"},
    "Charles V": {"battle": 2, "command": 10, "piracy": 0, "type": "army", "owner": "Hapsburgs"},
    "Ferdinand": {"battle": 1, "command": 6, "piracy": 0, "type": "army", "owner": "Hapsburgs"},
    "Duke of Alva": {"battle": 1, "command": 6, "piracy": 0, "type": "army", "owner": "Hapsburgs"},
    "Andrea Doria": {"battle": 2, "command": 0, "piracy": 0, "type": "naval", "owner": "Hapsburgs"},
    "Doria": {"battle": 2, "command": 0, "piracy": 0, "type": "naval", "owner": "Hapsburgs"},
    "Henry VIII": {"battle": 1, "command": 8, "piracy": 0, "type": "army", "owner": "England"},
    "Brandon": {"battle": 1, "command": 6, "piracy": 0, "type": "army", "owner": "England"},
    "Dudley": {"battle": 0, "command": 6, "piracy": 0, "type": "army", "owner": "England"},
    "Francis I": {"battle": 1, "command": 8, "piracy": 0, "type": "army", "owner": "France"},
    "Henry II": {"battle": 0, "command": 8, "piracy": 0, "type": "army", "owner": "France"},
    "Montmorency": {"battle": 1, "command": 6, "piracy": 0, "type": "army", "owner": "France"},
    "Philip of Hesse": {"battle": 0, "command": 6, "piracy": 0, "type": "army", "owner": "Protestant"},
    "John Frederick": {"battle": 0, "command": 6, "piracy": 0, "type": "army", "owner": "Protestant"},
    "Maurice of Saxony": {"battle": 1, "command": 6, "piracy": 0, "type": "army", "owner": "Protestant"},
    "Renegade": {"battle": 1, "command": 6, "piracy": 0, "type": "army", "owner": None},
}
_LEADER_RATINGS_NORM: Dict[str, dict] = {norm_key(k): {"name": k, **v} for k, v in LEADER_RATINGS.items()}


def get_leader_rating(name: str) -> dict:
    info = _LEADER_RATINGS_NORM.get(norm_key(name))
    if info:
        return dict(info)
    return {"name": name, "battle": 0, "command": 6, "piracy": 0, "type": "army", "owner": None}


def format_leader_badge(name: str) -> str:
    """Format compact inline leader badge: e.g. 'Suleiman[B2/C12]' or 'Barbarossa[B2/P1]'."""
    r = get_leader_rating(name)
    if r["type"] == "naval":
        if int(r["piracy"]) > 0:
            return f"{name}[B{r['battle']}/P{r['piracy']}]"
        return f"{name}[B{r['battle']}/N]"
    return f"{name}[B{r['battle']}/C{r['command']}]"


def formation_command_cap(leader_names: List[str]) -> int:
    """Rule 13.1: 4 without an army leader; top 1 or sum of top 2 army leaders' command ratings."""
    cmds = sorted(
        (int(get_leader_rating(n)["command"]) for n in leader_names if get_leader_rating(n)["type"] == "army"),
        reverse=True,
    )
    if not cmds:
        return 4
    return sum(cmds[:2])


# Exact VASSAL region names on Map (`MajorPowerDiplomacy` and `Diplomatic Status`)
DIPLOMACY_REGIONS: Dict[frozenset, Tuple[str, str]] = {
    frozenset(("Ottoman", "Hapsburgs")): ("Ottomans and Hapsburgs", "MajorPowerDiplomacy"),
    frozenset(("Ottoman", "England")): ("Ottomans and England", "MajorPowerDiplomacy"),
    frozenset(("Ottoman", "France")): ("Ottomans and France", "MajorPowerDiplomacy"),
    frozenset(("Ottoman", "Papacy")): ("Ottomans and the Papacy", "MajorPowerDiplomacy"),
    frozenset(("Ottoman", "Protestant")): ("Ottomans and the Protestants", "MajorPowerDiplomacy"),
    frozenset(("Hapsburgs", "England")): ("Hapsburgs and England", "MajorPowerDiplomacy"),
    frozenset(("Hapsburgs", "France")): ("Hapsburgs and France", "MajorPowerDiplomacy"),
    frozenset(("Hapsburgs", "Papacy")): ("Hapsburgs and the Papacy", "MajorPowerDiplomacy"),
    frozenset(("Hapsburgs", "Protestant")): ("Hapsburgs and the Protestants", "MajorPowerDiplomacy"),
    frozenset(("England", "France")): ("England and France", "MajorPowerDiplomacy"),
    frozenset(("England", "Papacy")): ("England and the Papacy", "MajorPowerDiplomacy"),
    frozenset(("England", "Protestant")): ("England and the Protestants", "MajorPowerDiplomacy"),
    frozenset(("France", "Papacy")): ("France and the Papacy", "MajorPowerDiplomacy"),
    frozenset(("France", "Protestant")): ("France and the Protestants", "MajorPowerDiplomacy"),
    frozenset(("Papacy", "Protestant")): ("Papacy and the Protestants", "MajorPowerDiplomacy"),
    frozenset(("Ottoman", "Hungary")): ("Ottomans and Hungary", "Diplomatic Status"),
    frozenset(("Ottoman", "Genoa")): ("Ottomans and Genoa", "Diplomatic Status"),
    frozenset(("Ottoman", "Venice")): ("Ottomans and Venice", "Diplomatic Status"),
    frozenset(("Hapsburgs", "Hungary")): ("Hapsburgs and Hungary", "Diplomatic Status"),
    frozenset(("Hapsburgs", "Genoa")): ("Hapsburgs and Genoa", "Diplomatic Status"),
    frozenset(("Hapsburgs", "Scotland")): ("Hapsburgs and Scotland", "Diplomatic Status"),
    frozenset(("Hapsburgs", "Venice")): ("Hapsburgs and Venice", "Diplomatic Status"),
    frozenset(("England", "Scotland")): ("England and Scotland", "Diplomatic Status"),
    frozenset(("England", "Genoa")): ("England and Genoa", "Diplomatic Status"),
    frozenset(("France", "Scotland")): ("France and Scotland", "Diplomatic Status"),
    frozenset(("France", "Genoa")): ("France and Genoa", "Diplomatic Status"),
    frozenset(("France", "Venice")): ("France and Venice", "Diplomatic Status"),
    frozenset(("Papacy", "Genoa")): ("Papacy and Genoa", "Diplomatic Status"),
    frozenset(("Papacy", "Venice")): ("Papacy and Venice", "Diplomatic Status"),
    frozenset(("Protestant", "Genoa")): ("Protestants and Genoa", "Diplomatic Status"),
    frozenset(("Protestant", "Venice")): ("Protestants and Venice", "Diplomatic Status"),
}


def diplomacy_region_name(power_a: str, power_b: str) -> Tuple[Optional[str], Optional[str]]:
    """Return (vassal_region_name, zone_name) for a diplomatic pair, or (None, None)."""
    a = normalize_power(power_a)
    b = normalize_power(power_b)
    if not a or not b or a == b:
        return None, None
    entry = DIPLOMACY_REGIONS.get(frozenset((a, b)))
    return entry if entry else (None, None)


def lookup_dow_cost(att_power: str, def_power: str, tables: Optional[dict] = None) -> dict:
    """Lookup Rule 9.6 DOW cost and intervention / Phony War warnings from rules/tables.json."""
    a = normalize_power(att_power)
    b = normalize_power(def_power)
    tbl = tables if tables is not None else load_tables_json()
    dow_costs = tbl.get("dowCosts") or {}
    raw_cost = (dow_costs.get(a or "") or {}).get(b or "") if a and b else None
    warnings: List[str] = []
    if b == "Scotland" and a == "England":
        warnings.append("France may intervene (2 CP/card, or free via Six Wives Event) to activate Scotland.")
        warnings.append("Phony War risk: -1 VP if no land combat/assault with Scotland before peace.")
    elif b == "Venice" and a in ("Ottoman", "Hapsburgs", "France"):
        warnings.append("Papacy may intervene to activate Venice as a Papal ally.")
        warnings.append("Phony War risk: -1 VP if no land combat/assault with Venice before peace.")
    elif b == "Genoa":
        warnings.append("Check Andrea Doria / French-Hapsburg alliance intervention rules (Rule 22.1).")
    return {
        "attacker": a or att_power,
        "defender": b or def_power,
        "cost": raw_cost or "unknown",
        "warnings": warnings,
    }


def minor_power_spaces(minor: str, map_json: dict) -> Tuple[List[str], List[str]]:
    """Return (key_spaces, non_key_spaces) for a minor power (`Venice`, `Scotland`, `Hungary`, `Genoa`)."""
    canon = normalize_power(minor)
    if not canon or canon not in MINOR_POWERS:
        raise ValueError(f"Unknown minor power '{minor}'. Expected one of: {', '.join(sorted(MINOR_POWERS))}.")
    keys: List[str] = []
    non_keys: List[str] = []
    for name, sp in (map_json.get("spaces") or {}).items():
        if sp.get("home") == canon:
            if sp.get("key"):
                keys.append(name)
            else:
                non_keys.append(name)
    return sorted(keys), sorted(non_keys)


def port_enemy_naval_units(sp: dict, power: str, diplo: DiplomacyState) -> List[dict]:
    """
    Return at-war enemy naval units currently occupying port `sp` for Rule 16.1 port-attack checks.
    Counts squadrons/corsairs owned by (or loaned to) an at-war power, as well as naval units
    belonging to allies of an at-war space controller.
    """
    p = normalize_power(power) or power
    ctrl = str((sp or {}).get("controller") or "")
    enemies = diplo.enemies_of(p)
    ctrl_at_war = ctrl in enemies or (diplo.major_controller(ctrl) in enemies)
    return [
        nu
        for nu in ((sp or {}).get("navalUnits") or [])
        if (nu.get("owner") in enemies)
        or (diplo.major_controller(nu.get("owner") or "") in enemies)
        or (ctrl_at_war and bool(nu.get("owner")) and diplo.are_allied(ctrl, nu["owner"]))
    ]
