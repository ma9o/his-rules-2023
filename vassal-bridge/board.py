#!/usr/bin/env python3
"""
Here I Stand board/rules domain module powering `./his` (`his.py` and `orchestrator.py`).

Pure domain logic over rules/map.json, rules/cards.json, rules/tables.json, and live
VASSAL map state: power & leader registries, DiplomacyState, piece/space classifiers,
space decoding, Rule 13.2/13.3 move reactions, piracy dice, and Rule 18.3/18.4 reformations.
"""

from __future__ import annotations

from collections import Counter, deque
import json
import math
import os
import re
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bridge_common import MAJOR_POWERS, norm_key, normalize_power, repo_root


POWERS: Dict[str, dict] = {
    "Ottoman": {
        "name": "Ottoman",
        "adjective": "Ottoman",
        "controlCommand": "Ottoman",
        "capitals": ["Istanbul"],
        "variants": ("ottoman", "ottomans", "turk", "turks"),
        "isMajor": True,
        "statusCode": 1,
        "vpProp": "OttomanVP",
    },
    "Hapsburgs": {
        "name": "Hapsburgs",
        "adjective": "Hapsburg",
        "controlCommand": "Hapsburg",
        "capitals": ["Vienna", "Valladolid"],
        "variants": ("hapsburg", "hapsburgs", "habsburg", "habsburgs"),
        "isMajor": True,
        "statusCode": 2,
        "vpProp": "HapsburgVP",
    },
    "England": {
        "name": "England",
        "adjective": "English",
        "controlCommand": "English",
        "capitals": ["London"],
        "variants": ("england", "english"),
        "isMajor": True,
        "statusCode": 3,
        "vpProp": "EnglandVP",
    },
    "France": {
        "name": "France",
        "adjective": "French",
        "controlCommand": "French",
        "capitals": ["Paris"],
        "variants": ("france", "french"),
        "isMajor": True,
        "statusCode": 4,
        "vpProp": "FranceVP",
    },
    "Papacy": {
        "name": "Papacy",
        "adjective": "Papal",
        "controlCommand": "Papal",
        "capitals": ["Rome"],
        "variants": ("papacy", "papal", "pope"),
        "isMajor": True,
        "statusCode": 5,
        "vpProp": "PapacyVP",
    },
    "Protestant": {
        "name": "Protestant",
        "adjective": "Protestant",
        "controlCommand": "Protestant",
        "capitals": [],
        "variants": ("protestant", "protestants"),
        "isMajor": True,
        "statusCode": 6,
        "vpProp": "ProtestantVP",
    },
    "Independent": {
        "name": "Independent",
        "adjective": "Independent",
        "controlCommand": "Independent",
        "capitals": [],
        "variants": ("independent",),
        "isMajor": False,
        "statusCode": 7,
        "vpProp": None,
    },
    "Scotland": {
        "name": "Scotland",
        "adjective": "Scottish",
        "controlCommand": None,
        "capitals": [],
        "variants": ("scotland", "scottish"),
        "isMajor": False,
        "statusCode": None,
        "vpProp": None,
    },
    "Venice": {
        "name": "Venice",
        "adjective": "Venetian",
        "controlCommand": None,
        "capitals": [],
        "variants": ("venice", "venetian"),
        "isMajor": False,
        "statusCode": None,
        "vpProp": None,
    },
    "Genoa": {
        "name": "Genoa",
        "adjective": "Genoese",
        "controlCommand": None,
        "capitals": [],
        "variants": ("genoa", "genoese"),
        "isMajor": False,
        "statusCode": None,
        "vpProp": None,
    },
    "Hungary": {
        "name": "Hungary",
        "adjective": "Hungarian",
        "controlCommand": None,
        "capitals": [],
        "variants": ("hungary", "hungarian"),
        "isMajor": False,
        "statusCode": None,
        "vpProp": None,
    },
}

STATUS_CONTROLLERS: Dict[int, str] = {
    meta["statusCode"]: name
    for name, meta in POWERS.items()
    if meta.get("statusCode") is not None
}
MINOR_POWERS: Set[str] = {
    name
    for name, meta in POWERS.items()
    if not meta["isMajor"] and name != "Independent"
}

LEADER_OWNERS: Dict[str, Optional[str]] = {
    "Suleiman": "Ottoman",
    "Ibrahim": "Ottoman",
    "Barbarossa": "Ottoman",
    "Dragut": "Ottoman",
    "Charles V": "Hapsburgs",
    "Ferdinand": "Hapsburgs",
    "Duke of Alva": "Hapsburgs",
    "Andrea Doria": "Hapsburgs",
    "Doria": "Hapsburgs",
    "Henry VIII": "England",
    "Brandon": "England",
    "Dudley": "England",
    "Francis I": "France",
    "Henry II": "France",
    "Montmorency": "France",
    "Philip of Hesse": "Protestant",
    "John Frederick": "Protestant",
    "Maurice of Saxony": "Protestant",
    "Renegade": None,
}
_LEADER_OWNERS_NORM: Dict[str, Optional[str]] = {
    norm_key(name): owner for name, owner in LEADER_OWNERS.items()
}

NON_CHRISTIAN_SPACES: Set[str] = {"Algiers", "Tunis", "Oran", "Tripoli"}
REFORMER_NAMES: Set[str] = {"Luther", "Zwingli", "Calvin", "Cranmer"}
NAVAL_LEADERS: Set[str] = {"Barbarossa", "Dragut", "Andrea Doria", "Doria"}
_NAVAL_LEADERS_NORM: Set[str] = {norm_key(n) for n in NAVAL_LEADERS}
MAX_BOARD_SNAP_DIST_PX = 85.0

LAND_UNIT_RE = re.compile(
    r"^(?P<count>\d+)\s+(?P<owner>Ottoman|Hapsburg|English|French|Papal|Protestant|Scottish|Venetian|Genoese|Hungarian|Independent)\s+"
    r"(?P<kind>regulars?|mercenar(?:y|ies)|cavalry)\b",
    re.IGNORECASE,
)


# ==================== Static Rules Reference Loaders ====================

def load_map_json() -> dict:
    p = os.path.join(repo_root(), "rules", "map.json")
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def load_cards_json() -> List[dict]:
    p = os.path.join(repo_root(), "rules", "cards.json")
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def load_tables_json() -> dict:
    p = os.path.join(repo_root(), "rules", "tables.json")
    if not os.path.isfile(p):
        return {}
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def debater_bonus_map() -> Dict[str, dict]:
    tables = load_tables_json()
    return {norm_key(d["name"]): d for d in (tables.get("debaters") or []) if d.get("name")}


def build_space_lookup(map_data: dict) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Return (norm_space_key -> canonical space name, norm_sea_key -> canonical sea name)."""
    space_idx: Dict[str, str] = {}
    for sp_name, sp in (map_data.get("spaces") or {}).items():
        space_idx[norm_key(sp_name)] = sp_name
        vr = sp.get("vassalRegion")
        if vr:
            space_idx[norm_key(vr)] = sp_name
    sea_idx: Dict[str, str] = {}
    for sea_name, sz in (map_data.get("seaZones") or {}).items():
        sea_idx[norm_key(sea_name)] = sea_name
        vz = sz.get("vassalZone")
        if vz:
            sea_idx[norm_key(vz)] = sea_name
    return space_idx, sea_idx


def resolve_space_name(
    query: str,
    space_idx: Dict[str, str],
    sea_idx: Optional[Dict[str, str]] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Return (space_name, sea_name) for an accent/case-insensitive query (exact, unique prefix, or unique substring)."""
    q = norm_key(query)
    if not q:
        return None, None
    if q in space_idx:
        return space_idx[q], None
    if sea_idx and q in sea_idx:
        return None, sea_idx[q]

    sp_matches = sorted({v for k, v in space_idx.items() if k.startswith(q)})
    if len(sp_matches) == 1:
        return sp_matches[0], None
    if sea_idx:
        sea_matches = sorted({v for k, v in sea_idx.items() if k.startswith(q)})
        if len(sea_matches) == 1 and not sp_matches:
            return None, sea_matches[0]

    sp_sub = sorted({v for k, v in space_idx.items() if q in k})
    if len(sp_sub) == 1:
        return sp_sub[0], None
    if sea_idx:
        sea_sub = sorted({v for k, v in sea_idx.items() if q in k})
        if len(sea_sub) == 1 and not sp_sub:
            return None, sea_sub[0]
    return None, None


# ==================== Piece & Space Classifiers ====================

def piece_display_name(p: dict) -> str:
    nm = str(p.get("name") or "").strip()
    bn = str(p.get("basicName") or "").strip()
    props = p.get("properties") or {}
    if p.get("displayName"):
        return str(p["displayName"])
    if (not nm or nm == "None") and props.get("ShipType"):
        return str(props["ShipType"])
    if nm and nm not in ("N", "None"):
        return nm
    if bn:
        return bn
    return nm or "(unnamed)"


def is_unrest_prop(val: Any) -> bool:
    if val is None:
        return False
    s = str(val).strip().lower()
    return s not in ("", "n", "0", "false", "no", "none")


def is_naval_piece(p: dict) -> bool:
    props = p.get("properties") or {}
    if props.get("ShipType"):
        return True
    low = str(p.get("label") or piece_display_name(p)).lower()
    return ("squadron" in low) or ("corsair" in low)


def is_squadron_piece(p: dict) -> bool:
    props = p.get("properties") or {}
    ship_type = str(props.get("ShipType") or "").lower()
    if "squadron" in ship_type:
        return True
    low = str(p.get("label") or piece_display_name(p)).lower()
    return "squadron" in low


def is_leader_piece(p: dict) -> bool:
    props = p.get("properties") or {}
    if "Captured" in props:
        return True
    bn = norm_key(str(p.get("basicName") or ""))
    disp = norm_key(piece_display_name(p))
    return bn in _LEADER_OWNERS_NORM or disp in _LEADER_OWNERS_NORM


def space_has_jesuit(sp: dict) -> bool:
    return any("jesuit" in m["label"].lower() for m in sp.get("markers") or [])


def space_has_fortress(sp: dict) -> bool:
    return bool(sp.get("fortress") or any("fortress" in m["label"].lower() for m in sp.get("markers") or []))


def space_is_fortified(sp: dict) -> bool:
    return bool(sp.get("fortified") or space_has_fortress(sp))


# ==================== Diplomacy & Rulers ====================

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


# VASSAL permanent invisible SendToLocation anchor pieces on MajorPowerDiplomacy
# (the actual Schmalkaldic League wars spawn separate "At War" markers onto these coordinates).
DIPLO_ANCHOR_NAMES: Set[str] = {"hapsprotwar", "papacyprotwar"}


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


# ==================== Space Decoding ====================

def _resolve_leader_owner(p: dict, disp: str) -> Tuple[str, Optional[str]]:
    bn = str(p.get("basicName") or "").strip()
    props = p.get("properties") or {}
    bn_norm = norm_key(bn)
    disp_norm = norm_key(disp)
    ldr_name = bn if bn_norm in _LEADER_OWNERS_NORM else disp

    allegiance = props.get("Allegiance")
    if allegiance:
        ally_power = normalize_power(str(allegiance))
        if ally_power:
            return ldr_name, ally_power
    if bn_norm in _LEADER_OWNERS_NORM:
        return ldr_name, _LEADER_OWNERS_NORM[bn_norm]
    return ldr_name, _LEADER_OWNERS_NORM.get(disp_norm)


def _is_naval_or_naval_leader(p: dict) -> bool:
    """Return True if piece `p` is a naval unit (squadron/corsair) or a naval leader."""
    if is_naval_piece(p):
        return True
    props = p.get("properties") or {}
    if str(props.get("Naval") or props.get("IsNaval") or "").strip().lower() in ("1", "true", "yes", "naval"):
        return True
    if is_leader_piece(p):
        disp = piece_display_name(p)
        bn_norm = norm_key(str(p.get("basicName") or ""))
        disp_norm = norm_key(disp)
        if bn_norm in _NAVAL_LEADERS_NORM or disp_norm in _NAVAL_LEADERS_NORM:
            return True
        lname, _ = _resolve_leader_owner(p, disp)
        return get_leader_rating(lname)["type"] == "naval"
    return False


def _nearest_sea_zone(
    px: float,
    py: float,
    seas_meta: Dict[str, dict],
    max_dist: float = 350.0,
) -> Optional[str]:
    """Return nearest sea zone within `max_dist` of its open-water coords or VASSAL zone center."""
    best_sea: Optional[str] = None
    best_dist = float("inf")
    for sea_name, sz in seas_meta.items():
        pts: List[Tuple[float, float]] = []
        if sz.get("x") is not None and sz.get("y") is not None:
            pts.append((float(sz["x"]), float(sz["y"])))
        vc = sz.get("vassalCenter")
        if isinstance(vc, (list, tuple)) and len(vc) == 2 and vc[0] is not None and vc[1] is not None:
            pts.append((float(vc[0]), float(vc[1])))
        for cx, cy in pts:
            d = math.hypot(px - cx, py - cy)
            if d < best_dist:
                best_dist = d
                best_sea = sea_name
    if best_sea is not None and best_dist <= max_dist:
        return best_sea
    return None


def sea_zone_move_payload(sea_name: str, map_json: dict) -> dict:
    """Return open-water Map move payload (`x`, `y`, `snap: False`) for `sea_name`, falling back to `zone`."""
    seas = (map_json or {}).get("seaZones") or {}
    canon = sea_name
    sz = seas.get(sea_name)
    if sz is None:
        _, sea_idx = build_space_lookup(map_json or {})
        hit = sea_idx.get(norm_key(sea_name))
        if hit and hit in seas:
            canon = hit
            sz = seas[hit]
    if sz and sz.get("x") is not None and sz.get("y") is not None:
        return {"map": "Map", "x": int(sz["x"]), "y": int(sz["y"]), "snap": False}
    return {"map": "Map", "zone": canon}


def decode_spaces(live_map: dict, map_json: dict) -> Tuple[Dict[str, dict], Dict[str, List[dict]]]:
    """
    Join live Map pieces with rules/map.json to build decoded per-space state
    and per-seaZone pieces, filtering out off-board pieces snapped to Candia/Turn Track
    and recovering naval units/leaders snapped onto adjacent ports while sitting in sea zones.
    """
    spaces_meta: Dict[str, dict] = map_json.get("spaces") or {}
    seas_meta: Dict[str, dict] = map_json.get("seaZones") or {}
    space_idx, sea_idx = build_space_lookup(map_json)

    space_pieces: Dict[str, List[dict]] = {name: [] for name in spaces_meta}
    sea_pieces: Dict[str, List[dict]] = {name: [] for name in seas_meta}

    for p in live_map.get("pieces") or []:
        loc = str(p.get("location") or "")
        zone = str(p.get("zone") or "")
        if zone in ("MajorPowerDiplomacy", "Diplomatic Status", "Turn Track"):
            continue
        if p.get("deck"):
            continue

        # Check explicit sea zone FIRST so fleets inside a sea zone never snap to a port
        sea_by_zone = sea_idx.get(norm_key(zone))
        if sea_by_zone:
            sea_pieces[sea_by_zone].append(p)
            continue

        sp_name = space_idx.get(norm_key(loc))
        if sp_name:
            meta = spaces_meta[sp_name]
            px, py = p.get("x"), p.get("y")
            mx, my = meta.get("x"), meta.get("y")
            bn = str(p.get("basicName") or "")
            props = p.get("properties") or {}
            is_marker = ("Key" in bn) or ("Status" in props)
            if not is_marker and px is not None and py is not None and mx is not None and my is not None:
                dist = math.hypot(float(px) - float(mx), float(py) - float(my))
                if dist > MAX_BOARD_SNAP_DIST_PX:
                    # Exclude off-board Turn Track / Reformer holding strip (bottom-right x>=3800, y>=2955)
                    in_turn_track_margin = float(px) >= 3800.0 and float(py) >= 2955.0
                    if not in_turn_track_margin and _is_naval_or_naval_leader(p):
                        near_sea = _nearest_sea_zone(float(px), float(py), seas_meta, max_dist=350.0)
                        if near_sea:
                            sea_pieces[near_sea].append(p)
                    continue
            space_pieces[sp_name].append(p)
            continue

        sea_name = sea_idx.get(norm_key(loc))
        if sea_name:
            sea_pieces[sea_name].append(p)

    decoded: Dict[str, dict] = {}
    for sp_name, meta in spaces_meta.items():
        ps = space_pieces[sp_name]
        key_markers = [p for p in ps if "Key" in str(p.get("basicName") or "")]
        hex_markers = [p for p in ps if "Status" in (p.get("properties") or {})]
        other_pieces = [p for p in ps if p not in key_markers and p not in hex_markers]

        is_christian = (meta.get("home") != "Ottoman") and (sp_name not in NON_CHRISTIAN_SPACES)
        controller: str = str(meta.get("home") or "Independent")
        religion: str = "Catholic" if is_christian else "Muslim"
        unrest = False

        if key_markers:
            kp = key_markers[0].get("properties") or {}
            raw_power = kp.get("Power") or key_markers[0].get("basicName", "").replace(" Key", "")
            controller = normalize_power(str(raw_power)) or str(raw_power)
            if is_christian:
                if str(kp.get("Religion")) == "2" or str(kp.get("Control")) == "Protestant":
                    religion = "Protestant"
                else:
                    religion = "Catholic"
            if is_unrest_prop(kp.get("Unrest")):
                unrest = True
            if hex_markers:
                hp = hex_markers[0].get("properties") or {}
                try:
                    if is_christian and int(str(hp.get("Status") or "1")) >= 11:
                        religion = "Protestant"
                except ValueError:
                    pass
                if is_unrest_prop(hp.get("Unrest")):
                    unrest = True
        elif hex_markers:
            hp = hex_markers[0].get("properties") or {}
            try:
                st = int(str(hp.get("Status") or "1"))
            except ValueError:
                st = 1
            if meta.get("key"):
                controller = str(meta.get("home") or "Independent")
            else:
                decoded_ctrl = STATUS_CONTROLLERS.get(st % 10, str(meta.get("home") or "Independent"))
                if decoded_ctrl == "Independent" and meta.get("home") in MINOR_POWERS:
                    controller = str(meta["home"])
                else:
                    controller = decoded_ctrl
            if is_christian:
                religion = "Protestant" if st >= 11 else "Catholic"
            if is_unrest_prop(hp.get("Unrest")):
                unrest = True

        land_units: List[dict] = []
        naval_units: List[dict] = []
        leaders: List[dict] = []
        reformers: List[dict] = []
        markers: List[dict] = []

        for p in other_pieces:
            bn = str(p.get("basicName") or "")
            disp = piece_display_name(p)
            m_land = LAND_UNIT_RE.match(disp)
            if m_land:
                owner = normalize_power(m_land.group("owner")) or m_land.group("owner")
                land_units.append({
                    "id": p["id"],
                    "owner": owner,
                    "count": int(m_land.group("count")),
                    "kind": m_land.group("kind").lower(),
                    "label": disp,
                })
            elif is_naval_piece(p):
                owner_word = disp.split()[0] if disp.split() else ""
                owner = normalize_power(owner_word) or owner_word
                naval_units.append({
                    "id": p["id"],
                    "owner": owner,
                    "label": disp,
                })
            elif bn in REFORMER_NAMES or disp in REFORMER_NAMES:
                reformers.append({"id": p["id"], "name": bn or disp})
            elif "unrest" in disp.lower() or "unrest" in bn.lower():
                unrest = True
                markers.append({"id": p["id"], "label": disp})
            elif any(w in disp.lower() for w in ("jesuit", "fortress", "pirate", "haven", "siege", "chateau")):
                markers.append({"id": p["id"], "label": disp})
            elif is_leader_piece(p):
                ldr_name, ldr_owner = _resolve_leader_owner(p, disp)
                leaders.append({"id": p["id"], "name": ldr_name, "owner": ldr_owner})
            else:
                markers.append({"id": p["id"], "label": disp})

        decoded[sp_name] = {
            "name": sp_name,
            "vassalRegion": meta.get("vassalRegion") or sp_name,
            "home": meta.get("home"),
            "language": meta.get("language"),
            "christian": is_christian,
            "controller": controller,
            "religion": religion,
            "unrest": unrest,
            "key": bool(meta.get("key")),
            "electorate": bool(meta.get("electorate")),
            "fortified": bool(meta.get("fortified")),
            "fortress": bool(meta.get("fortress")),
            "capital": bool(meta.get("capital")),
            "roads": list(meta.get("roads") or []),
            "passes": list(meta.get("passes") or []),
            "ports": list(meta.get("ports") or []),
            "markerIds": [p["id"] for p in (key_markers + hex_markers)],
            "keyMarkerId": key_markers[0]["id"] if key_markers else None,
            "hexMarkerId": hex_markers[0]["id"] if hex_markers else None,
            "landUnits": land_units,
            "navalUnits": naval_units,
            "leaders": leaders,
            "reformers": reformers,
            "markers": markers,
        }
    return decoded, sea_pieces


# ==================== Tactical / Reaction Computations ====================

def compute_move_reactors(
    live_map: dict,
    map_json: dict,
    mover: str,
    dest: str,
    origin: Optional[str] = None,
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

    # Attach enemy leaders in `dest` to their defending power's record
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

    # Rule 13.2 Interceptions: road-adjacent (NOT pass!) spaces with enemy land units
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
    sl_active = ("Hapsburgs" in diplo.enemies_of("Protestant")) or ("Papacy" in diplo.enemies_of("Protestant"))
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
            ow = normalize_power(disp.split()[0]) if disp.split() else None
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


# ==================== Reformation & Counter-Reformation (Rules 18.3 / 18.4) ====================

def unit_religious_camp(owner: str, english_ruler: str, scotland_allied_england: bool) -> str:
    """Rule 18.2 Land Unit religious alignment: 'Protestant', 'Catholic', or 'Unaligned'."""
    p = normalize_power(owner) or owner
    if p == "Protestant":
        return "Protestant"
    if p == "Ottoman":
        return "Unaligned"
    if p == "England":
        er = english_ruler.lower()
        if "edward" in er or "elizabeth" in er:
            return "Protestant"
        if "mary" in er:
            return "Catholic"
        return "Unaligned"
    if p == "Scotland" and scotland_allied_england:
        return unit_religious_camp("England", english_ruler, False)
    if p in ("Papacy", "Hapsburgs", "France", "Genoa", "Hungary", "Scotland", "Venice", "Independent"):
        return "Catholic"
    return "Unaligned"


def space_has_camp_land(sp: dict, camp: str, english_ruler: str, scot_eng_ally: bool) -> bool:
    for u in sp["landUnits"]:
        if unit_religious_camp(u["owner"], english_ruler, scot_eng_ally) == camp:
            return True
    return False


def analyze_refo_space(
    sp_name: str,
    decoded: Dict[str, dict],
    map_json: dict,
    is_counter: bool,
    english_ruler: str,
    papal_ruler: str,
    scot_eng_ally: bool,
    printing_press: bool,
    tzone: Optional[str] = None,
) -> dict:
    target = decoded[sp_name]
    wanted_current = "Protestant" if is_counter else "Catholic"

    elig_reasons: List[str] = []
    if not target["christian"]:
        elig_reasons_err = f"{sp_name} is a non-Christian space and cannot be targeted."
    elif target["religion"] != wanted_current:
        elig_reasons_err = f"{sp_name} is already {target['religion']} (must be {wanted_current})."
    else:
        elig_reasons_err = None
        if not is_counter:
            if target["reformers"]:
                elig_reasons.append("contains Reformer")
            for adj_name in target["roads"] + target["passes"]:
                adj = decoded.get(adj_name)
                if adj and adj["religion"] == "Protestant" and not adj["unrest"]:
                    via = " (via pass)" if adj_name in target["passes"] else ""
                    elig_reasons.append(f"adj Protestant space {adj_name}{via}")
            for sea_name in target["ports"]:
                for port_name in (map_json["seaZones"].get(sea_name) or {}).get("ports") or []:
                    if port_name == sp_name:
                        continue
                    psp = decoded.get(port_name)
                    if psp and psp["religion"] == "Protestant" and not psp["unrest"]:
                        elig_reasons.append(f"shared sea {sea_name} with Protestant port {port_name}")
                        break
        else:
            if space_has_jesuit(target):
                elig_reasons.append("contains Jesuit University")
            for adj_name in target["roads"] + target["passes"]:
                adj = decoded.get(adj_name)
                if adj and adj["christian"] and adj["religion"] == "Catholic" and not adj["unrest"]:
                    via = " (via pass)" if adj_name in target["passes"] else ""
                    elig_reasons.append(f"adj Catholic space {adj_name}{via}")
            for sea_name in target["ports"]:
                for port_name in (map_json["seaZones"].get(sea_name) or {}).get("ports") or []:
                    if port_name == sp_name:
                        continue
                    psp = decoded.get(port_name)
                    if psp and psp["christian"] and psp["religion"] == "Catholic" and not psp["unrest"]:
                        elig_reasons.append(f"shared sea {sea_name} with Catholic port {port_name}")
                        break

    prot_sources: List[str] = []
    cath_sources: List[str] = []
    ignored_notes: List[str] = []

    if target["reformers"]:
        prot_sources.append(f"+2 Reformer in {sp_name} ({','.join(r['name'] for r in target['reformers'])})")
    if space_has_camp_land(target, "Protestant", english_ruler, scot_eng_ally):
        prot_sources.append(f"+2 Protestant land stack in {sp_name}")
    if space_has_jesuit(target):
        cath_sources.append(f"+2 Jesuit University in {sp_name}")
    if space_has_camp_land(target, "Catholic", english_ruler, scot_eng_ally):
        cath_sources.append(f"+2 Catholic land stack in {sp_name}")

    prot_base = sum(2 if s.startswith("+2") else 1 for s in prot_sources)
    cath_base = sum(2 if s.startswith("+2") else 1 for s in cath_sources)

    for adj_name in target["roads"]:
        adj = decoded.get(adj_name)
        if not adj:
            continue
        if adj["unrest"]:
            ignored_notes.append(f"{adj_name} (in UNREST -> 0 dice)")
            continue
        if adj["christian"]:
            if adj["religion"] == "Protestant":
                prot_base += 1
                prot_sources.append(f"+1 adj Protestant space ({adj_name})")
            elif adj["religion"] == "Catholic":
                cath_base += 1
                cath_sources.append(f"+1 adj Catholic space ({adj_name})")
        if adj["reformers"]:
            prot_base += 1
            prot_sources.append(f"+1 adj Reformer in {adj_name} ({','.join(r['name'] for r in adj['reformers'])})")
        if space_has_camp_land(adj, "Protestant", english_ruler, scot_eng_ally):
            prot_base += 1
            prot_sources.append(f"+1 adj Protestant land ({adj_name})")
        if space_has_jesuit(adj):
            cath_base += 1
            cath_sources.append(f"+1 adj Jesuit University ({adj_name})")
        if space_has_camp_land(adj, "Catholic", english_ruler, scot_eng_ally):
            cath_base += 1
            cath_sources.append(f"+1 adj Catholic land ({adj_name})")

    for p_name in target["passes"]:
        ignored_notes.append(f"{p_name} (across PASS -> 0 dice)")

    if prot_base == 0:
        prot_base = 1
        prot_sources.append("+1 minimum 1 die")
    if cath_base == 0:
        cath_base = 1
        cath_sources.append("+1 minimum 1 die")

    prot_bonus = 0
    bonus_notes: List[str] = []
    if not is_counter and printing_press:
        prot_bonus += 1
        bonus_notes.append("+1 Printing Press Active")

    in_zone: Optional[bool] = None
    if tzone:
        if norm_key(tzone) == "all":
            in_zone = bool(target["language"])
        else:
            in_zone = norm_key(target["language"]) == norm_key(tzone)

    pope_wins_ties = any(p in papal_ruler.lower() for p in ("paul", "julius"))
    attacker_wins_ties = False
    if not is_counter:
        if in_zone is True:
            attacker_wins_ties = True
            tie_str = "Protestant/Attempting power wins ties (in target zone); natural/modified 6 = auto-success"
        elif in_zone is False:
            tie_str = "Papacy wins ties (OUTSIDE target zone); NO auto-success on 6"
        else:
            tie_str = f"If targeting {target['language'] or '(none)'}: Protestant wins ties + 6 auto-succeeds; otherwise Papacy wins ties"
    else:
        if in_zone is True and pope_wins_ties:
            attacker_wins_ties = True
            tie_str = f"Papacy wins ties ({papal_ruler} + in target zone); 6 = auto-success"
        elif in_zone is False:
            tie_str = "Protestant wins ties (outside target zone)"
        elif not pope_wins_ties:
            tie_str = f"Protestant wins ties (Papal ruler is {papal_ruler}; needs Paul III or Julius III)"
        else:
            tie_str = f"Papacy wins ties if targeting {target['language'] or '(none)'} ({papal_ruler}); otherwise Protestant wins ties"

    return {
        "space": sp_name,
        "mode": "counter" if is_counter else "reformation",
        "eligible": elig_reasons_err is None and bool(elig_reasons),
        "eligibilityError": elig_reasons_err,
        "eligibilityReasons": elig_reasons,
        "language": target["language"],
        "controller": target["controller"],
        "religion": target["religion"],
        "electorate": target["electorate"],
        "key": target["key"],
        "home": target["home"],
        "englishRuler": english_ruler,
        "papalRuler": papal_ruler,
        "printingPress": printing_press,
        "protestantBaseDice": prot_base,
        "protestantBonusDice": prot_bonus,
        "protestantTotalDice": prot_base + prot_bonus,
        "protestantSources": prot_sources + bonus_notes,
        "catholicDice": cath_base,
        "catholicSources": cath_sources,
        "attackerWinsTies": attacker_wins_ties,
        "tieRule": tie_str,
        "ignoredAdjacent": ignored_notes,
    }


def exact_refo_win_prob(att_dice: int, def_dice: int, att_wins_ties: bool) -> float:
    """Exact probability that max(att_dice d6) beats (or ties if att_wins_ties) max(def_dice d6)."""
    def cdf(n: int, k: int) -> float:
        if k <= 0:
            return 0.0
        if k >= 6:
            return 1.0
        return (k / 6.0) ** n

    prob = 0.0
    for a in range(1, 7):
        pa = cdf(att_dice, a) - cdf(att_dice, a - 1)
        if att_wins_ties and a == 6:
            prob += pa
            continue
        win_d_max = a if att_wins_ties else a - 1
        prob += pa * cdf(def_dice, win_d_max)
    return prob


# ==================== Sitrep, Card Draw, Unit Adjustment & Key Capture ====================

KEY_POWER_ZONES: Dict[str, Tuple[str, str]] = {
    "Ottoman": ("Ottoman Keys", "Ottoman Key"),
    "Hapsburgs": ("Hapsburg Keys", "Hapsburg Key"),
    "England": ("English Keys", "English Key"),
    "France": ("French Keys", "French Key"),
    "Papacy": ("Papacy Keys", "Papal Key"),
}

UNIT_KIND_ALIASES: Dict[str, str] = {
    "reg": "regular",
    "regular": "regular",
    "regulars": "regular",
    "merc": "mercenary",
    "mercs": "mercenary",
    "mercenary": "mercenary",
    "mercenaries": "mercenary",
    "cav": "cavalry",
    "cavalry": "cavalry",
    "ship": "squadron",
    "ships": "squadron",
    "sq": "squadron",
    "sqs": "squadron",
    "sqdn": "squadron",
    "sqdns": "squadron",
    "squadron": "squadron",
    "squadrons": "squadron",
    "fleet": "squadron",
    "cor": "corsair",
    "cors": "corsair",
    "corsair": "corsair",
    "corsairs": "corsair",
}


def normalize_unit_kind(raw: str) -> Optional[str]:
    return UNIT_KIND_ALIASES.get(norm_key(raw))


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


def compute_power_forces(
    decoded: Dict[str, dict],
    sea_pieces: Dict[str, List[dict]],
    power: str,
    diplo: DiplomacyState,
    pool_pieces: Optional[List[dict]] = None,
) -> dict:
    """Summarize a major power's on-map forces, leaders, fleets, sieges, unrest, and pool counts."""
    p = normalize_power(power) or power
    allies = diplo.allies_of(p)
    enemies = diplo.enemies_of(p)
    armies: List[dict] = []
    naval_ports: List[dict] = []
    naval_seas: List[dict] = []
    unrest_spaces: List[str] = []
    sieges: List[str] = []

    for sp_name, sp in sorted(decoded.items()):
        own_land = [u for u in sp["landUnits"] if u["owner"] == p or diplo.major_controller(u["owner"]) == p]
        own_ldrs = [l for l in sp["leaders"] if l.get("owner") == p]
        own_nav = [u for u in sp["navalUnits"] if u["owner"] == p or diplo.major_controller(u["owner"]) == p]
        other_land = [
            u for u in sp["landUnits"]
            if (u["owner"] not in allies and diplo.major_controller(u["owner"]) not in allies)
            and (u["owner"] in enemies or diplo.major_controller(u["owner"]) in enemies or (u["owner"] == "Independent" and p != "Independent"))
        ]
        ctrl_is_hostile = (
            (sp["controller"] not in allies and diplo.major_controller(sp["controller"]) not in allies)
            and (
                sp["controller"] in enemies
                or diplo.major_controller(sp["controller"]) in enemies
                or (sp["controller"] == "Independent" and p != "Independent")
            )
        )

        if sp["controller"] == p and sp["unrest"]:
            unrest_spaces.append(sp_name)

        if own_land or own_ldrs:
            by_kind: Dict[str, int] = {}
            for u in own_land:
                k = "merc" if "merc" in u["kind"] else ("cav" if "cav" in u["kind"] else "reg")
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
            disp = piece_display_name(pc)
            ow = normalize_power(disp.split()[0]) if disp.split() else None
            if ow == p or (ow and diplo.major_controller(ow) == p):
                own_sea.append(disp)
        if own_sea:
            naval_seas.append({"seaZone": sea_name, "units": own_sea, "count": len(own_sea)})

    pool_summary: Dict[str, Any] = {}
    if pool_pieces is not None:
        pmeta = POWERS.get(p) or {}
        adj = norm_key(pmeta.get("adjective") or p)
        variants = {norm_key(p), adj} | {norm_key(v) for v in (pmeta.get("variants") or ())}
        variants.discard("")
        land_denoms: Dict[int, int] = {}
        ships = 0
        for pc in pool_pieces:
            disp = piece_display_name(pc)
            m_land = LAND_UNIT_RE.match(disp)
            if m_land:
                ow = normalize_power(m_land.group("owner"))
                if ow == p:
                    cnt = int(m_land.group("count"))
                    land_denoms[cnt] = land_denoms.get(cnt, 0) + 1
            elif is_naval_piece(pc):
                ow_word = disp.split()[0] if disp.split() else ""
                if normalize_power(ow_word) == p:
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

    for sp_name, sp in sorted(decoded.items()):
        # Group land units by raw owner
        land_by_owner: Dict[str, Dict[str, int]] = {}
        for u in sp["landUnits"]:
            ow = u["owner"]
            if ow not in by_power:
                by_power[ow] = {"power": ow, "armies": [], "navalPorts": [], "navalSeas": [], "sieges": []}
            k = "m" if "merc" in u["kind"] else ("c" if "cav" in u["kind"] else "r")
            land_by_owner.setdefault(ow, {})
            land_by_owner[ow][k] = land_by_owner[ow].get(k, 0) + int(u["count"])

        leaders_by_owner: Dict[str, List[str]] = {}
        for ldr in sp["leaders"]:
            ow = ldr.get("owner") or _LEADER_OWNERS_NORM.get(norm_key(ldr["name"]))
            if not ow:
                continue
            if ow not in by_power:
                by_power[ow] = {"power": ow, "armies": [], "navalPorts": [], "navalSeas": [], "sieges": []}
            leaders_by_owner.setdefault(ow, []).append(ldr["name"])

        owners_here = sorted(set(land_by_owner.keys()) | set(leaders_by_owner.keys()))
        for ow in owners_here:
            maj_ow = diplo.major_controller(ow)
            allies = diplo.allies_of(ow) | diplo.allies_of(maj_ow)
            enemies = diplo.enemies_of(ow) | diplo.enemies_of(maj_ow)
            other_land = [
                u for u in sp["landUnits"]
                if (u["owner"] not in allies and diplo.major_controller(u["owner"]) not in allies)
                and (
                    u["owner"] in enemies
                    or diplo.major_controller(u["owner"]) in enemies
                    or ow == "Independent"
                    or u["owner"] == "Independent"
                )
            ]
            ctrl_hostile = (
                (sp["controller"] not in allies and diplo.major_controller(sp["controller"]) not in allies)
                and (
                    sp["controller"] in enemies
                    or diplo.major_controller(sp["controller"]) in enemies
                    or (sp["controller"] == "Independent" and ow != "Independent")
                )
            )
            is_besieging = (
                space_is_fortified(sp)
                and ctrl_hostile
                and bool(land_by_owner.get(ow))
            )
            is_besieged = (
                space_is_fortified(sp)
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
            if ow not in by_power:
                by_power[ow] = {"power": ow, "armies": [], "navalPorts": [], "navalSeas": [], "sieges": []}
            nk = "cors" if "corsair" in nu["label"].lower() else "sq"
            nav_by_owner.setdefault(ow, {})
            nav_by_owner[ow][nk] = nav_by_owner[ow].get(nk, 0) + 1
        for ow, counts in sorted(nav_by_owner.items()):
            by_power[ow]["navalPorts"].append({"space": sp_name, "counts": counts, "count": sum(counts.values())})

    for sea_name, pieces in sorted(sea_pieces.items()):
        sea_by_owner: Dict[str, Dict[str, int]] = {}
        for pc in pieces:
            if not is_naval_piece(pc):
                continue
            disp = piece_display_name(pc)
            ow = normalize_power(disp.split()[0]) if disp.split() else None
            if not ow:
                continue
            if ow not in by_power:
                by_power[ow] = {"power": ow, "armies": [], "navalPorts": [], "navalSeas": [], "sieges": []}
            nk = "cors" if "corsair" in disp.lower() else "sq"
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


def find_electorate_display_pieces(live_map: dict, space_name: str) -> List[dict]:
    """Return any Protestant Electorate regulars still waiting in VASSAL's Electorate Display for `space_name`."""
    want_elec = norm_key(f"Elec{space_name}")
    want_sp = norm_key(space_name)
    found: List[dict] = []
    for p in live_map.get("pieces") or []:
        zone = norm_key(p.get("zone") or "")
        loc = norm_key(p.get("location") or "")
        if zone != "electoratedisplay" and not loc.startswith("elec"):
            continue
        if loc == want_elec or loc == want_sp:
            found.append(p)
    return found


def can_deploy_electorate_regulars(sp: dict, sl_active: bool) -> Tuple[bool, Optional[str]]:
    """Rule 18.2 / 21.6 check for deploying Electorate Display regulars upon Protestant conversion."""
    if not sp.get("electorate"):
        return False, None
    if not sl_active:
        return True, None
    if sp.get("controller") != "Protestant":
        return False, "post-SL Electorate regulars withheld until under Protestant political control (Rule 21.6)"
    has_non_prot = any(u["owner"] != "Protestant" for u in sp.get("landUnits") or [])
    if has_non_prot:
        return False, "post-SL Electorate regulars withheld while Electorate is under siege (Rule 21.6)"
    return True, None


def _match_ruler_entry(rulers_list: List[dict], raw_name: str) -> Optional[dict]:
    rn = norm_key(raw_name)
    if not rn:
        return rulers_list[0] if rulers_list else None
    for r in rulers_list:
        if norm_key(r.get("name")) == rn:
            return r
    for r in rulers_list:
        if norm_key(r.get("name")).startswith(rn) or rn in norm_key(r.get("name")):
            return r
    return rulers_list[0] if rulers_list else None


def compute_turn_draw_counts(
    live_map: dict,
    power_cards_map: dict,
    map_json: dict,
    tables_json: dict,
) -> dict:
    """
    Compute Phase 2 Card Draw counts for all 6 major powers from live Map + Power Cards state:
      - Unrest-free Keys (or Protestant political Electorates)
      - Active Ruler card bonus
      - Active `-1 Card` / modifier markers on Power Cards (reported as warnings/adjustments)
      - Any unreturned Home Cards still sitting on Power Cards
    """
    decoded, _ = decode_spaces(live_map, map_json)
    rulers = extract_rulers(power_cards_map)
    powers_tbl = tables_json.get("powers") or {}

    keys_clean: Dict[str, int] = {p: 0 for p in MAJOR_POWERS}
    keys_unrest: Dict[str, List[str]] = {p: [] for p in MAJOR_POWERS}
    prot_elecs_clean = 0
    prot_elecs_unrest: List[str] = []

    for sp in decoded.values():
        ctrl = sp["controller"]
        if sp["key"] and ctrl in keys_clean:
            if sp["unrest"]:
                keys_unrest[ctrl].append(sp["name"])
            else:
                keys_clean[ctrl] += 1
        if sp["electorate"] and ctrl == "Protestant":
            if sp["unrest"]:
                prot_elecs_unrest.append(sp["name"])
            else:
                prot_elecs_clean += 1

    # Detect card-modifier markers & unreturned played Home Cards on Power Cards
    card_mods: Dict[str, List[str]] = {p: [] for p in MAJOR_POWERS}
    card_mod_delta: Dict[str, int] = {p: 0 for p in MAJOR_POWERS}
    unreturned_homes: List[str] = []
    for pc in (power_cards_map or {}).get("pieces") or []:
        bn = str(pc.get("basicName") or "")
        nm = str(pc.get("name") or "")
        loc = str(pc.get("location") or pc.get("zone") or "")
        props = pc.get("properties") or {}
        if str(props.get("Home")) == "1":
            unreturned_homes.append(f"{nm or bn} @ {loc}")
            continue
        low = f"{bn} {nm}".lower()
        if "-1 card" in low or "+1 card" in low or "fugger" in low or "persia" in low or "master of italy" in low:
            # Infer target power from zone/location text
            loc_low = norm_key(loc)
            matched_p = None
            for mp in MAJOR_POWERS:
                pmeta = POWERS[mp]
                if any(v in loc_low for v in (norm_key(mp), norm_key(pmeta["adjective"]))):
                    matched_p = mp
                    break
            delta = -1 if "-1 card" in low else (1 if "+1 card" in low else 0)
            if matched_p:
                card_mods[matched_p].append(f"{bn or nm} ({loc})")
                card_mod_delta[matched_p] += delta

    rows: List[dict] = []
    for p in MAJOR_POWERS:
        pt = powers_tbl.get(p) or {}
        ruler_raw = rulers.get(p) or (pt.get("rulers") or [{}])[0].get("name", "?")
        ruler_entry = _match_ruler_entry(pt.get("rulers") or [], ruler_raw) or {}
        ruler_name = ruler_entry.get("name") or ruler_raw
        ruler_bonus = int(ruler_entry.get("cardBonus", 0) or 0)

        if p == "Protestant":
            base_cards = 5 if prot_elecs_clean >= 4 else 4
            basis = f"{prot_elecs_clean} Prot electorates"
            unrest_list = prot_elecs_unrest
        else:
            k_cnt = keys_clean[p]
            chart = pt.get("keysChart") or []
            base_cards = 1
            for entry in chart:
                if int(entry["keys"]) <= k_cnt:
                    base_cards = int(entry["cards"])
            if k_cnt == 0:
                base_cards = 1
            basis = f"{k_cnt} keys"
            unrest_list = keys_unrest[p]

        mod_delta = card_mod_delta[p]
        total = max(1, base_cards + ruler_bonus + mod_delta)
        rows.append({
            "power": p,
            "basis": basis,
            "baseCards": base_cards,
            "ruler": ruler_name,
            "rulerBonus": ruler_bonus,
            "cardModifiers": card_mods[p],
            "modifierDelta": mod_delta,
            "unrestSkipped": unrest_list,
            "totalDraw": total,
        })

    return {
        "draws": rows,
        "unreturnedHomes": unreturned_homes,
    }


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


def _pool_power_land_counters(pool_pieces: List[dict], power: str) -> List[dict]:
    """Return all available land counters in `Land/Naval Units` belonging to `power`."""
    out: List[dict] = []
    for pc in pool_pieces:
        disp = piece_display_name(pc)
        m = LAND_UNIT_RE.match(disp)
        if not m:
            continue
        ow = normalize_power(m.group("owner"))
        if ow != power:
            continue
        raw_kind = m.group("kind").lower()
        cur_kind = "mercenary" if "merc" in raw_kind else ("cavalry" if "cav" in raw_kind else "regular")
        out.append({
            "id": pc["id"],
            "count": int(m.group("count")),
            "kind": cur_kind,
            "label": disp,
        })
    return out


def _solve_exact_subset(items: List[dict], target: int) -> Optional[List[dict]]:
    """
    Exact subset-sum minimizing:
      1. Number of board mutations (items with `inSpace=True` cost 0 to keep, 1 to remove;
         items with `inSpace=False` cost 1 to add, 0 to skip).
      2. Total counter count in the final stack.
    Returns the chosen subset summing to `target`, or None if impossible.
    """
    if target == 0:
        return []
    # Sort deterministically (largest denomination first, prefer keeping in-space items)
    ordered = sorted(items, key=lambda x: (-x["count"], 0 if x.get("inSpace") else 1, x["id"]))
    max_sum = sum(x["count"] for x in ordered)
    if target < 0 or target > max_sum:
        return None

    # dp[s] = (mutation_cost, piece_count, chosen_indices)
    # To minimize changes, baseline cost if we pick nothing is (# of inSpace items removed).
    # Picking an inSpace item reduces mutation cost by 1 (-1); picking a pool item adds +1.
    INF = (10**9, 10**9)
    dp: Dict[int, Tuple[int, int, Tuple[int, ...]]] = {0: (0, 0, ())}
    for idx, item in enumerate(ordered):
        w = item["count"]
        mut_delta = -1 if item.get("inSpace") else 1
        next_dp = dict(dp)
        for s, (mc, pc_cnt, chosen) in dp.items():
            ns = s + w
            if ns > target:
                continue
            cand = (mc + mut_delta, pc_cnt + 1, chosen + (idx,))
            cur = next_dp.get(ns)
            if cur is None or (cand[0], cand[1]) < (cur[0], cur[1]):
                next_dp[ns] = cand
        dp = next_dp

    ans = dp.get(target)
    if ans is None:
        return None
    return [ordered[i] for i in ans[2]]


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

    # Naval units (squadron / corsair)
    if k in ("squadron", "corsair"):
        actions: List[dict] = []
        if delta > 0:
            avail_ships = []
            for pc in pool_pieces:
                if not is_naval_piece(pc):
                    continue
                disp = piece_display_name(pc)
                ow_word = disp.split()[0] if disp.split() else ""
                if normalize_power(ow_word) != p:
                    continue
                is_cors = "corsair" in disp.lower()
                avail_ships.append({"id": pc["id"], "label": disp, "isCorsair": is_cors})
            # Prefer already-matching side first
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
                    disp = piece_display_name(pc)
                    ow = normalize_power(disp.split()[0]) if disp.split() else None
                    if ow != p:
                        continue
                    is_cors = "corsair" in disp.lower()
                    if is_cors == (k == "corsair"):
                        present.append({"id": pc["id"], "label": disp})
            if len(present) < need:
                raise ValueError(f"Only {len(present)} {p} {k}(s) present; cannot remove {need}.")
            dropped = present[:need]
            for item in dropped:
                if eliminated_ships:
                    actions.append({"op": "command", "pieceId": item["id"], "command": "Eliminated", "actor": actor})
                else:
                    if k == "corsair":
                        actions.append({"op": "command", "pieceId": item["id"], "command": "Squadron", "actor": actor})
                    actions.append({"op": "move", "pieceId": item["id"], "map": "Land/Naval Units", "x": 200, "y": 200, "actor": actor})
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
        uk = "mercenary" if "merc" in u["kind"] else ("cavalry" if "cav" in u["kind"] else "regular")
        if uk == k:
            in_space.append({
                "id": u["id"],
                "count": int(u["count"]),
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

    # Fast path 1: pure add directly from pool without disturbing existing stack
    chosen_add: Optional[List[dict]] = None
    chosen_remove: Optional[List[dict]] = None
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

    # General making-change path across (in_space + pool_land)
    if chosen_add is None or chosen_remove is None:
        combined = in_space + pool_land
        final_stack = _solve_exact_subset(combined, target_total)
        if final_stack is None:
            pool_sum = sum(x["count"] for x in pool_land)
            raise ValueError(
                f"Cannot form exact {target_total} {p} {k}(s) in {space_decoded['name']} "
                f"(currently {cur_total}, pool strength available: {pool_sum})."
            )
        final_ids = {x["id"] for x in final_stack}
        chosen_remove = [x for x in in_space if x["id"] not in final_ids]
        chosen_add = [x for x in final_stack if not x.get("inSpace")]

    cmds_map = commands_by_id or {}
    actions = []
    for rem in chosen_remove:
        if rem["kind"] != "regular":
            flip_back = _flip_cmd_for_kind(rem["count"], "regular", cmds_map.get(rem["id"]))
            if flip_back:
                actions.append({"op": "command", "pieceId": rem["id"], "command": flip_back, "actor": actor})
        actions.append({"op": "move", "pieceId": rem["id"], "map": "Land/Naval Units", "x": 200, "y": 200, "actor": actor})

    for add in chosen_add:
        if add["kind"] != k:
            flip_to = _flip_cmd_for_kind(add["count"], k, cmds_map.get(add["id"]))
            if flip_to:
                actions.append({"op": "command", "pieceId": add["id"], "command": flip_to, "actor": actor})
        actions.append({"op": "move", "pieceId": add["id"], "actor": actor, **dest_payload})

    return {
        "power": p,
        "kind": k,
        "space": space_decoded["name"],
        "currentTotal": cur_total,
        "targetTotal": target_total,
        "delta": delta,
        "removed": [f"{x['count']} ({x['id']})" for x in chosen_remove],
        "added": [f"{x['count']} ({x['id']})" for x in chosen_add],
        "actions": actions,
    }


def _power_card_key_slots(power_cards_map: dict, power: str) -> Tuple[List[Tuple[int, int]], List[dict]]:
    """
    Return `(ordered_slots, keys_on_card)` for a Key-owning major power on `Power Cards`.
    `ordered_slots` is a list of `(x, y)` coordinates ordered left-to-right, top-to-bottom.
    `keys_on_card` is a list of `{id, x, y, slotIdx, piece}` sorted by `slotIdx` ascending.
    """
    if power not in KEY_POWER_ZONES:
        return [], []
    zone_name, key_basic = KEY_POWER_ZONES[power]
    pieces = (power_cards_map or {}).get("pieces") or []
    raw_slots: List[Tuple[int, int]] = []
    raw_keys: List[dict] = []
    for pc in pieces:
        if str(pc.get("zone") or "") != zone_name:
            continue
        bn = str(pc.get("basicName") or "")
        x = int(pc.get("x") or 0)
        y = int(pc.get("y") or 0)
        if bn == "":
            raw_slots.append((x, y))
        elif bn == key_basic or "Key" in bn:
            raw_keys.append(pc)

    # Sort slots top-to-bottom (row-grouped within 25px), then left-to-right
    raw_slots.sort(key=lambda pt: (round(pt[1] / 30), pt[0]))

    keys_on_card: List[dict] = []
    for kpc in raw_keys:
        kx, ky = int(kpc.get("x") or 0), int(kpc.get("y") or 0)
        best_idx = 0
        best_d = 10**9
        for idx, (sx, sy) in enumerate(raw_slots):
            d = math.hypot(kx - sx, ky - sy)
            if d < best_d:
                best_d = d
                best_idx = idx
        keys_on_card.append({"id": kpc["id"], "x": kx, "y": ky, "slotIdx": best_idx, "piece": kpc})
    keys_on_card.sort(key=lambda item: (item["slotIdx"], item["x"]))
    return raw_slots, keys_on_card


def plan_key_capture(
    live_map: dict,
    power_cards_map: dict,
    map_json: dict,
    space_name: str,
    new_power: str,
    *,
    actor: str,
) -> dict:
    """
    Build an atomic `/api/batch` plan to transfer a Key space to `new_power`:
      - Returns any existing Major Power Key marker from `space_name` to the rightmost
        empty slot on its `Power Cards` Keys box (resetting Protestant/Unrest on the returning marker).
      - Moves the leftmost available Key marker from `new_power`'s `Power Cards` Keys box
        to `space_name` (if `new_power` is a Key-owning major power), preserving Religion & Unrest.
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
            "actions": [],
        }

    # Find raw live pieces for existing keyMarker / hexMarker
    live_by_id = {p["id"]: p for p in (live_map.get("pieces") or [])}
    old_key_piece = live_by_id.get(sp["keyMarkerId"]) if sp["keyMarkerId"] else None
    hex_piece = live_by_id.get(sp["hexMarkerId"]) if sp["hexMarkerId"] else None

    old_ctrl = sp["controller"]
    actions: List[dict] = []
    notes: List[str] = []

    key_was_protestant = False
    key_had_unrest = False
    hex_already_protestant = False
    if hex_piece:
        hp = hex_piece.get("properties") or {}
        try:
            hex_already_protestant = int(str(hp.get("Status") or "1")) >= 11
        except ValueError:
            hex_already_protestant = False

    # 1. Return old major power's Key marker to Power Cards
    if old_key_piece is not None:
        kp = old_key_piece.get("properties") or {}
        raw_old = kp.get("Power") or str(old_key_piece.get("basicName") or "").replace(" Key", "")
        old_key_owner = normalize_power(str(raw_old)) or old_ctrl
        key_was_protestant = sp["christian"] and (str(kp.get("Religion")) == "2" or str(kp.get("Control")) == "Protestant")
        key_had_unrest = is_unrest_prop(kp.get("Unrest"))

        if key_was_protestant:
            actions.append({"op": "command", "pieceId": old_key_piece["id"], "command": "Convert to Catholic", "actor": actor})
        if key_had_unrest:
            actions.append({"op": "command", "pieceId": old_key_piece["id"], "command": "Unrest", "actor": actor})

        slots, keys_on_card = _power_card_key_slots(power_cards_map, old_key_owner)
        if not slots:
            raise ValueError(f"Could not find Key slots on Power Cards for {old_key_owner}.")
        occupied_idxs = {k["slotIdx"] for k in keys_on_card}
        empty_idxs = [i for i in range(len(slots)) if i not in occupied_idxs]
        if not empty_idxs:
            raise ValueError(f"No empty Key slot found on Power Cards for {old_key_owner}.")
        return_idx = max(empty_idxs)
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

    # 2. Place new major power's Key marker onto Map
    if target_power in KEY_POWER_ZONES:
        slots, keys_on_card = _power_card_key_slots(power_cards_map, target_power)
        if not keys_on_card:
            raise ValueError(f"No unused {target_power} Key markers remaining on Power Cards!")
        chosen = keys_on_card[0]  # leftmost key reveals next VP/Cards box
        actions.append({
            "op": "move",
            "pieceId": chosen["id"],
            "map": "Map",
            "region": sp["vassalRegion"],
            "actor": actor,
        })
        notes.append(f"Place {target_power} Key ({chosen['id']}) from slot #{chosen['slotIdx'] + 1} -> {canon_sp}")
        if key_was_protestant and not hex_already_protestant:
            actions.append({"op": "command", "pieceId": chosen["id"], "command": "Convert to Protestant", "actor": actor})
            notes.append("Preserved Protestant religion on new Key")
        if key_had_unrest:
            actions.append({"op": "command", "pieceId": chosen["id"], "command": "Unrest", "actor": actor})
            notes.append("Preserved Unrest on new Key")
    else:
        # Target is Protestant or Minor/Independent (no Key marker of its own)
        if hex_piece is not None:
            ctrl_cmd = (POWERS.get(target_power) or {}).get("controlCommand")
            if ctrl_cmd:
                actions.append({"op": "command", "pieceId": hex_piece["id"], "command": ctrl_cmd, "actor": actor})
                notes.append(f"Set base hex marker ({hex_piece['id']}) -> {target_power}")
            if key_was_protestant and not hex_already_protestant:
                actions.append({"op": "command", "pieceId": hex_piece["id"], "command": "Convert to Protestant", "actor": actor})
                notes.append("Preserved Protestant religion on base hex marker")
            if key_had_unrest and not is_unrest_prop((hex_piece.get("properties") or {}).get("Unrest")):
                actions.append({"op": "command", "pieceId": hex_piece["id"], "command": "Unrest", "actor": actor})
                notes.append("Preserved Unrest on base hex marker")
        elif target_power != sp["home"]:
            raise ValueError(
                f"{canon_sp} has no underlying hex marker for non-Key power '{target_power}'. "
                "Only Key-owning major powers (Ottoman/Hapsburgs/England/France/Papacy) or the space's home power can hold it directly."
            )

    return {
        "space": canon_sp,
        "oldController": old_ctrl,
        "newController": target_power,
        "alreadyControlled": False,
        "notes": notes,
        "actions": actions,
    }


# ==================== Leader Ratings & Diplomacy Grid ====================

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


# ==================== Space Filters, Reach, LOC & Spring Targets ====================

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
            owners = {u["owner"] for u in sp["landUnits"]} | {l["owner"] for l in sp["leaders"] if l.get("owner")} | {n["owner"] for n in sp["navalUnits"]}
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

    def is_friendly_power(p: Optional[str]) -> bool:
        if not p:
            return False
        return p == canon_p or diplo.are_allied(canon_p, p)

    def has_enemy_pieces_in_space(sp: dict) -> bool:
        for u in sp["landUnits"]:
            if not is_friendly_power(u["owner"]):
                return True
        for l in sp["leaders"]:
            if l.get("owner") and not is_friendly_power(l["owner"]):
                return True
        for n in sp["navalUnits"]:
            if not is_friendly_power(n["owner"]):
                return True
        return False

    def is_valid_loc_source(sp: dict) -> bool:
        if not sp["fortified"] or sp["unrest"]:
            return False
        if not is_friendly_power(sp["controller"]):
            return False
        if not is_friendly_power(sp["home"]):
            return False
        if has_enemy_pieces_in_space(sp):
            return False
        return True

    def can_transit_space(sp: dict) -> bool:
        if sp["unrest"]:
            return False
        if not is_friendly_power(sp["controller"]):
            return False
        if has_enemy_pieces_in_space(sp):
            return False
        if sp["electorate"] and not schmalkaldic_active and canon_p != "Protestant":
            return False
        return True

    # Build sea zones with friendly naval units (squadrons or corsairs — Rule 12.1 allows naval units)
    sea_friendly: Set[str] = set()
    for sz, plist in sea_pieces.items():
        for p in plist:
            disp = piece_display_name(p)
            if is_naval_piece(p):
                low = disp.lower()
                for pname, meta in POWERS.items():
                    if any(v in low for v in meta["variants"]):
                        if is_friendly_power(pname):
                            sea_friendly.add(sz)
                        break

    sea_zones_meta = map_json.get("seaZones") or {}
    ports_by_sea: Dict[str, List[str]] = {}
    for sn, sp in decoded.items():
        for sz in sp["ports"]:
            ports_by_sea.setdefault(sz, []).append(sn)

    # BFS starting from neighbors of `target_space` (target_space itself may be enemy-controlled under siege!)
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
    if is_friendly_power(t_sp["controller"]) and not t_sp["unrest"] and not has_enemy_pieces_in_space(t_sp):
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
                if port_sp not in visited_spaces and can_transit_space(decoded[port_sp]):
                    visited_spaces.add(port_sp)
                    q.append(("space", port_sp, path + [port_sp]))

    return {"hasLoc": False, "path": [], "reason": f"No legal Rule 12.1 LOC found from {target_space} to any friendly fortified home space."}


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

    def is_friendly(p: Optional[str]) -> bool:
        return bool(p and (p == canon_p or diplo.are_allied(canon_p, p)))

    def has_enemy_land(sp: dict) -> bool:
        return any(not is_friendly(u["owner"]) for u in sp["landUnits"]) or any(
            l.get("owner") and not is_friendly(l["owner"]) for l in sp["leaders"]
        )

    def can_use_space(sp: dict) -> bool:
        return is_friendly(sp["controller"]) and (not sp["unrest"]) and (not has_enemy_land(sp))

    # Determine which sea zones are blocked by ANY other major power's ships (in sea zone or bordering port)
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
            low = piece_display_name(p).lower()
            for mp in MAJOR_POWERS:
                if mp != canon_p and any(v in low for v in POWERS[mp]["variants"]):
                    sea_blockers.setdefault(sz, set()).add(f"{mp}@{sz}")
                    break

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

        # 1. Pure road BFS
        visited: Dict[str, List[str]] = {cap: [cap]}
        q: deque = deque([cap])
        while q:
            cur = q.popleft()
            for nxt in decoded[cur]["roads"]:
                if nxt in decoded and nxt not in visited and can_use_space(decoded[nxt]):
                    visited[nxt] = visited[cur] + [nxt]
                    q.append(nxt)

        # 2. One sea crossing from any land-reachable friendly port (then road BFS on the far side!)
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
                    # BFS across far-side roads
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


# ==================== March & Sail Planners ====================

UNIT_SPEC_TOKEN_RE = re.compile(r"^(?P<count>\d+)\s*(?P<kind>reg(?:ulars?)?|merc(?:enar(?:y|ies)|s)?|cav(?:alry)?|sq(?:dns?|uadron)?s?|cor(?:sair)?s?|ships?)$", re.IGNORECASE)


def parse_unit_spec(raw: str) -> Dict[str, int]:
    """Parse specs like '4reg,2merc,1cav' or '3 regular, 1 cavalry' into {'regular': 4, 'merc': 2, 'cavalry': 1}."""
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

    # Need to break a counter using the force pool so `want_count` and `leave_count` both have exact counters
    leave_count = total_avail - want_count
    pool_counters = _pool_power_land_counters(pool_pieces, power)
    # Build combined candidate pool (existing matching counters + pool counters)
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

    # Return unneeded origin counters to pool (resetting to Regular first if non-regular)
    for u in matching:
        if u["id"] not in keep_on_map_ids:
            if kind != "regular":
                reg_cmd = _flip_cmd_for_kind(u["count"], "regular")
                if reg_cmd:
                    pre_actions.append({"op": "command", "pieceId": u["id"], "command": reg_cmd, "actor": actor})
            pre_actions.append({"op": "move", "pieceId": u["id"], "map": "Land/Naval Units", "x": 100, "y": 100, "snap": False, "actor": actor})
            notes.append(f"Split: return {u['count']} {power} {kind} ({u['id']}) -> pool")

    # Pull any needed pool counters onto origin (flipping to target kind)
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
) -> dict:
    """
    Validate and build atomic move/split actions for a 1-step land march (`origin -> dest`).
    Checks adjacency (road=1 CP, pass=2 CP), formation command cap, Rule 13.4 fort bounce,
    Rule 15.3 breaking an active siege, and solo-leader auto-capture.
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

    # Pick leaders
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

    # Pick land units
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
            if kind not in ("regular", "mercenary", "cavalry"):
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
    errors: List[str] = []

    if moving_total > cap:
        warnings.append(
            f"Formation size {moving_total} exceeds command cap {cap} "
            f"({'leaders: ' + ', '.join(leader_name_list) if leader_name_list else 'no army leader (max 4)'}) — Rule 13.1!"
        )

    # Check if leaving an active siege at origin drops besiegers <= enemy garrison (Rule 15.3)
    src_enemies = sum(u["count"] for u in src_sp["landUnits"] if u["owner"] != canon_p and not diplo.are_allied(canon_p, u["owner"]))
    src_own_total = sum(u["count"] for u in own_units)
    leaving_own = src_own_total - moving_total
    if src_sp["fortified"] and src_sp["controller"] != canon_p and not diplo.are_allied(canon_p, src_sp["controller"]):
        if (src_enemies > 0 and leaving_own <= src_enemies) or (src_enemies == 0 and leaving_own == 0):
            warnings.append(
                f"Leaving {src} with {leaving_own} unit(s) vs {src_enemies} garrison BREAKS the siege (Rule 15.3)!"
            )

    # Check destination situation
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
        warnings.append(
            f"Solo leader(s) ({', '.join(leader_name_list)}) entering enemy-occupied {dst} would be AUTO-CAPTURED (Rule 13.1)!"
        )

    sl_active = ("Hapsburgs" in diplo.enemies_of("Protestant")) or ("Papacy" in diplo.enemies_of("Protestant"))
    if not sl_active:
        if canon_p == "Protestant":
            warnings.append("Rule 21.6: Protestant cannot move military units prior to Schmalkaldic League!")
        elif dst_sp["electorate"]:
            warnings.append(f"Rule 21.6: Units may not move into Electorate {dst} prior to Schmalkaldic League!")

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
        "errors": errors,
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
    # Validate naval adjacency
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

    # Gather own naval units & naval leaders in origin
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
                for pname, meta in POWERS.items():
                    if any(v in low for v in meta["variants"]):
                        if pname == canon_p:
                            kind = "corsair" if "corsair" in low else "squadron"
                            avail_ships.append({"id": p["id"], "owner": pname, "kind": kind, "name": disp})
                        break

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


# ==================== Combat, Assault & Piracy Calculators ====================

def _collect_side_forces(sp: dict, side_powers: Set[str]) -> dict:
    regulars = 0
    mercs = 0
    cavalry = 0
    leaders: List[dict] = []
    for u in sp["landUnits"]:
        if u["owner"] in side_powers:
            k = normalize_unit_kind(u["kind"])
            if k == "merc":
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

    # Legal defender retreat spaces (Rule 14.1: adjacent friendly/allied unrest-free space with NO enemy units, never attacker's origin)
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


def _naval_piece_owner(p: dict) -> Optional[str]:
    """Infer canonical owning power of a naval unit piece."""
    disp = piece_display_name(p)
    first = disp.split()[0] if disp.split() else ""
    ow = normalize_power(first)
    if ow:
        return ow
    low = disp.lower()
    for pname, meta in POWERS.items():
        if any(v in low for v in meta["variants"]):
            return pname
    return None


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


def _summarize_naval_forces(ships: List[dict], leaders: List[dict]) -> dict:
    squadrons = sum(1 for s in ships if s["kind"] == "squadron")
    corsairs = sum(1 for s in ships if s["kind"] == "corsair")
    best_battle = max((int(l["battle"]) for l in leaders), default=0)
    return {
        "squadrons": squadrons,
        "corsairs": corsairs,
        "total": squadrons + corsairs,
        "leaders": leaders,
        "bestBattle": best_battle,
    }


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
    # Also treat any minor power whose major controller is an enemy as enemy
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


def compute_naval_casualties(
    squadrons: int,
    corsairs: int,
    hits: int,
    *,
    is_loser: bool = False,
) -> dict:
    """
    Rule 16.2 Step 8 naval casualty breakdown:
    - Each 2 hits removes 1 naval squadron.
    - If hits remain after removing squadrons (or odd hit with corsairs present), each remaining hit removes 1 corsair.
    - An odd hit remaining against the losing side eliminates 1 extra squadron; odd hits against the winner are ignored.
    """
    sq_lost = min(squadrons, max(0, hits) // 2)
    rem_hits = max(0, hits) - 2 * sq_lost
    cor_lost = min(corsairs, rem_hits)
    rem_hits -= cor_lost
    if is_loser and rem_hits > 0 and sq_lost < squadrons:
        sq_lost += 1
        rem_hits = 0
    return {
        "squadronsLost": sq_lost,
        "corsairsLost": cor_lost,
        "ignoredHits": rem_hits,
    }


def compute_naval_battle(
    live_map: dict,
    map_json: dict,
    sea_zone: str,
    attacker: str,
    *,
    defender: Optional[str] = None,
    att_mod: int = 0,
    def_mod: int = 0,
) -> dict:
    """
    Compute Rule 16.2 Naval Combat dice, leader ratings, casualty rules, card hints, and legal retreats.
    Accepts a sea zone (normal naval combat) or port space (port naval combat: defender +1d6, attacker always retreats).
    """
    decoded, sea_pieces = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    sp_idx, sea_idx = build_space_lookup(map_json)
    sp_canon, sea_canon = resolve_space_name(sea_zone, sp_idx, sea_idx)
    if not sp_canon and not sea_canon:
        raise ValueError(f"Unknown sea zone or port '{sea_zone}'.")
    is_port = sp_canon is not None
    loc_name = sp_canon or sea_canon
    assert loc_name is not None

    att_p = normalize_power(attacker)
    if not att_p:
        raise ValueError(f"Unknown attacker '{attacker}'.")

    # Group minor allies with their major controller (Rule 16.2: Genoese/Venetian ally fights under major controller)
    att_powers = {att_p} | {mp for mp in MINOR_POWERS if diplo.major_controller(mp) == att_p}
    all_ships, all_leaders = _gather_naval_location(decoded, sea_pieces, loc_name, not is_port)

    # Identify enemy naval powers present (grouped by major controller)
    present_by_ctrl: Dict[str, Set[str]] = {}
    for item in all_ships + all_leaders:
        ow = item.get("owner")
        if not ow or ow in att_powers:
            continue
        ctrl_p = diplo.major_controller(ow) if ow in MINOR_POWERS else ow
        present_by_ctrl.setdefault(ctrl_p, set()).add(ow)
        present_by_ctrl[ctrl_p].add(ctrl_p)

    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []

    if defender:
        def_p = normalize_power(defender)
        if not def_p:
            raise ValueError(f"Unknown defender '{defender}'.")
        def_powers = {def_p} | {mp for mp in MINOR_POWERS if diplo.major_controller(mp) == def_p}
        primary_def = def_p
    else:
        enemies = diplo.enemies_of(att_p)
        at_war_present = [p for p in MAJOR_POWERS if p in present_by_ctrl and p in enemies]
        other_present = [p for p in sorted(present_by_ctrl) if p not in at_war_present]
        candidates = at_war_present or other_present
        if len(candidates) > 1:
            warnings.append(
                f"Rule 16.1 Step 7: Multiple enemy naval powers present ({', '.join(candidates)}); "
                "allied enemy stacks do NOT combine — pass `--defender <Power>` to resolve each individually."
            )
        primary_def = candidates[0] if candidates else (decoded[loc_name]["controller"] if is_port else None)
        def_powers = (
            ({primary_def} | {mp for mp in MINOR_POWERS if diplo.major_controller(mp) == primary_def})
            if primary_def
            else set()
        )

    att_ships = [s for s in all_ships if s["owner"] in att_powers]
    att_ldrs = [l for l in all_leaders if l.get("owner") in att_powers]
    def_ships = [s for s in all_ships if s["owner"] in def_powers]
    def_ldrs = [l for l in all_leaders if l.get("owner") in def_powers]

    att_f = _summarize_naval_forces(att_ships, att_ldrs)
    def_f = _summarize_naval_forces(def_ships, def_ldrs)

    if att_f["total"] == 0:
        violations.append(f"Rule 16.2: No {att_p} naval units found in {loc_name}.")
    if def_f["total"] == 0:
        violations.append(f"Rule 16.2: No enemy naval units found in {loc_name}.")
    if primary_def and primary_def != att_p and not diplo.are_at_war(att_p, primary_def):
        warnings.append(
            f"Rule 16.1: {att_p} and {primary_def} are NOT marked At War — naval combat only occurs between powers at war."
        )

    def_port_bonus = 1 if is_port else 0
    att_dice = max(1, (2 * att_f["squadrons"]) + att_f["corsairs"] + att_f["bestBattle"] + int(att_mod)) if att_f["total"] > 0 else 0
    def_dice = max(1, (2 * def_f["squadrons"]) + def_f["corsairs"] + def_f["bestBattle"] + def_port_bonus + int(def_mod)) if def_f["total"] > 0 else 0

    att_med_only = any(
        s["owner"] in ("Genoa", "Venice") for s in att_ships
    ) or any(norm_key(l["name"]) in ("andrea doria", "doria") for l in att_ldrs)
    def_med_only = any(
        s["owner"] in ("Genoa", "Venice") for s in def_ships
    ) or any(norm_key(l["name"]) in ("andrea doria", "doria") for l in def_ldrs)

    att_retreats = _legal_naval_retreats(decoded, sea_pieces, map_json, diplo, att_p, loc_name, is_port, has_med_only_unit=att_med_only)
    def_retreats = (
        []
        if is_port
        else (
            _legal_naval_retreats(decoded, sea_pieces, map_json, diplo, primary_def, loc_name, False, has_med_only_unit=def_med_only)
            if primary_def
            else []
        )
    )

    if is_port:
        notes.append("Rule 16.2 Port Naval Combat: defender gets +1 die; attacker must retreat to an enemy-free sea zone regardless of outcome.")
    else:
        notes.append("Rule 16.2 Sea Zone Naval Combat: squadrons=2d6, corsairs=1d6, defender +0 port die; 2 hits=1 squadron (odd hit removes extra squadron only on loser, or 1 corsair).")

    return {
        "location": loc_name,
        "seaZone": None if is_port else loc_name,
        "isPort": is_port,
        "attacker": att_p,
        "attPowers": sorted({s["owner"] for s in att_ships} | {att_p}),
        "defPowers": sorted({s["owner"] for s in def_ships} | ({primary_def} if primary_def else set())),
        "primaryDefender": primary_def,
        "attForces": att_f,
        "defForces": def_f,
        "attDice": att_dice,
        "defDice": def_dice,
        "attMod": int(att_mod),
        "defMod": int(def_mod),
        "defPortBonus": def_port_bonus,
        "tieWinner": "defender",
        "hitRule": "2 hits = 1 squadron (odd hit removes 1 extra squadron only on loser, or 1 corsair if Ottoman has corsairs); 1 hit = 1 corsair",
        "attRetreats": att_retreats,
        "defRetreats": def_retreats,
        "cardHints": {
            "preRoll": ["Arquebusiers (+2d6)"],
            "postRoll": ["Professional Rowers (+3d6)", "Janissaries (+4d6 if Ottoman)"],
        },
        "warnings": warnings,
        "validation": make_validation(violations, warnings, notes),
    }


def compute_assault(
    live_map: dict,
    map_json: dict,
    space_name: str,
    attacker: str,
    *,
    schmalkaldic_active: bool = True,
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

    loc = trace_loc(decoded, sea_pieces, map_json, att_p, sp_canon, diplo, schmalkaldic_active=schmalkaldic_active)
    if not loc["hasLoc"]:
        blockers.append(f"Rule 15.1 LOC failed: {loc['reason']}")

    att_powers = {att_p} | {p for p in POWERS if diplo.are_allied(att_p, p)}
    present_owners = {u["owner"] for u in sp["landUnits"]} | {l["owner"] for l in sp["leaders"] if l.get("owner")}
    def_powers = {p for p in present_owners if p not in att_powers}
    if not def_powers and sp["controller"] not in att_powers:
        def_powers = {sp["controller"]}

    # Port blockade check (Rule 15.1 — corsairs do NOT count for or against blockades!)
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
                low = piece_display_name(p).lower()
                for pname, meta in POWERS.items():
                    if any(v in low for v in meta["variants"]):
                        if pname in att_powers:
                            att_adj_sq += 1
                        elif pname in def_powers:
                            def_adj_sq += 1
                        break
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


# ==================== Pass Legality, VP Audit, New World & Sitrep Alerts ====================

def get_ruler_admin_rating(power: str, rulers: Dict[str, str], tables: Optional[dict] = None) -> Tuple[str, int]:
    """Return (ruler_name, admin_rating) for `power` from live Power Cards rulers + rules/tables.json."""
    tbl = tables if tables is not None else load_tables_json()
    pinfo = (tbl.get("powers") or {}).get(power) or {}
    rlist = pinfo.get("rulers") or []
    raw_ruler = rulers.get(power, "")
    matched = _match_ruler_entry(rlist, raw_ruler)
    if matched is None and rlist:
        matched = rlist[0]
    if matched:
        return str(matched.get("name") or raw_ruler or power), int(matched.get("admin", 0))
    return raw_ruler or power, 0


def check_pass_legality(
    power: str,
    hand_pieces: List[dict],
    rulers: Dict[str, str],
    tables: Optional[dict] = None,
    cards_by_num: Optional[Dict[int, dict]] = None,
    cards_by_title: Optional[Dict[str, dict]] = None,
) -> dict:
    """Rule 11 Pass legality: cannot pass with Home Card, Mandatory Event, or > Admin Rating cards."""
    if cards_by_num is None or cards_by_title is None:
        cards = load_cards_json()
        cards_by_num = {int(c["number"]): c for c in cards if c.get("number") is not None}
        cards_by_title = {norm_key(c["title"]): c for c in cards if c.get("title")}

    ruler_name, admin_rating = get_ruler_admin_rating(power, rulers, tables)
    reasons: List[str] = []
    home_cards: List[str] = []
    mandatory_cards: List[str] = []

    for p in hand_pieces:
        props = p.get("properties") or {}
        title = str(p.get("name") or p.get("basicName") or "?")
        meta = cards_by_title.get(norm_key(title))
        if meta is None:
            img = str(p.get("image") or "")
            m = re.search(r"HIS-(\d+)", img, re.IGNORECASE)
            if m:
                meta = cards_by_num.get(int(m.group(1)))
        cat = str((meta or {}).get("category") or "")
        if str(props.get("Home") or "") == "1" or cat == "Home":
            home_cards.append(title)
        elif cat == "Mandatory" or any("mandatory" in str(c.get("name", "")).lower() for c in (p.get("commands") or [])):
            mandatory_cards.append(title)

    if home_cards:
        reasons.append(f"Still holding Home Card ({', '.join(home_cards)})")
    if mandatory_cards:
        reasons.append(f"Still holding Mandatory Event ({', '.join(mandatory_cards)})")
    if len(hand_pieces) > admin_rating:
        reasons.append(f"Holding {len(hand_pieces)} card(s) > Admin Rating {admin_rating} ({ruler_name})")

    return {
        "power": power,
        "ruler": ruler_name,
        "adminRating": admin_rating,
        "handCount": len(hand_pieces),
        "legal": len(reasons) == 0,
        "reasons": reasons,
    }


def _keys_vp_for_power(power: str, key_count: int, tables: dict) -> int:
    chart = ((tables.get("powers") or {}).get(power) or {}).get("keysChart") or []
    best = 0
    for row in chart:
        if int(row.get("keys", 0)) <= key_count:
            best = int(row.get("vp", 0))
    return best


def _prot_track_vp(prot_spaces: int, tables: dict) -> Tuple[int, int]:
    """Return (papacy_vp, protestant_vp) for `prot_spaces` unrest-free Protestant spaces."""
    track = tables.get("protestantSpacesTrack") or []
    best = (15, 0)
    for row in track:
        if int(row.get("spaces", 0)) <= prot_spaces:
            best = (int(row.get("papacyVP", 0)), int(row.get("protestantVP", 0)))
    return best


def compute_vp_audit(state: dict, map_json: dict, tables: Optional[dict] = None) -> dict:
    """
    Recompute exact per-power VP breakdown from live board state (unrest-free Keys,
    Electorates, Protestant Spaces, English Protestant Spaces, Tracks, New World, Debaters,
    Bonus VP markers, Marital Status) and diff against VASSAL's GlobalProperties.
    Also evaluates immediate Military/Religious auto-wins, 25 VP standard win, and Turn 4+ Domination.
    """
    tbl = tables if tables is not None else load_tables_json()
    maps = state.get("maps") or {}
    live_map = maps.get("Map") or {}
    pc_map = maps.get("Power Cards") or {}
    rel_map = maps.get("Religion") or {}
    gp = state.get("globalProperties") or {}
    turn = int(((state.get("turn") or {}).get("turn")) or 1)

    decoded, _ = decode_spaces(live_map, map_json)
    rulers = extract_rulers(pc_map)

    # 1. Board space counts (excluding Unrest — Rule 12.4!)
    sl_active = str(gp.get("SLeague") or "no").strip().lower() not in ("", "no", "false", "0", "none")
    keys_clean: Counter = Counter()
    keys_unrest: Counter = Counter()
    prot_spaces_clean = 0
    prot_spaces_unrest = 0
    prot_eng_clean = 0
    prot_electorates_clean = 0
    haps_electorates_clean = 0

    for sp in decoded.values():
        if sp["key"]:
            if sp["unrest"]:
                keys_unrest[sp["controller"]] += 1
            else:
                keys_clean[sp["controller"]] += 1
        if sp["electorate"] and not sp["unrest"] and sp["controller"] == "Hapsburgs":
            haps_electorates_clean += 1
        if sp["christian"] and sp["religion"] == "Protestant":
            if sp["unrest"]:
                prot_spaces_unrest += 1
            else:
                prot_spaces_clean += 1
                if sp["home"] == "England":
                    prot_eng_clean += 1
                if sp["electorate"] and sp["controller"] == "Protestant":
                    prot_electorates_clean += 1

    # 2. Bonus VP markers on Power Cards (`<Power> Bonus VP` zones)
    bonus_vp: Counter = Counter()
    bonus_items: Dict[str, List[str]] = {p: [] for p in MAJOR_POWERS}
    bonus_zone_map = {
        "Ottoman Bonus VP": "Ottoman",
        "Hapsburg Bonus VP": "Hapsburgs",
        "English Bonus VP": "England",
        "French Bonus VP": "France",
        "Papacy Bonus VP": "Papacy",
        "Protestant Bonus VP": "Protestant",
    }
    for p in pc_map.get("pieces") or []:
        zn = str(p.get("zone") or "")
        owner = bonus_zone_map.get(zn)
        if not owner:
            continue
        bn = str(p.get("basicName") or p.get("name") or "").strip()
        if not bn:
            continue
        m_neg = re.search(r"(-\d+)\s*VP", bn, re.IGNORECASE)
        m_pos = re.search(r"(\d+)\s*VP", bn, re.IGNORECASE)
        val = 0
        if m_neg:
            val = int(m_neg.group(1))
        elif m_pos:
            val = int(m_pos.group(1))
        elif "bible complete" in bn.lower():
            val = 1
        elif "phony war" in bn.lower():
            val = -1
        elif "war winner 2" in bn.lower():
            val = 2
        elif "war winner 1" in bn.lower() or "war winner" in bn.lower():
            val = 1
        elif any(k in bn.lower() for k in ("edward", "elizabeth", "thomas more", "servetus", "gonzaga", "st. lawrence", "mississippi", "great lakes", "pacific", "maya")):
            val = 1
        elif any(k in bn.lower() for k in ("amazon", "aztec", "inca")):
            val = 2
        elif "circumnav" in bn.lower():
            val = 3
        bonus_vp[owner] += val
        bonus_items[owner].append(f"{bn}({val:+d})")

    # 3. Completed Bibles (if not already in Bonus VP zone)
    bibles_gp_vp = 0
    for lang in ("German", "English", "French"):
        if int(gp.get(f"{lang}BibleCP") or 0) >= 10:
            if not any(f"{lang.lower()} bible" in x.lower() for x in bonus_items["Protestant"]):
                bibles_gp_vp += 1

    # 4. New World VP from GlobalProperties (if not already counted in Bonus VP zone)
    nw_vp: Counter = Counter()
    nw_checks = [
        ("AmazonDiscovery", 2, "amazon"),
        ("PacificDiscovery", 1, "pacific"),
        ("CircumnavDiscovery", 3, "circumnav"),
        ("MississippiDiscovery", 1, "mississippi"),
        ("GreatLakesDiscovery", 1, "great lakes"),
        ("StLawrenceDiscovery", 1, "st. lawrence"),
        ("AztecsConquered", 2, "aztec"),
        ("IncaConquered", 2, "inca"),
        ("MayaConquered", 1, "maya"),
    ]
    for prop_name, val, kw in nw_checks:
        raw = str(gp.get(prop_name) or "none").strip()
        p_owner = normalize_power(raw)
        if p_owner and p_owner in MAJOR_POWERS:
            if not any(kw in x.lower() for x in bonus_items[p_owner]):
                nw_vp[p_owner] += val

    # 5. Burnt / Disgraced debaters on Religion map
    burnt_vp = 0
    disgraced_vp = 0
    for p in rel_map.get("pieces") or []:
        loc = str(p.get("location") or "").lower()
        props = p.get("properties") or {}
        if "DebateVal" not in props:
            continue
        val = int(props.get("DebateVal") or 0)
        if "burn" in loc:
            burnt_vp += val
        elif "disgrac" in loc:
            disgraced_vp += val

    pap_track_vp, prot_track_vp = _prot_track_vp(prot_spaces_clean, tbl)
    breakdown: Dict[str, dict] = {}
    drifts: List[str] = []

    for power in MAJOR_POWERS:
        parts: Dict[str, int] = {}
        if power != "Protestant":
            parts["keys"] = _keys_vp_for_power(power, keys_clean[power], tbl)
        if power == "Ottoman":
            parts["piracy"] = int(gp.get("PiracyVP") or 0)
        elif power == "Hapsburgs":
            # Rule 23.2: 1 VP per unrest-free Hapsburg-controlled Electorate after Schmalkaldic League
            if sl_active and haps_electorates_clean:
                parts["electorates"] = haps_electorates_clean
        elif power == "England":
            parts["protEng"] = prot_eng_clean // 2
            if gp.get("EdwardBorn") and not any("edward" in x.lower() for x in bonus_items["England"]):
                parts["heir"] = 5
            elif gp.get("ElizabethBorn") and not any("elizabeth" in x.lower() for x in bonus_items["England"]):
                parts["heir"] = 2
        elif power == "France":
            parts["chateaux"] = int(gp.get("ChateauxVP") or 0)
        elif power == "Papacy":
            parts["catholicTrack"] = pap_track_vp
            parts["stPeters"] = int(gp.get("StPetersVP") or 0)
            if burnt_vp:
                parts["burntDebaters"] = burnt_vp
        elif power == "Protestant":
            parts["protTrack"] = prot_track_vp
            # Rule 23.2: 2 VP per unrest-free Electorate under both Protestant religion & political control
            parts["electorates"] = 2 * prot_electorates_clean
            if bibles_gp_vp:
                parts["bibles"] = bibles_gp_vp
            if disgraced_vp:
                parts["disgracedDebaters"] = disgraced_vp

        if nw_vp[power]:
            parts["newWorld"] = nw_vp[power]
        if bonus_vp[power]:
            parts["bonusMarkers"] = bonus_vp[power]

        computed = sum(parts.values())
        vassal_val = int(gp.get(POWERS[power]["vpProp"]) or 0)
        diff = computed - vassal_val
        if diff != 0:
            drifts.append(
                f"{power}: computed={computed} vs VASSAL {POWERS[power]['vpProp']}={vassal_val} (diff={diff:+d})"
            )

        breakdown[power] = {
            "computed": computed,
            "vassal": vassal_val,
            "diff": diff,
            "keysClean": keys_clean[power],
            "keysUnrest": keys_unrest[power],
            "parts": parts,
            "bonusItems": bonus_items[power],
            "ruler": rulers.get(power, ""),
        }

    # Check victory triggers (Rule 23)
    victory_alerts: List[str] = []
    auto_win_keys = {"Ottoman": 11, "Hapsburgs": 14, "England": 9, "France": 11, "Papacy": 7}
    for p, thresh in auto_win_keys.items():
        if keys_clean[p] >= thresh:
            victory_alerts.append(f"IMMEDIATE MILITARY AUTO-WIN: {p} holds {keys_clean[p]}/{thresh} unrest-free Keys!")
    if prot_spaces_clean >= 50:
        victory_alerts.append(f"IMMEDIATE RELIGIOUS AUTO-WIN: Protestant holds {prot_spaces_clean}/50 unrest-free spaces!")

    ranked = sorted(MAJOR_POWERS, key=lambda p: (-breakdown[p]["computed"], p))
    top_p, second_p = ranked[0], ranked[1]
    lead = breakdown[top_p]["computed"] - breakdown[second_p]["computed"]
    if breakdown[top_p]["computed"] >= 25:
        victory_alerts.append(f"STANDARD VICTORY (25+ VP): {top_p} at {breakdown[top_p]['computed']} VP!")
    if turn >= 4 and lead >= 5:
        victory_alerts.append(f"DOMINATION VICTORY (Turn {turn} >= 4, +{lead} VP lead): {top_p} ({breakdown[top_p]['computed']}) over {second_p} ({breakdown[second_p]['computed']})!")

    gp_prot = int(gp.get("ProtestantSpaces") or 0)
    if gp_prot != prot_spaces_clean:
        drifts.append(f"ProtestantSpaces: unrest-free board count={prot_spaces_clean} (unrest={prot_spaces_unrest}) vs VASSAL={gp_prot}")

    return {
        "turn": turn,
        "sLeagueActive": sl_active,
        "protSpacesClean": prot_spaces_clean,
        "protSpacesUnrest": prot_spaces_unrest,
        "protElectoratesClean": prot_electorates_clean,
        "hapsElectoratesClean": haps_electorates_clean,
        "breakdown": breakdown,
        "drifts": drifts,
        "victoryAlerts": victory_alerts,
    }


def _match_nw_table_row(rows: List[dict], total: int) -> str:
    for r in rows:
        spec = str(r.get("roll") or "").strip().lower()
        if spec.endswith("+"):
            if total >= int(spec[:-1]):
                return str(r.get("result") or "")
        elif "or less" in spec:
            num = int(spec.split()[0])
            if total <= num:
                return str(r.get("result") or "")
        elif "-" in spec:
            lo, hi = [int(x.strip()) for x in spec.split("-", 1)]
            if lo <= total <= hi:
                return str(r.get("result") or "")
        elif spec.isdigit() and total == int(spec):
            return str(r.get("result") or "")
    return "(no table match)"


def _nw_match_piece_cmd(candidates: List[str], piece_commands: Optional[List[str]]) -> Optional[str]:
    """Match a desired New World VASSAL right-click command against live enabled commands."""
    if not piece_commands:
        return None
    norm_cmds = [(norm_key(c), c) for c in piece_commands if c]
    for cand in candidates:
        ck = norm_key(cand)
        for nk, raw in norm_cmds:
            if nk == ck:
                return raw
    for cand in candidates:
        ck = norm_key(cand)
        for nk, raw in norm_cmds:
            if ck and (ck in nk or nk in ck):
                return raw
    return None


def resolve_new_world_outcome(
    kind: str,
    total: int,
    claimed: Set[str],
    piece_commands: Optional[List[str]] = None,
    tables: Optional[dict] = None,
) -> dict:
    """
    Evaluate Rule 20.2 / 20.3 New World tables with exact cascade over already-claimed
    discoveries/conquests and live VASSAL command resolution.
    """
    tbl = tables if tables is not None else load_tables_json()
    nw_tbl = tbl.get("newWorld") or {}

    if kind == "exploration":
        if total <= 4:
            return {
                "status": "lost",
                "summary": "Explorer is lost at sea (remove from game)",
                "command": _nw_match_piece_cmd(["Lost at Sea"], piece_commands) or "Lost at Sea",
                "choice": False,
                "claimedProp": None,
                "vp": 0,
            }
        if total <= 6:
            return {
                "status": "none",
                "summary": "No new discovery (return explorer to pool)",
                "command": None,
                "choice": False,
                "claimedProp": None,
                "vp": 0,
            }
        ladder = [
            (9, "MississippiDiscovery", "Mississippi River", 1, ["Mississippi River"]),
            (8, "GreatLakesDiscovery", "Great Lakes", 1, ["Great Lakes"]),
            (7, "StLawrenceDiscovery", "St. Lawrence River", 1, ["St. Lawrence River", "St Lawrence River"]),
        ]
        if total <= 9:
            for req, prop_k, label, vp, aliases in ladder:
                if req <= total and prop_k not in claimed:
                    casc = " [cascaded]" if req < total else ""
                    return {
                        "status": "discovery",
                        "summary": f"{label} (+{vp} VP){casc}",
                        "command": _nw_match_piece_cmd(aliases, piece_commands) or aliases[0],
                        "choice": False,
                        "claimedProp": prop_k,
                        "vp": vp,
                    }
            return {
                "status": "none",
                "summary": "No unclaimed discovery at or below roll (return explorer to pool)",
                "command": None,
                "choice": False,
                "claimedProp": None,
                "vp": 0,
            }
        # 10+: Explorer choice (Rule 20.2)
        options: List[dict] = []
        if "CircumnavDiscovery" not in claimed:
            ps_unclaimed = "PacificDiscovery" not in claimed
            ps_vp = " (+1 VP)" if ps_unclaimed else " (0 VP, Pacific Strait already claimed)"
            options.append({
                "label": f"Pacific Strait{ps_vp} & attempt Circumnavigation",
                "command": (_nw_match_piece_cmd(["Pacific Strait"], piece_commands) or "Pacific Strait") if ps_unclaimed else None,
                "circumnavigate": True,
                "claimedProp": "PacificDiscovery" if ps_unclaimed else None,
            })
        if "AmazonDiscovery" not in claimed:
            options.append({
                "label": "Amazon River (+2 VP)",
                "command": _nw_match_piece_cmd(["Amazon River"], piece_commands) or "Amazon River",
                "circumnavigate": False,
                "claimedProp": "AmazonDiscovery",
            })
        for _req, prop_k, label, vp, aliases in ladder:
            if prop_k not in claimed:
                options.append({
                    "label": f"{label} (+{vp} VP)",
                    "command": _nw_match_piece_cmd(aliases, piece_commands) or aliases[0],
                    "circumnavigate": False,
                    "claimedProp": prop_k,
                })
        opt_str = "; ".join(f"({i + 1}) {o['label']}" for i, o in enumerate(options)) or "all discoveries already claimed"
        return {
            "status": "choice",
            "summary": f"10+ CHOICE: {opt_str}",
            "command": None,
            "choice": True,
            "choices": options,
            "claimedProp": None,
            "vp": 0,
        }

    if kind == "conquest":
        if total <= 6:
            return {
                "status": "killed",
                "summary": "Conquistador/marker killed by natives (remove from game)",
                "command": _nw_match_piece_cmd(["Killed by Natives"], piece_commands) or "Killed by Natives",
                "choice": False,
                "claimedProp": None,
                "vp": 0,
            }
        if total <= 8:
            return {
                "status": "none",
                "summary": "No conquest (return marker to pool)",
                "command": None,
                "choice": False,
                "claimedProp": None,
                "vp": 0,
            }
        conq_ladder = [
            (11, "IncaConquered", "Inca", 2, ["Inca", "Incas"]),
            (10, "AztecsConquered", "Aztecs", 2, ["Aztecs", "Aztec"]),
            (9, "MayaConquered", "Maya", 1, ["Maya"]),
        ]
        cap_roll = min(total, 11)
        for req, prop_k, label, vp, aliases in conq_ladder:
            if req <= cap_roll and prop_k not in claimed:
                casc = " [cascaded]" if req < cap_roll else ""
                return {
                    "status": "conquest",
                    "summary": f"{label} (+{vp} VP){casc}",
                    "command": _nw_match_piece_cmd(aliases, piece_commands) or aliases[0],
                    "choice": False,
                    "claimedProp": prop_k,
                    "vp": vp,
                }
        return {
            "status": "none",
            "summary": "No unclaimed conquest at or below roll (return marker to pool)",
            "command": None,
            "choice": False,
            "claimedProp": None,
            "vp": 0,
        }

    # Circumnavigation (Rule 20.2)
    row_txt = _match_nw_table_row(nw_tbl.get("circumnavigationTable") or [], total)
    if total >= 12:
        return {
            "status": "circumnavigated_card",
            "summary": row_txt,
            "command": _nw_match_piece_cmd(["Circumnavigates!", "Circumnavigates"], piece_commands) or "Circumnavigates",
            "choice": False,
            "drawCard": True,
            "claimedProp": "CircumnavDiscovery",
            "vp": 3,
        }
    if total >= 10:
        return {
            "status": "circumnavigated",
            "summary": row_txt,
            "command": _nw_match_piece_cmd(["Circumnavigates!", "Circumnavigates"], piece_commands) or "Circumnavigates",
            "choice": False,
            "drawCard": False,
            "claimedProp": "CircumnavDiscovery",
            "vp": 3,
        }
    return {
        "status": "lost",
        "summary": f"{row_txt} (failed — explorer lost; leave on Pacific Strait if he claimed it, else Lost at Sea)",
        "command": _nw_match_piece_cmd(["Lost at Sea"], piece_commands) or "Lost at Sea",
        "choice": False,
        "drawCard": False,
        "claimedProp": None,
        "vp": 0,
    }


def compute_new_world_plan(
    state: dict,
    tables: Optional[dict] = None,
    commands_by_id: Optional[Dict[str, List[str]]] = None,
) -> dict:
    """
    Scan live Map for Phase 8 New World expeditions (`Crossing Atlantic`), available
    Explorer/Conquistador pools (`Seville` / `Corunna`), colonies, modifiers, and claimed items.
    Detects `-1 Uncharted` from VASSAL's enabled `'Charts Available'` right-click command.
    """
    tbl = tables if tables is not None else load_tables_json()
    nw_tbl = tbl.get("newWorld") or {}
    live_map = (state.get("maps") or {}).get("Map") or {}
    gp = state.get("globalProperties") or {}
    cmds_lookup = commands_by_id or {}

    nw_powers = ("Hapsburgs", "England", "France")
    explorers_tbl = nw_tbl.get("explorers") or {}
    conq_tbl = nw_tbl.get("conquistadors") or {}

    exp_name_map: Dict[str, Tuple[str, str, int]] = {}
    for mp in nw_powers:
        for nm, val in (explorers_tbl.get(mp) or {}).items():
            if norm_key(nm) != "cabot":
                exp_name_map[norm_key(nm)] = (mp, nm, int(val))

    conq_name_map: Dict[str, Tuple[str, str, int]] = {}
    for mp in nw_powers:
        for nm, val in (conq_tbl.get(mp) or {}).items():
            conq_name_map[norm_key(nm)] = (mp, nm, int(val))

    def _piece_owner(p: dict, low_text: str) -> Optional[str]:
        nat = str((p.get("properties") or {}).get("Nationality") or "").strip()
        if nat:
            np = normalize_power(nat)
            if np in nw_powers:
                return np
        for mp in nw_powers:
            if any(v in low_text for v in POWERS[mp]["variants"]):
                return mp
        return None

    def _piece_cmds(p: dict) -> List[str]:
        pid = p.get("id")
        if pid and pid in cmds_lookup:
            return list(cmds_lookup[pid])
        return [str(c.get("name") or "") for c in (p.get("commands") or []) if isinstance(c, dict) and c.get("name")]

    explorations: List[dict] = []
    conquests: List[dict] = []
    colonies: List[dict] = []
    modifiers: List[str] = []
    available_explorers: Dict[str, List[dict]] = {p: [] for p in nw_powers}
    available_conquistadors: Dict[str, List[dict]] = {p: [] for p in nw_powers}
    cabot_pieces: Dict[str, dict] = {}
    all_explorer_pieces: List[dict] = []

    for p in live_map.get("pieces") or []:
        if p.get("deck"):
            continue
        zn = str(p.get("zone") or "")
        loc = str(p.get("location") or "")
        bn = str(p.get("basicName") or p.get("name") or "")
        nm = str(p.get("name") or bn)
        low = f"{bn} {nm}".lower()
        nk_bn = norm_key(bn)
        nk_nm = norm_key(nm)
        cmds = _piece_cmds(p)

        # Index every Explorer piece anywhere on Map (for `--circumnavigate` piece lookup)
        exp_hit = exp_name_map.get(nk_bn) or exp_name_map.get(nk_nm)
        if exp_hit:
            epwr, ecanon, erat = exp_hit
            all_explorer_pieces.append({
                "name": ecanon,
                "displayName": nm,
                "power": epwr,
                "rating": erat,
                "id": p["id"],
                "location": loc,
                "zone": zn,
                "commands": cmds,
            })
        elif "cabot" in low:
            cpwr = _piece_owner(p, low)
            if cpwr:
                entry = {
                    "name": "Cabot",
                    "displayName": nm,
                    "power": cpwr,
                    "rating": 1,
                    "id": p["id"],
                    "location": loc,
                    "zone": zn,
                    "commands": cmds,
                }
                all_explorer_pieces.append(entry)
                if loc in ("Seville", "Corunna"):
                    cabot_pieces[cpwr] = entry

        if zn == "Crossing Atlantic" or loc == "Crossing Atlantic":
            if nk_bn == "crossing atlantic":
                continue
            owner = _piece_owner(p, low)
            if any(k in low for k in ("smallpox", "mercator")):
                modifiers.append(f"{bn}@{zn or loc}")
            elif "explor" in low or "cabot" in low or exp_hit:
                charts_cmd = next((c for c in cmds if "charts available" in c.lower()), None)
                uncharted = bool(charts_cmd) or ("uncharted" in low) or ("-1" in low)
                is_cabot = "cabot" in low
                item: Dict[str, Any] = {
                    "power": (exp_hit[0] if exp_hit else owner) or "?",
                    "name": nm,
                    "basicName": bn,
                    "id": p["id"],
                    "uncharted": uncharted,
                    "chartsCmd": charts_cmd,
                    "isCabot": is_cabot,
                    "commands": cmds,
                }
                if exp_hit:
                    item["drawnExplorer"] = exp_hit[1]
                    item["drawnRating"] = exp_hit[2]
                    item["explorerPieceId"] = p["id"]
                elif is_cabot:
                    item["drawnExplorer"] = "Cabot"
                    item["drawnRating"] = 1
                    item["explorerPieceId"] = p["id"]
                explorations.append(item)
            elif "conquest" in low or (nk_bn in conq_name_map or nk_nm in conq_name_map):
                conq_hit = conq_name_map.get(nk_bn) or conq_name_map.get(nk_nm)
                c_owner = (conq_hit[0] if conq_hit else owner) or "?"
                item = {
                    "power": c_owner,
                    "name": nm,
                    "basicName": bn,
                    "id": p["id"],
                    "commands": cmds,
                }
                if conq_hit and (c_owner != "Hapsburgs" or "conquest" not in low):
                    item["drawnConquistador"] = conq_hit[1]
                    item["drawnRating"] = conq_hit[2]
                    item["conqPieceId"] = p["id"]
                elif c_owner in ("England", "France"):
                    item["drawnConquistador"] = f"{'English' if c_owner == 'England' else 'French'} Conquest"
                    item["drawnRating"] = 0
                    item["conqPieceId"] = p["id"]
                conquests.append(item)
        elif loc in ("Seville", "Corunna"):
            if exp_hit:
                epwr, ecanon, erat = exp_hit
                available_explorers[epwr].append({
                    "name": ecanon,
                    "displayName": nm,
                    "power": epwr,
                    "rating": erat,
                    "id": p["id"],
                    "location": loc,
                    "commands": cmds,
                })
            else:
                conq_hit = conq_name_map.get(nk_bn) or conq_name_map.get(nk_nm)
                if conq_hit:
                    cpwr, ccanon, crat = conq_hit
                    available_conquistadors[cpwr].append({
                        "name": ccanon,
                        "displayName": nm,
                        "power": cpwr,
                        "rating": crat,
                        "id": p["id"],
                        "location": loc,
                        "commands": cmds,
                    })
        elif zn == "Colonies" and bn and bn not in ("France", "England", "Hapsburg"):
            colonies.append({"name": nm, "basicName": bn, "location": loc, "id": p["id"]})
        elif zn == "Galleons" and bn:
            modifiers.append(f"Galleons:{bn}")

    for mp in nw_powers:
        available_explorers[mp].sort(key=lambda x: (-x["rating"], x["name"], x["id"]))
        available_conquistadors[mp].sort(key=lambda x: (-x["rating"], x["name"], x["id"]))

    claimed_discoveries = {
        k: gp.get(k) for k in ("AmazonDiscovery", "PacificDiscovery", "CircumnavDiscovery", "MississippiDiscovery", "GreatLakesDiscovery", "StLawrenceDiscovery")
        if str(gp.get(k) or "none").lower() != "none"
    }
    claimed_conquests = {
        k: gp.get(k) for k in ("AztecsConquered", "IncaConquered", "MayaConquered")
        if str(gp.get(k) or "none").lower() != "none"
    }

    return {
        "explorations": explorations,
        "conquests": conquests,
        "colonies": colonies,
        "modifiers": modifiers,
        "availableExplorers": available_explorers,
        "availableConquistadors": available_conquistadors,
        "cabotPieces": cabot_pieces,
        "explorerPieces": all_explorer_pieces,
        "claimedDiscoveries": claimed_discoveries,
        "claimedConquests": claimed_conquests,
        "tables": nw_tbl,
    }


def compute_sitrep_alerts(
    power: str,
    hand_pieces: List[dict],
    forces: dict,
    rulers: Dict[str, str],
    runtime: Optional[dict] = None,
    religion_map: Optional[dict] = None,
    tables: Optional[dict] = None,
) -> List[str]:
    """Generate compact, high-signal alerts for `./his sitrep`."""
    alerts: List[str] = []
    if hand_pieces:
        pass_chk = check_pass_legality(power, hand_pieces, rulers, tables=tables)
        if not pass_chk["legal"]:
            alerts.append("Cannot pass yet: " + "; ".join(pass_chk["reasons"]))
        else:
            alerts.append(f"Passing legal ({pass_chk['handCount']} <= Admin {pass_chk['adminRating']})")
    else:
        alerts.append("Hand empty (auto-pass in Action Phase)")

    if forces.get("sieges"):
        alerts.append("Sieges: " + ", ".join(forces["sieges"]))
    if forces.get("unrestSpaces"):
        alerts.append("Home Unrest: " + ", ".join(forces["unrestSpaces"]))

    if power in ("Papacy", "Protestant") and religion_map:
        uncomm = []
        for p in religion_map.get("pieces") or []:
            props = p.get("properties") or {}
            if "DebateVal" not in props or str(p.get("location") or "") == "offboard":
                continue
            rel = str(props.get("Religion") or "")
            is_mine = (power == "Papacy" and rel == "Catholic") or (power == "Protestant" and rel != "Catholic")
            if is_mine and not str(props.get("Commitment") or p.get("name") or "").lower().startswith("comm"):
                uncomm.append(f"{p.get('basicName')}({props.get('DebateVal')})")
        if uncomm:
            alerts.append(f"Uncommitted debaters ({len(uncomm)}): {', '.join(uncomm[:8])}")

    imp = (runtime or {}).get("impulse") or {}
    if imp.get("power") == power and (imp.get("card") or imp.get("cpSpent")):
        bud = imp.get("cpBudget")
        spent = int(imp.get("cpSpent") or 0)
        rem_s = f", {bud - spent} left" if bud is not None else ""
        alerts.append(f"Impulse ledger: card={imp.get('card') or '?'} | CP spent={spent}/{bud if bud is not None else '?'}{rem_s}")

    return alerts


# ==================== Unified Post-Hoc Validation ====================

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
    imp = (runtime or {}).get("impulse") or {}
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
    sl_active: bool = True,
) -> dict:
    """Post-hoc Rule 12 / Rule 21.6 validation for recruiting/adding units to a space."""
    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    p = normalize_power(power) or power
    k = normalize_unit_kind(unit_kind) or unit_kind

    if count <= 0:
        return make_validation(notes=["removal / casualty adjustment"])

    if not sl_active and p == "Protestant" and k in ("regular", "mercenary", "cavalry", "squadron", "corsair"):
        violations.append("Rule 21.6: Protestant cannot build military units prior to Schmalkaldic League.")
    if p == "Ottoman" and k == "mercenary":
        violations.append("Rule 12: Ottoman cannot build mercenaries (use cavalry or regulars).")
    if p != "Ottoman" and k in ("cavalry", "corsair"):
        violations.append(f"Rule 12: Only Ottoman can build {k} units.")

    if sp is None:
        violations.extend(validate_cp_posthoc(runtime, p))
        return make_validation(violations, warnings, notes)

    sp_name = sp["name"]
    ctrl = sp["controller"]
    is_ally_minor = bool(diplo and ctrl in MINOR_POWERS and diplo.major_controller(ctrl) == p)
    if ctrl != p and not is_ally_minor:
        violations.append(f"Rule 12: Cannot build in {sp_name} — controlled by {ctrl}, not {p}.")
    if sp["unrest"]:
        violations.append(f"Rule 12: Cannot build in {sp_name} while space is in UNREST.")

    # Besieged check (enemy land units present)
    enemy_land = [
        u for u in sp["landUnits"]
        if u["owner"] != p and not (diplo and diplo.are_allied(p, u["owner"]))
    ]
    if enemy_land:
        e_owners = ", ".join(sorted({u["owner"] for u in enemy_land}))
        violations.append(f"Rule 12: Cannot build in {sp_name} while enemy units ({e_owners}) are present / besieging.")

    if k in ("regular", "cavalry", "squadron", "corsair"):
        home = sp["home"]
        home_ok = (home == p) or (home in MINOR_POWERS and diplo and diplo.major_controller(home) == p)
        if not home_ok:
            violations.append(f"Rule 12: {k.title()}s must be built in a friendly controlled HOME space ({sp_name} is {home} home).")
    if k in ("squadron", "corsair") and not sp["ports"]:
        violations.append(f"Rule 12: {k.title()}s can only be built in a port ({sp_name} is not a port).")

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
    sl_active: bool = True,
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

    # Land move checks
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

        if not sl_active:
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

    # Naval move checks
    if (naval_total > 0 or naval_leaders):
        if dest_sea == "Atlantic Ocean":
            if any(norm_key(l) in ("andrea doria", "doria") for l in naval_leaders):
                violations.append("Rule 16.1: Andrea Doria / Genoese / Venetian naval units may NEVER enter the Atlantic Ocean.")
        if dest_space and dest_space in decoded:
            dst_sp = decoded[dest_space]
            if not dst_sp["ports"]:
                violations.append(f"Rule 16.1: Naval units moved to non-port space {dest_space}.")
            ctrl = dst_sp["controller"]
            if ctrl != p and ctrl not in eff_diplo.allies_of(p):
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
        warnings.append(f"Card '{title}' has category '{raw_cat}', not Mandatory.")
    elif mode_low == "discard":
        if cat == "home":
            violations.append(f"Rule 11: Home card '{title}' cannot be voluntarily discarded in Action Phase.")
        elif cat == "mandatory":
            warnings.append(
                f"Mandatory Event '{title}' discarded — valid only if forced/random discard or post-turn excess."
            )
    elif mode_low == "combat" and cat and cat not in ("combat", "home"):
        warnings.append(f"Card '{title}' ({raw_cat}) played via `--as combat`.")
    elif mode_low == "response" and cat and cat not in ("response", "home"):
        warnings.append(f"Card '{title}' ({raw_cat}) played via `--as response`.")
    elif mode_low == "event" and cat == "mandatory":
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
    if (attacker or {}).get("committed"):
        violations.append(f"Rule 18.5: Attacking debater '{att_name}' must be uncommitted.")
    if (attacker or {}).get("excommunicated"):
        violations.append(f"Rule 18.5: Excommunicated debater '{att_name}' cannot initiate a debate.")
    if (defender or {}).get("excommunicated") and z_norm != "german":
        violations.append("Rule 21.1: Excommunicated Luther can only substitute in German zone debates.")

    expected_rel = {"german": "Lutheran", "french": "Calvinist", "english": "Anglican"}.get(z_norm)
    if p == "Papacy" and expected_rel and (defender or {}).get("religion") and defender.get("religion") != expected_rel:
        violations.append(f"Rule 18.5: Defender '{def_name}' ({defender.get('religion')}) does not match {lang_zone} zone ({expected_rel}).")
    elif p == "Protestant" and (defender or {}).get("religion") and defender.get("religion") != "Catholic":
        violations.append(f"Rule 18.5: Papal defender '{def_name}' must be Catholic.")

    for deb in (attacker or {}, defender or {}):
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
            warnings.append("Rule 16.4: Global property BarbaryPirates is False — verify Barbary Pirates event was played.")

    # Check Piracy markers on live_map (Rule 16.4: max 4/turn, max 1/sea zone/turn)
    piracy_markers = 0
    for pc in (live_map or {}).get("pieces") or []:
        if pc.get("deck"):
            continue
        disp = piece_display_name(pc).lower()
        bn = str(pc.get("basicName") or "").lower()
        if ("piracy" in disp or "piracy" in bn) and "haven" not in disp and "haven" not in bn:
            piracy_markers += 1
    if piracy_markers > 4:
        warnings.append(f"Rule 16.4: {piracy_markers} Piracy markers on Map (max 4 per turn).")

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
            warnings.append(f"Rule 9.2: {a} and {b} are currently At War — must make peace before/when forming an alliance.")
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
            warnings.append(f"Rule 9.6: {a} and {b} are currently Allied — cannot declare war on a current ally.")
        for mp in (a, b):
            if mp in MINOR_POWERS:
                maj = diplo.major_controller(mp)
                if maj != mp:
                    warnings.append(f"Rule 9.6: {mp} is allied to {maj} — DOW must target {maj} instead.")
    elif m == "clear":
        if sl_active and "Protestant" in pair and ("Hapsburgs" in pair or "Papacy" in pair):
            warnings.append(f"Rule 9.1 / 9.3: Protestant may never end wars with Hapsburgs or Papacy triggered by Schmalkaldic League.")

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


# ==================== Deploy (Spring / Winter), Build, Intercept / Avoid ====================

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
    sl_active: bool = True,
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
            if kind not in ("regular", "mercenary", "cavalry"):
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

    if not sl_active:
        if canon_p == "Protestant":
            violations.append("Rule 21.6: Protestant cannot move military units prior to Schmalkaldic League.")
        elif dst_sp["electorate"]:
            violations.append(f"Rule 21.6: Cannot deploy into Electorate {dst} prior to Schmalkaldic League.")

    if not winter:
        # Rule 10 Spring Deployment checks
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
                    # Reconstruct shortest friendly land path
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
        # Rule 19.3 Winter Return checks
        if not space_is_fortified(dst_sp):
            violations.append(f"Rule 19.3: Winter return destination {dst} is NOT fortified.")
        if dst_sp["controller"] not in allies and not ((not sl_active) and canon_p == "Protestant" and dst_sp["electorate"] and dst_sp["religion"] == "Protestant"):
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
    sl_active: bool = True,
) -> dict:
    """
    CP-aware recruitment planner supporting multi-type unit specs (e.g. `2reg,1merc` or `1sqdn`).
    Tracks pool IDs across types so no counter is double-allocated, computes Rule 12 CP cost,
    and attaches full post-hoc build validation.
    """
    canon_p = normalize_power(power)
    if not canon_p or canon_p not in POWERS:
        raise ValueError(f"Unknown power '{power}'.")
    eff_actor = actor or canon_p

    decoded, _ = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    sp_idx, _ = build_space_lookup(map_json)
    canon_sp, _ = resolve_space_name(space_name, sp_idx)
    if not canon_sp:
        raise ValueError(f"Unknown space '{space_name}'.")
    sp = decoded[canon_sp]
    spec = parse_unit_spec(unit_spec)
    if not spec:
        raise ValueError("Provide --units e.g. '2reg,1merc' or '1sqdn'.")

    dest_payload = {"map": "Map", "region": sp["vassalRegion"]}
    rem_pool = list(pool_pieces)
    all_actions: List[dict] = []
    built_items: List[dict] = []
    total_cp = 0
    all_violations: List[str] = []
    all_warnings: List[str] = []
    all_notes: List[str] = []

    for kind, cnt in spec.items():
        val = validate_build_posthoc(sp, canon_p, kind, cnt, diplo=diplo, sl_active=sl_active)
        for v in val["violations"]:
            if v not in all_violations:
                all_violations.append(v)
        for w in val["warnings"]:
            if w not in all_warnings:
                all_warnings.append(w)

        plan = plan_unit_adjustment(
            sp,
            None,
            rem_pool,
            canon_p,
            kind,
            cnt,
            dest_payload=dest_payload,
            actor=eff_actor,
            commands_by_id=commands_by_id,
        )
        # Remove allocated pool piece IDs so subsequent unit types in same `--units` don't collide
        used_ids = {a["pieceId"] for a in plan["actions"] if a.get("op") == "move" and a.get("map") == "Map"}
        rem_pool = [pc for pc in rem_pool if pc.get("id") not in used_ids]
        cp_cost = UNIT_BUILD_COSTS.get(kind, 2) * cnt
        total_cp += cp_cost
        all_actions.extend(plan["actions"])
        built_items.append({"kind": kind, "count": cnt, "cpCost": cp_cost, "added": plan["added"], "removed": plan["removed"]})

    if not all_violations:
        all_notes.append(f"Rule 12 legal build at {canon_sp} ({total_cp} CP)")

    return {
        "power": canon_p,
        "space": canon_sp,
        "items": built_items,
        "cpCost": total_cp,
        "validation": make_validation(all_violations, all_warnings, all_notes),
        "actions": all_actions,
    }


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
            if kind not in ("regular", "mercenary", "cavalry"):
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
    sl_active: bool = False,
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
            if kind not in ("regular", "mercenary", "cavalry"):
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
    if not sl_active and dst_obj["electorate"] and canon_p != "Protestant":
        violations.append(f"Rule 21.6: Cannot retreat into Electorate {dst_sp} prior to Schmalkaldic League.")

    # Check if ANY legal land retreat exists from src_sp
    legal_land_retreats: List[str] = []
    for nxt in src_obj["roads"] + src_obj["passes"]:
        if nxt == att_orig or nxt not in decoded:
            continue
        nsp = decoded[nxt]
        if nsp["unrest"] or nsp["controller"] not in allies:
            continue
        if not sl_active and nsp["electorate"] and canon_p != "Protestant":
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


# ==================== Chateau Table, New World Riches & Pregnancy Chart ====================

def compute_chateau_plan(state: dict, map_json: dict, *, tournament: bool = False) -> dict:
    """Compute all 6 Patron of the Arts Chateau Table modifiers & legality from live board state."""
    maps = state.get("maps") or {}
    live_map = maps.get("Map") or {}
    pc_map = maps.get("Power Cards") or {}
    gp = state.get("globalProperties") or {}

    decoded, _ = decode_spaces(live_map, map_json)
    diplo = DiplomacyState.from_map(live_map)
    rulers = extract_rulers(pc_map)
    fr_ruler = rulers.get("France", "")

    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []

    if fr_ruler and "francis" not in fr_ruler.lower():
        violations.append(f"Patron of the Arts requires Francis I as ruler of France (current ruler: {fr_ruler}).")

    # Locate Francis I on Map to check if besieged / captured
    francis_space: Optional[str] = None
    for sp_name, sp in decoded.items():
        if any(norm_key(l["name"]) == "francis i" for l in sp["leaders"]):
            francis_space = sp_name
            fr_allies = diplo.allies_of("France")
            en_here = sum(u["count"] for u in sp["landUnits"] if u["owner"] not in fr_allies)
            if en_here > 0 and sp["fortified"]:
                violations.append(f"Patron of the Arts unusable while Francis I is under siege in {sp_name}!")
            break
    if francis_space is None:
        warnings.append("Francis I was not found on Map — verify he is not captured before rolling Chateau Table.")

    mods: List[Tuple[str, int]] = []
    if decoded.get("Milan", {}).get("controller") == "France":
        mods.append(("Milan controlled by France", +2))
    if decoded.get("Florence", {}).get("controller") == "France":
        mods.append(("Florence controlled by France", +1))

    ital_keys = [sp["name"] for sp in decoded.values() if sp["key"] and sp["language"] == "Italian" and sp["controller"] == "France"]
    if len(ital_keys) >= 3:
        mods.append((f"France controls {len(ital_keys)} Italian keys ({', '.join(sorted(ital_keys))})", +2))
    if tournament:
        mods.append(("Tournament Scenario", +1))

    lost_home = [sp["name"] for sp in decoded.values() if sp["home"] == "France" and sp["controller"] != "France"]
    if lost_home:
        mods.append((f"French home space(s) controlled by another power ({', '.join(sorted(lost_home))})", -1))

    fr_allies = diplo.allies_of("France")
    occ_home = [
        sp["name"]
        for sp in decoded.values()
        if sp["home"] == "France" and any(u["owner"] not in fr_allies for u in sp["landUnits"])
    ]
    if occ_home:
        mods.append((f"Enemy units occupy French home space(s) ({', '.join(sorted(occ_home))})", -2))

    total_mod = sum(v for _, v in mods)
    chateau_vp = int(gp.get("ChateauxVP") or 0)
    if not violations:
        notes.append(f"Francis I @ {francis_space or '?'} | current ChateauxVP={chateau_vp}")

    return {
        "ruler": fr_ruler or "Francis I",
        "francisSpace": francis_space,
        "currentChateauxVP": chateau_vp,
        "modifiers": [{"reason": r, "value": v} for r, v in mods],
        "totalMod": total_mod,
        "validation": make_validation(violations, warnings, notes),
    }


def evaluate_chateau_roll(total: int, tables: Optional[dict] = None) -> dict:
    tbl = tables if tables is not None else load_tables_json()
    rows = (tbl.get("chateauTable") or {}).get("rows") or []
    for row in rows:
        spec = str(row.get("roll") or "").strip().lower()
        matched = False
        if spec.endswith("+"):
            matched = total >= int(spec[:-1])
        elif "or less" in spec:
            matched = total <= int(spec.split()[0])
        elif "-" in spec:
            lo, hi = [int(x.strip()) for x in spec.split("-", 1)]
            matched = lo <= total <= hi
        if matched:
            return {"roll": row["roll"], "vp": int(row.get("vp", 0)), "cards": str(row.get("cards") or "")}
    return {"roll": str(total), "vp": 0, "cards": "(no match)"}


def compute_new_world_riches_plan(
    state: dict,
    tables: Optional[dict] = None,
    commands_by_id: Optional[Dict[str, List[str]]] = None,
) -> dict:
    """Scan live Map for Phase 2 Card Draw New World Riches targets (Rule 20.4)."""
    tbl = tables if tables is not None else load_tables_json()
    nw_tbl = tbl.get("newWorld") or {}
    live_map = (state.get("maps") or {}).get("Map") or {}
    gp = state.get("globalProperties") or {}
    cmds_lookup = commands_by_id or {}

    colony_owner_map = {
        "puerto rico": "Hapsburgs", "hispaniola": "Hapsburgs", "cuba": "Hapsburgs", "potosi": "Hapsburgs",
        "roanoke": "England", "jamestown": "England",
        "montreal": "France", "charlesbourg": "France",
    }
    conq_prop_map = {
        "inca": ("Inca", "IncaConquered"),
        "aztecs": ("Aztec", "AztecsConquered"),
        "aztec": ("Aztec", "AztecsConquered"),
        "maya": ("Maya", "MayaConquered"),
    }

    entries: List[dict] = []
    plantations: Set[str] = set()
    galleons: Set[str] = set()
    governors: Set[str] = set()
    uprisings: Set[str] = set()
    raiders: List[dict] = []

    for p in live_map.get("pieces") or []:
        if p.get("deck"):
            continue
        zn = str(p.get("zone") or "")
        loc = str(p.get("location") or "")
        bn = str(p.get("basicName") or p.get("name") or "")
        nm = str(p.get("name") or bn)
        low = f"{bn} {nm}".lower()
        nk = norm_key(bn)
        cmds = list(cmds_lookup.get(p["id"]) or [str(c.get("name") or "") for c in (p.get("commands") or []) if isinstance(c, dict) and c.get("name")])

        def _detect_pwr() -> str:
            nat = str((p.get("properties") or {}).get("Nationality") or "")
            np = normalize_power(nat) if nat else None
            if np in ("Hapsburgs", "England", "France", "Protestant"):
                return np
            for mp in ("Hapsburgs", "England", "France", "Protestant"):
                if any(v in low for v in POWERS[mp]["variants"]):
                    return mp
            return colony_owner_map.get(nk, "Hapsburgs")

        if "plantation" in low and zn in ("Colonies", "New World Conquests", "Galleons", "NewWorld"):
            plantations.add(_detect_pwr())
        elif "galleon" in low and zn in ("Colonies", "New World Conquests", "Galleons", "NewWorld"):
            galleons.add(_detect_pwr())
        elif "colonial governor" in low and zn in ("Colonies", "New World Conquests", "Galleons", "NewWorld"):
            governors.add(_detect_pwr())
        elif "native uprising" in low and zn in ("Colonies", "New World Conquests", "Galleons", "NewWorld"):
            uprisings.add(_detect_pwr())
        elif "raider" in low and zn in ("Colonies", "New World Conquests", "Galleons", "NewWorld", "Crossing Atlantic"):
            raiders.append({"power": _detect_pwr(), "name": nm, "id": p["id"], "commands": cmds})
        elif zn == "New World Conquests" and nk in conq_prop_map:
            col_key, gp_key = conq_prop_map[nk]
            owner = normalize_power(str(gp.get(gp_key) or "")) or _detect_pwr()
            entries.append({"power": owner, "name": nm, "column": col_key, "isColony": False, "id": p["id"], "commands": cmds})
        elif zn in ("Colonies", "New World Conquests") and nk in colony_owner_map:
            col_key = "Potosi" if "potosi" in nk else "Colony"
            entries.append({"power": colony_owner_map[nk], "name": nm, "column": col_key, "isColony": True, "id": p["id"], "commands": cmds})

    # Rule 20.4 Raider order: French -> English -> Protestant
    raider_order = {"France": 0, "England": 1, "Protestant": 2}
    raiders.sort(key=lambda r: (raider_order.get(r["power"], 9), r["id"]))

    return {
        "entries": entries,
        "plantations": sorted(plantations),
        "galleons": sorted(galleons),
        "colonialGovernors": sorted(governors),
        "nativeUprisings": sorted(uprisings),
        "raiders": raiders,
        "tables": nw_tbl,
    }


def evaluate_riches_roll(column: str, total: int, *, has_galleons: bool = False, tables: Optional[dict] = None) -> dict:
    tbl = tables if tables is not None else load_tables_json()
    rows = ((tbl.get("newWorld") or {}).get("richesTable") or {}).get("rows") or {}
    clamped = max(2, min(12, int(total)))
    raw = str((rows.get(str(clamped)) or {}).get(column) or "NE")
    low = raw.lower()
    if "deplete" in low:
        return {"raw": raw, "card": True, "depleted": True, "eliminated": False, "note": "Draw 1 card; conquest depleted -> Bonus VP"}
    if low == "card":
        return {"raw": raw, "card": True, "depleted": False, "eliminated": False, "note": "Draw 1 card; remains active"}
    if low == "galleon":
        return {
            "raw": raw,
            "card": bool(has_galleons),
            "depleted": False,
            "eliminated": False,
            "note": "Draw 1 card (Galleons active!)" if has_galleons else "No card (no Galleons in play); remains active",
        }
    if low == "elim":
        return {"raw": raw, "card": False, "depleted": False, "eliminated": True, "note": "Eliminated (conquest -> Bonus VP; colony -> pool)"}
    return {"raw": raw, "card": False, "depleted": False, "eliminated": False, "note": "No effect; remains active"}


def evaluate_raider_roll(die: int, *, has_galleons: bool = False) -> dict:
    """Rule 20.4 Raider 1d6 resolution against a Hapsburg New World card."""
    d = int(die)
    if d <= 1:
        return {"stolen": False, "eliminated": True, "note": "Raider eliminated (card stays with Hapsburgs)"}
    if d == 2:
        if has_galleons:
            return {"stolen": False, "eliminated": True, "note": "Raider eliminated by Hapsburg Galleons (card stays with Hapsburgs)"}
        return {"stolen": False, "eliminated": False, "note": "No effect (no Galleons; card stays with Hapsburgs)"}
    if d in (3, 4):
        return {"stolen": False, "eliminated": False, "note": "No effect (card stays with Hapsburgs)"}
    if d == 5:
        return {"stolen": True, "eliminated": True, "note": "Card STOLEN! Raider retired/eliminated"}
    return {"stolen": True, "eliminated": False, "note": "Card STOLEN! Raider remains in play"}


def compute_pregnancy_plan(
    state: dict,
    tables: Optional[dict] = None,
    *,
    wife_override: Optional[str] = None,
    commands_by_id: Optional[Dict[str, List[str]]] = None,
) -> dict:
    """Inspect England's Henry's Marital Status & Pregnancy Chart occupancy (Rule 21.3)."""
    tbl = tables if tables is not None else load_tables_json()
    pc_map = (state.get("maps") or {}).get("Power Cards") or {}
    gp = state.get("globalProperties") or {}
    cmds_lookup = commands_by_id or {}

    status_loc = ""
    wives: Dict[str, dict] = {}
    for p in pc_map.get("pieces") or []:
        zn = str(p.get("zone") or "")
        if zn != "Henry's Marital Status":
            continue
        bn = str(p.get("basicName") or p.get("name") or "")
        loc = str(p.get("location") or "")
        props = p.get("properties") or {}
        if "marital status" in bn.lower():
            status_loc = loc
        elif str(props.get("Wife") or "") == "1":
            cmds = list(cmds_lookup.get(p["id"]) or [str(c.get("name") or "") for c in (p.get("commands") or []) if isinstance(c, dict) and c.get("name")])
            wives[norm_key(bn)] = {"name": bn, "id": p["id"], "location": loc, "commands": cmds}

    current_wife: Optional[dict] = None
    if wife_override:
        wk = norm_key(wife_override)
        current_wife = next((v for k, v in wives.items() if wk == k or wk in k), {"name": wife_override, "id": None, "location": "", "commands": []})
    else:
        for k, v in wives.items():
            if k and k in norm_key(status_loc):
                current_wife = v
                break

    occupied: List[int] = []
    for slot in range(1, 7):
        val = str(gp.get(f"Pregnancy{slot}") or "").strip().lower()
        if val not in ("", "0", "false", "no", "none"):
            occupied.append(slot)

    edward_born = str(gp.get("EdwardBorn") or "").strip().lower() not in ("", "0", "false", "no", "none")
    elizabeth_born = str(gp.get("ElizabethBorn") or "").strip().lower() not in ("", "0", "false", "no", "none")

    wife_name = current_wife["name"] if current_wife else (status_loc or "Unknown")
    jane_bonus = 1 if "jane seymour" in norm_key(wife_name) else 0

    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    if "catherine of aragon" in norm_key(wife_name):
        violations.append("Rule 21.3: Henry VIII cannot roll on the Pregnancy Chart while married to Catherine of Aragon.")
    if edward_born:
        violations.append("Rule 21.3: Edward VI has already been born (no further Pregnancy Chart rolls if Healthy Edward).")
    if not violations:
        notes.append(f"Current wife: {wife_name}" + (" (+1 Jane Seymour)" if jane_bonus else ""))

    return {
        "maritalStatus": status_loc,
        "wife": current_wife,
        "wifeName": wife_name,
        "janeBonus": jane_bonus,
        "occupiedSlots": occupied,
        "edwardBorn": edward_born,
        "elizabethBorn": elizabeth_born,
        "chart": (tbl.get("pregnancyChart") or {}).get("rows") or [],
        "validation": make_validation(violations, warnings, notes),
    }


def evaluate_pregnancy_roll(raw_die: int, plan: dict, *, mod: int = 0) -> dict:
    """Resolve Rule 21.3 Pregnancy Chart roll with automatic UP-shift past occupied lines."""
    total = int(raw_die) + int(plan.get("janeBonus") or 0) + int(mod)
    slot = max(1, min(6, total))
    occupied = set(plan.get("occupiedSlots") or [])
    bumped_from: Optional[int] = None
    while slot in occupied and slot < 6:
        if bumped_from is None:
            bumped_from = slot
        slot += 1

    slot_cmds = {
        1: "1: No Success",
        2: "2: Unable to Conceive",
        3: "3: Beheaded",
        4: "4: Elizabeth Born",
        5: "5: Sickly Edward",
        6: "6: Healthy Edward",
    }
    row_text = ""
    for r in plan.get("chart") or []:
        sp = str(r.get("roll") or "")
        if sp == str(slot) or (slot == 6 and sp == "6+"):
            row_text = str(r.get("result") or "")
            break

    wife_cmds = (plan.get("wife") or {}).get("commands") or []
    desired = slot_cmds[slot]
    matched_cmd = next((c for c in wife_cmds if c.startswith(f"{slot}:")), desired)
    return {
        "rawDie": int(raw_die),
        "modifiedRoll": total,
        "resolvedSlot": slot,
        "bumpedFrom": bumped_from,
        "result": row_text or desired,
        "command": matched_cmd,
        "pieceId": (plan.get("wife") or {}).get("id"),
    }
