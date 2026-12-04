#!/usr/bin/env python3
"""
Static rules data loaders, canonical power/unit registries, piece classifiers,
and live VASSAL space decoding for Here I Stand.
"""

from __future__ import annotations

import functools
import json
import math
import os
import re
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

_BRIDGE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _BRIDGE_DIR not in sys.path:
    sys.path.insert(0, _BRIDGE_DIR)

from his_cli.infra import MAJOR_POWERS, norm_key, normalize_power, repo_root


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
LAND_UNIT_KINDS: Tuple[str, ...] = ("regular", "mercenary", "cavalry")
NAVAL_UNIT_KINDS: Tuple[str, ...] = ("squadron", "corsair")
POOL_RETURN_COORDS: Tuple[int, int] = (200, 200)

UNIT_SPEC_TOKEN_RE = re.compile(
    r"^(?P<count>\d+)\s*(?P<kind>reg(?:ulars?)?|merc(?:enar(?:y|ies)|s)?|cav(?:alry)?|sq(?:dns?|uadron)?s?|cor(?:sair)?s?|ships?)$",
    re.IGNORECASE,
)
SIGNED_UNIT_SPEC_TOKEN_RE = re.compile(
    r"^(?P<sign>[+-])(?P<count>\d+)\s*(?P<kind>reg(?:ulars?)?|merc(?:enar(?:y|ies)|s)?|cav(?:alry)?|sq(?:dns?|uadron)?s?|cor(?:sair)?s?|ships?)$",
    re.IGNORECASE,
)


def normalize_unit_kind(raw: str) -> Optional[str]:
    return UNIT_KIND_ALIASES.get(norm_key(raw))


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


def parse_signed_unit_spec(raw: str) -> Dict[str, int]:
    """Parse signed specs like '-1merc,-3reg', '-2sqdn,-1cor', or '+2merc,+1reg' into signed per-kind deltas."""
    totals: Dict[str, int] = {}
    for tok in re.split(r"[,;\s]+", (raw or "").strip()):
        if not tok:
            continue
        m = SIGNED_UNIT_SPEC_TOKEN_RE.match(tok)
        if not m:
            raise ValueError(f"Invalid signed unit spec token '{tok}'. Use e.g. '-1merc,-3reg' or '+2merc'.")
        cnt = int(m.group("count"))
        sign = -1 if m.group("sign") == "-" else 1
        kind = normalize_unit_kind(m.group("kind"))
        if not kind or cnt <= 0:
            raise ValueError(f"Invalid signed unit spec token '{tok}'.")
        totals[kind] = totals.get(kind, 0) + (sign * cnt)
    return {k: v for k, v in totals.items() if v != 0}


# ==================== Static Rules Reference Loaders ====================

@functools.lru_cache(maxsize=1)
def load_map_json() -> dict:
    p = os.path.join(repo_root(), "rules", "map.json")
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


@functools.lru_cache(maxsize=1)
def load_cards_json() -> List[dict]:
    p = os.path.join(repo_root(), "rules", "cards.json")
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


@functools.lru_cache(maxsize=1)
def load_tables_json() -> dict:
    p = os.path.join(repo_root(), "rules", "tables.json")
    if not os.path.isfile(p):
        return {}
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def card_meta_index() -> Tuple[Dict[int, dict], Dict[str, dict]]:
    """Build (by_number, by_norm_title) lookup dicts over rules/cards.json (excluding 2P variant duplicates)."""
    try:
        cards = load_cards_json()
    except Exception:
        return {}, {}
    by_num: Dict[int, dict] = {}
    by_title: Dict[str, dict] = {}
    for c in cards:
        if c.get("variant2P"):
            continue
        num = c.get("number")
        if isinstance(num, int):
            by_num.setdefault(num, c)
        elif num is not None:
            try:
                by_num.setdefault(int(num), c)
            except (TypeError, ValueError):
                pass
        if c.get("title"):
            by_title.setdefault(norm_key(c["title"]), c)
    return by_num, by_title


def debater_bonus_map() -> Dict[str, dict]:
    tables = load_tables_json()
    return {norm_key(d["name"]): d for d in (tables.get("debaters") or []) if d.get("name")}


def _compute_space_lookup(map_data: dict) -> Tuple[Dict[str, str], Dict[str, str]]:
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


@functools.lru_cache(maxsize=1)
def get_space_lookup() -> Tuple[Dict[str, str], Dict[str, str]]:
    """Return cached `(norm_space_key -> canonical space name, norm_sea_key -> canonical sea name)` over `load_map_json()`."""
    return _compute_space_lookup(load_map_json())


def build_space_lookup(map_data: Optional[dict] = None) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Return `(norm_space_key -> canonical space name, norm_sea_key -> canonical sea name)`."""
    if map_data is None or map_data is load_map_json():
        return get_space_lookup()
    return _compute_space_lookup(map_data)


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
    ship_type = str(props.get("ShipType") or "").strip()
    loan_raw = str(props.get("Loan") or "").strip()
    if ship_type and loan_raw and loan_raw.lower() not in ("none", "0", "false"):
        loan_p = normalize_power(loan_raw)
        if loan_p:
            return f"{ship_type} [loaned->{loan_p}]"
    if (not nm or nm == "None") and ship_type:
        return ship_type
    if nm and nm not in ("N", "None"):
        return nm
    if bn:
        return bn
    return nm or "(unnamed)"


def infer_piece_owner(piece: dict) -> Optional[str]:
    """
    Infer the canonical owning/controlling power of a live VASSAL piece:
      0. `properties.Loan` (Rule 9.1/10/16.1 loaned naval squadron -> borrowing power)
      1. `properties.Owner` / `properties.Power` / `properties.Nationality`
      2. First word of `properties.ShipType` or `piece_display_name(piece)` via `normalize_power`
      3. Token / `POWERS[...]["variants"]` fallback over ShipType, display name, and basicName.
    """
    props = piece.get("properties") or {}
    loan_raw = str(props.get("Loan") or "").strip()
    if loan_raw and loan_raw.lower() not in ("none", "0", "false"):
        loan_ow = normalize_power(loan_raw)
        if loan_ow:
            return loan_ow
    for prop_key in ("Owner", "Power", "Nationality"):
        raw = props.get(prop_key)
        if raw:
            ow = normalize_power(str(raw))
            if ow:
                return ow

    ship_type = str(props.get("ShipType") or "").strip()
    disp = piece_display_name(piece)
    for candidate in (ship_type, disp):
        if not candidate:
            continue
        first_word = candidate.split()[0]
        ow = normalize_power(first_word)
        if ow:
            return ow

    bn = str(piece.get("basicName") or "").strip()
    hay = " ".join(x for x in (ship_type, disp, bn) if x).lower()
    for tok in re.split(r"[^a-z0-9]+", hay):
        if not tok:
            continue
        ow = normalize_power(tok)
        if ow:
            return ow
    for pname, meta in POWERS.items():
        if any(v in hay for v in meta["variants"]):
            return pname
    return None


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


def space_has_jesuit(sp: dict) -> bool:
    return any("jesuit" in m["label"].lower() for m in sp.get("markers") or [])


def space_has_fortress(sp: dict) -> bool:
    return bool(sp.get("fortress") or any("fortress" in m["label"].lower() for m in sp.get("markers") or []))


def space_is_fortified(sp: dict) -> bool:
    return bool(sp.get("fortified") or space_has_fortress(sp))


def is_schmalkaldic_active(
    global_props: Optional[dict] = None,
    diplo: Optional[Any] = None,
) -> bool:
    """
    Determine whether the Schmalkaldic League has been formed:
      - Checks `global_props["SLeague"]` when provided and present
      - Else falls back to `diplo` Protestant-at-war-with-Hapsburgs/Papacy check.
    """
    if global_props is not None and "SLeague" in global_props and global_props.get("SLeague") is not None:
        return str(global_props.get("SLeague")).strip().lower() not in ("", "no", "false", "0", "none")
    if diplo is not None:
        prot_enemies = diplo.enemies_of("Protestant")
        return ("Hapsburgs" in prot_enemies) or ("Papacy" in prot_enemies)
    return False


def _naval_piece_owner(p: dict) -> Optional[str]:
    """Infer canonical owning power of a naval unit piece."""
    return infer_piece_owner(p)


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
        return norm_key(lname) in _NAVAL_LEADERS_NORM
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


# ==================== Space Decoding ====================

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
            controller = infer_piece_owner(key_markers[0]) or normalize_power(str(raw_power)) or str(raw_power)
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
                owner = infer_piece_owner(p) or normalize_power(m_land.group("owner")) or m_land.group("owner")
                kind = normalize_unit_kind(m_land.group("kind")) or m_land.group("kind").lower()
                land_units.append({
                    "id": p["id"],
                    "owner": owner,
                    "count": int(m_land.group("count")),
                    "kind": kind,
                    "label": disp,
                    "basicName": bn,
                })
            elif is_naval_piece(p):
                owner = infer_piece_owner(p) or (disp.split()[0] if disp.split() else "")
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

        has_fortress_marker = any("fortress" in m["label"].lower() for m in markers)
        is_fortress = bool(meta.get("fortress")) or has_fortress_marker
        is_fortified = bool(meta.get("fortified")) or is_fortress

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
            "fortified": is_fortified,
            "fortress": is_fortress,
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
