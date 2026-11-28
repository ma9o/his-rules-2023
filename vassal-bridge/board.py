#!/usr/bin/env python3
"""
Here I Stand board/rules domain module shared by his.py and msg.py.

Pure domain logic over rules/map.json, rules/cards.json, rules/tables.json, and live
VASSAL map state: power & leader registries, DiplomacyState, piece/space classifiers,
space decoding, Rule 13.2/13.3 move reactions, piracy dice, and Rule 18.3/18.4 reformations.
"""

from __future__ import annotations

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
MAX_BOARD_SNAP_DIST_PX = 160.0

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
        if "War" in bn or "War" in nm:
            wars.append(loc)
        elif "Allied" in bn or "Allied" in nm:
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


def decode_spaces(live_map: dict, map_json: dict) -> Tuple[Dict[str, dict], Dict[str, List[dict]]]:
    """
    Join live Map pieces with rules/map.json to build decoded per-space state
    and per-seaZone pieces, filtering out off-board pieces snapped to Candia.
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
                    continue
            space_pieces[sp_name].append(p)
            continue

        sea_name = sea_idx.get(norm_key(zone)) or sea_idx.get(norm_key(loc))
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
                controller = STATUS_CONTROLLERS.get(st % 10, str(meta.get("home") or "Independent"))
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
    return {
        "mover": mover_canon,
        "origin": origin_name,
        "dest": dest_name,
        "controller": ctrl,
        "fortified": fortified,
        "friendlyFortifiedBlocked": is_friendly_fortified_unbesieged,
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
