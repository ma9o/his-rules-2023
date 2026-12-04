#!/usr/bin/env python3
"""
Religious domain logic: Reformation / Counter-Reformation (Rules 18.3 / 18.4),
Electorate regular deployment (Rules 18.2 / 21.6), and Theological Debate scanning.
"""

from __future__ import annotations

from collections import deque
from typing import Dict, List, Optional, Set, Tuple

from his_cli.infra import norm_key, normalize_power

from .data import debater_bonus_map, piece_display_name, space_has_jesuit


TRANSLATION_DEBATERS: Dict[str, str] = {
    "luther": "German",
    "melanchthon": "German",
    "tyndale": "English",
    "coverdale": "English",
    "olivetan": "French",
}

# Rule 18.2 debater Reformation / Counter-Reformation bonus rules
_REFO_DEBATER_RULES: Dict[str, dict] = {
    # Catholic Counter-Reformation
    "canisius": {"camp": "Catholic", "dice": 1, "extraAttempts": 0, "anchorSpace": "Regensburg", "maxSteps": 2},
    "faber": {"camp": "Catholic", "dice": 2, "extraAttempts": 0, "electorateOnly": True},
    "contarini": {"camp": "Catholic", "dice": 1, "extraAttempts": 0, "anchorLeader": "Charles V", "maxSteps": 2},
    "caraffa": {"camp": "Catholic", "dice": 0, "extraAttempts": 1, "targetZone": "All"},
    "cajetan": {"camp": "Catholic", "dice": 0, "extraAttempts": 1},
    "tetzel": {"camp": "Catholic", "dice": 0, "extraAttempts": 0, "stPetersCp": True},
    # Protestant Reformation
    "zwingli": {"camp": "Protestant", "dice": 1, "extraAttempts": 0, "anchorSpace": "Zürich", "maxSteps": 2},
    "bucer": {"camp": "Protestant", "dice": 1, "extraAttempts": 0, "anchorSpace": "Strasburg", "maxSteps": 2},
    "oekolampadius": {"camp": "Protestant", "dice": 1, "extraAttempts": 0, "anchorSpace": "Basel", "maxSteps": 2},
    "cop": {"camp": "Protestant", "dice": 1, "extraAttempts": 0, "anchorSpace": "Paris", "maxSteps": 2},
    "farel": {"camp": "Protestant", "dice": 1, "extraAttempts": 0, "anchorSpace": "Geneva", "maxSteps": 2},
    "cranmer": {"camp": "Protestant", "dice": 1, "extraAttempts": 0, "anchorSpace": "London", "maxSteps": 2},
    "knox": {"camp": "Protestant", "dice": 1, "extraAttempts": 0, "homes": ("England", "Scotland")},
    "latimer": {"camp": "Protestant", "dice": 1, "extraAttempts": 0, "homes": ("England",)},
    "wishart": {"camp": "Protestant", "dice": 1, "extraAttempts": 0, "homes": ("Scotland",)},
    "carlstadt": {"camp": "Protestant", "dice": 0, "extraAttempts": 1, "zone": "German", "unrestOnFail": True},
    "calvin": {"camp": "Protestant", "dice": 0, "extraAttempts": 1, "zone": "French"},
}


def _resolve_decoded_space(decoded: Dict[str, dict], name: str) -> Optional[str]:
    """Resolve `name` against `decoded` keys exact-first, then accent/case-insensitive via `norm_key`."""
    if name in decoded:
        return name
    nk = norm_key(name)
    for k in decoded:
        if norm_key(k) == nk:
            return k
    return None


def _land_step_distance(decoded: Dict[str, dict], src: str, dst: str, max_steps: int = 2) -> Optional[int]:
    """Shortest land hop distance (roads or passes) between two spaces up to `max_steps`."""
    src_k = _resolve_decoded_space(decoded, src)
    dst_k = _resolve_decoded_space(decoded, dst)
    if src_k is None or dst_k is None:
        return None
    if src_k == dst_k:
        return 0
    q: deque = deque([(src_k, 0)])
    seen: Set[str] = {src_k}
    while q:
        cur, dist = q.popleft()
        if dist >= max_steps:
            continue
        sp = decoded[cur]
        for nxt in list(sp.get("roads") or []) + list(sp.get("passes") or []):
            if nxt == dst_k:
                return dist + 1
            if nxt in decoded and nxt not in seen:
                seen.add(nxt)
                q.append((nxt, dist + 1))
    return None


def evaluate_refo_debater_bonus(
    debater_name: str,
    target_space: str,
    is_counter: bool,
    decoded: Dict[str, dict],
    active_debaters: List[dict],
    *,
    allow_committed: bool = False,
) -> dict:
    """
    Validate and compute Rule 18.2 debater bonus for a Reformation (`is_counter=False`)
    or Counter-Reformation (`is_counter=True`) attempt at `target_space`.
    """
    dk = norm_key(debater_name)
    rule = _REFO_DEBATER_RULES.get(dk)
    expected_camp = "Catholic" if is_counter else "Protestant"

    if rule is None:
        return {
            "ok": False,
            "error": (
                f"Rule 18.2: '{debater_name}' does not provide a "
                f"{'Counter-Reformation' if is_counter else 'Reformation'} bonus."
            ),
            "dice": 0,
            "extraAttempts": 0,
            "debater": None,
            "notes": [],
        }

    if rule["camp"] != expected_camp:
        return {
            "ok": False,
            "error": (
                f"Rule 18.2: '{debater_name}' is a {rule['camp']} debater and cannot be used for "
                f"{'Counter-Reformation' if is_counter else 'Reformation'}."
            ),
            "dice": 0,
            "extraAttempts": 0,
            "debater": None,
            "notes": [],
        }

    match = next(
        (d for d in active_debaters if norm_key(d.get("name")) == dk and d.get("status") == "active"),
        None,
    )
    if match is None:
        return {
            "ok": False,
            "error": f"Rule 18.2: Debater '{debater_name}' is not active on the Religion board (offboard/burned/disgraced).",
            "dice": 0,
            "extraAttempts": 0,
            "debater": None,
            "notes": [],
        }
    if match.get("committed") and not allow_committed:
        return {
            "ok": False,
            "error": f"Rule 18.2: Debater '{match['name']}' is already committed and cannot provide a bonus this turn.",
            "dice": 0,
            "extraAttempts": 0,
            "debater": match,
            "notes": [],
        }

    sp = decoded.get(target_space)
    if sp is None:
        return {
            "ok": False,
            "error": f"Unknown target space '{target_space}'.",
            "dice": 0,
            "extraAttempts": 0,
            "debater": match,
            "notes": [],
        }

    if rule.get("electorateOnly") and not sp.get("electorate"):
        return {
            "ok": False,
            "error": f"Rule 18.2: {match['name']} bonus applies only against an Electorate ({target_space} is not an Electorate).",
            "dice": 0,
            "extraAttempts": 0,
            "debater": match,
            "notes": [],
        }
    if rule.get("zone") and norm_key(sp.get("language")) != norm_key(rule["zone"]):
        return {
            "ok": False,
            "error": f"Rule 18.2: {match['name']} bonus applies only in the {rule['zone']} language zone ({target_space} is {sp.get('language') or 'None'}).",
            "dice": 0,
            "extraAttempts": 0,
            "debater": match,
            "notes": [],
        }
    if rule.get("homes") and sp.get("home") not in rule["homes"]:
        return {
            "ok": False,
            "error": f"Rule 18.2: {match['name']} bonus applies only in {'/'.join(rule['homes'])} home spaces ({target_space} is {sp.get('home')}).",
            "dice": 0,
            "extraAttempts": 0,
            "debater": match,
            "notes": [],
        }
    if rule.get("anchorSpace"):
        anchor = rule["anchorSpace"]
        max_st = int(rule.get("maxSteps", 2))
        dist = _land_step_distance(decoded, anchor, target_space, max_steps=max_st)
        if dist is None:
            return {
                "ok": False,
                "error": f"Rule 18.2: {match['name']} bonus applies only within {max_st} spaces of {anchor} ({target_space} is out of range).",
                "dice": 0,
                "extraAttempts": 0,
                "debater": match,
                "notes": [],
            }
    if rule.get("anchorLeader"):
        ldr_q = norm_key(rule["anchorLeader"])
        ldr_space = next(
            (sn for sn, s_obj in decoded.items() if any(norm_key(l.get("name")) == ldr_q for l in s_obj.get("leaders") or [])),
            None,
        )
        max_st = int(rule.get("maxSteps", 2))
        if not ldr_space or _land_step_distance(decoded, ldr_space, target_space, max_steps=max_st) is None:
            return {
                "ok": False,
                "error": f"Rule 18.2: {match['name']} bonus applies only within {max_st} spaces of {rule['anchorLeader']} (currently at {ldr_space or 'not on map'}).",
                "dice": 0,
                "extraAttempts": 0,
                "debater": match,
                "notes": [],
            }

    notes: List[str] = []
    if rule.get("dice"):
        notes.append(f"+{rule['dice']}d6 from {match['name']}")
    if rule.get("extraAttempts"):
        notes.append(f"+{rule['extraAttempts']} extra attempt (3 total) from {match['name']}")
    if rule.get("unrestOnFail"):
        notes.append("Carlstadt: place Unrest in target space if attempt fails")
    if rule.get("stPetersCp"):
        notes.append("Tetzel: +1 CP to St. Peter's per space attempted")
    return {
        "ok": True,
        "error": None,
        "dice": int(rule.get("dice", 0)),
        "extraAttempts": int(rule.get("extraAttempts", 0)),
        "targetZone": rule.get("targetZone"),
        "stPetersCp": bool(rule.get("stPetersCp", False)),
        "unrestOnFail": bool(rule.get("unrestOnFail", False)),
        "debater": match,
        "notes": notes,
    }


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
    *,
    augsburg_confession: bool = False,
    att_die_mod: int = 0,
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

    eff_att_die_mod = 0
    cath_bonus_notes: List[str] = []
    if is_counter:
        if augsburg_confession:
            eff_att_die_mod -= 1
            cath_bonus_notes.append("-1 per Papal die (Augsburg Confession active)")
    else:
        if att_die_mod and in_zone is True:
            eff_att_die_mod += int(att_die_mod)
            bonus_notes.append(f"{att_die_mod:+d} per Protestant die (Full Bible / Calvin's Institutes in target zone)")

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
        aug_s = "; -1 per Papal die (Augsburg Confession -> max modified 5, no auto-6)" if augsburg_confession else ""
        if in_zone is True and pope_wins_ties:
            attacker_wins_ties = True
            auto_s = "" if augsburg_confession else "; 6 = auto-success"
            tie_str = f"Papacy wins ties ({papal_ruler} + in target zone){auto_s}{aug_s}"
        elif in_zone is False:
            tie_str = f"Protestant wins ties (outside target zone){aug_s}"
        elif not pope_wins_ties:
            tie_str = f"Protestant wins ties (Papal ruler is {papal_ruler}; needs Paul III or Julius III){aug_s}"
        else:
            tie_str = f"Papacy wins ties if targeting {target['language'] or '(none)'} ({papal_ruler}); otherwise Protestant wins ties{aug_s}"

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
        "augsburgConfession": augsburg_confession,
        "inTargetZone": in_zone,
        "attDieMod": eff_att_die_mod,
        "protestantBaseDice": prot_base,
        "protestantBonusDice": prot_bonus,
        "protestantTotalDice": prot_base + prot_bonus,
        "protestantSources": prot_sources + bonus_notes,
        "catholicDice": cath_base,
        "catholicSources": cath_sources + cath_bonus_notes,
        "attackerWinsTies": attacker_wins_ties,
        "tieRule": tie_str,
        "ignoredAdjacent": ignored_notes,
    }


def exact_refo_win_prob(
    att_dice: int,
    def_dice: int,
    att_wins_ties: bool,
    att_die_mod: int = 0,
) -> float:
    """Exact probability that max(att_dice d6) + att_die_mod beats (or ties if att_wins_ties) max(def_dice d6)."""
    def cdf(n: int, k: int) -> float:
        if k <= 0:
            return 0.0
        if k >= 6:
            return 1.0
        return (k / 6.0) ** n

    prob = 0.0
    for a in range(1, 7):
        pa = cdf(att_dice, a) - cdf(att_dice, a - 1)
        mod_a = a + int(att_die_mod)
        win_d_max = mod_a if att_wins_ties else (mod_a - 1)
        prob += pa * cdf(def_dice, win_d_max)
    return prob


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


def plan_electorate_deploy(live_map: dict, sp_obj: dict, sl_active: bool) -> dict:
    """
    Plan Rule 18.2 / 21.6 Electorate regular deployment when converting an Electorate to Protestant.
    Returns `{"pieceIds": [...], "pieceNames": [...], "region": sp_obj["vassalRegion"], "note": Optional[str]}`.
    """
    sp_name = sp_obj["name"]
    region = sp_obj.get("vassalRegion") or sp_name
    if not sp_obj.get("electorate"):
        return {"pieceIds": [], "pieceNames": [], "region": region, "note": None}

    waiting = find_electorate_display_pieces(live_map, sp_name)
    if not waiting:
        return {"pieceIds": [], "pieceNames": [], "region": region, "note": None}

    can_dep, reason = can_deploy_electorate_regulars(sp_obj, sl_active)
    if can_dep:
        return {
            "pieceIds": [p["id"] for p in waiting],
            "pieceNames": [piece_display_name(p) for p in waiting],
            "region": region,
            "note": None,
        }
    return {
        "pieceIds": [],
        "pieceNames": [],
        "region": region,
        "note": reason,
    }


def extract_active_debaters(
    maps: dict,
    *,
    include_offboard: bool = False,
    include_excomm_luther: bool = True,
) -> List[dict]:
    """
    Scan VASSAL maps (`Religion`, `Power Cards`, `Map`) for theological debater pieces,
    unifying `cmd_debaters`, `cmd_debate`, `cmd_refo`, `compute_vp_audit`, and `compute_sitrep_alerts`.
    """
    bonus_idx = debater_bonus_map()
    debaters: List[dict] = []
    seen_ids: Set[str] = set()

    for map_name in ("Religion", "Power Cards", "Map"):
        m_obj = (maps or {}).get(map_name)
        if not m_obj:
            continue
        for p in m_obj.get("pieces") or []:
            props = p.get("properties") or {}
            if "DebateVal" not in props:
                continue
            dname = str(p.get("basicName") or p.get("name") or "")
            loc = str(p.get("location") or "")
            is_excomm = bool(map_name == "Map" and "turn" in loc.lower())
            if is_excomm and not include_excomm_luther:
                continue
            if not is_excomm and loc == "offboard" and not include_offboard:
                continue
            pid = p["id"]
            if pid in seen_ids:
                continue
            seen_ids.add(pid)

            comm_raw = str(props.get("Commitment") or p.get("name") or ("Committed" if is_excomm else ""))
            raw_val = props.get("DebateVal")
            val_int = int(raw_val) if (raw_val is not None and str(raw_val).lstrip("-").isdigit()) else 0
            rel = str(props.get("Religion") or "Other")
            meta = bonus_idx.get(norm_key(dname)) or {}
            loc_low = loc.lower()
            zn_low = str(p.get("zone") or "").lower()
            if "burn" in loc_low or "burn" in zn_low or (map_name == "Power Cards" and "papacy" in zn_low and "bonus" in zn_low):
                status = "burned"
            elif "disgrac" in loc_low or "disgrac" in zn_low or (map_name == "Power Cards" and "protestant" in zn_low and "bonus" in zn_low):
                status = "disgraced"
            elif is_excomm:
                status = "excommunicated"
            elif loc == "offboard":
                status = "offboard"
            else:
                status = "active"

            debaters.append({
                "id": pid,
                "name": dname,
                "val": val_int,
                "religion": rel,
                "commitment": comm_raw,
                "committed": comm_raw.lower().startswith("comm") or is_excomm,
                "excommunicated": is_excomm,
                "status": status,
                "map": map_name,
                "location": loc,
                "entryTurn": props.get("EntryTurn"),
                "bonus": meta.get("bonus") or "",
                "meta": meta,
            })

    return debaters
