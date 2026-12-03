#!/usr/bin/env python3
"""
Here I Stand board/rules domain module powering `./his` (`his.py` and `orchestrator.py`).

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
    "squadron": "squadron",
    "squadrons": "squadron",
    "fleet": "squadron",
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
    armies: List[dict] = []
    naval_ports: List[dict] = []
    naval_seas: List[dict] = []
    unrest_spaces: List[str] = []
    sieges: List[str] = []

    for sp_name, sp in sorted(decoded.items()):
        own_land = [u for u in sp["landUnits"] if u["owner"] == p or diplo.major_controller(u["owner"]) == p]
        own_ldrs = [l for l in sp["leaders"] if l.get("owner") == p]
        own_nav = [u for u in sp["navalUnits"] if u["owner"] == p or diplo.major_controller(u["owner"]) == p]
        other_land = [u for u in sp["landUnits"] if u["owner"] not in allies and diplo.major_controller(u["owner"]) not in allies]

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
            if other_land or (space_is_fortified(sp) and sp["controller"] not in allies):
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
