#!/usr/bin/env python3
"""
Turn-level domain logic: Phase 2 Card Draw calculation, Rule 11 Pass legality,
Rule 23 VP Audit, Phase 7 New World scanning, and Sitrep alerts.
"""

from __future__ import annotations

from collections import Counter
import re
from typing import Dict, List, Optional, Tuple

from bridge_common import MAJOR_POWERS, norm_key, normalize_power

from .data import (
    POWERS,
    card_meta_index,
    decode_spaces,
    infer_piece_owner,
    load_tables_json,
)
from .diplomacy import extract_rulers
from .religion import extract_active_debaters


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
        if "-1 card" in low or "+1 card" in low or "fugger" in low or "persia" in low or "master of italy" in low:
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

    keys_clean: Counter = Counter()
    keys_unrest: Counter = Counter()
    prot_spaces_clean = 0
    prot_spaces_unrest = 0
    prot_eng_clean = 0
    prot_electorates_clean = 0

    for sp in decoded.values():
        if sp["key"]:
            if sp["unrest"]:
                keys_unrest[sp["controller"]] += 1
            else:
                keys_clean[sp["controller"]] += 1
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
        elif any(k in bn.lower() for k in ("edward", "elizabeth", "thomas more", "servetus", "gonzaga", "st. lawrence", "mississippi", "great lakes", "pacific")):
            val = 1
        elif any(k in bn.lower() for k in ("amazon", "aztec", "inca", "maya")):
            val = 2
        elif "circumnav" in bn.lower():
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
        ("MayaConquered", 2, "maya"),
    ]
    for prop_name, val, kw in nw_checks:
        raw = str(gp.get(prop_name) or "none").strip()
        p_owner = normalize_power(raw)
        if p_owner and p_owner in MAJOR_POWERS:
            if not any(kw in x.lower() for x in bonus_items[p_owner]):
                nw_vp[p_owner] += val

    burnt_vp = 0
    disgraced_vp = 0
    for deb in extract_active_debaters({"Religion": rel_map}, include_offboard=False, include_excomm_luther=False):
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
            parts["electorates"] = prot_electorates_clean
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
        "protSpacesClean": prot_spaces_clean,
        "protSpacesUnrest": prot_spaces_unrest,
        "protElectoratesClean": prot_electorates_clean,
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


def compute_new_world_plan(state: dict, tables: Optional[dict] = None) -> dict:
    """Scan live Map for Phase 7 New World expeditions (`Crossing Atlantic`), colonies, and conquests."""
    tbl = tables if tables is not None else load_tables_json()
    nw_tbl = tbl.get("newWorld") or {}
    live_map = (state.get("maps") or {}).get("Map") or {}
    gp = state.get("globalProperties") or {}

    explorations: List[dict] = []
    conquests: List[dict] = []
    colonies: List[dict] = []
    modifiers: List[str] = []

    for p in live_map.get("pieces") or []:
        zn = str(p.get("zone") or "")
        bn = str(p.get("basicName") or p.get("name") or "")
        nm = str(p.get("name") or bn)
        low = f"{bn} {nm}".lower()
        if zn == "Crossing Atlantic" and norm_key(bn) != "crossing atlantic":
            owner = infer_piece_owner(p)
            if owner not in ("Hapsburgs", "England", "France"):
                owner = None
            if "explor" in low or "cabot" in low:
                uncharted = "uncharted" in low or "-1" in low
                explorations.append({"power": owner or "?", "name": nm, "basicName": bn, "id": p["id"], "uncharted": uncharted})
            elif "conquest" in low:
                conquests.append({"power": owner or "?", "name": nm, "basicName": bn, "id": p["id"]})
            elif any(k in low for k in ("smallpox", "mercator")):
                modifiers.append(f"{bn}@{zn}")
        elif zn == "Colonies" and bn and bn not in ("France", "England", "Hapsburg"):
            colonies.append({"name": nm, "basicName": bn, "location": p.get("location"), "id": p["id"]})
        elif zn == "Galleons" and bn:
            modifiers.append(f"Galleons:{bn}")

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

    imp = (runtime or {}).get("impulse") or {}
    if imp.get("power") == power and (imp.get("card") or imp.get("cpSpent")):
        bud = imp.get("cpBudget")
        spent = int(imp.get("cpSpent") or 0)
        rem_s = f", {bud - spent} left" if bud is not None else ""
        alerts.append(f"Impulse ledger: card={imp.get('card') or '?'} | CP spent={spent}/{bud if bud is not None else '?'}{rem_s}")

    return alerts
