#!/usr/bin/env python3
"""
Turn-level domain logic: Phase 2 Card Draw calculation, Rule 11 Pass legality,
Rule 23 VP Audit, Phase 7 New World scanning, and Sitrep alerts.
"""

from __future__ import annotations

from collections import Counter
import math
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from his_cli.infra import MAJOR_POWERS, get_impulse_ledger, norm_key, normalize_power

from .data import (
    LAND_UNIT_RE,
    POWERS,
    _resolve_leader_owner,
    card_meta_index,
    decode_spaces,
    infer_piece_owner,
    is_leader_piece,
    is_schmalkaldic_active,
    is_truthy_prop,
    load_cards_json,
    load_tables_json,
    piece_display_name,
    resolve_card_meta,
    space_is_fortified,
)
from .diplomacy import DiplomacyState, extract_rulers
from .foreign_war import extract_foreign_wars, is_foreign_war_card_title
from .religion import extract_active_debaters
from .validation import make_validation


AUTO_WIN_KEY_THRESHOLDS: Dict[str, int] = {
    "Ottoman": 11,
    "Hapsburgs": 14,
    "England": 9,
    "France": 11,
    "Papacy": 7,
}

COLONY_OWNER_MAP: Dict[str, str] = {
    "puerto rico": "Hapsburgs",
    "hispaniola": "Hapsburgs",
    "cuba": "Hapsburgs",
    "potosi": "Hapsburgs",
    "roanoke": "England",
    "jamestown": "England",
    "montreal": "France",
    "charlesbourg": "France",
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
        if "-1 card" in low or "+1 card" in low or "fugger" in low or "master of italy" in low:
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

    # Rule 21.7: Active Foreign War cards (#92 Egypt, #93 Ireland, #110 Persia) on Map or Power Cards
    for fw in extract_foreign_wars(live_map, power_cards_map):
        tp = fw["targetPower"]
        if tp in card_mods:
            card_mods[tp].append(f"{fw['title']} (active on {fw['map']})")
            if not fw.get("minusCardId"):
                card_mod_delta[tp] -= 1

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
        cards_by_num, cards_by_title = card_meta_index()

    ruler_name, admin_rating = get_ruler_admin_rating(power, rulers, tables)
    reasons: List[str] = []
    home_cards: List[str] = []
    mandatory_cards: List[str] = []

    for p in hand_pieces:
        props = p.get("properties") or {}
        title = str(p.get("name") or p.get("basicName") or "?")
        _, meta = resolve_card_meta(p, cards_by_num, cards_by_title)
        cat = str(meta.get("category") or "")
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
    prev_best = 0
    for row in chart:
        if int(row.get("keys", 0)) <= key_count:
            raw_vp = row.get("vp", 0)
            if isinstance(raw_vp, (int, float)) or (isinstance(raw_vp, str) and raw_vp.strip().lstrip("-").isdigit()):
                prev_best = best
                best = int(raw_vp)
            else:
                # Auto Win box (e.g. "Auto Win"): VASSAL advances the power's VP marker by one key step.
                step = (best - prev_best) if best > prev_best else (1 if power == "Hapsburgs" else 2)
                prev_best = best
                best = best + step
    return best


def _prot_track_vp(prot_spaces: int, tables: dict) -> Tuple[int, int]:
    """Return (papacy_vp, protestant_vp) for `prot_spaces` unrest-free Protestant spaces."""
    track = tables.get("protestantSpacesTrack") or []
    best = (15, 0)
    for row in track:
        if int(row.get("spaces", 0)) <= prot_spaces:
            raw_pap = row.get("papacyVP", 0)
            raw_prot = row.get("protestantVP", 0)
            pap_vp = int(raw_pap) if isinstance(raw_pap, (int, float)) or str(raw_pap).strip().lstrip("-").isdigit() else best[0]
            prot_vp = int(raw_prot) if isinstance(raw_prot, (int, float)) or str(raw_prot).strip().lstrip("-").isdigit() else best[1]
            best = (pap_vp, prot_vp)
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

    sl_active = is_schmalkaldic_active(gp)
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
        if "DebateVal" in (p.get("properties") or {}):
            # Burned/disgraced debaters are tallied below via extract_active_debaters.
            continue
        bn = str(p.get("basicName") or p.get("name") or "").strip()
        if not bn:
            continue
        bn_low = bn.lower()
        # Skip non-VP utility pieces that may temporarily sit in a Bonus VP box
        if "-1 card" in bn_low or "+1 card" in bn_low or is_foreign_war_card_title(bn):
            continue
        if LAND_UNIT_RE.match(piece_display_name(p)):
            continue
        if is_leader_piece(p):
            p_props = p.get("properties") or {}
            _lname, lowner = _resolve_leader_owner(p, piece_display_name(p))
            if str(p_props.get("Captured") or "").strip().lower() != "true" and (lowner == owner or infer_piece_owner(p) == owner):
                continue
        m_neg = re.search(r"(-\d+)\s*VP", bn, re.IGNORECASE)
        m_pos = re.search(r"(\d+)\s*VP", bn, re.IGNORECASE)
        val = 0
        if m_neg:
            val = int(m_neg.group(1))
        elif m_pos:
            val = int(m_pos.group(1))
        elif "bible complete" in bn_low:
            val = 1
        elif "phony war" in bn_low:
            val = -1
        elif "war winner 2" in bn_low:
            val = 2
        elif "war winner 1" in bn_low or "war winner" in bn_low:
            val = 1
        elif "edward" in bn_low:
            val = 5
        elif "elizabeth" in bn_low:
            val = 2
        elif any(k in bn_low for k in ("thomas more", "servetus", "gonzaga", "st. lawrence", "mississippi", "great lakes", "pacific", "maya")):
            val = 1
        elif any(k in bn_low for k in ("amazon", "aztec", "inca")):
            val = 2
        elif "circumnav" in bn_low:
            val = 3
        bonus_vp[owner] += val
        bonus_items[owner].append(f"{bn}({val:+d})")

    bibles_gp_vp = 0
    for lang in ("German", "English", "French"):
        if int(gp.get(f"{lang}BibleCP") or 0) >= 10:
            if not any(f"{lang.lower()} bible" in x.lower() for x in bonus_items["Protestant"]):
                bibles_gp_vp += 1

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

    burnt_vp = 0
    disgraced_vp = 0
    for deb in extract_active_debaters(
        {"Religion": rel_map, "Power Cards": pc_map},
        include_offboard=False,
        include_excomm_luther=False,
    ):
        if deb["status"] == "burned":
            burnt_vp += int(deb["val"])
        elif deb["status"] == "disgraced":
            disgraced_vp += int(deb["val"])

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
            edward_born = is_truthy_prop(gp.get("EdwardBorn"))
            elizabeth_born = is_truthy_prop(gp.get("ElizabethBorn"))
            if edward_born and not any("edward" in x.lower() for x in bonus_items["England"]):
                parts["heir"] = 5
            elif elizabeth_born and not any("elizabeth" in x.lower() for x in bonus_items["England"]):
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

    victory_alerts: List[str] = []
    for p, thresh in AUTO_WIN_KEY_THRESHOLDS.items():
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


def _roll_matches_spec(spec_raw: Any, total: int) -> bool:
    """Return True if integer `total` matches a table roll spec ('12+', '4 or less', '10-11', '6')."""
    spec = str(spec_raw or "").strip().lower()
    if spec.endswith("+"):
        return total >= int(spec[:-1])
    if "or less" in spec:
        return total <= int(spec.split()[0])
    if "-" in spec:
        lo, hi = [int(x.strip()) for x in spec.split("-", 1)]
        return lo <= total <= hi
    if spec.isdigit():
        return total == int(spec)
    return False


def _match_nw_table_row(rows: List[dict], total: int) -> str:
    for r in rows:
        if _roll_matches_spec(r.get("roll"), total):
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


COLONY_BOX_COORDS: Dict[str, Tuple[Tuple[int, int], ...]] = {
    "England": ((176, 1132), (177, 1244)),
    "France": ((176, 1354), (178, 1467)),
    "Hapsburgs": ((176, 1580), (176, 1691), (176, 1804)),
}
COLONY_SLOT_OCCUPANCY_RADIUS_PX = 50.0


def pick_open_colony_slot(
    live_map: Optional[dict],
    power: str,
    *,
    regions: Optional[List[dict]] = None,
    extra_occupied: Optional[List[Tuple[int, int]]] = None,
    exclude_piece_ids: Optional[Set[str]] = None,
) -> Optional[Tuple[int, int, int]]:
    """
    Pick the first open (least-occupied, top-to-bottom) colony square `(slot_index, x, y)`
    inside `Map/Colonies` for `power` (`England`, `France`, or `Hapsburgs`).

    Uses a 50px proximity radius (~half the 112px vertical box spacing) so pieces dragged
    slightly off-center still count as occupying their square.
    """
    pwr = normalize_power(power) or power
    slots: List[Tuple[int, int]] = []
    if regions:
        for reg in regions:
            if norm_key(reg.get("zone")) != "colonies":
                continue
            if normalize_power(str(reg.get("name") or "")) != pwr:
                continue
            if reg.get("x") is not None and reg.get("y") is not None:
                slots.append((int(reg["x"]), int(reg["y"])))
        slots.sort(key=lambda pt: (pt[1], pt[0]))
    if not slots:
        slots = list(COLONY_BOX_COORDS.get(pwr, ()))
    if not slots:
        return None

    counts = [0] * len(slots)
    excl = exclude_piece_ids or set()

    def _record_point(px: float, py: float) -> None:
        best_idx = -1
        best_dist = COLONY_SLOT_OCCUPANCY_RADIUS_PX
        for idx, (sx, sy) in enumerate(slots):
            d = math.hypot(px - sx, py - sy)
            if d <= best_dist:
                best_dist = d
                best_idx = idx
        if best_idx >= 0:
            counts[best_idx] += 1

    for p in (live_map or {}).get("pieces") or []:
        if p.get("deck"):
            continue
        pid = str(p.get("id") or "")
        if pid and pid in excl:
            continue
        if not str(p.get("name") or p.get("basicName") or "").strip():
            continue
        px = p.get("x")
        py = p.get("y")
        if px is None or py is None:
            continue
        try:
            _record_point(float(px), float(py))
        except (TypeError, ValueError):
            continue

    for ex, ey in extra_occupied or ():
        _record_point(float(ex), float(ey))

    best_idx = 0
    for idx in range(1, len(slots)):
        if counts[idx] < counts[best_idx]:
            best_idx = idx
    sx, sy = slots[best_idx]
    return best_idx, sx, sy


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

    def _piece_owner(p: dict) -> Optional[str]:
        nat = str((p.get("properties") or {}).get("Nationality") or "").strip()
        if nat:
            np = normalize_power(nat)
            if np in nw_powers:
                return np
        ow = infer_piece_owner(p)
        return ow if ow in nw_powers else None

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
            cpwr = _piece_owner(p)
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
            owner = _piece_owner(p)
            if any(k in low for k in ("smallpox", "mercator")):
                modifiers.append(f"{bn}@{zn or loc}")
            elif "explor" in low or "cabot" in low or exp_hit:
                charts_cmd = next((c for c in cmds if "charts available" in c.lower()), None)
                is_cabot = "cabot" in low
                exp_prop = str((p.get("properties") or {}).get("Exploration") or "").strip().lower()
                nm_low = nm.lower()
                # Note: VASSAL keeps the 'Charts Available' toggle command enabled even on the Charted side,
                # so explicit Charted state (Exploration='Charted' / name='Charted') must take precedence.
                if is_cabot or exp_prop == "charted" or ("charted" in nm_low and "uncharted" not in nm_low) or ("0:" in nm_low):
                    uncharted = False
                elif exp_prop == "uncharted" or ("uncharted" in low) or ("-1" in low):
                    uncharted = True
                else:
                    uncharted = bool(charts_cmd)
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
            low_col = f"{bn} {nm}".lower()
            col_pwr = infer_piece_owner(p) or normalize_power(loc) or loc
            if any(mk in low_col for mk in ("galleon", "plantation", "colonial governor", "native uprising", "raider")):
                modifiers.append(f"{col_pwr}:{nm}")
            else:
                colonies.append({"name": nm, "basicName": bn, "power": col_pwr, "location": loc, "id": p["id"]})
        elif zn == "Galleons" and bn:
            mod_pwr = infer_piece_owner(p) or normalize_power(loc) or ""
            modifiers.append(f"{mod_pwr}:{nm}" if mod_pwr else f"Galleons:{nm}")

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
    foreign_wars: Optional[List[dict]] = None,
) -> List[str]:
    """Generate compact, high-signal alerts for `./his sitrep`."""
    alerts: List[str] = []
    cur_phase = str((runtime or {}).get("phase") or "action").strip().lower()
    if cur_phase == "action":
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

    for fw in foreign_wars or []:
        if fw.get("targetPower") != power:
            continue
        if fw.get("mandatoryRebuild"):
            alerts.append(
                f"MANDATORY FOREIGN WAR REBUILD: {fw['title']} ({fw['friendlyTotal']}/{fw['requiredFriendly']} {power} units, "
                f"deficit {fw['deficit']}) — rebuild onto card via `./his foreign-war build {fw['key']} --units ...` before map land builds"
            )
        else:
            alerts.append(
                f"Active Foreign War: {fw['title']} ({fw['friendlyTotal']}/{fw['requiredFriendly']} vs {fw['enemyTotal']} {fw['enemyLabel']}, "
                f"dice {fw['friendlyDice']}v{fw['enemyDice']}; fight 1 CP via `./his foreign-war fight {fw['key']} --roll`)"
            )

    if power in ("Papacy", "Protestant") and religion_map:
        debs = extract_active_debaters(
            {"Religion": religion_map},
            include_offboard=False,
            include_excomm_luther=False,
        )
        uncomm = [
            f"{d['name']}({d['val']})"
            for d in debs
            if d["status"] == "active"
            and not d["committed"]
            and ((power == "Papacy" and d["religion"] == "Catholic") or (power == "Protestant" and d["religion"] != "Catholic"))
        ]
        if uncomm:
            alerts.append(f"Uncommitted debaters ({len(uncomm)}): {', '.join(uncomm[:8])}")

    imp = get_impulse_ledger(runtime, power) if runtime is not None else {}
    if imp.get("power") == power and (imp.get("card") or imp.get("cpSpent")):
        bud = imp.get("cpBudget")
        spent = int(imp.get("cpSpent") or 0)
        rem_s = f", {bud - spent} left" if bud is not None else ""
        alerts.append(f"Impulse ledger: card={imp.get('card') or '?'} | CP spent={spent}/{bud if bud is not None else '?'}{rem_s}")

    # Proactive watch-filter nudge for routine-trigger response cards (Foul Weather / Gout)
    if hand_pieces and runtime is not None:
        my_watch = ((runtime.get("watchRules") or {}).get(power) or {})
        if not (isinstance(my_watch, dict) and my_watch.get("*")):
            unwatched: List[str] = []
            for hp in hand_pieces:
                nm_raw = str(hp.get("name") or hp.get("basicName") or "")
                nm_k = norm_key(nm_raw)
                img = str(hp.get("image") or "")
                if "foul weather" in nm_k or "his-031" in img.lower() or "his-31" in img.lower():
                    if not isinstance(my_watch, dict) or ("foul weather" not in my_watch and "31" not in my_watch):
                        if "Foul Weather" not in unwatched:
                            unwatched.append("Foul Weather")
                elif nm_k == "gout" or "his-032" in img.lower() or "his-32" in img.lower():
                    if not isinstance(my_watch, dict) or ("gout" not in my_watch and "32" not in my_watch):
                        if "Gout" not in unwatched:
                            unwatched.append("Gout")
            if unwatched:
                first_c = unwatched[0]
                alerts.append(
                    f"Watch tip: {'/'.join(unwatched)} unwatched — set `./his watch --card \"{first_c}\" --actors <rivals>` (or `--off`) to skip unrelated wakeups"
                )

    return alerts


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

    fr_allies = diplo.allies_of("France")

    # Locate Francis I on Map to check if besieged / captured
    francis_space: Optional[str] = None
    for sp_name, sp in decoded.items():
        if any(norm_key(l["name"]) == "francis i" for l in sp["leaders"]):
            francis_space = sp_name
            en_here = sum(u["count"] for u in sp["landUnits"] if u["owner"] not in fr_allies)
            if en_here > 0 and space_is_fortified(sp):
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
        if _roll_matches_spec(row.get("roll"), total):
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

    colony_owner_map = COLONY_OWNER_MAP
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
        bn = str(p.get("basicName") or p.get("name") or "")
        nm = str(p.get("name") or bn)
        low = f"{bn} {nm}".lower()
        nk = norm_key(bn)
        cmds = list(cmds_lookup.get(p["id"]) or [str(c.get("name") or "") for c in (p.get("commands") or []) if isinstance(c, dict) and c.get("name")])

        def _detect_pwr(piece: dict = p, norm_bn: str = nk) -> str:
            ow = infer_piece_owner(piece)
            if ow in ("Hapsburgs", "England", "France", "Protestant"):
                return ow
            loc_pwr = normalize_power(str(piece.get("location") or ""))
            if loc_pwr in ("Hapsburgs", "England", "France", "Protestant"):
                return loc_pwr
            return colony_owner_map.get(norm_bn, "Hapsburgs")

        nm_low = nm.lower()
        if "plantation" in low and zn in ("Colonies", "New World Conquests", "Galleons", "NewWorld"):
            plantations.add(_detect_pwr())
        elif "galleon" in low and zn in ("Colonies", "New World Conquests", "Galleons", "NewWorld"):
            galleons.add(_detect_pwr())
        elif ("native uprising" in nm_low and "colonial governor" not in nm_low) and zn in ("Colonies", "New World Conquests", "Galleons", "NewWorld"):
            uprisings.add(_detect_pwr())
        elif ("colonial governor" in nm_low and "native uprising" not in nm_low) and zn in ("Colonies", "New World Conquests", "Galleons", "NewWorld"):
            governors.add(_detect_pwr())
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
            col_owner = _detect_pwr() if "potosi" in nk else colony_owner_map[nk]
            entries.append({"power": col_owner, "name": nm, "column": col_key, "isColony": True, "id": p["id"], "commands": cmds})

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

    occupied: List[int] = [slot for slot in range(1, 7) if is_truthy_prop(gp.get(f"Pregnancy{slot}"))]

    edward_born = is_truthy_prop(gp.get("EdwardBorn"))
    elizabeth_born = is_truthy_prop(gp.get("ElizabethBorn"))

    wife_name = current_wife["name"] if current_wife else (status_loc or "Unknown")
    jane_bonus = 1 if "jane seymour" in norm_key(wife_name) else 0

    violations: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []
    if "catherine of aragon" in norm_key(wife_name):
        violations.append("Rule 21.3: Henry VIII cannot roll on the Pregnancy Chart while married to Catherine of Aragon.")
    elif "divorce" in norm_key(wife_name):
        violations.append("Rule 21.3: Henry VIII cannot roll on the Pregnancy Chart while on 'asks for a divorce' (must advance to Anne Boleyn first).")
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


# ==================== Win-Clock Radar, Public Card Intel & Sitrep Delta ====================

_CARD_DECK_ENTRY_TURN_RE = re.compile(r"\bturn\s+(\d+)\b", re.IGNORECASE)
_RULER_MANDATORY_RULERS: Dict[int, Tuple[str, str]] = {
    10: ("Papacy", "clement vii"),
    14: ("Papacy", "paul iii"),
    19: ("England", "edward vi"),
    20: ("France", "henry ii"),
    21: ("England", "mary i"),
    22: ("Papacy", "julius iii"),
    23: ("England", "elizabeth i"),
}


def _card_entry_turn(card_meta: dict) -> int:
    """Return the Turn number when a main-deck card enters play (1 for initial Deck/Turn 1)."""
    deck = str(card_meta.get("deck") or "").strip()
    if not deck or deck.lower() in ("deck", "main deck", "cards", "turn 1"):
        return 1
    m = _CARD_DECK_ENTRY_TURN_RE.search(deck)
    if m:
        return int(m.group(1))
    # Variable cards (e.g. Mary I / Elizabeth I) only enter late via Pregnancy Chart
    if "variable" in deck.lower():
        return 99
    return 1


def compute_win_clock_and_threats(
    state: dict,
    decoded: Dict[str, dict],
    sea_pieces: Dict[str, List[dict]],
    diplo: DiplomacyState,
    map_json: dict,
    *,
    target_power: Optional[str] = None,
) -> dict:
    """
    Compute deterministic live Victory Clocks (Military Auto-Win Keys, 25 VP, 50 ProtSpaces,
    Turn 4+ Domination) and, when `target_power` is specified, 1-2 hop land & 1-sea amphibious
    Strike Radar (defensive threats to your Keys/Capitals/Electorates and exposed enemy Keys).
    """
    gp = state.get("globalProperties") or {}
    turn = int(((state.get("turn") or {}).get("turn")) or 1)

    keys_clean: Counter = Counter()
    prot_spaces_clean = 0
    for sp in decoded.values():
        if sp["key"] and not sp["unrest"]:
            keys_clean[sp["controller"]] += 1
        if sp["christian"] and sp["religion"] == "Protestant" and not sp["unrest"]:
            prot_spaces_clean += 1

    vps: Dict[str, int] = {}
    for p in MAJOR_POWERS:
        raw = gp.get(POWERS[p]["vpProp"])
        try:
            vps[p] = int(raw) if raw is not None and str(raw).strip() != "" else 0
        except (TypeError, ValueError):
            vps[p] = 0

    clocks: List[str] = []
    # 1. Military Auto-Win Key clocks
    for p, thresh in AUTO_WIN_KEY_THRESHOLDS.items():
        k = keys_clean[p]
        dist = thresh - k
        if dist <= 0:
            clocks.append(f"RED ALERT: {p} AT AUTO-WIN KEYS ({k}/{thresh})!")
        elif dist <= 2:
            clocks.append(f"KEY CLOCK: {p} {k}/{thresh} Keys ({dist} from Auto-Win!)")

    # 2. Religious Auto-Win clock
    if prot_spaces_clean >= 50:
        clocks.append(f"RED ALERT: Protestant AT {prot_spaces_clean}/50 spaces!")
    elif prot_spaces_clean >= 38:
        clocks.append(f"RELIGION CLOCK: Protestant {prot_spaces_clean}/50 spaces ({50 - prot_spaces_clean} away)")

    # 3. 25 VP & Turn 4+ Domination clocks
    ranked = sorted(MAJOR_POWERS, key=lambda p: (-vps[p], p))
    top_p, second_p = ranked[0], ranked[1]
    lead = vps[top_p] - vps[second_p]
    for p in ranked:
        if vps[p] >= 25:
            clocks.append(f"RED ALERT: {p} AT {vps[p]}/25 VP!")
        elif vps[p] >= 18:
            clocks.append(f"VP CLOCK: {p} {vps[p]}/25 VP ({25 - vps[p]} away)")
    if turn >= 4 and lead >= 3:
        tag = "RED ALERT" if lead >= 5 else "DOMINATION"
        clocks.append(f"{tag} (T{turn}): {top_p}({vps[top_p]}) leads {second_p}({vps[second_p]}) by +{lead}/5")

    key_threats: List[dict] = []
    targets_in_reach: List[dict] = []

    if target_power and target_power in MAJOR_POWERS:
        # Map each minor power to its controlling major power (if active)
        def _eff_major(owner: Optional[str]) -> Optional[str]:
            if not owner:
                return None
            if owner in MAJOR_POWERS:
                return owner
            mc = diplo.major_controller(owner)
            return mc if mc in MAJOR_POWERS else None

        # Aggregate land stacks & naval presence per space / sea zone
        land_by_space: Dict[str, Dict[str, int]] = {}
        leaders_by_space: Dict[str, Dict[str, List[str]]] = {}
        naval_by_space: Dict[str, Dict[str, int]] = {}
        for sp_name, sp in decoded.items():
            for u in sp["landUnits"]:
                mp = _eff_major(u["owner"])
                if mp:
                    land_by_space.setdefault(sp_name, Counter())[mp] += int(u.get("count", 1))
            for ldr in sp["leaders"]:
                mp = _eff_major(ldr.get("owner"))
                if mp:
                    leaders_by_space.setdefault(sp_name, {}).setdefault(mp, []).append(ldr["name"])
            for nv in sp["navalUnits"]:
                mp = _eff_major(nv["owner"])
                if mp:
                    naval_by_space.setdefault(sp_name, Counter())[mp] += 1

        sea_nav_owners: Dict[str, Set[str]] = {}
        for sz_name, pcs in (sea_pieces or {}).items():
            for pc in pcs:
                mp = _eff_major(infer_piece_owner(pc))
                if mp:
                    sea_nav_owners.setdefault(sz_name, set()).add(mp)

        # Build 1-sea amphibious port adjacency: sea_zone -> ports
        sea_zones_meta = (map_json or {}).get("seaZones") or {}
        port_to_seas: Dict[str, List[str]] = {}
        for sz_name, sz_meta in sea_zones_meta.items():
            for pt in sz_meta.get("ports") or []:
                port_to_seas.setdefault(pt, []).append(sz_name)

        def _within_two_hops(origin: str) -> Dict[str, Tuple[int, int]]:
            """Return {space: (hops, min_cp)} within <= 2 land hops of `origin`."""
            best: Dict[str, Tuple[int, int]] = {}
            sp0 = decoded.get(origin)
            if not sp0:
                return best
            first_edges = [(n, 1) for n in sp0["roads"]] + [(n, 2) for n in sp0["passes"]]
            for n1, c1 in first_edges:
                if n1 not in decoded:
                    continue
                if n1 not in best or (1, c1) < best[n1]:
                    best[n1] = (1, c1)
                sp1 = decoded[n1]
                for n2, c2 in [(x, 1) for x in sp1["roads"]] + [(x, 2) for x in sp1["passes"]]:
                    if n2 == origin or n2 not in decoded:
                        continue
                    cand = (2, c1 + c2)
                    if n2 not in best or cand < best[n2]:
                        best[n2] = cand
            return best

        def _amphib_ports(origin: str, mover: str) -> List[Tuple[str, str]]:
            """Return [(dest_port, sea_zone)] reachable via 1-sea amphibious transport by `mover`."""
            if origin not in port_to_seas:
                return []
            has_port_ship = naval_by_space.get(origin, {}).get(mover, 0) > 0
            out: List[Tuple[str, str]] = []
            seen_dest: Set[str] = set()
            for sz in port_to_seas[origin]:
                if not (has_port_ship or mover in sea_nav_owners.get(sz, set())):
                    continue
                for pt in (sea_zones_meta.get(sz) or {}).get("ports") or []:
                    if pt != origin and pt not in seen_dest and pt in decoded:
                        seen_dest.add(pt)
                        out.append((pt, sz))
            return out

        def _is_high_value(sp: dict) -> bool:
            return bool(sp["key"] or sp["capital"] or sp["electorate"])

        # 1. Defensive threats against `target_power`'s high-value spaces
        seen_threats: Set[Tuple[str, str, str]] = set()
        for orig_name, owner_counts in land_by_space.items():
            for enemy_p, enemy_u in owner_counts.items():
                if enemy_p == target_power or enemy_u <= 0:
                    continue
                if not diplo.are_at_war(target_power, enemy_p):
                    continue
                ldrs = leaders_by_space.get(orig_name, {}).get(enemy_p) or []
                ldr_tag = f"+{ldrs[0]}" if ldrs else ""
                # Land reach <= 2 hops
                for dest_name, (hops, cp_cost) in _within_two_hops(orig_name).items():
                    dsp = decoded[dest_name]
                    if _eff_major(dsp["controller"]) != target_power or not _is_high_value(dsp):
                        continue
                    garr = sum(
                        int(u.get("count", 1))
                        for u in dsp["landUnits"]
                        if _eff_major(u["owner"]) in (target_power,) or diplo.are_allied(target_power, _eff_major(u["owner"]) or "")
                    )
                    if enemy_u > garr or (garr == 0 and enemy_u >= 1):
                        sig = (dest_name, enemy_p, orig_name)
                        if sig not in seen_threats:
                            seen_threats.add(sig)
                            key_threats.append({
                                "space": dest_name,
                                "garrison": garr,
                                "enemy": enemy_p,
                                "from": orig_name,
                                "units": enemy_u,
                                "leader": ldrs[0] if ldrs else None,
                                "mode": f"{hops}h/{cp_cost}CP",
                                "score": (10 if dsp["capital"] else (6 if dsp["key"] else 4)) + (enemy_u - garr) - hops,
                                "text": f"{dest_name}({garr}u) <- {enemy_p}@{orig_name}({enemy_u}u{ldr_tag}, {hops}h/{cp_cost}CP)",
                            })
                # 1-sea amphibious transport threat
                if enemy_u >= 2:
                    for dest_name, sz in _amphib_ports(orig_name, enemy_p):
                        dsp = decoded[dest_name]
                        if _eff_major(dsp["controller"]) != target_power or not _is_high_value(dsp):
                            continue
                        garr = sum(
                            int(u.get("count", 1))
                            for u in dsp["landUnits"]
                            if _eff_major(u["owner"]) == target_power
                        )
                        if min(enemy_u, 5) > garr:
                            sig = (dest_name, enemy_p, orig_name)
                            if sig not in seen_threats:
                                seen_threats.add(sig)
                                key_threats.append({
                                    "space": dest_name,
                                    "garrison": garr,
                                    "enemy": enemy_p,
                                    "from": orig_name,
                                    "units": enemy_u,
                                    "leader": ldrs[0] if ldrs else None,
                                    "mode": f"amph:{sz}",
                                    "score": (10 if dsp["capital"] else 6) + (min(enemy_u, 5) - garr) - 1,
                                    "text": f"{dest_name}({garr}u) <- {enemy_p}@{orig_name}({enemy_u}u{ldr_tag}, amph via {sz})",
                                })

        # 2. Offensive exposed enemy high-value spaces within reach of `target_power`
        seen_targets: Set[Tuple[str, str]] = set()
        for orig_name, owner_counts in land_by_space.items():
            my_u = owner_counts.get(target_power, 0)
            if my_u <= 0:
                continue
            ldrs = leaders_by_space.get(orig_name, {}).get(target_power) or []
            ldr_tag = f"+{ldrs[0]}" if ldrs else ""
            for dest_name, (hops, cp_cost) in _within_two_hops(orig_name).items():
                dsp = decoded[dest_name]
                dctrl = _eff_major(dsp["controller"])
                if not dctrl or dctrl == target_power or not _is_high_value(dsp):
                    continue
                if not diplo.are_at_war(target_power, dctrl):
                    continue
                garr = sum(
                    int(u.get("count", 1))
                    for u in dsp["landUnits"]
                    if _eff_major(u["owner"]) != target_power
                )
                if my_u > garr:
                    sig = (dest_name, orig_name)
                    if sig not in seen_targets:
                        seen_targets.add(sig)
                        targets_in_reach.append({
                            "space": dest_name,
                            "controller": dctrl,
                            "garrison": garr,
                            "from": orig_name,
                            "units": my_u,
                            "mode": f"{hops}h/{cp_cost}CP",
                            "score": (10 if dsp["capital"] else (6 if dsp["key"] else 4)) + (my_u - garr) - hops,
                            "text": f"{dest_name}({dctrl}, {garr}u) <- {orig_name}({my_u}u{ldr_tag}, {hops}h/{cp_cost}CP)",
                        })

        key_threats.sort(key=lambda x: (-x["score"], x["space"]))
        targets_in_reach.sort(key=lambda x: (-x["score"], x["space"]))
        key_threats = key_threats[:5]
        targets_in_reach = targets_in_reach[:5]

    return {
        "turn": turn,
        "clocks": clocks,
        "keyThreats": key_threats,
        "targetsInReach": targets_in_reach,
    }


def compute_public_card_intel(
    state: dict,
    *,
    target_power: Optional[str] = None,
    own_hand_pieces: Optional[List[dict]] = None,
) -> dict:
    """
    Fog-of-war-safe public card accounting & live probability tracker:
    - Reconciles Discard Pile (spent this turn — reshuffles next turn per Rule 6.2!),
      Removed From Game, Played Home Cards, and Draw Deck count.
    - Computes live `P(any specific unseen live card is in a rival's hand)` from public
      hand counts minus unplayed Home Cards (strictly public info, zero hand peeking).
    - Lists key unseen Response, Combat, and entered Mandatory cards still live this turn.
    """
    turn = int(((state.get("turn") or {}).get("turn")) or 1)
    decks = state.get("decks") or []
    hands = state.get("hands") or {}
    pc_map = (state.get("maps") or {}).get("Power Cards") or {}
    rulers = extract_rulers(pc_map)
    by_num, by_title = card_meta_index()

    def _piece_card_num(pc: dict) -> Optional[int]:
        num, _ = resolve_card_meta(pc, by_num, by_title)
        return num

    draw_deck_count = 0
    discard_nums: Set[int] = set()
    removed_nums: Set[int] = set()
    discard_titles: List[str] = []
    removed_titles: List[str] = []

    for dk in decks:
        dname = str(dk.get("name") or "")
        if dname == "Cards":
            draw_deck_count = int(dk.get("count") or 0)
        elif dname == "Discard Pile":
            for pc in dk.get("pieces") or []:
                num = _piece_card_num(pc)
                if num is not None:
                    discard_nums.add(num)
                    meta = by_num.get(num) or {}
                    discard_titles.append(f"#{num} {meta.get('title') or pc.get('name') or '?'}")
                else:
                    discard_titles.append(str(pc.get("name") or pc.get("basicName") or "?"))
        elif dname == "Removed From Game":
            for pc in dk.get("pieces") or []:
                num = _piece_card_num(pc)
                if num is not None:
                    removed_nums.add(num)
                    meta = by_num.get(num) or {}
                    removed_titles.append(f"#{num} {meta.get('title') or pc.get('name') or '?'}")
                else:
                    removed_titles.append(str(pc.get("name") or pc.get("basicName") or "?"))

    # Count played Home Cards currently visible on `Power Cards` map per power
    played_home_by_power: Counter = Counter()
    for pc in pc_map.get("pieces") or []:
        props = pc.get("properties") or {}
        if str(props.get("Home") or "") == "1":
            loc = norm_key(str(pc.get("location") or pc.get("zone") or ""))
            for mp in MAJOR_POWERS:
                pmeta = POWERS[mp]
                if any(v in loc for v in (norm_key(mp), norm_key(pmeta["adjective"]))):
                    played_home_by_power[mp] += 1
                    break

    # Public main-deck card count held by rivals (subtracting unplayed Home Cards)
    rival_main_cards = 0
    for mp in MAJOR_POWERS:
        if target_power and mp == target_power:
            continue
        cnt = int((hands.get(mp) or {}).get("count") or 0)
        total_homes = 2 if mp == "Papacy" else 1
        unplayed_homes = max(0, total_homes - played_home_by_power[mp])
        rival_main_cards += max(0, cnt - unplayed_homes)

    own_nums: Set[int] = set()
    for pc in own_hand_pieces or []:
        num = _piece_card_num(pc)
        if num is not None:
            own_nums.add(num)

    # Also treat already-replaced ruler Mandatory cards as resolved (they self-delete in VASSAL)
    resolved_ruler_nums: Set[int] = set()
    for num, (rpwr, rname_low) in _RULER_MANDATORY_RULERS.items():
        cur_r = norm_key(rulers.get(rpwr, ""))
        if cur_r and rname_low in cur_r:
            resolved_ruler_nums.add(num)

    unseen_pool = draw_deck_count + rival_main_cards
    prob_rival_pct = int(round(100.0 * rival_main_cards / unseen_pool)) if unseen_pool > 0 else 0

    all_cards = load_cards_json()
    spent_notable: List[str] = []
    unseen_responses: List[str] = []
    unseen_combats: List[str] = []
    unseen_mandatories: List[str] = []

    for c in all_cards:
        if c.get("variant2P"):
            continue
        cat = str(c.get("category") or "")
        if cat in ("Home", "Diplomacy"):
            continue
        num = c.get("number")
        if not isinstance(num, int) or num >= 200:
            continue
        entry_t = _card_entry_turn(c)
        if entry_t > turn:
            continue
        title = str(c.get("title") or f"#{num}")
        if num in discard_nums:
            if cat in ("Response", "Combat", "Mandatory"):
                spent_notable.append(f"#{num} {title}")
            continue
        if num in removed_nums or num in own_nums or num in resolved_ruler_nums:
            continue
        if cat == "Response":
            unseen_responses.append(title)
        elif cat == "Combat":
            unseen_combats.append(title)
        elif cat == "Mandatory":
            unseen_mandatories.append(f"#{num} {title}")

    return {
        "turn": turn,
        "drawDeckCount": draw_deck_count,
        "rivalMainCards": rival_main_cards,
        "probRivalHeldPct": prob_rival_pct,
        "discardCount": len(discard_titles),
        "removedCount": len(removed_titles),
        "discardTitles": discard_titles,
        "removedTitles": removed_titles,
        "spentNotable": spent_notable,
        "unseenResponses": unseen_responses,
        "unseenCombats": unseen_combats,
        "unseenMandatories": unseen_mandatories,
    }


def build_sitrep_snapshot(
    state: dict,
    decoded: Dict[str, dict],
    sea_pieces: Dict[str, List[dict]],
    diplo: DiplomacyState,
    foreign_wars: List[dict],
    *,
    latest_seq: int,
    target_power: Optional[str] = None,
    own_hand_pieces: Optional[List[dict]] = None,
) -> dict:
    """Build a compact JSON-serializable board snapshot for fast `./his sitrep --delta` diffs."""
    gp = state.get("globalProperties") or {}
    hands = state.get("hands") or {}
    turn = int(((state.get("turn") or {}).get("turn")) or 1)
    by_num, by_title = card_meta_index()

    vps: Dict[str, int] = {}
    hand_counts: Dict[str, int] = {}
    keys: Counter = Counter()
    for p in MAJOR_POWERS:
        raw_vp = gp.get(POWERS[p]["vpProp"])
        try:
            vps[p] = int(raw_vp) if raw_vp is not None and str(raw_vp).strip() != "" else 0
        except (TypeError, ValueError):
            vps[p] = 0
        hand_counts[p] = int((hands.get(p) or {}).get("count") or 0)

    spaces_snap: Dict[str, dict] = {}
    for sp_name, sp in decoded.items():
        if sp["key"] and not sp["unrest"]:
            keys[sp["controller"]] += 1
        units_by_owner: Counter = Counter()
        for u in sp["landUnits"]:
            units_by_owner[u["owner"]] += int(u.get("count", 1))
        naval_by_owner: Counter = Counter()
        for nv in sp["navalUnits"]:
            naval_by_owner[nv["owner"]] += 1
        leaders = sorted(l["name"] for l in sp["leaders"])
        ctrl_allies = diplo.allies_of(sp["controller"]) if sp["controller"] else set()
        is_besieged = bool(
            space_is_fortified(sp)
            and any(u["owner"] not in ctrl_allies for u in sp["landUnits"])
        )
        spaces_snap[sp_name] = {
            "ctrl": sp["controller"],
            "rel": sp["religion"],
            "unrest": bool(sp["unrest"]),
            "siege": is_besieged,
            "units": dict(sorted(units_by_owner.items())),
            "leaders": leaders,
            "naval": dict(sorted(naval_by_owner.items())),
        }

    seas_snap: Dict[str, dict] = {}
    for sz_name, pcs in (sea_pieces or {}).items():
        nv_cnt: Counter = Counter()
        ldrs: List[str] = []
        for pc in pcs:
            ow = infer_piece_owner(pc) or "?"
            if is_leader_piece(pc):
                ldrs.append(piece_display_name(pc))
            else:
                nv_cnt[ow] += 1
        if nv_cnt or ldrs:
            seas_snap[sz_name] = {
                "naval": dict(sorted(nv_cnt.items())),
                "leaders": sorted(ldrs),
            }

    fw_snap: Dict[str, str] = {}
    for fw in foreign_wars or []:
        fw_snap[str(fw.get("key") or fw.get("title") or "?")] = (
            f"{fw.get('friendlyTotal', 0)}/{fw.get('requiredFriendly', 0)} vs {fw.get('enemyTotal', 0)}"
        )

    own_hand_map: Dict[str, str] = {}
    for pc in own_hand_pieces or []:
        pid = str(pc.get("id") or "")
        if not pid:
            continue
        raw_n = str(pc.get("name") or pc.get("basicName") or "?")
        num, meta = resolve_card_meta(pc, by_num, by_title)
        own_hand_map[pid] = f"#{num} {meta.get('title') or raw_n}" if num is not None else raw_n

    return {
        "turn": turn,
        "logSeq": int(latest_seq),
        "power": target_power,
        "vps": vps,
        "hands": hand_counts,
        "keys": {p: keys[p] for p in ("Ottoman", "Hapsburgs", "England", "France", "Papacy")},
        "protSpaces": int(gp.get("ProtestantSpaces") or 0),
        "wars": sorted(diplo.wars),
        "allies": sorted(diplo.allies),
        "foreignWars": fw_snap,
        "ownHand": own_hand_map,
        "spaces": spaces_snap,
        "seas": seas_snap,
    }


def diff_sitrep_snapshots(prev: dict, curr: dict) -> dict:
    """Compute a concise, high-signal semantic diff between two sitrep snapshots."""
    vp_changes: List[str] = []
    for p in MAJOR_POWERS:
        old_v = int((prev.get("vps") or {}).get(p, 0))
        new_v = int((curr.get("vps") or {}).get(p, 0))
        if old_v != new_v:
            vp_changes.append(f"{p} {old_v}->{new_v} ({new_v - old_v:+d})")

    key_changes: List[str] = []
    for p in ("Ottoman", "Hapsburgs", "England", "France", "Papacy"):
        old_k = int((prev.get("keys") or {}).get(p, 0))
        new_k = int((curr.get("keys") or {}).get(p, 0))
        if old_k != new_k:
            key_changes.append(f"{p} {old_k}->{new_k}")

    hand_changes: List[str] = []
    for p in MAJOR_POWERS:
        old_h = int((prev.get("hands") or {}).get(p, 0))
        new_h = int((curr.get("hands") or {}).get(p, 0))
        if old_h != new_h:
            hand_changes.append(f"{p} {old_h}->{new_h}")

    prot_old = int(prev.get("protSpaces") or 0)
    prot_new = int(curr.get("protSpaces") or 0)
    prot_delta = prot_new - prot_old

    old_wars = set(prev.get("wars") or [])
    new_wars = set(curr.get("wars") or [])
    old_allies = set(prev.get("allies") or [])
    new_allies = set(curr.get("allies") or [])

    diplo_changes: List[str] = []
    for w in sorted(new_wars - old_wars):
        diplo_changes.append(f"+WAR({w})")
    for w in sorted(old_wars - new_wars):
        diplo_changes.append(f"-WAR({w})")
    for a in sorted(new_allies - old_allies):
        diplo_changes.append(f"+ALLY({a})")
    for a in sorted(old_allies - new_allies):
        diplo_changes.append(f"-ALLY({a})")

    fw_changes: List[str] = []
    old_fws = prev.get("foreignWars") or {}
    new_fws = curr.get("foreignWars") or {}
    for k in sorted(set(old_fws.keys()) | set(new_fws.keys())):
        if old_fws.get(k) != new_fws.get(k):
            if k not in old_fws:
                fw_changes.append(f"+{k}({new_fws[k]})")
            elif k not in new_fws:
                fw_changes.append(f"-{k}(cleared)")
            else:
                fw_changes.append(f"{k}: {old_fws[k]} -> {new_fws[k]}")

    old_hand = prev.get("ownHand") or {}
    new_hand = curr.get("ownHand") or {}
    own_added = [new_hand[k] for k in sorted(set(new_hand.keys()) - set(old_hand.keys()))]
    own_removed = [old_hand[k] for k in sorted(set(old_hand.keys()) - set(new_hand.keys()))]

    changed_spaces: List[str] = []
    old_spaces = prev.get("spaces") or {}
    new_spaces = curr.get("spaces") or {}
    for sp_name in sorted(set(old_spaces.keys()) | set(new_spaces.keys())):
        a = old_spaces.get(sp_name) or {}
        b = new_spaces.get(sp_name) or {}
        if a == b:
            continue
        bits: List[str] = []
        if a.get("ctrl") != b.get("ctrl"):
            bits.append(f"ctrl {a.get('ctrl')}->{b.get('ctrl')}")
        if a.get("rel") != b.get("rel"):
            bits.append(f"rel {a.get('rel')}->{b.get('rel')}")
        if a.get("unrest") != b.get("unrest"):
            bits.append("UNREST+" if b.get("unrest") else "unrest-cleared")
        if a.get("siege") != b.get("siege"):
            bits.append("BESIEGED" if b.get("siege") else "siege-lifted")
        if a.get("units") != b.get("units"):
            u_old = a.get("units") or {}
            u_new = b.get("units") or {}
            u_parts = []
            for ow in sorted(set(u_old.keys()) | set(u_new.keys())):
                ov, nv = int(u_old.get(ow, 0)), int(u_new.get(ow, 0))
                if ov != nv:
                    u_parts.append(f"{ow} {ov}->{nv}u")
            if u_parts:
                bits.append("units: " + ", ".join(u_parts))
        if a.get("leaders") != b.get("leaders"):
            lo, ln = set(a.get("leaders") or []), set(b.get("leaders") or [])
            l_parts = [f"+{x}" for x in sorted(ln - lo)] + [f"-{x}" for x in sorted(lo - ln)]
            if l_parts:
                bits.append("leaders: " + ", ".join(l_parts))
        if a.get("naval") != b.get("naval"):
            n_old = a.get("naval") or {}
            n_new = b.get("naval") or {}
            n_parts = []
            for ow in sorted(set(n_old.keys()) | set(n_new.keys())):
                ov, nv = int(n_old.get(ow, 0)), int(n_new.get(ow, 0))
                if ov != nv:
                    n_parts.append(f"{ow} {ov}->{nv}s")
            if n_parts:
                bits.append("naval: " + ", ".join(n_parts))
        if bits:
            changed_spaces.append(f"{sp_name}: " + "; ".join(bits))

    changed_seas: List[str] = []
    old_seas = prev.get("seas") or {}
    new_seas = curr.get("seas") or {}
    for sz_name in sorted(set(old_seas.keys()) | set(new_seas.keys())):
        a = old_seas.get(sz_name) or {}
        b = new_seas.get(sz_name) or {}
        if a == b:
            continue
        bits = []
        if a.get("naval") != b.get("naval"):
            n_old, n_new = a.get("naval") or {}, b.get("naval") or {}
            n_parts = [
                f"{ow} {int(n_old.get(ow, 0))}->{int(n_new.get(ow, 0))}s"
                for ow in sorted(set(n_old.keys()) | set(n_new.keys()))
                if int(n_old.get(ow, 0)) != int(n_new.get(ow, 0))
            ]
            if n_parts:
                bits.append(", ".join(n_parts))
        if a.get("leaders") != b.get("leaders"):
            lo, ln = set(a.get("leaders") or []), set(b.get("leaders") or [])
            bits.extend([f"+{x}" for x in sorted(ln - lo)] + [f"-{x}" for x in sorted(lo - ln)])
        if bits:
            changed_seas.append(f"[{sz_name}]: " + "; ".join(bits))

    has_changes = bool(
        vp_changes or key_changes or hand_changes or prot_delta or diplo_changes
        or fw_changes or own_added or own_removed or changed_spaces or changed_seas
    )
    return {
        "fromTurn": prev.get("turn"),
        "toTurn": curr.get("turn"),
        "fromSeq": prev.get("logSeq"),
        "toSeq": curr.get("logSeq"),
        "hasChanges": has_changes,
        "vpChanges": vp_changes,
        "keyChanges": key_changes,
        "handChanges": hand_changes,
        "protSpacesDelta": prot_delta,
        "protSpacesNow": prot_new,
        "diploChanges": diplo_changes,
        "foreignWarChanges": fw_changes,
        "ownHandAdded": own_added,
        "ownHandRemoved": own_removed,
        "changedSpaces": changed_spaces,
        "changedSeas": changed_seas,
    }
