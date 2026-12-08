#!/usr/bin/env python3
"""
Focused unit tests for `his_cli.domain` decomposition, bug fixes, and Wave 2 domain contracts.
"""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import his_cli.domain as domain
import his_cli.infra as infra
from his_cli.infra import BridgeHttpError, roll_vassal_dice
from his_cli.domain.combat import (
    _collect_side_forces,
    _gather_naval_location,
    _legal_naval_retreats,
    _summarize_naval_forces,
    compute_assault,
    compute_field_battle,
    compute_naval_battle,
    compute_naval_casualties,
    compute_piracy_info,
)
from his_cli.domain.data import (
    LAND_UNIT_KINDS,
    MAX_BOARD_SNAP_DIST_PX,
    NAVAL_LEADERS,
    NAVAL_UNIT_KINDS,
    POOL_RETURN_COORDS,
    _is_naval_or_naval_leader,
    _naval_piece_owner,
    _nearest_sea_zone,
    build_space_lookup,
    card_meta_index,
    decode_spaces,
    get_space_lookup,
    infer_piece_owner,
    is_schmalkaldic_active,
    load_cards_json,
    load_map_json,
    load_tables_json,
    parse_signed_unit_spec,
    sea_zone_move_payload,
    space_has_fortress,
    space_is_fortified,
)
from his_cli.domain.diplomacy import DiplomacyState, format_leader_badge
from his_cli.domain.foreign_war import (
    FOREIGN_WAR_SPECS,
    extract_foreign_wars,
    find_active_foreign_war,
    is_foreign_war_card_title,
    plan_foreign_war_build,
    plan_foreign_war_divert,
    plan_foreign_war_losses,
    plan_foreign_war_start,
    plan_foreign_war_victory,
    resolve_foreign_war_spec,
)
from his_cli.domain.movement import (
    _select_land_formation,
    _select_naval_formation,
    compute_battle_react_facts,
    filter_spaces,
    find_shortest_land_path,
    parse_unit_spec,
    plan_deploy,
    plan_intercept_or_avoid,
    plan_march,
    plan_march_route,
    plan_retreat,
    plan_sail,
    plan_transport,
    trace_friendly_path,
    trace_loc,
)
from his_cli.domain.religion import extract_active_debaters, plan_electorate_deploy
from his_cli.domain.turn import (
    _nw_match_piece_cmd,
    compute_chateau_plan,
    compute_new_world_plan,
    compute_new_world_riches_plan,
    compute_pregnancy_plan,
    compute_sitrep_alerts,
    compute_vp_audit,
    evaluate_chateau_roll,
    evaluate_pregnancy_roll,
    evaluate_raider_roll,
    evaluate_riches_roll,
    resolve_new_world_outcome,
)
from his_cli.domain.units import (
    build_pool_return_actions,
    check_winter_violations,
    compute_all_forces,
    compute_power_forces,
    format_all_forces_lines,
    plan_build,
    plan_unit_adjustment,
    plan_winter_cleanup,
)
from his_cli.domain.validation import (
    UNIT_BUILD_COSTS,
    format_validation_lines,
    make_validation,
    validate_build,
)


def _piece(
    pid: str,
    *,
    name: str = "",
    basic: str = "",
    loc: str = "",
    zone: str = "",
    x: int = 0,
    y: int = 0,
    props: dict | None = None,
) -> dict:
    return {
        "id": pid,
        "name": name,
        "basicName": basic,
        "location": loc,
        "zone": zone,
        "x": x,
        "y": y,
        "properties": props or {},
    }


class TestDomainCleanupAndFixes(unittest.TestCase):
    def setUp(self) -> None:
        self.map_json = load_map_json()
        self.tables_json = load_tables_json()

    def test_integrated_package_structure_and_domain_exports(self) -> None:
        # Verify canonical his_cli package structure and key public domain exports.
        self.assertTrue(os.path.exists(os.path.join(_SCRIPT_DIR, "his_cli", "__init__.py")))
        self.assertTrue(os.path.exists(os.path.join(_SCRIPT_DIR, "his_cli", "commands", "__init__.py")))
        for sym in (
            "plan_march",
            "infer_piece_owner",
            "is_schmalkaldic_active",
            "find_shortest_land_path",
            "trace_friendly_path",
            "plan_electorate_deploy",
            "extract_active_debaters",
            "check_winter_violations",
            "plan_winter_cleanup",
            "resolve_new_world_outcome",
        ):
            self.assertIn(sym, domain.__all__)
            self.assertTrue(hasattr(domain, sym), f"his_cli.domain missing {sym}")
        self.assertEqual(LAND_UNIT_KINDS, ("regular", "mercenary", "cavalry"))
        self.assertEqual(NAVAL_UNIT_KINDS, ("squadron", "corsair"))
        self.assertEqual(POOL_RETURN_COORDS, (200, 200))

    def test_lru_cache_loaders_and_card_meta_index(self) -> None:
        load_map_json.cache_clear()
        load_cards_json.cache_clear()
        load_tables_json.cache_clear()

        m1 = load_map_json()
        m2 = load_map_json()
        c1 = load_cards_json()
        c2 = load_cards_json()
        t1 = load_tables_json()
        t2 = load_tables_json()

        self.assertIs(m1, m2)
        self.assertIs(c1, c2)
        self.assertIs(t1, t2)
        self.assertGreaterEqual(load_map_json.cache_info().hits, 1)
        self.assertGreaterEqual(load_cards_json.cache_info().hits, 1)
        self.assertGreaterEqual(load_tables_json.cache_info().hits, 1)

        by_num, by_title = card_meta_index()
        self.assertIn(31, by_num)
        self.assertIn("foul weather", by_title)
        self.assertEqual(by_num[31]["title"], by_title["foul weather"]["title"])

    def test_infer_piece_owner_variants(self) -> None:
        self.assertEqual(infer_piece_owner(_piece("p1", props={"Owner": "Hapsburg"})), "Hapsburgs")
        self.assertEqual(infer_piece_owner(_piece("p2", props={"Power": "Papal"})), "Papacy")
        self.assertEqual(
            infer_piece_owner(_piece("p3", name="None", props={"ShipType": "Venetian squadron"})),
            "Venice",
        )
        self.assertEqual(infer_piece_owner(_piece("p4", name="Ottoman corsair")), "Ottoman")
        self.assertEqual(infer_piece_owner(_piece("p5", name="4 Scottish regulars")), "Scotland")
        self.assertEqual(infer_piece_owner(_piece("p6", basic="Hapsburg Exploration")), "Hapsburgs")
        self.assertEqual(infer_piece_owner(_piece("p7", name="At War", basic="At War")), None)

    def test_is_schmalkaldic_active(self) -> None:
        diplo_sl = DiplomacyState(["Hapsburgs and the Protestants"], [])
        diplo_pap = DiplomacyState(["Papacy and the Protestants"], [])
        diplo_none = DiplomacyState(["France and Hapsburgs"], [])

        # Global property takes precedence when present
        self.assertTrue(is_schmalkaldic_active({"SLeague": "yes"}, diplo_none))
        self.assertTrue(is_schmalkaldic_active({"SLeague": "1"}, diplo_none))
        self.assertFalse(is_schmalkaldic_active({"SLeague": "no"}, diplo_sl))
        self.assertFalse(is_schmalkaldic_active({"SLeague": "false"}, diplo_sl))
        self.assertFalse(is_schmalkaldic_active({"SLeague": "0"}, diplo_sl))

        # Missing SLeague falls back to diplo
        self.assertTrue(is_schmalkaldic_active({}, diplo_sl))
        self.assertTrue(is_schmalkaldic_active({"OttomanVP": "10"}, diplo_pap))
        self.assertFalse(is_schmalkaldic_active(None, diplo_none))
        self.assertFalse(is_schmalkaldic_active(None, None))

    def test_decode_spaces_normalizes_unit_kind_and_folds_spawned_fortress(self) -> None:
        dijon = self.map_json["spaces"]["Dijon"]
        paris = self.map_json["spaces"]["Paris"]
        oran = self.map_json["spaces"]["Oran"]
        live_map = {
            "pieces": [
                _piece("hex_dij", name="N", loc="Dijon", x=dijon["x"], y=dijon["y"], props={"Status": "2"}),
                _piece("fort_dij", name="Fortress", basic="Fortress", loc="Dijon", x=dijon["x"], y=dijon["y"]),
                _piece("fr_reg_dij", name="4 French regulars", basic="France 4", loc="Dijon", x=dijon["x"], y=dijon["y"]),
                _piece("fr_merc_dij", name="2 French mercenaries", basic="France 2", loc="Dijon", x=dijon["x"], y=dijon["y"]),
                _piece("hap_reg_dij", name="1 Hapsburg regular", basic="Hapsburg 1", loc="Dijon", x=dijon["x"], y=dijon["y"]),
                _piece("hex_par", name="N", loc="Paris", x=paris["x"], y=paris["y"], props={"Status": "4"}),
                _piece("fr_par", name="4 French regulars", basic="France 4", loc="Paris", x=paris["x"], y=paris["y"]),
                _piece("hex_oran", name="N", loc="Oran", x=oran["x"], y=oran["y"], props={"Status": "2"}),
                _piece("fort_oran", name="Fortress", basic="Fortress", loc="Oran", x=oran["x"], y=oran["y"]),
                _piece("war_fh", name="At War", basic="At War", loc="France and Hapsburgs", zone="MajorPowerDiplomacy"),
            ]
        }
        decoded, _seas = decode_spaces(live_map, self.map_json)
        self.assertEqual([u["kind"] for u in decoded["Dijon"]["landUnits"]], ["regular", "mercenary", "regular"])
        self.assertTrue(decoded["Dijon"]["fortress"])
        self.assertTrue(decoded["Dijon"]["fortified"])
        self.assertTrue(space_has_fortress(decoded["Dijon"]))
        self.assertTrue(space_is_fortified(decoded["Dijon"]))

        # filter_spaces recognizes spawned fortress automatically
        fortified_names = {sp["name"] for sp in filter_spaces(decoded, fortified=True)}
        self.assertIn("Dijon", fortified_names)
        self.assertIn("Oran", fortified_names)

        # compute_piracy_info sees spawned fortress in Oran (+1 over Cagliari baseline)
        base_map = {"pieces": [pc for pc in live_map["pieces"] if pc["id"] != "fort_oran"]}
        pinfo_base = compute_piracy_info(base_map, self.map_json, "Barbary Coast", target_power="Hapsburgs")
        pinfo = compute_piracy_info(live_map, self.map_json, "Barbary Coast", target_power="Hapsburgs")
        self.assertEqual(pinfo["antiPiracyDice"], pinfo_base["antiPiracyDice"] + 1)
        self.assertTrue(any("fortress Oran" in s for s in pinfo["antiPiracySources"]))

        # compute_assault recognizes Dijon as fortified via spawned Fortress marker
        # and enforces Rule 15.1 leaderless single-formation cap (4 of 6 units)
        assault = compute_assault(live_map, self.map_json, "Dijon", "France")
        self.assertTrue(assault["legal"], assault["blockers"])
        self.assertEqual(assault["attForces"]["mercs"], 2)
        self.assertEqual(assault["attForces"]["regulars"], 4)
        self.assertFalse(assault["emptyFort"])
        self.assertEqual(assault["attDice"], 2)  # ceil(min(6,4)/2) vs 1 garrison (leaderless cap 4)
        self.assertEqual(assault["defDice"], 2)  # 1 unit + 1 defender

        # Empty fortified space: full attacker dice (capped at 4 leaderless), and still 1 defender die (Rule 15.1 Step 4)
        empty_dijon_map = {"pieces": [pc for pc in live_map["pieces"] if pc["id"] != "hap_reg_dij"]}
        empty_assault = compute_assault(empty_dijon_map, self.map_json, "Dijon", "France")
        self.assertTrue(empty_assault["legal"], empty_assault["blockers"])
        self.assertTrue(empty_assault["emptyFort"])
        self.assertEqual(empty_assault["attDice"], 4)
        self.assertEqual(empty_assault["defDice"], 1)

        # trace_loc recognizes friendly-controlled fortified home Dijon itself as valid LOC source
        dijon_friendly_map = {
            "pieces": [
                _piece("hex_dij", name="N", loc="Dijon", x=dijon["x"], y=dijon["y"], props={"Status": "4"}),
                _piece("fort_dij", name="Fortress", basic="Fortress", loc="Dijon", x=dijon["x"], y=dijon["y"]),
            ]
        }
        dec_f, seas_f = decode_spaces(dijon_friendly_map, self.map_json)
        loc = trace_loc(dec_f, seas_f, self.map_json, "France", "Dijon", DiplomacyState([], []))
        self.assertTrue(loc["hasLoc"])
        self.assertEqual(loc["source"], "Dijon")

    def test_plan_march_2merc_fix_and_blockers(self) -> None:
        spec = parse_unit_spec("4reg,2merc,1cav")
        self.assertEqual(spec, {"regular": 4, "mercenary": 2, "cavalry": 1})
        self.assertIn("'mercenary': 2", parse_unit_spec.__doc__ or "")

        turin = self.map_json["spaces"]["Turin"]
        milan = self.map_json["spaces"]["Milan"]
        trier = self.map_json["spaces"]["Trier"]
        cologne = self.map_json["spaces"]["Cologne"]
        live_map = {
            "pieces": [
                _piece("hex_mil", name="N", loc="Milan", x=milan["x"], y=milan["y"], props={"Status": "4"}),
                _piece("fr_4reg", name="4 French regulars", basic="France 4", loc="Milan", x=milan["x"], y=milan["y"]),
                _piece("fr_4merc", name="4 French mercenaries", basic="France 4", loc="Milan", x=milan["x"], y=milan["y"]),
                _piece("fr_2merc", name="2 French mercenaries", basic="France 2", loc="Milan", x=milan["x"], y=milan["y"]),
                _piece("fr_ldr", name="Francis I", basic="Francis I", loc="Milan", x=milan["x"], y=milan["y"]),
                _piece("hex_tur", name="N", loc="Turin", x=turin["x"], y=turin["y"], props={"Status": "2"}),
                _piece("fort_tur", name="Fortress", basic="Fortress", loc="Turin", x=turin["x"], y=turin["y"]),
                _piece("hap_tur", name="2 Hapsburg regulars", basic="Hapsburg 2", loc="Turin", x=turin["x"], y=turin["y"]),
                _piece("hex_col", name="N", loc="Cologne", x=cologne["x"], y=cologne["y"], props={"Status": "2"}),
                _piece("hap_col", name="6 Hapsburg regulars", basic="Hapsburg 6", loc="Cologne", x=cologne["x"], y=cologne["y"]),
                _piece("hap_ldr_col", name="Ferdinand", basic="Ferdinand", loc="Cologne", x=cologne["x"], y=cologne["y"]),
                _piece("hex_tri", name="N", loc="Trier", x=trier["x"], y=trier["y"], props={"Status": "2"}),
                _piece("war_fh", name="At War", basic="At War", loc="France and Hapsburgs", zone="MajorPowerDiplomacy"),
            ]
        }
        pool = [
            _piece("p_fr_2a", name="2 French regulars", basic="France 2"),
            _piece("p_fr_2b", name="2 French regulars", basic="France 2"),
        ]

        # LIVE BUG FIX: `--units 2merc` marches mercenaries instead of raising naval error!
        plan = plan_march(live_map, pool, self.map_json, "France", "Milan", "Turin", unit_spec="2merc")
        self.assertEqual(plan["movingCounts"], {"mercenary": 2})
        self.assertEqual(plan["movingTotal"], 2)
        self.assertEqual(plan["blockers"], [])
        self.assertTrue(plan["dstFortified"])
        self.assertEqual(plan["outcome"], "contested_fort")
        self.assertTrue(any("Fort Bounce" in w for w in plan["warnings"]))

        # Naval unit spec still fails cleanly
        with self.assertRaises(ValueError):
            plan_march(live_map, pool, self.map_json, "France", "Milan", "Turin", unit_spec="2sq")

        # Command-cap violation populates BOTH blockers and warnings
        cap_plan = plan_march(live_map, pool, self.map_json, "France", "Milan", "Turin", unit_spec="4reg,2merc")
        self.assertTrue(any("exceeds command cap" in b for b in cap_plan["blockers"]))
        self.assertEqual(cap_plan["blockers"], [w for w in cap_plan["warnings"] if "exceeds command cap" in w])

        # Solo leader into enemy-occupied destination populates blockers
        solo_plan = plan_march(live_map, pool, self.map_json, "France", "Milan", "Turin", leader_names=["Francis I"])
        self.assertTrue(any("AUTO-CAPTURED" in b for b in solo_plan["blockers"]))

        # Rule 21.6 pre-SL Electorate violation populates blockers when sl_active=False, clears when True
        elec_pre = plan_march(
            live_map, pool, self.map_json, "Hapsburgs", "Cologne", "Trier",
            unit_spec="6reg", leader_names=["Ferdinand"], schmalkaldic_active=False,
        )
        self.assertTrue(any("Rule 21.6:" in b for b in elec_pre["blockers"]))
        elec_post = plan_march(
            live_map, pool, self.map_json, "Hapsburgs", "Cologne", "Trier",
            unit_spec="6reg", leader_names=["Ferdinand"], schmalkaldic_active=True,
        )
        self.assertEqual(elec_post["blockers"], [])

        # Splitting 2 regular from 4 regular stack uses POOL_RETURN_COORDS = (200, 200)
        pool_acts = build_pool_return_actions("fr_4merc", 4, "mercenary", "France", snap=False)
        self.assertEqual(pool_acts[0]["command"], "Regulars")
        self.assertEqual((pool_acts[1]["x"], pool_acts[1]["y"]), POOL_RETURN_COORDS)

    def test_collect_side_forces_and_field_battle_merc_counting(self) -> None:
        # LIVE BUG FIX: both normalized ("mercenary") and legacy/alias ("merc", "mercenaries") count as mercs!
        fake_sp = {
            "landUnits": [
                {"id": "u1", "owner": "France", "count": 4, "kind": "regular"},
                {"id": "u2", "owner": "France", "count": 2, "kind": "mercenary"},
                {"id": "u3", "owner": "France", "count": 1, "kind": "merc"},
            ],
            "leaders": [],
        }
        sf = _collect_side_forces(fake_sp, {"France"})
        self.assertEqual(sf["regulars"], 4)
        self.assertEqual(sf["mercs"], 3)
        self.assertEqual(sf["cavalry"], 0)
        self.assertEqual(sf["total"], 7)

        milan = self.map_json["spaces"]["Milan"]
        live_map = {
            "pieces": [
                _piece("hex_mil", name="N", loc="Milan", x=milan["x"], y=milan["y"], props={"Status": "2"}),
                _piece("fr_2merc", name="2 French mercenaries", basic="France 2", loc="Milan", x=milan["x"], y=milan["y"]),
                _piece("hap_2reg", name="2 Hapsburg regulars", basic="Hapsburg 2", loc="Milan", x=milan["x"], y=milan["y"]),
                _piece("war_fh", name="At War", basic="At War", loc="France and Hapsburgs", zone="MajorPowerDiplomacy"),
            ]
        }
        fb = compute_field_battle(live_map, self.map_json, "Milan", "France")
        self.assertEqual(fb["attForces"]["mercs"], 2)
        self.assertEqual(fb["attForces"]["regulars"], 0)
        self.assertEqual(fb["attDice"], 2)

    def test_shortest_land_path_and_trace_friendly_path(self) -> None:
        decoded, sea_pieces = decode_spaces({"pieces": []}, self.map_json)
        p_pass, e_pass = find_shortest_land_path(decoded, "Grenoble", "Turin", allow_passes=True)
        self.assertEqual(p_pass, ["Grenoble", "Turin"])
        self.assertEqual(e_pass, ["PASS"])

        p_nopass, e_nopass = find_shortest_land_path(decoded, "Grenoble", "Turin", allow_passes=False)
        self.assertIsNotNone(p_nopass)
        self.assertNotIn("PASS", e_nopass)
        self.assertGreater(len(e_nopass), 1)

        # Friendly sea crossing Paris -> Rouen -> [English Channel] -> London
        live_map = {
            "pieces": [
                _piece("fr_ship", name="None", basic="French squadron", zone="English Channel", props={"ShipType": "French squadron"}),
                _piece("ally_ef", name="Allied", basic="Allied", loc="England and France", zone="MajorPowerDiplomacy"),
            ]
        }
        dec, seas = decode_spaces(live_map, self.map_json)
        diplo = DiplomacyState.from_map(live_map)
        fpath = trace_friendly_path(dec, seas, self.map_json, "France", "Paris", "London", diplo)
        self.assertIsNotNone(fpath)
        self.assertIn(("sea", "English Channel"), fpath)
        self.assertEqual(fpath[0], ("sp", "Paris"))
        self.assertEqual(fpath[-1], ("sp", "London"))

    def test_plan_electorate_deploy_and_extract_active_debaters(self) -> None:
        trier = self.map_json["spaces"]["Trier"]
        live_map = {
            "pieces": [
                _piece("hex_trier", name="N", loc="Trier", x=trier["x"], y=trier["y"], props={"Status": "2"}),
                _piece("elec_trier", name="1 Protestant regular", basic="Protestant 1/2", loc="ElecTrier", zone="Electorate Display"),
            ]
        }
        decoded, _ = decode_spaces(live_map, self.map_json)
        dep_pre = plan_electorate_deploy(live_map, decoded["Trier"], sl_active=False)
        self.assertEqual(dep_pre["pieceIds"], ["elec_trier"])
        self.assertEqual(dep_pre["pieceNames"], ["1 Protestant regular"])
        self.assertEqual(dep_pre["region"], "Trier")
        self.assertIsNone(dep_pre["note"])

        dep_post = plan_electorate_deploy(live_map, decoded["Trier"], sl_active=True)
        self.assertEqual(dep_post["pieceIds"], [])
        self.assertIn("Rule 21.6", dep_post["note"] or "")

        maps = {
            "Religion": {
                "pieces": [
                    _piece("d_eck", name="Uncommitted", basic="Eck", loc="Catholic", props={"DebateVal": "3", "Religion": "Catholic", "Commitment": "Uncommitted"}),
                    _piece("d_carl", name="Committed", basic="Carlstadt", loc="Protestant", props={"DebateVal": "1", "Religion": "Lutheran", "Commitment": "Committed"}),
                    _piece("d_calv", name="Uncommitted", basic="Calvin", loc="offboard", props={"DebateVal": "4", "Religion": "Calvinist", "EntryTurn": "3"}),
                    _piece("d_burn", name="Committed", basic="Zwingli", loc="Burned at the Stake", props={"DebateVal": "3", "Religion": "Calvinist"}),
                ]
            },
            "Map": {
                "pieces": [
                    # Live VASSAL has BOTH Reformer (no DebateVal) and Debater (DebateVal="4") on Turn Track
                    _piece("ref_luth", name="Luther", basic="Luther", loc="Turn 2", zone="Turn Track"),
                    _piece("d_luth", name="Committed", basic="Luther", loc="Turn 2", zone="Turn Track", props={"DebateVal": "4", "Religion": "Lutheran", "Commitment": "Committed"}),
                ]
            },
        }
        active_no_off = extract_active_debaters(maps, include_offboard=False, include_excomm_luther=True)
        names = {d["name"] for d in active_no_off}
        self.assertEqual(len(active_no_off), 4)
        self.assertEqual(names, {"Eck", "Carlstadt", "Zwingli", "Luther"})
        luth = next(d for d in active_no_off if d["name"] == "Luther")
        self.assertTrue(luth["excommunicated"])
        self.assertEqual(luth["status"], "excommunicated")
        zwing = next(d for d in active_no_off if d["name"] == "Zwingli")
        self.assertEqual(zwing["status"], "burned")

        with_off = extract_active_debaters(maps, include_offboard=True, include_excomm_luther=False)
        self.assertIn("Calvin", {d["name"] for d in with_off})
        self.assertNotIn("Luther", {d["name"] for d in with_off})

    def test_forces_unification_and_winter_check_and_cleanup(self) -> None:
        vienna = self.map_json["spaces"]["Vienna"]
        valladolid = self.map_json["spaces"]["Valladolid"]
        paris = self.map_json["spaces"]["Paris"]
        dijon = self.map_json["spaces"]["Dijon"]
        live_map = {
            "pieces": [
                _piece("ally_fh", name="Allied", basic="Allied", loc="France and Hapsburgs", zone="MajorPowerDiplomacy"),
                _piece("pir_ion", name="Piracy", basic="Piracy", loc="Ionian Sea", zone="Ionian Sea"),
                _piece("pir_box", name="Piracy", basic="Piracy", loc="Ottoman Piracy", zone="Ottoman Piracy"),
                _piece("hap_vie", name="1 Hapsburg regular", basic="Hapsburg 1", loc="Vienna", x=vienna["x"], y=vienna["y"]),
                _piece("hap_val", name="1 Hapsburg regular", basic="Hapsburg 1", loc="Valladolid", x=valladolid["x"], y=valladolid["y"]),
                _piece("fr_par", name="1 French regular", basic="France 1", loc="Paris", x=paris["x"], y=paris["y"]),
                # Dijon has spawned Fortress + 2 French regulars -> NOT an unfortified winter violation!
                _piece("hex_dij", name="N", loc="Dijon", x=dijon["x"], y=dijon["y"], props={"Status": "4"}),
                _piece("fort_dij", name="Fortress", basic="Fortress", loc="Dijon", x=dijon["x"], y=dijon["y"]),
                _piece("fr_dij", name="2 French regulars", basic="France 2", loc="Dijon", x=dijon["x"], y=dijon["y"]),
                # Genoa unfortified check: Turin has 1 French regular without fortress -> violation
                _piece("fr_tur", name="1 French regular", basic="France 1", loc="Turin", x=self.map_json["spaces"]["Turin"]["x"], y=self.map_json["spaces"]["Turin"]["y"]),
                _piece("fr_sea", name="None", basic="French squadron", zone="Gulf of Lyon", props={"ShipType": "French squadron"}),
            ]
        }
        pool = [
            _piece("p_hap_1", name="1 Hapsburg regular", basic="Hapsburg 1"),
            _piece("p_hap_2", name="2 Hapsburg regulars", basic="Hapsburg 2"),
            _piece("p_fr_1", name="1 French regular", basic="France 1"),
        ]

        decoded, seas = decode_spaces(live_map, self.map_json)
        diplo = DiplomacyState.from_map(live_map)
        pf = compute_power_forces(decoded, seas, "France", diplo, pool)
        af = compute_all_forces(decoded, seas, diplo)
        self.assertEqual(pf["pool"]["landStrength"], 1)
        self.assertEqual(len(pf["navalSeas"]), 1)
        self.assertEqual(len(af["France"]["navalSeas"]), 1)

        violations = check_winter_violations(decoded, seas, diplo)
        self.assertTrue(any("SEA ZONE Gulf of Lyon" in v for v in violations))
        self.assertTrue(any("UNFORTIFIED Turin" in v for v in violations))
        self.assertFalse(any("Dijon" in v for v in violations))

        cleanup = plan_winter_cleanup(live_map, pool, self.map_json)
        self.assertEqual(cleanup["deleteIds"], ["ally_fh"])
        self.assertEqual(cleanup["returnedPiracyIds"], ["pir_ion"])
        self.assertTrue(
            any(a["op"] == "move" and a["pieceId"] == "pir_ion" and a["map"] == "Power Cards" for a in cleanup["actions"])
        )
        by_cap = {c["capital"]: c for c in cleanup["capitalAdds"]}
        self.assertIn("Vienna", by_cap)
        self.assertIn("Valladolid", by_cap)
        self.assertIn("Paris", by_cap)
        # Vienna uses p_hap_1, Valladolid swaps hap_val -> p_hap_2 (never reuses p_hap_1!)
        vienna_added = [a["pieceId"] for a in by_cap["Vienna"]["actions"] if a["op"] == "move" and a["map"] == "Map"]
        val_added = [a["pieceId"] for a in by_cap["Valladolid"]["actions"] if a["op"] == "move" and a["map"] == "Map"]
        self.assertEqual(vienna_added, ["p_hap_1"])
        self.assertEqual(val_added, ["p_hap_2"])
        self.assertTrue(any(a["op"] == "move" and a["pieceId"] == "hap_val" and a["map"] == "Land/Naval Units" for a in by_cap["Valladolid"]["actions"]))

    def test_winter_check_pre_sl_electorate_and_vp_audit_new_world_sync(self) -> None:
        mainz = self.map_json["spaces"]["Mainz"]
        witt = self.map_json["spaces"]["Wittenberg"]
        trier = self.map_json["spaces"]["Trier"]
        aug = self.map_json["spaces"]["Augsburg"]
        bra = self.map_json["spaces"]["Brandenburg"]
        col = self.map_json["spaces"]["Cologne"]
        live_map = {
            "pieces": [
                _piece("hex_mai", name="N", loc="Mainz", x=mainz["x"], y=mainz["y"], props={"Status": "12"}),
                _piece("prot_mai", name="1 Protestant regular", basic="Protestant 1", loc="Mainz", x=mainz["x"], y=mainz["y"]),
                _piece("hex_witt", name="N", loc="Wittenberg", x=witt["x"], y=witt["y"], props={"Status": "16"}),
                _piece("hex_tri", name="N", loc="Trier", x=trier["x"], y=trier["y"], props={"Status": "2"}),
                _piece("hex_aug", name="N", loc="Augsburg", x=aug["x"], y=aug["y"], props={"Status": "2"}),
                _piece("hex_bra", name="N", loc="Brandenburg", x=bra["x"], y=bra["y"], props={"Status": "2"}),
                _piece("hex_col", name="N", loc="Cologne", x=col["x"], y=col["y"], props={"Status": "2"}),
            ]
        }
        decoded, seas = decode_spaces(live_map, self.map_json)
        diplo = DiplomacyState.from_map(live_map)
        self.assertEqual(check_winter_violations(decoded, seas, diplo, sl_active=False), [])
        post_sl = check_winter_violations(decoded, seas, diplo, sl_active=True)
        self.assertTrue(any("HOSTILE OCCUPANTS Mainz" in v for v in post_sl))

        # VP Audit: Protestant Electorates = 2 VP each; Hapsburgs Electorates = 1 VP post-SL only; Maya = 1 VP
        state_pre = {
            "turn": {"turn": 1},
            "globalProperties": {"SLeague": "no", "MayaConquered": "Hapsburg"},
            "maps": {"Map": live_map, "Power Cards": {"pieces": []}, "Religion": {"pieces": []}},
        }
        audit_pre = compute_vp_audit(state_pre, self.map_json, self.tables_json)
        self.assertFalse(audit_pre["sLeagueActive"])
        self.assertEqual(audit_pre["breakdown"]["Protestant"]["parts"]["electorates"], 2)
        self.assertNotIn("electorates", audit_pre["breakdown"]["Hapsburgs"]["parts"])
        self.assertEqual(audit_pre["breakdown"]["Hapsburgs"]["parts"]["newWorld"], 1)

        state_post = {
            **state_pre,
            "globalProperties": {"SLeague": "yes", "MayaConquered": "Hapsburg"},
        }
        audit_post = compute_vp_audit(state_post, self.map_json, self.tables_json)
        self.assertTrue(audit_post["sLeagueActive"])
        self.assertEqual(audit_post["hapsElectoratesClean"], 5)
        self.assertEqual(audit_post["breakdown"]["Hapsburgs"]["parts"]["electorates"], 5)

        # New World cascade + command matching
        self.assertEqual(_nw_match_piece_cmd(["Circumnavigates", "Circumnavigates!"], ["Circumnavigates!", "Lost at Sea"]), "Circumnavigates!")
        self.assertEqual(_nw_match_piece_cmd(["St. Lawrence River", "St Lawrence River"], ["St. Lawrence River", "Lost at Sea"]), "St. Lawrence River")
        out_exp = resolve_new_world_outcome("exploration", 9, {"MississippiDiscovery"}, ["Great Lakes"], self.tables_json)
        self.assertEqual(out_exp["claimedProp"], "GreatLakesDiscovery")
        self.assertEqual(out_exp["command"], "Great Lakes")
        out_circ = resolve_new_world_outcome("circumnavigation", 12, set(), ["Circumnavigates!"], self.tables_json)
        self.assertEqual(out_circ["status"], "circumnavigated_card")
        self.assertTrue(out_circ["drawCard"])

        nw_state = {
            "globalProperties": {},
            "maps": {
                "Map": {
                    "pieces": [
                        {
                            "id": "nw_he",
                            "basicName": "Hapsburg Exploration",
                            "name": "Hapsburg Exploration",
                            "zone": "Crossing Atlantic",
                            "location": "Crossing Atlantic",
                            "commands": [{"name": "Charts Available"}],
                        },
                        {
                            "id": "exp_dv",
                            "basicName": "De Vaca",
                            "name": "De Vaca",
                            "location": "Seville",
                            "properties": {"Nationality": "Hapsburg"},
                            "commands": [],
                        },
                    ]
                }
            },
        }
        nw_plan = compute_new_world_plan(nw_state, self.tables_json)
        self.assertTrue(nw_plan["explorations"][0]["uncharted"])
        self.assertEqual(nw_plan["availableExplorers"]["Hapsburgs"][0]["name"], "De Vaca")

    def test_tier12_ports_build_deploy_intercept_validation_and_badges(self) -> None:
        for sym in (
            "UNIT_BUILD_COSTS",
            "make_validation",
            "format_validation_lines",
            "validate_build",
            "format_leader_badge",
            "plan_build",
            "plan_deploy",
            "plan_intercept_or_avoid",
            "compute_chateau_plan",
            "evaluate_chateau_roll",
            "compute_new_world_riches_plan",
            "evaluate_riches_roll",
            "evaluate_raider_roll",
            "compute_pregnancy_plan",
            "evaluate_pregnancy_roll",
        ):
            self.assertIn(sym, domain.__all__)
            self.assertTrue(hasattr(domain, sym))

        self.assertEqual(parse_unit_spec("2sq, 1cor, 3ships"), {"squadron": 5, "corsair": 1})
        self.assertEqual(format_leader_badge("Suleiman"), "Suleiman[B2/C12]")
        self.assertEqual(format_leader_badge("Barbarossa"), "Barbarossa[B2/P1]")

        # validation helpers (silent when OK; emits violations/warnings when present)
        self.assertEqual(UNIT_BUILD_COSTS["regular"], 2)
        val_ok = make_validation(notes=["all clear"])
        self.assertTrue(val_ok["ok"])
        self.assertEqual(format_validation_lines(val_ok), [])
        val_bad = make_validation(violations=["Rule 12: bad build"])
        self.assertFalse(val_bad["ok"])
        self.assertTrue(any("[VALIDATION VIOLATION] Rule 12: bad build" in ln for ln in format_validation_lines(val_bad)))

        paris = self.map_json["spaces"]["Paris"]
        dijon = self.map_json["spaces"]["Dijon"]
        rouen = self.map_json["spaces"]["Rouen"]
        brussels = self.map_json["spaces"]["Brussels"]
        eng_ch = self.map_json["seaZones"]["English Channel"]

        live_map = {
            "pieces": [
                _piece("hex_par", name="N", loc="Paris", x=paris["x"], y=paris["y"], props={"Status": "4"}),
                _piece("hex_dij", name="N", loc="Dijon", x=dijon["x"], y=dijon["y"], props={"Status": "4"}),
                _piece("hex_rou", name="N", loc="Rouen", x=rouen["x"], y=rouen["y"], props={"Status": "4"}),
                _piece("hex_bru", name="N", loc="Brussels", x=brussels["x"], y=brussels["y"], props={"Status": "2"}),
                _piece("fr_reg_par", name="4 French regular", basic="French 4", loc="Paris", x=paris["x"], y=paris["y"]),
                _piece("fr_f1", name="Francis I", basic="Francis I", loc="Paris", x=paris["x"], y=paris["y"]),
                _piece("fr_reg_rou", name="2 French regular", basic="French 2", loc="Rouen", x=rouen["x"], y=rouen["y"]),
                _piece("fr_sq_rou", name="1 French Squadron", basic="French Squadron", loc="Rouen", x=rouen["x"], y=rouen["y"], props={"ShipType": "French Squadron"}),
                _piece("hap_reg_bru", name="2 Hapsburg regular", basic="Hapsburg 2", loc="Brussels", x=brussels["x"], y=brussels["y"]),
            ]
        }
        pool = [
            _piece("pool_fr_2", name="2 French regular", basic="French 2", zone="French", loc="French"),
            _piece("pool_fr_2b", name="2 French regular", basic="French 2", zone="French", loc="French"),
            _piece("pool_fr_m1", name="1 French mercenary", basic="French Merc 1", zone="French", loc="French"),
            _piece("pool_fr_sq", name="1 French Squadron", basic="French Squadron", zone="French", loc="French", props={"ShipType": "French Squadron"}),
        ]

        decoded, seas = decode_spaces(live_map, self.map_json)
        diplo = DiplomacyState.from_map(live_map)
        all_f = compute_all_forces(decoded, seas, diplo)
        self.assertTrue(any("Francis I[B1/C8]" in ln for ln in format_all_forces_lines(all_f)))

        # plan_build + active build rule validation
        b_plan = plan_build(live_map, pool, self.map_json, "France", "Paris", "2reg,1merc")
        self.assertTrue(b_plan["validation"]["ok"])
        self.assertEqual(b_plan["cpCost"], 5)
        self.assertEqual(len([a for a in b_plan["actions"] if a.get("op") == "move"]), 2)

        b_prot_err = validate_build(decoded["Paris"], "Protestant", "regular", 1, diplo=diplo, sl_active=False)
        self.assertFalse(b_prot_err["ok"])

        # plan_march non-war Rule 13.1 violation is a hard blocker (as well as warning)
        stq = self.map_json["spaces"]["St. Quentin"]
        live_map["pieces"].append(_piece("hex_stq", name="N", loc="St. Quentin", x=stq["x"], y=stq["y"], props={"Status": "2"}))
        m_nonwar = plan_march(live_map, pool, self.map_json, "France", "Paris", "St. Quentin", unit_spec="2reg")
        self.assertTrue(any("Rule 13.1:" in b for b in m_nonwar["blockers"]))
        self.assertTrue(any("Rule 13.1:" in w for w in m_nonwar["warnings"]))

        # plan_sail non-allied port warning
        calais = self.map_json["spaces"]["Calais"]
        live_map["pieces"].append(_piece("hex_cal", name="N", loc="Calais", x=calais["x"], y=calais["y"], props={"Status": "3"}))
        live_map["pieces"].append(_piece("fr_sq_ec", name="1 French Squadron", basic="French Squadron", loc="English Channel", zone="English Channel", x=eng_ch["x"], y=eng_ch["y"], props={"ShipType": "French Squadron"}))
        sail_plan = plan_sail(live_map, self.map_json, "France", "English Channel", "Calais", count=1)
        self.assertTrue(any("Rule 16.1:" in w for w in sail_plan["warnings"]))

        # plan_deploy (Rule 10 Spring Deployment + Winter Return)
        dep_ok = plan_deploy(live_map, pool, self.map_json, "France", "Paris", "Dijon", unit_spec="2reg", leader_names=["Francis I"])
        self.assertTrue(dep_ok["validation"]["ok"])
        self.assertEqual(dep_ok["path"], ["Paris", "Dijon"])
        dep_win_err = plan_deploy(live_map, pool, self.map_json, "France", "Paris", "Dijon", unit_spec="2reg", winter=True)
        self.assertFalse(dep_win_err["validation"]["ok"])
        self.assertTrue(any("NOT fortified" in v for v in dep_win_err["validation"]["violations"]))

        # plan_intercept_or_avoid (Rule 13.2 & Rule 13.3)
        int_ok = plan_intercept_or_avoid(live_map, pool, self.map_json, "France", "Paris", "Dijon", mode="intercept", unit_spec="4reg", leader_names=["Francis I"])
        self.assertTrue(int_ok["validation"]["ok"])
        self.assertEqual(int_ok["needed2d6"], 8)  # 9 - 1 battle rating
        av_err = plan_intercept_or_avoid(live_map, pool, self.map_json, "France", "Dijon", "Paris", mode="avoid", attacker_origin="Paris")
        self.assertFalse(av_err["validation"]["ok"])

    def test_chateau_nw_riches_and_pregnancy_tables(self) -> None:
        paris = self.map_json["spaces"]["Paris"]
        dijon = self.map_json["spaces"]["Dijon"]
        milan = self.map_json["spaces"]["Milan"]
        florence = self.map_json["spaces"]["Florence"]
        venice = self.map_json["spaces"]["Venice"]
        genoa = self.map_json["spaces"]["Genoa"]
        live_map = {
            "pieces": [
                _piece("key_par", name="French Key", basic="French Key", loc="Paris", x=paris["x"], y=paris["y"], props={"Power": "France"}),
                _piece("hex_dij", name="N", loc="Dijon", x=dijon["x"], y=dijon["y"], props={"Status": "2"}),
                _piece("hap_dij", name="1 Hapsburg regular", basic="Hapsburg 1", loc="Dijon", x=dijon["x"], y=dijon["y"]),
                _piece("key_mil", name="French Key", basic="French Key", loc="Milan", x=milan["x"], y=milan["y"], props={"Power": "France"}),
                _piece("key_flo", name="French Key", basic="French Key", loc="Florence", x=florence["x"], y=florence["y"], props={"Power": "France"}),
                _piece("key_ven", name="French Key", basic="French Key", loc="Venice", x=venice["x"], y=venice["y"], props={"Power": "France"}),
                _piece("key_gen", name="French Key", basic="French Key", loc="Genoa", x=genoa["x"], y=genoa["y"], props={"Power": "France"}),
                _piece("fr_f1", name="Francis I", basic="Francis I", loc="Paris", x=paris["x"], y=paris["y"]),
                # New World pieces
                _piece("nw_pot", name="Potosi", basic="Potosi", zone="Colonies", loc="Potosi"),
                _piece("nw_inc", name="Inca", basic="Inca", zone="New World Conquests", loc="Inca"),
                _piece("nw_gal", name="Spanish Galleons", basic="Galleons", zone="Galleons", loc="Galleons", props={"Nationality": "Hapsburg"}),
                _piece("nw_eng_r", name="English Raider", basic="Raider", zone="Crossing Atlantic", loc="Crossing Atlantic", props={"Nationality": "English"}),
                _piece("nw_fr_r", name="French Raider", basic="Raider", zone="NewWorld", loc="NewWorld"),
            ]
        }
        state = {
            "globalProperties": {"ChateauxVP": "2", "IncaConquered": "Hapsburg", "Pregnancy4": "1", "Pregnancy5": "1"},
            "maps": {
                "Map": live_map,
                "Power Cards": {
                    "pieces": [
                        _piece("fr_rul", name="Francis I", basic="Francis I", zone="FranceRuler", loc="FranceRuler"),
                        _piece("wife_ms", name="Marital Status", basic="Henry's Marital Status", zone="Henry's Marital Status", loc="Jane Seymour"),
                        {
                            **_piece("wife_js", name="Jane Seymour", basic="Jane Seymour", zone="Henry's Marital Status", loc="Jane Seymour", props={"Wife": "1"}),
                            "commands": [{"name": "6: Healthy Edward"}],
                        },
                    ]
                },
            },
        }

        ch = compute_chateau_plan(state, self.map_json, tournament=True)
        # Milan +2, Florence +1, >=3 Italian keys +2, Tournament +1, Dijon lost -1, Dijon enemy occupied -2 => +3
        self.assertEqual(ch["totalMod"], 3)
        self.assertEqual(ch["currentChateauxVP"], 2)
        self.assertTrue(ch["validation"]["ok"])
        ev_ch = evaluate_chateau_roll(8, self.tables_json)
        self.assertGreaterEqual(ev_ch["vp"], 1)

        riches = compute_new_world_riches_plan(state, self.tables_json)
        self.assertEqual(riches["galleons"], ["Hapsburgs"])
        self.assertEqual([r["power"] for r in riches["raiders"]], ["France", "England"])
        self.assertEqual({e["column"] for e in riches["entries"]}, {"Potosi", "Inca"})
        self.assertTrue(evaluate_riches_roll("Potosi", 7, has_galleons=True, tables=self.tables_json)["card"])
        self.assertTrue(evaluate_raider_roll(2, has_galleons=True)["eliminated"])
        self.assertTrue(evaluate_raider_roll(6)["stolen"])

        preg = compute_pregnancy_plan(state, self.tables_json)
        self.assertEqual(preg["janeBonus"], 1)
        self.assertEqual(preg["occupiedSlots"], [4, 5])
        ev_preg = evaluate_pregnancy_roll(3, preg)  # 3 + 1(Jane) = 4 -> bumped past 4,5 -> 6!
        self.assertEqual(ev_preg["bumpedFrom"], 4)
        self.assertEqual(ev_preg["resolvedSlot"], 6)
        self.assertEqual(ev_preg["command"], "6: Healthy Edward")

    def test_wave3_naval_snap_combat_retreat_and_validators(self) -> None:
        for sym in (
            "NAVAL_LEADERS",
            "sea_zone_move_payload",
            "compute_naval_casualties",
            "compute_naval_battle",
            "plan_retreat",
        ):
            self.assertIn(sym, domain.__all__)
            self.assertTrue(hasattr(domain, sym))

        self.assertEqual(MAX_BOARD_SNAP_DIST_PX, 85.0)
        self.assertIn("Barbarossa", NAVAL_LEADERS)
        barb = _piece("ldr_barb", name="Barbarossa", basic="Barbarossa", zone="Gulf of Lyon", loc="Gulf of Lyon")
        tt_naval = _piece("tt_nav", name="1 French Squadron", basic="French Squadron", loc="Marseille", x=3850, y=3000, props={"ShipType": "French Squadron"})
        self.assertTrue(_is_naval_or_naval_leader(barb))
        self.assertTrue(_is_naval_or_naval_leader(_piece("flag_nav", name="Flagship", props={"Naval": "1"})))
        self.assertEqual(sea_zone_move_payload("Gulf of Lyon", self.map_json), {"map": "Map", "x": 2550, "y": 2120, "snap": False})
        self.assertEqual(_naval_piece_owner(tt_naval), "France")

        # Sea-zone/port snap collision recovery & Turn Track exclusion
        mars = self.map_json["spaces"]["Marseille"]
        gen = self.map_json["spaces"]["Genoa"]
        live_snap = {
            "pieces": [
                _piece("war_oh", name="At War", basic="At War", zone="MajorPowerDiplomacy", loc="Ottomans and Hapsburgs"),
                _piece("ally_hg", name="Allied", basic="Allied", zone="Diplomatic Status", loc="Hapsburgs and Genoa"),
                # Explicit sea zone overrides stale loc="Marseille"
                _piece("ott_sq1", name="1 Ottoman Squadron", basic="Ottoman Squadron", zone="Gulf of Lyon", loc="Marseille", x=2550, y=2120, props={"ShipType": "Ottoman Squadron"}),
                # Naval piece drifted far (>85px) from Marseille into open Gulf of Lyon coordinates -> snapped to sea zone
                _piece("ott_cor1", name="1 Ottoman Corsair", basic="Ottoman Corsair", zone="", loc="Marseille", x=2550, y=2120, props={"ShipType": "Ottoman Corsair"}),
                barb,
                # Turn track piece ignored completely
                tt_naval,
                # Hapsburg + Genoese allied defenders in Gulf of Lyon & Hapsburg squadron in Tyrrhenian Sea
                _piece("hap_sq1", name="1 Hapsburg Squadron", basic="Hapsburg Squadron", zone="Gulf of Lyon", loc="Gulf of Lyon", x=2550, y=2120, props={"ShipType": "Hapsburg Squadron"}),
                _piece("gen_sq1", name="1 Genoese Squadron", basic="Genoese Squadron", zone="Gulf of Lyon", loc="Gulf of Lyon", x=2550, y=2120, props={"ShipType": "Genoese Squadron"}),
                _piece("ldr_doria", name="Andrea Doria", basic="Andrea Doria", zone="Gulf of Lyon", loc="Gulf of Lyon", x=2550, y=2120),
                # Marseille defender port squadron stays in port when coords are near Marseille
                _piece("fr_sq_mars", name="1 French Squadron", basic="French Squadron", zone="", loc="Marseille", x=mars["x"], y=mars["y"], props={"ShipType": "French Squadron"}),
                _piece("key_gen", name="Hapsburg Key", basic="Hapsburg Key", loc="Genoa", x=gen["x"], y=gen["y"], props={"Power": "Hapsburg"}),
            ]
        }
        decoded, sea_pieces = decode_spaces(live_snap, self.map_json)
        diplo = DiplomacyState.from_map(live_snap)
        self.assertTrue(diplo.are_at_war("Ottoman", "Hapsburgs"))
        self.assertEqual(len(sea_pieces["Gulf of Lyon"]), 6)
        self.assertEqual(len(decoded["Marseille"]["navalUnits"]), 1)
        self.assertEqual(_nearest_sea_zone(2550, 2120, self.map_json["seaZones"]), "Gulf of Lyon")

        # Naval casualties (Rule 16.2 Step 8)
        cas_win = compute_naval_casualties(2, 1, 3, is_loser=False)
        self.assertEqual((cas_win["squadronsLost"], cas_win["corsairsLost"]), (1, 1))
        cas_lose = compute_naval_casualties(2, 0, 3, is_loser=True)
        self.assertEqual(cas_lose["squadronsLost"], 2)  # 2 hits -> 1 sq, odd loser hit -> +1 sq

        # Naval combat (Rule 16.2): Ottoman (1 sq + 1 cor + Barbarossa B2) vs Hapsburgs + Genoese ally + Doria B2
        nb = compute_naval_battle(live_snap, self.map_json, "Gulf of Lyon", "Ottoman")
        self.assertEqual(nb["primaryDefender"], "Hapsburgs")
        self.assertEqual(nb["attDice"], 2 + 1 + 2)
        self.assertEqual(nb["defDice"], 4 + 2)
        self.assertEqual(sorted(nb["defPowers"]), ["Genoa", "Hapsburgs"])

        # Open-water sea payload in plan_sail & naval plan_intercept_or_avoid + plan_retreat
        sail_sea = plan_sail(live_snap, self.map_json, "France", "Marseille", "Gulf of Lyon", count=1)
        self.assertEqual(sail_sea["actions"][0]["x"], 2550)
        self.assertEqual(sail_sea["actions"][0]["snap"], False)

        # Naval avoid from Gulf of Lyon to Genoa (friendly Hapsburg port) vs Tyrrhenian Sea
        nav_av = plan_intercept_or_avoid(live_snap, [], self.map_json, "Hapsburgs", "Gulf of Lyon", "Tyrrhenian Sea", mode="avoid", mod=1)
        self.assertEqual(nav_av["modeKind"], "naval")
        self.assertTrue(nav_av["validation"]["ok"])
        self.assertEqual(nav_av["needed2d6"], 9 - 2 - 1)

        # Naval retreat validation (Atlantic Ocean block for Genoese/Doria; sea->port legal)
        nav_ret_ok = plan_retreat(live_snap, [], self.map_json, "Hapsburgs", "Gulf of Lyon", "Tyrrhenian Sea")
        self.assertEqual(nav_ret_ok["mode"], "naval")
        self.assertTrue(nav_ret_ok["validation"]["ok"])

        # Land retreat validation (non-adjacent/unrest/attacker origin + legal space)
        paris = self.map_json["spaces"]["Paris"]
        dijon = self.map_json["spaces"]["Dijon"]
        orleans = self.map_json["spaces"]["Orléans"]
        live_land_ret = {
            "pieces": [
                _piece("hex_par", name="N", loc="Paris", x=paris["x"], y=paris["y"], props={"Status": "4"}),
                _piece("hex_dij", name="N", loc="Dijon", x=dijon["x"], y=dijon["y"], props={"Status": "4"}),
                _piece("hex_orl", name="N", loc="Orléans", x=orleans["x"], y=orleans["y"], props={"Status": "4"}),
                _piece("fr_2", name="2 French regular", basic="French 2", loc="Dijon", x=dijon["x"], y=dijon["y"]),
            ]
        }
        land_ret_bad = plan_retreat(live_land_ret, [], self.map_json, "France", "Dijon", "Paris", attacker_origin="Paris")
        self.assertFalse(land_ret_bad["validation"]["ok"])
        land_ret_ok = plan_retreat(live_land_ret, [], self.map_json, "France", "Dijon", "Orléans", attacker_origin="Paris")
        self.assertTrue(land_ret_ok["validation"]["ok"])

    def test_no_bridge_common_imports_and_canonical_merc_in_domain(self) -> None:
        domain_dir = os.path.join(_SCRIPT_DIR, "his_cli", "domain")
        py_files = sorted(f for f in os.listdir(domain_dir) if f.endswith(".py"))
        self.assertGreaterEqual(len(py_files), 8)
        for fname in py_files:
            path = os.path.join(domain_dir, fname)
            with open(path, "r", encoding="utf-8") as fh:
                src = fh.read()
            self.assertNotIn("bridge_common", src, f"{fname} still references bridge_common")
            self.assertNotIn('"merc" in', src, f"{fname} still uses fuzzy '\"merc\" in'")
            self.assertNotIn("'merc' in", src, f"{fname} still uses fuzzy \"'merc' in\"")

        # Canonical "mercenary" kind works across battle facts and force summaries
        milan = self.map_json["spaces"]["Milan"]
        live_merc = {
            "pieces": [
                _piece("fr_2m", name="2 French mercenaries", basic="France 2", loc="Milan", x=milan["x"], y=milan["y"]),
                _piece("hap_3r", name="4 Hapsburg regulars", basic="Hapsburg 4", loc="Milan", x=milan["x"], y=milan["y"]),
            ]
        }
        facts = compute_battle_react_facts(live_merc, self.map_json, "France", dest="Milan")
        self.assertTrue(facts["hasMercs"])
        self.assertTrue(facts["hasHapsburgRegulars3"])

        dec, seas = decode_spaces(live_merc, self.map_json)
        diplo = DiplomacyState([], [])
        pf = compute_power_forces(dec, seas, "France", diplo)
        self.assertEqual(pf["armies"][0]["units"], {"merc": 2})
        af = compute_all_forces(dec, seas, diplo)
        self.assertEqual(af["France"]["armies"][0]["units"], {"m": 2})

    def test_barrel_exports_no_duplicates_or_private_leaks(self) -> None:
        self.assertEqual(len(infra.__all__), len(set(infra.__all__)))
        for sym in infra.__all__:
            self.assertTrue(hasattr(infra, sym), f"his_cli.infra missing {sym}")
        self.assertTrue(infra._is_barrier_expired({"expiresAt": 10.0}, 20.0))
        self.assertIs(infra.roll_vassal_dice, roll_vassal_dice)

        self.assertEqual(len(domain.__all__), len(set(domain.__all__)))
        self.assertEqual([s for s in domain.__all__ if s.startswith("_")], [])
        for sym in domain.__all__:
            self.assertTrue(hasattr(domain, sym), f"his_cli.domain missing {sym}")
        self.assertIs(domain.get_space_lookup, get_space_lookup)

    def test_roll_vassal_dice_payload_and_parsing(self) -> None:
        with mock.patch("his_cli.infra.http.http_post_json") as m_post:
            m_post.return_value = {
                "ok": True,
                "buttonsTriggered": ["3d6"],
                "newLogLines": ["** France rolls 3 d6: 6, 5, 1"],
                "logSeq": 42,
            }
            res = roll_vassal_dice("http://127.0.0.1:18421", 3, actor="France", label="Field Battle")
            m_post.assert_called_once_with(
                "http://127.0.0.1:18421",
                "/api/dice/roll",
                {"actor": "France", "count": 3, "label": "Field Battle"},
                timeout=25.0,
            )
            self.assertEqual(res["dice"], [6, 5, 1])
            self.assertEqual(res["newLogLines"], ["** France rolls 3 d6: 6, 5, 1"])
            self.assertEqual(res["logSeq"], 42)

            m_post.reset_mock()
            m_post.return_value = {"ok": True, "newLogLines": ["** GM rolls 1 d6: 4"]}
            res_default = roll_vassal_dice("http://127.0.0.1:18421", label="")
            m_post.assert_called_once_with("http://127.0.0.1:18421", "/api/dice/roll", {"count": 1}, timeout=25.0)
            self.assertEqual(res_default["dice"], [4])

            m_post.reset_mock()
            m_post.return_value = {"ok": True, "newLogLines": ["** GM rolls 3 d6: 2, 3, 6"]}
            res_btn = roll_vassal_dice("http://127.0.0.1:18421", button="3d6", actor="GM")
            m_post.assert_called_once_with(
                "http://127.0.0.1:18421", "/api/dice/roll", {"actor": "GM", "button": "3d6"}, timeout=25.0
            )
            self.assertEqual(res_btn["dice"], [2, 3, 6])

            m_post.return_value = {"ok": False, "error": "No DiceButtons"}
            with self.assertRaises(BridgeHttpError):
                roll_vassal_dice("http://127.0.0.1:18421", 2)

        for bad_kwargs in (
            {"count": 0},
            {"count": 51},
            {"count": True},
            {"count": 2, "button": "2d6"},
            {"button": "   "},
        ):
            with self.assertRaises(ValueError):
                roll_vassal_dice("http://127.0.0.1:18421", **bad_kwargs)

    def test_get_space_lookup_caching_and_custom_dict_compat(self) -> None:
        get_space_lookup.cache_clear()
        sp1, sea1 = get_space_lookup()
        sp2, sea2 = get_space_lookup()
        self.assertIs(sp1, sp2)
        self.assertIs(sea1, sea2)
        self.assertGreaterEqual(get_space_lookup.cache_info().hits, 1)

        # Backwards-compatible build_space_lookup hits cache for None / load_map_json()
        sp_none, sea_none = build_space_lookup()
        sp_canon, sea_canon = build_space_lookup(load_map_json())
        self.assertIs(sp_none, sp1)
        self.assertIs(sea_none, sea1)
        self.assertIs(sp_canon, sp1)
        self.assertIs(sea_canon, sea1)

        # Custom/mock dicts compute fresh without polluting or reading the lru_cache
        custom_map = {
            "spaces": {"Avalon": {"vassalRegion": "Avalon Keep"}},
            "seaZones": {"Silver Sea": {"vassalZone": "Silver Sea Zone"}},
        }
        sp_cust, sea_cust = build_space_lookup(custom_map)
        self.assertIsNot(sp_cust, sp1)
        self.assertEqual(sp_cust, {"avalon": "Avalon", "avalon keep": "Avalon"})
        self.assertEqual(sea_cust, {"silver sea": "Silver Sea", "silver sea zone": "Silver Sea"})

    def test_shared_movement_formation_helpers(self) -> None:
        paris = self.map_json["spaces"]["Paris"]
        mars = self.map_json["spaces"]["Marseille"]
        gulf = self.map_json["seaZones"]["Gulf of Lyon"]
        live_map = {
            "pieces": [
                _piece("hex_par", name="N", loc="Paris", x=paris["x"], y=paris["y"], props={"Status": "4"}),
                _piece("fr_4reg", name="4 French regulars", basic="France 4", loc="Paris", x=paris["x"], y=paris["y"]),
                _piece("fr_2merc", name="2 French mercenaries", basic="France 2", loc="Paris", x=paris["x"], y=paris["y"]),
                _piece("fr_1cav", name="1 French cavalry", basic="France 1", loc="Paris", x=paris["x"], y=paris["y"]),
                _piece("fr_ldr", name="Francis I", basic="Francis I", loc="Paris", x=paris["x"], y=paris["y"]),
                _piece("fr_sq1", name="1 French Squadron", basic="French Squadron", loc="Marseille", x=mars["x"], y=mars["y"], props={"ShipType": "French Squadron"}),
                _piece("ott_cor1", name="1 Ottoman Corsair", basic="Ottoman Corsair", zone="Gulf of Lyon", loc="Gulf of Lyon", x=gulf["x"], y=gulf["y"], props={"ShipType": "Ottoman Corsair"}),
                _piece("ott_sq1", name="1 Ottoman Squadron", basic="Ottoman Squadron", zone="Gulf of Lyon", loc="Gulf of Lyon", x=gulf["x"], y=gulf["y"], props={"ShipType": "Ottoman Squadron"}),
                _piece("ott_barb", name="Barbarossa", basic="Barbarossa", zone="Gulf of Lyon", loc="Gulf of Lyon", x=gulf["x"], y=gulf["y"]),
            ]
        }
        pool = [
            _piece("pool_2r_a", name="2 French regulars", basic="France 2"),
            _piece("pool_2r_b", name="2 French regulars", basic="France 2"),
        ]
        decoded, sea_pieces = decode_spaces(live_map, self.map_json)

        # Land formation: regular split + merc + cavalry + deduplicated leader -> command cap 8
        land_form = _select_land_formation(
            decoded["Paris"], pool, "France",
            unit_spec="2reg,2merc,1cav", leader_names=["Francis I", "Francis"], actor="France",
        )
        self.assertEqual(land_form["movingCounts"], {"regular": 2, "mercenary": 2, "cavalry": 1})
        self.assertEqual(land_form["movingTotal"], 5)
        self.assertEqual(land_form["leaders"], ["Francis I"])
        self.assertEqual(land_form["commandCap"], 8)
        self.assertTrue(any(a.get("op") == "move" and a.get("map") == "Land/Naval Units" for a in land_form["preActions"]))

        # No leader -> command cap 4, default_all selects all units + army leaders
        land_no_ldr = _select_land_formation(decoded["Paris"], pool, "France", unit_spec="2reg")
        self.assertEqual(land_no_ldr["commandCap"], 4)
        land_default_all = _select_land_formation(decoded["Paris"], pool, "France", default_all=True, army_leaders_only=True)
        self.assertEqual(land_default_all["movingTotal"], 7)
        self.assertEqual(land_default_all["leaders"], ["Francis I"])

        with self.assertRaises(ValueError):
            _select_land_formation(decoded["Paris"], pool, "France")
        with self.assertRaises(ValueError):
            _select_land_formation(decoded["Paris"], pool, "France", unit_spec="1sq")

        # Naval formation: squadrons, corsairs, and naval leader battle rating
        nav_sea = _select_naval_formation(
            decoded, sea_pieces, "Ottoman", "Gulf of Lyon", True, {"Ottoman"},
            unit_spec="1sq,1cor", leader_names=["Barbarossa"],
        )
        self.assertEqual(nav_sea["movingCounts"], {"squadron": 1, "corsair": 1})
        self.assertEqual(nav_sea["movingTotal"], 2)
        self.assertEqual(nav_sea["leaders"], ["Barbarossa"])
        self.assertEqual(nav_sea["battleRating"], 2)

        nav_port = _select_naval_formation(
            decoded, sea_pieces, "France", "Marseille", False, {"France"},
            count=1, unit_type="squadron", default_all_leaders=False, ships_when_leaders_only=False,
        )
        self.assertEqual(nav_port["movingCounts"], {"squadron": 1})
        self.assertEqual(nav_port["leaders"], [])

    def test_streamline_domain_routes_transport_signed_units_and_watch_alert(self) -> None:
        # 1. Signed multi-type unit specs
        self.assertEqual(parse_signed_unit_spec("-1merc,-3reg,+2cav"), {"mercenary": -1, "regular": -3, "cavalry": 2})
        self.assertEqual(parse_signed_unit_spec("-2sqdn,-1cor"), {"squadron": -2, "corsair": -1})
        with self.assertRaises(ValueError):
            parse_signed_unit_spec("2reg")  # missing leading +/- sign

        # 2. Multi-step march route + simulated-LOC auto-flip + fortified intermediate blocker
        lyon = self.map_json["spaces"]["Lyon"]
        dijon = self.map_json["spaces"]["Dijon"]
        stdiz = self.map_json["spaces"]["St. Dizier"]
        besan = self.map_json["spaces"]["Besançon"]
        live_map = {
            "pieces": [
                _piece("war_fh", name="At War", basic="At War", loc="Hapsburgs and France", zone="MajorPowerDiplomacy"),
                _piece("key_lyon", name="N", basic="French Key", loc="Lyon", x=lyon["x"], y=lyon["y"], props={"Power": "France", "Religion": "1", "Unrest": "N"}),
                _piece("hex_dij", name="N", loc="Dijon", x=dijon["x"], y=dijon["y"], props={"Status": "2", "Unrest": "N"}),
                _piece("hex_std", name="N", loc="St. Dizier", x=stdiz["x"], y=stdiz["y"], props={"Status": "2", "Unrest": "N"}),
                _piece("hex_bes", name="N", loc="Besançon", x=besan["x"], y=besan["y"], props={"Status": "2", "Unrest": "N"}),
                _piece("fr_4", name="4 French regulars", basic="France 4", loc="Lyon", x=lyon["x"], y=lyon["y"]),
                _piece("fr_ldr", name="Francis I", basic="Francis I", loc="Lyon", x=lyon["x"], y=lyon["y"]),
            ]
        }
        route_plan = plan_march_route(
            live_map, [], self.map_json, "France", ["Lyon", "Dijon", "St. Dizier"],
            unit_spec="4reg", leader_names=["Francis I"], auto_flip=True, actor="France",
        )
        self.assertEqual(route_plan["cpCost"], 4)  # 2 CP move + 2 CP Rule 12.2 Control Unfortified Space
        self.assertEqual(route_plan["autoFlipped"], ["Dijon", "St. Dizier"])
        self.assertTrue(any(a["op"] == "command" and a["pieceId"] == "hex_dij" and a["command"] == "French" for a in route_plan["actions"]))
        self.assertTrue(any(a["op"] == "command" and a["pieceId"] == "hex_std" and a["command"] == "French" for a in route_plan["actions"]))
        self.assertEqual(route_plan["blockers"], [])

        # Traversing through fortified enemy space Besançon emits a Rule 13.1 blocker
        blocked_plan = plan_march_route(
            live_map, [], self.map_json, "France", ["Lyon", "Dijon", "Besancon", "Metz"],
            unit_spec="4reg", leader_names=["Francis I"], auto_flip=True,
        )
        self.assertTrue(any("Besançon" in b and "fortified" in b.lower() for b in blocked_plan["blockers"]))

        # 3. Rule 16.3 Naval Transport + sail --units
        mars = self.map_json["spaces"]["Marseille"]
        palma = self.map_json["spaces"]["Palma"]
        gulf = self.map_json["seaZones"]["Gulf of Lyon"]
        bar = self.map_json["seaZones"]["Barbary Coast"]
        trans_map = {
            "pieces": [
                _piece("war_fh", name="At War", basic="At War", loc="Hapsburgs and France", zone="MajorPowerDiplomacy"),
                _piece("key_mars", name="N", basic="French Key", loc="Marseille", x=mars["x"], y=mars["y"], props={"Power": "France", "Religion": "1", "Unrest": "N"}),
                _piece("hex_palma", name="N", loc="Palma", x=palma["x"], y=palma["y"], props={"Status": "2", "Unrest": "N"}),
                _piece("fr_4r", name="4 French regulars", basic="France 4", loc="Marseille", x=mars["x"], y=mars["y"]),
                _piece("fr_2m", name="2 French mercenaries", basic="France 2", loc="Marseille", x=mars["x"], y=mars["y"]),
                _piece("fr_ldr", name="Francis I", basic="Francis I", loc="Marseille", x=mars["x"], y=mars["y"]),
                _piece("fr_sq_gulf", name="1 French Squadron", basic="French Squadron", zone="Gulf of Lyon", loc="Gulf of Lyon", x=gulf["x"], y=gulf["y"], props={"ShipType": "French Squadron"}),
                _piece("fr_sq_bar", name="1 French Squadron", basic="French Squadron", zone="Barbary Coast", loc="Barbary Coast", x=bar["x"], y=bar["y"], props={"ShipType": "French Squadron"}),
            ]
        }
        tplan = plan_transport(
            trans_map, [], self.map_json, "France", "Marseille", "Palma",
            unit_spec="4reg", leader_names=["Francis I"], auto_flip=True, actor="France",
        )
        self.assertEqual(tplan["seaPath"], ["Gulf of Lyon"])
        self.assertEqual(tplan["cpCost"], 3)  # 2 CP transport (1 sea + 1) + 1 CP Rule 12.2 flip
        self.assertEqual(tplan["autoFlipped"], ["Palma"])
        self.assertEqual(tplan["blockers"], [])

        # Exceeding 5 land units triggers Rule 16.3 blocker
        tplan_big = plan_transport(
            trans_map, [], self.map_json, "France", "Marseille", "Palma",
            move_all=True, auto_flip=False, actor="France",
        )
        self.assertTrue(any("5 land units" in v for v in tplan_big["blockers"]))

        # sail --units selects exact naval formation
        ott_map = {
            "pieces": [
                _piece("o_sq", name="1 Ottoman Squadron", basic="Ottoman Squadron", zone="Gulf of Lyon", loc="Gulf of Lyon", x=gulf["x"], y=gulf["y"], props={"ShipType": "Ottoman Squadron"}),
                _piece("o_cor1", name="1 Ottoman Corsair", basic="Ottoman Corsair", zone="Gulf of Lyon", loc="Gulf of Lyon", x=gulf["x"], y=gulf["y"], props={"ShipType": "Ottoman Corsair"}),
                _piece("o_cor2", name="1 Ottoman Corsair", basic="Ottoman Corsair", zone="Gulf of Lyon", loc="Gulf of Lyon", x=gulf["x"], y=gulf["y"], props={"ShipType": "Ottoman Corsair"}),
            ]
        }
        splan = plan_sail(ott_map, self.map_json, "Ottoman", "Gulf of Lyon", "Barbary Coast", unit_spec="1sqdn,1cor")
        self.assertEqual(splan["shipsMoved"], 2)
        self.assertEqual(splan["shipKinds"], {"squadron": 1, "corsair": 1})

    def test_religion_domain_augsburg_bible_drm_zwingli_and_burned_debater_vp(self) -> None:
        from his_cli.domain.religion import (
            analyze_refo_space,
            evaluate_refo_debater_bonus,
            exact_refo_win_prob,
        )

        # Build minimal decoded map with Zürich Protestant (Zwingli), Wittenberg Protestant, Basel/Innsbruck/Prague Catholic
        zur = self.map_json["spaces"]["Zürich"]
        witt = self.map_json["spaces"]["Wittenberg"]
        live_map = {
            "pieces": [
                _piece("hex_zur", name="N", loc="Zürich", x=zur["x"], y=zur["y"], props={"Status": "17"}),
                _piece("ref_zwi", name="Zwingli", basic="Zwingli", loc="Zürich", x=zur["x"], y=zur["y"]),
                _piece("hex_witt", name="N", loc="Wittenberg", x=witt["x"], y=witt["y"], props={"Status": "16"}),
            ]
        }
        decoded, _ = decode_spaces(live_map, self.map_json)
        debs = [
            {"id": "d_zwi", "name": "Zwingli", "val": 3, "religion": "Lutheran", "committed": False, "status": "active"},
            {"id": "d_car", "name": "Caraffa", "val": 2, "religion": "Catholic", "committed": False, "status": "active"},
        ]

        # 1. Zwingli anchor 'Zürich' resolves properly (Basel is 1 step from Zürich; Lübeck is out of range)
        ev_ok = evaluate_refo_debater_bonus("Zwingli", "Basel", False, decoded, debs)
        self.assertTrue(ev_ok["ok"], ev_ok.get("error"))
        self.assertEqual(ev_ok["dice"], 1)
        ev_far = evaluate_refo_debater_bonus("Zwingli", "Lübeck", False, decoded, debs)
        self.assertFalse(ev_far["ok"])

        # 2. Caraffa sets targetZone="All" and extraAttempts=1
        ev_car = evaluate_refo_debater_bonus("Caraffa", "Zürich", True, decoded, debs)
        self.assertTrue(ev_car["ok"], ev_car.get("error"))
        self.assertEqual(ev_car["extraAttempts"], 1)
        self.assertEqual(ev_car["targetZone"], "All")

        # 3. Augsburg Confession (-1 per Papal CR die) reduces probability and disables auto-6
        info_cr_norm = analyze_refo_space("Zürich", decoded, self.map_json, True, "Henry VIII", "Paul III", False, False, "German")
        info_cr_aug = analyze_refo_space(
            "Zürich", decoded, self.map_json, True, "Henry VIII", "Paul III", False, False, "German",
            augsburg_confession=True,
        )
        self.assertEqual(info_cr_norm["attDieMod"], 0)
        self.assertEqual(info_cr_aug["attDieMod"], -1)
        p_norm = exact_refo_win_prob(2, 2, True, att_die_mod=0)
        p_aug = exact_refo_win_prob(2, 2, True, att_die_mod=-1)
        self.assertLess(p_aug, p_norm)
        # 1d6 vs 1d6 with -1 DRM and ties won by attacker: att wins iff (a-1) >= d -> (1,2,3,4,5) = 15/36
        self.assertAlmostEqual(exact_refo_win_prob(1, 1, True, att_die_mod=-1), 15.0 / 36.0, places=6)

        # 4. Full Bible / Calvin's Institutes +1 DRM applies ONLY in target zone
        info_in = analyze_refo_space(
            "Basel", decoded, self.map_json, False, "Henry VIII", "Leo X", False, False, "German", att_die_mod=1
        )
        info_out = analyze_refo_space(
            "Prague", decoded, self.map_json, False, "Henry VIII", "Leo X", False, False, "German", att_die_mod=1
        )
        self.assertEqual(info_in["attDieMod"], 1)
        self.assertEqual(info_out["attDieMod"], 0)
        # 1d6 vs 1d6 with +1 DRM and ties won by attacker: att wins unless (a=1,d>=3 [4]), (a=2,d>=4 [3]), (a=3,d>=5 [2]), (a=4,d=6 [1]) -> 26/36
        self.assertAlmostEqual(exact_refo_win_prob(1, 1, True, att_die_mod=1), 26.0 / 36.0, places=6)

        # 5. Burned / disgraced debaters placed in Power Cards Bonus VP boxes are tallied in compute_vp_audit
        pc_map = {
            "pieces": [
                _piece("burn_tyn", name="Committed", basic="Tyndale", loc="Papacy Bonus VP", zone="Papacy Bonus VP", props={"DebateVal": "2", "Religion": "Anglican", "Commitment": "Committed"}),
                _piece("disg_eck", name="Committed", basic="Eck", loc="Protestant Bonus VP", zone="Protestant Bonus VP", props={"DebateVal": "3", "Religion": "Catholic", "Commitment": "Committed"}),
            ]
        }
        state = {
            "maps": {"Map": {"pieces": []}, "Power Cards": pc_map, "Religion": {"pieces": []}},
            "globalProperties": {"OttomanVP": 0, "HapsburgVP": 0, "EnglandVP": 0, "FranceVP": 0, "PapacyVP": 17, "ProtestantVP": 3},
            "turn": {"turn": 3},
        }
        audit = compute_vp_audit(state, self.map_json)
        self.assertEqual(audit["breakdown"]["Papacy"]["parts"].get("burntDebaters"), 2)
        self.assertEqual(audit["breakdown"]["Protestant"]["parts"].get("disgracedDebaters"), 3)
        self.assertNotIn("bonusMarkers", audit["breakdown"]["Papacy"]["parts"])
        self.assertNotIn("bonusMarkers", audit["breakdown"]["Protestant"]["parts"])

    def test_loaned_squadrons_algiers_independent_key_and_cross_map_change(self) -> None:
        from his_cli.domain import compute_spring_targets, plan_build, plan_key_capture, plan_march, validate_build
        from his_cli.domain.data import piece_display_name

        # 1. Loaned squadron: infer_piece_owner, piece_display_name, Spring Deployment, and sail
        calais = self.map_json["spaces"]["Calais"]
        london = self.map_json["spaces"]["London"]
        edinburgh = self.map_json["spaces"]["Edinburgh"]
        loaned_sq = _piece(
            "sq_loan_1",
            name="England",
            basic="Hapsburg squadron",
            loc="Calais",
            x=calais["x"],
            y=calais["y"],
            props={"Loan": "England", "LoanedTo": "3", "ShipType": "Hapsburg squadron"},
        )
        unloaned_sq = _piece(
            "sq_own_1",
            name="Hapsburg squadron",
            basic="Hapsburg squadron",
            loc="Antwerp",
            props={"Loan": "None", "LoanedTo": "0", "ShipType": "Hapsburg squadron"},
        )
        self.assertEqual(infer_piece_owner(loaned_sq), "England")
        self.assertEqual(piece_display_name(loaned_sq), "Hapsburg squadron [loaned->England]")
        self.assertEqual(infer_piece_owner(unloaned_sq), "Hapsburgs")

        scot_sq = _piece(
            "sq_scot_1",
            name="Scottish squadron",
            basic="Scottish squadron",
            loc="Edinburgh",
            x=edinburgh["x"],
            y=edinburgh["y"],
            props={"Loan": "None", "LoanedTo": "0", "ShipType": "Scottish squadron"},
        )
        live_map_loan = {
            "pieces": [
                _piece("ally_es", name="Allied", basic="Allied", loc="England and Scotland", zone="Diplomatic Status"),
                _piece("key_lon", name="N", basic="English Key", loc="London", x=london["x"], y=london["y"], props={"Power": "England", "Religion": "1", "Unrest": "N"}),
                _piece("key_cal", name="N", basic="English Key", loc="Calais", x=calais["x"], y=calais["y"], props={"Power": "England", "Religion": "1", "Unrest": "N"}),
                _piece("key_edi", name="N", basic="English Key", loc="Edinburgh", x=edinburgh["x"], y=edinburgh["y"], props={"Power": "England", "Religion": "1", "Unrest": "N"}),
                loaned_sq,
                scot_sq,
            ]
        }
        dec_loan, sea_loan = decode_spaces(live_map_loan, self.map_json)
        diplo_loan = DiplomacyState.from_map(live_map_loan)
        st_eng = compute_spring_targets(dec_loan, sea_loan, self.map_json, "England", diplo_loan)
        lon_cap = st_eng["capitals"][0]
        self.assertNotIn("North Sea", lon_cap["blockedSeas"])
        self.assertIn("Calais", [x["space"] for x in lon_cap["seaTargets"]])

        # England can sail its loaned Hapsburg squadron from Calais AND allied Scottish squadron from Edinburgh directly
        s_loan = plan_sail(live_map_loan, self.map_json, "England", "Calais", "English Channel", move_all=True)
        self.assertEqual(s_loan["shipsMoved"], 1)
        self.assertEqual(s_loan["moveIds"], ["sq_loan_1"])
        s_scot = plan_sail(live_map_loan, self.map_json, "England", "Edinburgh", "North Sea", move_all=True)
        self.assertEqual(s_scot["shipsMoved"], 1)
        self.assertEqual(s_scot["moveIds"], ["sq_scot_1"])

        # Winter naval return: Sea -> friendly port valid, Sea -> Sea blocked
        nac = self.map_json["seaZones"]["North African Coast"]
        tunis = self.map_json["spaces"]["Tunis"]
        w_map = {
            "pieces": [
                _piece("key_tun", name="N", basic="Ottoman Key", loc="Tunis", x=tunis["x"], y=tunis["y"], props={"Power": "Ottoman"}),
                _piece("ott_cor", name="Ottoman corsair", basic="Ottoman corsair", zone="North African Coast", loc="North African Coast", x=nac["x"], y=nac["y"], props={"ShipType": "Ottoman corsair"}),
            ]
        }
        sw_ok = plan_sail(w_map, self.map_json, "Ottoman", "North African Coast", "Tunis", move_all=True, winter=True)
        self.assertTrue(sw_ok["validation"]["ok"], sw_ok["validation"]["violations"])
        sw_bad = plan_sail(w_map, self.map_json, "Ottoman", "North African Coast", "Ionian Sea", move_all=True, winter=True)
        self.assertFalse(sw_bad["validation"]["ok"])

        # 2. Algiers & Pirate Haven corsair builds (Rule 17 & 21.1) + Foreign Recruits
        algiers = self.map_json["spaces"]["Algiers"]
        oran = self.map_json["spaces"]["Oran"]
        alg_map = {
            "pieces": [
                _piece("key_alg", name="N", basic="Ottoman Key", loc="Algiers", x=algiers["x"], y=algiers["y"], props={"Power": "Ottoman"}),
                _piece("hex_oran", name="N", loc="Oran", x=oran["x"], y=oran["y"], props={"Status": "1", "Unrest": "N"}),
                _piece("mk_ph", name="Pirate Haven", basic="Pirate Haven", loc="Oran", x=oran["x"], y=oran["y"]),
            ]
        }
        dec_alg, _ = decode_spaces(alg_map, self.map_json)
        v_alg_cor = validate_build(dec_alg["Algiers"], "Ottoman", "corsair", 1, global_props={"BarbaryPirates": "true"})
        self.assertTrue(v_alg_cor["ok"], v_alg_cor["violations"])
        v_oran_cor = validate_build(dec_alg["Oran"], "Ottoman", "corsair", 1, global_props={"BarbaryPirates": "true"})
        self.assertTrue(v_oran_cor["ok"], v_oran_cor["violations"])
        v_alg_reg = validate_build(dec_alg["Algiers"], "Ottoman", "regular", 1, global_props={"BarbaryPirates": "true"})
        self.assertFalse(v_alg_reg["ok"])
        v_alg_fr = validate_build(
            dec_alg["Algiers"],
            "Ottoman",
            "regular",
            1,
            global_props={"BarbaryPirates": "true"},
            runtime={"impulse": {"power": "Ottoman", "card": "Foreign Recruits", "cardMode": "event"}},
        )
        self.assertTrue(v_alg_fr["ok"], v_alg_fr["violations"])

        # 3. Independent Key revert (e.g. Metz in City State Rebels) must NOT send 'Independent' to religion-only hex marker
        metz = self.map_json["spaces"]["Metz"]
        metz_map = {
            "pieces": [
                _piece("key_metz_h", name="N", basic="Hapsburg Key", loc="Metz", x=metz["x"], y=metz["y"], props={"Power": "Hapsburgs", "Religion": "2", "Unrest": "N"}),
                _piece("hex_metz", name="N", basic="", loc="Metz", x=metz["x"], y=metz["y"], props={"Control_Level": 0, "Status": "1", "Unrest": "N"}),
            ]
        }
        pc_map_h = {
            "pieces": [
                _piece("slot_bg1", name="", basic="", zone="Hapsburg Keys", x=100, y=100),
                _piece("slot_bg2", name="", basic="", zone="Hapsburg Keys", x=200, y=100),
                _piece("hk_slot1", name="N", basic="Hapsburg Key", zone="Hapsburg Keys", x=100, y=100),
            ]
        }
        kplan = plan_key_capture(metz_map, pc_map_h, self.map_json, "Metz", "Independent", actor="France")
        cmds_sent = [a.get("command") for a in kplan["actions"] if a.get("op") == "command"]
        self.assertNotIn("Independent", cmds_sent)
        self.assertIn("Convert to Protestant", cmds_sent)

        # 4. Cross-map counter denomination change when pool only has 4s/6s (no 1s/2s)
        paris = self.map_json["spaces"]["Paris"]
        rouen = self.map_json["spaces"]["Rouen"]
        bordeaux = self.map_json["spaces"]["Bordeaux"]
        lyon = self.map_json["spaces"]["Lyon"]
        fr_map = {
            "pieces": [
                _piece("key_par", name="N", basic="French Key", loc="Paris", x=paris["x"], y=paris["y"], props={"Power": "France"}),
                _piece("key_rou", name="N", basic="French Key", loc="Rouen", x=rouen["x"], y=rouen["y"], props={"Power": "France"}),
                _piece("key_bor", name="N", basic="French Key", loc="Bordeaux", x=bordeaux["x"], y=bordeaux["y"], props={"Power": "France"}),
                _piece("key_lyo", name="N", basic="French Key", loc="Lyon", x=lyon["x"], y=lyon["y"], props={"Power": "France"}),
                _piece("fr_par_2a", name="2 French regulars", basic="France 2", loc="Paris", x=paris["x"], y=paris["y"]),
                _piece("fr_par_2b", name="2 French regulars", basic="France 2", loc="Paris", x=paris["x"], y=paris["y"]),
                _piece("fr_bor_1a", name="1 French mercenary", basic="France 1", loc="Bordeaux", x=bordeaux["x"], y=bordeaux["y"]),
                _piece("fr_bor_1b", name="1 French mercenary", basic="France 1", loc="Bordeaux", x=bordeaux["x"], y=bordeaux["y"]),
                _piece("fr_lyo_4", name="4 French regulars", basic="France 4", loc="Lyon", x=lyon["x"], y=lyon["y"]),
            ]
        }
        fr_pool_only4 = [
            _piece("pool_fr_4a", name="4 French regulars", basic="France 4", loc="offboard"),
            _piece("pool_fr_4b", name="4 French regulars", basic="France 4", loc="offboard"),
        ]
        # Build 1 merc in Rouen chains Paris (2r+2r -> 4r) then Bordeaux (1m+1m -> 2m) to free 1-counters!
        bplan = plan_build(fr_map, fr_pool_only4, self.map_json, "France", "Rouen", "1merc", actor="France")
        self.assertTrue(bplan["validation"]["ok"], bplan["validation"]["violations"])
        self.assertTrue(any("consolidated" in n for n in bplan["validation"]["notes"]))
        self.assertTrue(any(a.get("op") == "move" and a.get("region") == "Rouen" for a in bplan["actions"]))

        # Split Lyon 4r -> 1 moving + 3 garrison via cross-map change from Paris/Bordeaux!
        mplan = plan_march(fr_map, fr_pool_only4, self.map_json, "France", "Lyon", "Dijon", unit_spec="1reg", actor="France")
        self.assertEqual(mplan["movingCounts"], {"regular": 1})
        self.assertTrue(any("consolidated" in n for n in mplan["notes"]))

    def test_foreign_war_domain_vp_audit_and_card_draw(self) -> None:
        # 1. Spec resolution & title matching
        self.assertEqual(resolve_foreign_war_spec("110")["key"], "persia")
        self.assertEqual(resolve_foreign_war_spec("Revolt in Egypt")["key"], "egypt")
        self.assertEqual(resolve_foreign_war_spec("irish")["key"], "ireland")
        self.assertTrue(is_foreign_war_card_title("War in Persia"))
        self.assertFalse(is_foreign_war_card_title("Patron of the Arts"))

        # 2. Extract + repair active War in Persia misplaced on Power Cards/Ottoman Bonus VP
        ist = self.map_json["spaces"]["Istanbul"]
        edi = self.map_json["spaces"]["Edirne"]
        bel = self.map_json["spaces"]["Belgrade"]
        paris = self.map_json["spaces"]["Paris"]
        pc_misplaced = {
            "pieces": [
                _piece("fw_persia", name="War in Persia", basic="War in Persia", zone="Ottoman Bonus VP", loc="Ottoman", x=1026, y=680),
                _piece("ldr_ibrahim", name="Ibrahim", basic="Ibrahim", zone="Ottoman Bonus VP", loc="Ottoman", x=1026, y=680, props={"Captured": "false"}),
                _piece("mk_minus1", name="-1 Card", basic="-1 Card", zone="Ottoman Bonus VP", loc="Ottoman", x=1026, y=680),
                _piece("mk_ww2", name="War Winner 2VP", basic="War Winner 2VP", zone="Ottoman Bonus VP", loc="Ottoman", x=1026, y=680),
                # England Edward VI & Elizabeth VP audit checks
                _piece("mk_edw", name="Edward VI", basic="Edward VI", zone="English Bonus VP", loc="England", x=300, y=300),
                _piece("ldr_ferd_cap", name="Ferdinand", basic="Ferdinand", zone="French Bonus VP", loc="France", x=400, y=400, props={"Captured": "true"}),
            ]
        }
        live_base = {
            "pieces": [
                _piece("key_ist", name="N", basic="Ottoman Key", loc="Istanbul", x=ist["x"], y=ist["y"], props={"Power": "Ottoman"}),
                _piece("key_edi", name="N", basic="Ottoman Key", loc="Edirne", x=edi["x"], y=edi["y"], props={"Power": "Ottoman"}),
                _piece("key_bel", name="N", basic="Ottoman Key", loc="Belgrade", x=bel["x"], y=bel["y"], props={"Power": "Ottoman"}),
                _piece("ott_4r_ist", name="4 Ottoman regulars", basic="Ottoman 4", loc="Istanbul", x=ist["x"], y=ist["y"]),
                _piece("ott_1c_ist", name="1 Ottoman cavalry", basic="Ottoman 1", loc="Istanbul", x=ist["x"], y=ist["y"]),
                # Besieged Belgrade: Ottoman 1r + Hapsburg 2r
                _piece("ott_1r_bel", name="1 Ottoman regular", basic="Ottoman 1", loc="Belgrade", x=bel["x"], y=bel["y"]),
                _piece("hap_2r_bel", name="2 Hapsburg regulars", basic="Hapsburg 2", loc="Belgrade", x=bel["x"], y=bel["y"]),
                _piece("key_par", name="N", basic="French Key", loc="Paris", x=paris["x"], y=paris["y"], props={"Power": "France"}),
                _piece("fr_2m_par", name="2 French mercenaries", basic="France 2", loc="Paris", x=paris["x"], y=paris["y"]),
            ]
        }
        pool = [
            _piece("ind_1", name="1 Independent regular", basic="Independent 1", loc="offboard"),
            _piece("ind_2", name="1 Independent regular", basic="Independent 1", loc="offboard"),
            _piece("ind_3", name="1 Independent regular", basic="Independent 1", loc="offboard"),
            _piece("ind_4", name="1 Independent regular", basic="Independent 1", loc="offboard"),
            _piece("ott_p4", name="4 Ottoman regulars", basic="Ottoman 4", loc="offboard"),
            _piece("ott_p1", name="1 Ottoman regular", basic="Ottoman 1", loc="offboard"),
            _piece("ott_p1b", name="1 Ottoman regular", basic="Ottoman 1", loc="offboard"),
            _piece("fr_p1", name="1 French regular", basic="France 1", loc="offboard"),
        ]

        fws_pc = extract_foreign_wars(live_base, pc_misplaced)
        self.assertEqual(len(fws_pc), 1)
        self.assertEqual(fws_pc[0]["key"], "persia")
        self.assertEqual(fws_pc[0]["map"], "Power Cards")
        self.assertEqual([l["name"] for l in fws_pc[0]["leaders"]], ["Ibrahim"])
        self.assertEqual(fws_pc[0]["minusCardId"], "mk_minus1")
        self.assertIsNone(fws_pc[0]["warWinnerMarkerId"])  # never mistake War Winner 2VP on Power Cards!
        self.assertTrue(fws_pc[0]["mandatoryRebuild"])

        # Repair start relocates card + Ibrahim to Map, places 4 Persians + War Winner 1VP reminder, keeps existing -1 Card
        st_plan = plan_foreign_war_start(live_base, pc_misplaced, pool, self.map_json, "persia", actor="GM")
        moved_ids = {a["pieceId"] for a in st_plan["actions"] if a.get("op") == "move"}
        spawn_slots = [a["slot"] for a in st_plan["actions"] if a.get("op") == "spawn"]
        self.assertIn("fw_persia", moved_ids)
        self.assertIn("ldr_ibrahim", moved_ids)
        self.assertEqual(len(moved_ids & {"ind_1", "ind_2", "ind_3", "ind_4"}), 4)
        self.assertIn("War Winner 1VP", spawn_slots)
        self.assertNotIn("-1 Card", spawn_slots)  # already present

        # 3. Active War in Persia properly staged on Map
        mx, my = FOREIGN_WAR_SPECS["persia"]["mapCoords"]
        fx, fy = FOREIGN_WAR_SPECS["persia"]["friendlyCoords"]
        ex, ey = FOREIGN_WAR_SPECS["persia"]["enemyCoords"]
        vx, vy = FOREIGN_WAR_SPECS["persia"]["vpCoords"]
        live_staged = {
            "pieces": list(live_base["pieces"]) + [
                _piece("fw_persia", name="War in Persia", basic="War in Persia", x=mx, y=my),
                _piece("ldr_ibrahim", name="Ibrahim", basic="Ibrahim", x=fx, y=fy, props={"Captured": "false"}),
                _piece("ww1_rem", name="War Winner 1VP", basic="War Winner 1VP", x=vx, y=vy),
                _piece("ind_1", name="1 Independent regular", basic="Independent 1", x=ex, y=ey),
                _piece("ind_2", name="1 Independent regular", basic="Independent 1", x=ex, y=ey),
                _piece("ind_3", name="1 Independent regular", basic="Independent 1", x=ex, y=ey),
                _piece("ind_4", name="1 Independent regular", basic="Independent 1", x=ex, y=ey),
            ]
        }
        pc_clean = {
            "pieces": [
                _piece("mk_minus1", name="-1 Card", basic="-1 Card", zone="Ottoman Bonus VP", loc="Ottoman", x=945, y=680),
                _piece("mk_ww2", name="War Winner 2VP", basic="War Winner 2VP", zone="Ottoman Bonus VP", loc="Ottoman", x=1026, y=680),
                _piece("mk_edw", name="Edward VI", basic="Edward VI", zone="English Bonus VP", loc="England", x=300, y=300),
            ]
        }
        # Besieged Belgrade diversion is blocked; Istanbul diversion succeeds
        div_bad = plan_foreign_war_divert(live_staged, pc_clean, pool, self.map_json, "persia", [("Belgrade", "1reg")])
        self.assertFalse(div_bad["validation"]["ok"])
        self.assertTrue(any("besieged" in v.lower() for v in div_bad["validation"]["violations"]))

        div_ok = plan_foreign_war_divert(live_staged, pc_clean, pool, self.map_json, "persia", [("Istanbul", "4reg,1cav")])
        self.assertTrue(div_ok["validation"]["ok"], div_ok["validation"]["violations"])
        self.assertEqual(div_ok["newFriendlyTotal"], 5)

        # Mandatory rebuild: Ottoman has 3/5 on Persia -> map land build BLOCKED, naval build ALLOWED, card build ALLOWED (up to 5)
        live_3of5 = {
            "pieces": list(live_staged["pieces"]) + [
                _piece("ott_3r_fw", name="3 Ottoman regulars", basic="Ottoman 3", x=fx, y=fy),
            ]
        }
        fws_3 = extract_foreign_wars(live_3of5, pc_clean)
        self.assertTrue(fws_3[0]["mandatoryRebuild"])
        self.assertEqual(fws_3[0]["deficit"], 2)
        self.assertEqual(fws_3[0]["friendlyDice"], 4)  # 3 units + Ibrahim B1
        self.assertEqual(fws_3[0]["enemyDice"], 4)

        b_map_blk = plan_build(live_3of5, pool, self.map_json, "Ottoman", "Istanbul", "1reg", foreign_wars=fws_3)
        self.assertFalse(b_map_blk["validation"]["ok"])
        self.assertTrue(any("Rule 21.7" in v for v in b_map_blk["validation"]["violations"]))

        pool_with_ship = pool + [_piece("ott_sq_p", name="Ottoman squadron", basic="Ottoman squadron", loc="offboard")]
        b_nav_ok = plan_build(live_3of5, pool_with_ship, self.map_json, "Ottoman", "Istanbul", "1sqdn", foreign_wars=fws_3)
        self.assertTrue(b_nav_ok["validation"]["ok"], b_nav_ok["validation"]["violations"])

        b_fw_ok = plan_foreign_war_build(live_3of5, pc_clean, pool, self.map_json, "persia", "2reg")
        self.assertTrue(b_fw_ok["validation"]["ok"], b_fw_ok["validation"]["violations"])
        self.assertEqual(b_fw_ok["cpCost"], 4)
        self.assertEqual(b_fw_ok["newFriendlyTotal"], 5)

        b_fw_over = plan_foreign_war_build(live_3of5, pc_clean, pool, self.map_json, "persia", "3reg")
        self.assertFalse(b_fw_over["validation"]["ok"])

        # Losses & Victory cleanup (capital occupied by enemy -> falls back to friendly home key Edirne!)
        loss_p = plan_foreign_war_losses(live_3of5, pc_clean, pool, self.map_json, "persia", friendly_spec="-1reg", enemy_delta=-2)
        self.assertEqual(loss_p["friendlyRemaining"], 2)
        self.assertEqual(loss_p["enemyRemaining"], 2)

        live_ist_contested = {
            "pieces": list(live_3of5["pieces"]) + [
                _piece("hap_ist_inv", name="2 Hapsburg regulars", basic="Hapsburg 2", loc="Istanbul", x=ist["x"], y=ist["y"]),
            ]
        }
        vic = plan_foreign_war_victory(live_ist_contested, pc_clean, self.map_json, "persia")
        self.assertNotEqual(vic["returnTo"], "Istanbul")
        self.assertEqual(self.map_json["spaces"][vic["returnTo"]]["home"], "Ottoman")
        self.assertTrue(self.map_json["spaces"][vic["returnTo"]]["key"])
        vic_explicit = plan_foreign_war_victory(live_ist_contested, pc_clean, self.map_json, "persia", return_to="Edirne")
        self.assertEqual(vic_explicit["returnTo"], "Edirne")
        self.assertTrue(any(a.get("op") == "move" and a.get("pieceId") == "ww1_rem" and a.get("zone") == "Ottoman Bonus VP" for a in vic["actions"]))
        self.assertTrue(any(a.get("op") == "delete" and a.get("pieceId") == "mk_minus1" for a in vic["actions"]))
        self.assertTrue(any(a.get("op") == "move" and a.get("pieceId") == "fw_persia" and a.get("deck") == "Discard Pile" for a in vic["actions"]))

        # Ireland #93 boost by France using mercenaries (when Paris has only mercenaries)
        ire_start = plan_foreign_war_start(
            live_base,
            {"pieces": []},
            pool,
            self.map_json,
            "ireland",
            card_piece_id="fw_ire_id",
            boost_from="Paris",
            boost_power="France",
            actor="France",
        )
        self.assertEqual(ire_start["enemyTotal"], 4)
        self.assertTrue(any("mercenary" in n for n in ire_start["notes"]))

        # 4. VP Audit: Edward VI (+5), Elizabeth (+2), string "false" safety, and non-VP Bonus VP filtering
        state_vp = {
            "turn": {"turn": "4"},
            "globalProperties": {
                "OttomanVP": "6", "HapsburgVP": "0", "EnglandVP": "5",
                "FranceVP": "2", "PapacyVP": "15", "ProtestantVP": "0",
                "ProtestantSpaces": "0", "EdwardBorn": "false", "ElizabethBorn": "false",
            },
            "maps": {"Map": live_base, "Power Cards": pc_misplaced, "Religion": {"pieces": []}},
        }
        audit = compute_vp_audit(state_vp, self.map_json)
        self.assertEqual(audit["breakdown"]["England"]["parts"]["bonusMarkers"], 5)
        self.assertIn("Edward VI(+5)", audit["breakdown"]["England"]["bonusItems"])
        self.assertNotIn("heir", audit["breakdown"]["England"]["parts"])
        self.assertEqual(audit["breakdown"]["Ottoman"]["bonusItems"], ["War Winner 2VP(+2)"])

        # Elizabeth = +2 VP
        pc_eliz = {"pieces": [_piece("mk_eliz", name="Elizabeth", basic="Elizabeth", zone="English Bonus VP", loc="England", x=300, y=300)]}
        state_vp_e = {**state_vp, "maps": {"Map": live_base, "Power Cards": pc_eliz, "Religion": {"pieces": []}}}
        audit_e = compute_vp_audit(state_vp_e, self.map_json)
        self.assertEqual(audit_e["breakdown"]["England"]["parts"]["bonusMarkers"], 2)

        # 5. Card draw count: Foreign War applies -1 without double-subtracting when -1 Card marker exists,
        #    and STILL applies -1 if -1 Card marker is missing!
        from his_cli.domain.turn import compute_turn_draw_counts
        draws_with_mk = compute_turn_draw_counts(live_staged, pc_clean, self.map_json, load_tables_json())
        ott_row_1 = next(r for r in draws_with_mk["draws"] if r["power"] == "Ottoman")
        self.assertEqual(ott_row_1["modifierDelta"], -1)

        draws_no_mk = compute_turn_draw_counts(live_staged, {"pieces": []}, self.map_json, load_tables_json())
        ott_row_2 = next(r for r in draws_no_mk["draws"] if r["power"] == "Ottoman")
        self.assertEqual(ott_row_2["modifierDelta"], -1)

    def test_main3x_override_bug_regressions(self):
        # 1. Rule 16.1 sailing into enemy-controlled port occupied by enemy naval units (Cagliari)
        cag = self.map_json["spaces"]["Cagliari"]
        bc = self.map_json["seaZones"]["Barbary Coast"]
        cag_empty_map = {
            "pieces": [
                _piece("war_oh", name="At War", basic="At War", loc="Ottoman and Hapsburg", zone="MajorPowerDiplomacy"),
                _piece("hex_cag", name="N", loc="Cagliari", x=cag["x"], y=cag["y"], props={"Status": "2", "Unrest": "N"}),
                _piece("ott_sq1", name="Ottoman squadron", basic="Ottoman squadron", zone="Barbary Coast", loc="Barbary Coast", x=bc["x"], y=bc["y"], props={"ShipType": "Ottoman squadron"}),
                _piece("ldr_barb", name="Barbarossa", basic="Barbarossa", zone="Barbary Coast", loc="Barbary Coast", x=bc["x"], y=bc["y"]),
            ]
        }
        s_empty = plan_sail(cag_empty_map, self.map_json, "Ottoman", "Barbary Coast", "Cagliari", move_all=True)
        self.assertFalse(s_empty["validation"]["ok"])

        loaned_papal = _piece(
            "pap_loan_cag",
            name="Papal squadron",
            basic="Papal squadron",
            loc="Cagliari",
            x=cag["x"],
            y=cag["y"],
            props={"ShipType": "Papal squadron", "Loan": "Hapsburg"},
        )
        cag_occ_map = {"pieces": list(cag_empty_map["pieces"]) + [loaned_papal]}
        s_occ = plan_sail(cag_occ_map, self.map_json, "Ottoman", "Barbary Coast", "Cagliari", move_all=True)
        self.assertTrue(s_occ["validation"]["ok"], s_occ["validation"]["violations"])
        self.assertTrue(any("Rule 16.1" in n for n in s_occ["validation"]["notes"]))

        # Winter return into enemy-occupied port remains blocked
        s_occ_win = plan_sail(cag_occ_map, self.map_json, "Ottoman", "Barbary Coast", "Cagliari", move_all=True, winter=True)
        self.assertFalse(s_occ_win["validation"]["ok"])

        # 3. Loaned squadron removal hint in plan_unit_adjustment
        dec_cag, _ = decode_spaces(cag_occ_map, self.map_json)
        with self.assertRaises(ValueError) as ctx_loan:
            plan_unit_adjustment(
                dec_cag["Cagliari"],
                None,
                [],
                "Papacy",
                "squadron",
                -1,
                dest_payload={"map": "Map", "region": "Cagliari"},
                actor="Ottoman",
                eliminated_ships=True,
            )
        self.assertIn("use --power Hapsburgs", str(ctx_loan.exception))

        # 4. Rule 19.3 multi-hop Winter naval return + nearest-port warning + Med-only Atlantic ban
        tyr = self.map_json["seaZones"]["Tyrrhenian Sea"]
        ec = self.map_json["seaZones"]["English Channel"]
        bob = self.map_json["seaZones"]["Bay of Biscay"]
        tunis = self.map_json["spaces"]["Tunis"]
        ist = self.map_json["spaces"]["Istanbul"]
        ant = self.map_json["spaces"]["Antwerp"]
        sev = self.map_json["spaces"]["Seville"]
        win_map = {
            "pieces": [
                _piece("key_tun", name="N", basic="Ottoman Key", loc="Tunis", x=tunis["x"], y=tunis["y"], props={"Power": "Ottoman"}),
                _piece("key_ist", name="N", basic="Ottoman Key", loc="Istanbul", x=ist["x"], y=ist["y"], props={"Power": "Ottoman"}),
                _piece("key_ant", name="N", basic="Hapsburg Key", loc="Antwerp", x=ant["x"], y=ant["y"], props={"Power": "Hapsburgs"}),
                _piece("key_sev", name="N", basic="Hapsburg Key", loc="Seville", x=sev["x"], y=sev["y"], props={"Power": "Hapsburgs"}),
                _piece("ott_tyr", name="Ottoman squadron", basic="Ottoman squadron", zone="Tyrrhenian Sea", loc="Tyrrhenian Sea", x=tyr["x"], y=tyr["y"], props={"ShipType": "Ottoman squadron"}),
                _piece("hap_ec", name="Hapsburg squadron", basic="Hapsburg squadron", zone="English Channel", loc="English Channel", x=ec["x"], y=ec["y"], props={"ShipType": "Hapsburg squadron"}),
                _piece("ven_bob", name="Venetian squadron", basic="Venetian squadron", zone="Bay of Biscay", loc="Bay of Biscay", x=bob["x"], y=bob["y"], props={"ShipType": "Venetian squadron", "Loan": "Hapsburg"}),
            ]
        }
        sw_ott = plan_sail(win_map, self.map_json, "Ottoman", "Tyrrhenian Sea", "Tunis", move_all=True, winter=True)
        self.assertTrue(sw_ott["validation"]["ok"], sw_ott["validation"]["violations"])
        self.assertEqual(sw_ott["seaPath"], ["Tyrrhenian Sea", "Barbary Coast"])
        self.assertEqual(sw_ott["validation"]["warnings"], [])

        sw_ott_far = plan_sail(win_map, self.map_json, "Ottoman", "Tyrrhenian Sea", "Istanbul", move_all=True, winter=True)
        self.assertTrue(sw_ott_far["validation"]["ok"])
        self.assertTrue(any("Tunis" in w for w in sw_ott_far["validation"]["warnings"]))

        sw_hap = plan_sail(win_map, self.map_json, "Hapsburgs", "English Channel", "Antwerp", move_all=True, winter=True)
        self.assertTrue(sw_hap["validation"]["ok"], sw_hap["validation"]["violations"])
        self.assertEqual(sw_hap["seaPath"], ["English Channel", "North Sea"])

        sw_med = plan_sail(win_map, self.map_json, "Hapsburgs", "Bay of Biscay", "Seville", move_all=True, winter=True)
        self.assertFalse(sw_med["validation"]["ok"])
        self.assertTrue(any("Atlantic Ocean" in v for v in sw_med["validation"]["violations"]))

        # Rule 19.1: plan_winter_cleanup removes Loan markers on squadrons (including Turn Track)
        wc_plan = plan_winter_cleanup(cag_occ_map, [], self.map_json)
        self.assertEqual(len(wc_plan["loanRemovals"]), 1)
        self.assertTrue(
            any(a.get("op") == "command" and a.get("pieceId") == "pap_loan_cag" and a.get("command") == "Remove Loan" for a in wc_plan["actions"])
        )

        # 5. Unified EVENT_CARD_SPECS + event_adjust validation (generalizes Trace Italienne, John Zapolya, etc.)
        from his_cli.domain.data import lookup_event_card_spec

        self.assertEqual(lookup_event_card_spec("Janissaries")["freeBuild"]["count"], 4)
        self.assertEqual(lookup_event_card_spec("Janissaries Rebel"), {})  # exact match prevents false match
        self.assertTrue(lookup_event_card_spec("Trace Italienne")["freeBuild"]["anyPower"])
        self.assertTrue(lookup_event_card_spec("John Zapolya")["freeBuild"]["anySpace"])
        self.assertTrue(lookup_event_card_spec("Calvin\u2019s Institutes")["refo"]["attempts"] == 5)

        moh = self.map_json["spaces"]["Mohacs"]
        moh_map = {
            "pieces": [
                _piece("hex_moh", name="N", loc="Mohacs", x=moh["x"], y=moh["y"], props={"Status": "2", "Unrest": "N"}),
            ]
        }
        dec_moh, _ = decode_spaces(moh_map, self.map_json)
        fw_def = [{"targetPower": "Hapsburgs", "mandatoryRebuild": True, "title": "War in Persia", "friendlyTotal": 2, "requiredFriendly": 5, "deficit": 3, "key": "persia"}]
        v_norm = validate_build(dec_moh["Mohacs"], "Hapsburgs", "regular", 1, foreign_wars=fw_def)
        self.assertFalse(v_norm["ok"])
        v_ti = validate_build(
            dec_moh["Mohacs"],
            "Hapsburgs",
            "regular",
            1,
            foreign_wars=fw_def,
            runtime={"impulse": {"power": "Protestant", "card": "Trace Italienne", "cardMode": "event", "freeBuildKind": "regular", "freeBuildRemaining": 1, "freeBuildCard": "Trace Italienne"}},
        )
        self.assertTrue(v_ti["ok"], v_ti["violations"])
        v_adj = validate_build(
            dec_moh["Mohacs"],
            "Hapsburgs",
            "regular",
            1,
            foreign_wars=fw_def,
            event_adjust=True,
        )
        self.assertTrue(v_adj["ok"], v_adj["violations"])

        # 6. filter_spaces --zone Other / None matches language-less spaces
        other_sps = filter_spaces(dec_moh, language="Other")
        none_sps = filter_spaces(dec_moh, language="None")
        self.assertGreater(len(other_sps), 0)
        self.assertEqual([s["name"] for s in other_sps], [s["name"] for s in none_sps])
        self.assertIn("Istanbul", [s["name"] for s in other_sps])
        self.assertNotIn("Paris", [s["name"] for s in other_sps])

    def test_game8_turn3_regression_fixes(self):
        # 1. Charted Exploration marker keeps 'Charts Available' toggle command in VASSAL -> must be uncharted=False
        nw_state = {
            "maps": {
                "Map": {
                    "pieces": [
                        _piece(
                            "eng_exp_ch",
                            name="Charted",
                            basic="English Exploration",
                            zone="Crossing Atlantic",
                            loc="Crossing Atlantic",
                            props={"Exploration": "Charted"},
                        ),
                        _piece(
                            "fra_exp_un",
                            name="French Exploration",
                            basic="French Exploration",
                            zone="Crossing Atlantic",
                            loc="Crossing Atlantic",
                            props={},
                        ),
                    ]
                }
            },
            "globalProperties": {},
        }
        nw = compute_new_world_plan(
            nw_state,
            commands_by_id={
                "eng_exp_ch": ["Charts Available", "Delete"],
                "fra_exp_un": ["Charts Available", "Delete"],
            },
        )
        by_pwr = {e["power"]: e for e in nw["explorations"]}
        self.assertFalse(by_pwr["England"]["uncharted"])
        self.assertTrue(by_pwr["France"]["uncharted"])

        # 2. Multi-source foreign-war divert must NOT consolidate counters from an already-diverted source space
        buda = self.map_json["spaces"]["Buda"]
        alg = self.map_json["spaces"]["Algiers"]
        belg = self.map_json["spaces"]["Belgrade"]
        live_fw = {
            "pieces": [
                _piece("fw_persia", name="War in Persia", basic="War in Persia", loc="Rhodes", x=4920, y=2320),
                _piece("key_buda", name="N", basic="Ottoman Key", loc="Buda", x=buda["x"], y=buda["y"], props={"Power": "Ottoman", "Religion": "1", "Unrest": "N"}),
                _piece("key_alg", name="N", basic="Ottoman Key", loc="Algiers", x=alg["x"], y=alg["y"], props={"Power": "Ottoman", "Religion": "3", "Unrest": "N"}),
                _piece("key_belg", name="N", basic="Ottoman Key", loc="Belgrade", x=belg["x"], y=belg["y"], props={"Power": "Ottoman", "Religion": "1", "Unrest": "N"}),
                _piece("buda_4r", name="4 Ottoman regulars", basic="4 Ottoman regulars", loc="Buda", x=buda["x"], y=buda["y"]),
                _piece("buda_2r", name="2 Ottoman regulars", basic="2 Ottoman regulars", loc="Buda", x=buda["x"], y=buda["y"]),
                _piece("buda_1r", name="1 Ottoman regular", basic="1 Ottoman regular", loc="Buda", x=buda["x"], y=buda["y"]),
                _piece("alg_2r", name="2 Ottoman regulars", basic="2 Ottoman regulars", loc="Algiers", x=alg["x"], y=alg["y"]),
                _piece("belg_1a", name="1 Ottoman regular", basic="1 Ottoman regular", loc="Belgrade", x=belg["x"], y=belg["y"]),
                _piece("belg_1b", name="1 Ottoman regular", basic="1 Ottoman regular", loc="Belgrade", x=belg["x"], y=belg["y"]),
            ]
        }
        # Pool has only ONE 1-regular + one 2-regular + one 6-regular -> Algiers split requires map consolidation;
        # it MUST consolidate Belgrade (1+1 -> 2), NEVER Buda (4+2 -> 6) whose 2r was already diverted!
        pool = [
            _piece("pool_1a", name="1 Ottoman regular", basic="1 Ottoman regular", loc="Land/Naval Units"),
            _piece("pool_2a", name="2 Ottoman regulars", basic="2 Ottoman regulars", loc="Land/Naval Units"),
            _piece("pool_6a", name="6 Ottoman regulars", basic="6 Ottoman regulars", loc="Land/Naval Units"),
        ]
        div = plan_foreign_war_divert(
            live_fw,
            {"pieces": []},
            pool,
            self.map_json,
            "persia",
            [("Buda", "2reg"), ("Algiers", "1reg")],
            actor="Ottoman",
        )
        self.assertEqual(div["movedTotal"], 3)
        # Ensure Buda's 2r was moved ONLY to War in Persia (never returned to pool by a consolidation step)
        buda_2r_moves = [a for a in div["actions"] if a.get("pieceId") == "buda_2r"]
        self.assertEqual(len(buda_2r_moves), 1)
        self.assertEqual(buda_2r_moves[0].get("map"), "Map")
        self.assertNotIn("pool_6a", {a.get("pieceId") for a in div["actions"]})

        # 3. Six Wives advanceMaritalStatus spec & Pregnancy Chart block on 'asks for a divorce'
        self.assertTrue(domain.lookup_event_card_spec("Six Wives of Henry VIII").get("advanceMaritalStatus"))
        pr_state = {
            "maps": {
                "Power Cards": {
                    "pieces": [
                        _piece("ms_tok", name="Henry's Marital Status", basic="Henry's Marital Status", zone="Henry's Marital Status", loc="asks for a divorce"),
                    ]
                }
            },
            "globalProperties": {},
        }
        pr = compute_pregnancy_plan(pr_state)
        self.assertFalse(pr["validation"]["ok"])
        self.assertTrue(any("asks for a divorce" in v for v in pr["validation"]["violations"]))

        # 4. Rule 12.4: flip --unrest off must charge 1 CP (not 2 CP)
        from his_cli.commands import actions as actions_mod
        import inspect
        flip_src = inspect.getsource(actions_mod.cmd_flip)
        self.assertIn("raw_unrest_cp = 1 if", flip_src)
        self.assertIn("debit_impulse_cp(ctx, actor, 1)", flip_src)

    def test_new_world_dry_run_and_colony_owner(self):
        import argparse
        import io
        from contextlib import redirect_stdout
        from pathlib import Path
        from types import SimpleNamespace
        from unittest import mock
        from his_cli.commands import gm as gm_mod

        state = {
            "maps": {
                "Map": {
                    "pieces": [
                        _piece("pr1", name="Puerto Rico", basic="Puerto Rico", zone="Colonies", loc="France", props={"Owner": "Hapsburg"}),
                        _piece("in1", name="Inca", basic="Inca", zone="New World Conquests", loc="Inca", props={"Owner": "Hapsburg"}),
                    ]
                }
            },
            "globalProperties": {"IncaConquered": "Hapsburg"},
        }
        plan = compute_new_world_plan(state, commands_by_id={})
        self.assertEqual(len(plan["colonies"]), 1)
        self.assertEqual(plan["colonies"][0]["power"], "Hapsburgs")

        ctx = SimpleNamespace(base_url="http://127.0.0.1:18421", viewer="gm", as_json=False, session={}, session_path=Path(".his-session.json"))
        args = argparse.Namespace(dry_run=True, apply=True, mod=0, riches=True, mercator=False)
        out = io.StringIO()
        with mock.patch.object(gm_mod, "fetch_commands_by_id", return_value={}), \
             mock.patch.object(gm_mod, "roll_vassal_dice", side_effect=AssertionError("must not roll dice on dry-run")), \
             mock.patch.object(gm_mod, "http_post_json", side_effect=AssertionError("must not mutate on dry-run")):
            with redirect_stdout(out):
                rc = gm_mod._new_world_riches(args, ctx, state, {}, plan["tables"])
        self.assertEqual(rc, 0)
        self.assertIn("[DRY-RUN] Phase 2: New World Riches", out.getvalue())
        self.assertIn("Hapsburgs Puerto Rico", out.getvalue())
        self.assertIn("Hapsburgs Inca", out.getvalue())

        # Galleons placed in England/France Galleons boxes (VASSAL regions: English, French, Hapsburg)
        # must credit England/France (not default to Hapsburgs), Potosi credits its box owner,
        # Native Uprising distinguishes its active face from Colonial Governor/Native Uprising basicName,
        # and a Galleons marker in Colonies must be listed under modifiers, not colonies.
        gal_state = {
            "maps": {
                "Map": {
                    "pieces": [
                        _piece("gal_en", name="Galleons", basic="Galleons", zone="Galleons", loc="English"),
                        _piece("gal_fr", name="Galleons", basic="Galleons", zone="Colonies", loc="France"),
                        _piece("up_fr", name="Native Uprising", basic="Colonial Governor/Native Uprising", zone="Galleons", loc="French"),
                        _piece("raider_en", name="English Raider", basic="English Raider", zone="Galleons", loc="Hapsburg"),
                        _piece("col_en", name="Roanoke", basic="Roanoke", zone="Colonies", loc="England", props={"Owner": "English"}),
                        _piece("pot_fr", name="Potosi", basic="Potosi", zone="Colonies", loc="France"),
                    ]
                }
            },
            "globalProperties": {},
        }
        gplan = compute_new_world_plan(gal_state, commands_by_id={})
        self.assertEqual([c["name"] for c in gplan["colonies"]], ["Roanoke", "Potosi"])
        self.assertIn("England:Galleons", gplan["modifiers"])
        self.assertIn("France:Galleons", gplan["modifiers"])
        rplan = compute_new_world_riches_plan(gal_state, commands_by_id={})
        self.assertEqual(rplan["galleons"], ["England", "France"])
        self.assertEqual(rplan["nativeUprisings"], ["France"])
        self.assertEqual(rplan["colonialGovernors"], [])
        potosi_ent = next(e for e in rplan["entries"] if e["name"] == "Potosi")
        self.assertEqual(potosi_ent["power"], "France")

        # `--marker galleons --power England` spawns into Map/Galleons/English (exact VASSAL region name),
        # while `--marker potosi --power France` spawns into Map/Colonies/France.
        m_args = argparse.Namespace(marker="galleons", power="England", actor="GM", remove=False, dry_run=False)
        spawned = []
        with mock.patch.object(gm_mod, "http_post_json", side_effect=lambda u, p, body: (spawned.append((p, body)) or {"piece": {"id": "p99"}})):
            with redirect_stdout(io.StringIO()):
                rc2 = gm_mod._new_world_marker(m_args, ctx, gal_state, "galleons")
        self.assertEqual(rc2, 0)
        self.assertEqual(spawned[0][0], "/api/pieces/spawn")
        self.assertEqual(spawned[0][1]["slot"], "Galleons")
        self.assertEqual(spawned[0][1]["zone"], "Galleons")
        self.assertEqual(spawned[0][1]["region"], "English")

        p_args = argparse.Namespace(marker="potosi", power="France", actor="GM", remove=False, dry_run=False)
        spawned_p = []
        with mock.patch.object(gm_mod, "http_post_json", side_effect=lambda u, p, body: (spawned_p.append((p, body)) or {"piece": {"id": "p100"}})):
            with redirect_stdout(io.StringIO()):
                rc3 = gm_mod._new_world_marker(p_args, ctx, gal_state, "potosi")
        self.assertEqual(rc3, 0)
        self.assertEqual(spawned_p[0][1]["zone"], "Colonies")
        self.assertEqual(spawned_p[0][1]["region"], "France")

        # `--marker raider --power England --remove` matches 'English Raider'
        rm_args = argparse.Namespace(marker="raider", power="England", actor="GM", remove=True, dry_run=False)
        deleted = []
        with mock.patch.object(gm_mod, "http_post_json", side_effect=lambda u, p, body: (deleted.append((p, body)) or {"ok": True})):
            with redirect_stdout(io.StringIO()):
                rc4 = gm_mod._new_world_marker(rm_args, ctx, gal_state, "raider")
        self.assertEqual(rc4, 0)
        self.assertEqual(deleted[0][0], "/api/pieces/delete")
        self.assertEqual(deleted[0][1]["pieceIds"], ["raider_en"])

    def test_deck_extract_gm_only_rule_19_8(self):
        import argparse
        import io
        from contextlib import redirect_stdout, redirect_stderr
        from pathlib import Path
        from types import SimpleNamespace
        from unittest import mock
        from his_cli.commands import gm as gm_mod

        ext_calls = []
        e_args = argparse.Namespace(
            deck_action="extract", name="Clement VII", from_deck="Cards",
            command="Play Mandatory Event", to=None, no_shuffle=False, dry_run=False, actor="GM", force=False,
        )
        gm_ctx = SimpleNamespace(
            base_url="http://127.0.0.1:18421", viewer="gm", caller_role="GM", actor="GM",
            as_json=False, session={}, session_path=Path(".his-session.json"),
        )
        with mock.patch.object(
            gm_mod,
            "http_post_json",
            side_effect=lambda u, p, body: (
                ext_calls.append((p, body))
                or {"ok": True, "found": True, "cardNumber": 10, "name": "Clement VII", "deck": "Cards", "commandExecuted": "Play Mandatory Event", "remainingCount": 30, "logSeq": 749}
            ),
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = gm_mod.cmd_deck(e_args, gm_ctx)
        self.assertEqual(rc, 0)
        self.assertEqual(ext_calls[0][0], "/api/decks/extract")
        self.assertEqual(ext_calls[0][1]["card"], "Clement VII")
        self.assertEqual(ext_calls[0][1]["command"], "Play Mandatory Event")
        self.assertIn("Play Mandatory Event", out.getvalue())

        ai_ctx = SimpleNamespace(
            base_url="http://127.0.0.1:18421", viewer="France", caller_role="France", actor="France",
            as_json=False, session={}, session_path=Path(".his-session.json"),
        )
        err = io.StringIO()
        with redirect_stderr(err):
            rc_ai = gm_mod.cmd_deck(e_args, ai_ctx)
        self.assertEqual(rc_ai, 2)

    def test_colony_box_slot_selection_and_settle(self):
        import argparse
        import io
        from contextlib import redirect_stdout
        from pathlib import Path
        from types import SimpleNamespace
        from unittest import mock
        from his_cli.commands import gm as gm_mod
        from his_cli.domain import COLONY_BOX_COORDS, pick_open_colony_slot

        empty_map = {"pieces": []}
        self.assertEqual(pick_open_colony_slot(empty_map, "England"), (0, 176, 1132))
        self.assertEqual(pick_open_colony_slot(empty_map, "France"), (0, 176, 1354))
        self.assertEqual(pick_open_colony_slot(empty_map, "Hapsburgs"), (0, 176, 1580))

        # Live-like board: Roanoke in England box 1, Montreal 2px off-center in France box 2,
        # Puerto Rico in Hapsburg box 1; Jamestown/Charlesbourg/Hispaniola in Crossing Atlantic.
        live_map = {
            "pieces": [
                _piece("en1", name="Roanoke", basic="Roanoke", zone="Colonies", loc="England", x=176, y=1132, props={"Owner": "English"}),
                _piece("fr1", name="Montreal", basic="Montreal", zone="Colonies", loc="France", x=178, y=1465, props={"Owner": "French"}),
                _piece("ha1", name="Puerto Rico", basic="Puerto Rico", zone="Colonies", loc="Hapsburg", x=176, y=1580, props={"Owner": "Hapsburg"}),
                _piece("en2", name="Jamestown", basic="Jamestown", zone="Crossing Atlantic", loc="Crossing Atlantic", x=860, y=2237, props={"Owner": "English"}),
                _piece("fr2", name="Charlesbourg", basic="Charlesbourg", zone="Crossing Atlantic", loc="Crossing Atlantic", x=860, y=2237, props={"Owner": "French"}),
                _piece("ha2", name="Hispaniola", basic="Hispaniola", zone="Crossing Atlantic", loc="Crossing Atlantic", x=860, y=2237, props={"Owner": "Hapsburg"}),
            ]
        }
        self.assertEqual(pick_open_colony_slot(live_map, "England"), (1, 177, 1244))
        self.assertEqual(pick_open_colony_slot(live_map, "France"), (0, 176, 1354))
        self.assertEqual(pick_open_colony_slot(live_map, "Hapsburgs"), (1, 176, 1691))
        self.assertEqual(
            pick_open_colony_slot(live_map, "Hapsburgs", extra_occupied=[(176, 1691)]),
            (2, 176, 1804),
        )

        # `--settle` moves each Crossing Atlantic colony into its power's exact open square
        ctx = SimpleNamespace(
            base_url="http://127.0.0.1:18421", viewer="gm", caller_role="GM", actor="GM",
            as_json=False, session={}, session_path=Path(".his-session.json"),
        )
        s_args = argparse.Namespace(actor="GM", dry_run=False)
        moved = []
        with mock.patch.object(gm_mod, "http_post_json", side_effect=lambda u, p, body: (moved.append((p, body)) or {"ok": True})):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = gm_mod._new_world_settle(s_args, ctx, {"maps": {"Map": live_map}})
        self.assertEqual(rc, 0)
        self.assertEqual(len(moved), 3)
        by_id = {body["pieceId"]: body for _, body in moved}
        self.assertEqual((by_id["en2"]["x"], by_id["en2"]["y"]), COLONY_BOX_COORDS["England"][1])
        self.assertEqual((by_id["fr2"]["x"], by_id["fr2"]["y"]), COLONY_BOX_COORDS["France"][0])
        self.assertEqual((by_id["ha2"]["x"], by_id["ha2"]["y"]), COLONY_BOX_COORDS["Hapsburgs"][1])
        self.assertEqual(by_id["en2"]["zone"], "Colonies")
        self.assertEqual(by_id["fr2"]["region"], "France")
        self.assertEqual(by_id["ha2"]["region"], "Hapsburg")

        # `--marker potosi --power Hapsburgs` picks open box #3 when boxes #1 and #2 are occupied
        haps_two = {
            "maps": {
                "Map": {
                    "pieces": [
                        _piece("ha1", name="Puerto Rico", basic="Puerto Rico", zone="Colonies", loc="Hapsburg", x=176, y=1580, props={"Owner": "Hapsburg"}),
                        _piece("ha2", name="Hispaniola", basic="Hispaniola", zone="Colonies", loc="Hapsburg", x=176, y=1691, props={"Owner": "Hapsburg"}),
                    ]
                }
            }
        }
        p_args = argparse.Namespace(marker="potosi", power="Hapsburgs", actor="GM", remove=False, dry_run=False)
        spawned = []
        with mock.patch.object(gm_mod, "http_post_json", side_effect=lambda u, p, body: (spawned.append((p, body)) or {"piece": {"id": "pot1"}})):
            with redirect_stdout(io.StringIO()):
                rc_p = gm_mod._new_world_marker(p_args, ctx, haps_two, "potosi")
        self.assertEqual(rc_p, 0)
        self.assertEqual(spawned[0][1]["zone"], "Colonies")
        self.assertEqual(spawned[0][1]["region"], "Hapsburg")
        self.assertEqual((spawned[0][1]["x"], spawned[0][1]["y"]), (176, 1804))

    def test_force_pool_return_coordinates(self):
        from his_cli.domain import resolve_pool_return_coords

        # Major land units -> exact SetupStack (x=125/325/525/725, y=250..1250)
        self.assertEqual(resolve_pool_return_coords("Ottoman", 1, "regular"), (125, 250))
        self.assertEqual(resolve_pool_return_coords("Ottoman", 6, "regular"), (725, 250))
        self.assertEqual(resolve_pool_return_coords("Hapsburgs", 2, "mercenary"), (325, 450))
        self.assertEqual(resolve_pool_return_coords("England", 4, "regular"), (525, 650))
        self.assertEqual(resolve_pool_return_coords("France", 4, "mercenary"), (525, 850))
        self.assertEqual(resolve_pool_return_coords("Papacy", 2, "regular"), (325, 1050))
        self.assertEqual(resolve_pool_return_coords("Protestant", 4, "regular"), (525, 1250))

        # Minor & Independent land units + Knights -> x=1125
        self.assertEqual(resolve_pool_return_coords("Hungary", 4, "regular"), (1125, 450))
        self.assertEqual(resolve_pool_return_coords("Scotland", 2, "regular"), (1125, 650))
        self.assertEqual(resolve_pool_return_coords("Genoa", 1, "regular"), (1125, 850))
        self.assertEqual(resolve_pool_return_coords("Venice", 2, "regular"), (1125, 1050))
        self.assertEqual(resolve_pool_return_coords("Independent", 2, "regular"), (1125, 1250))
        self.assertEqual(
            resolve_pool_return_coords(None, 1, "regular", piece=_piece("k1", name="Knights of St. John", basic="Knights of St. John")),
            (1125, 1250),
        )

        # Naval units (including Papacy x=725, minor x=1325, and native ForcePoolX/Y on loaned ship)
        self.assertEqual(resolve_pool_return_coords("Ottoman", 1, "corsair"), (925, 250))
        self.assertEqual(resolve_pool_return_coords("Hapsburgs", 1, "squadron"), (925, 450))
        self.assertEqual(resolve_pool_return_coords("Papacy", 1, "squadron"), (725, 1050))
        self.assertEqual(resolve_pool_return_coords("Scotland", 1, "squadron"), (1325, 650))
        self.assertEqual(resolve_pool_return_coords("Venice", 1, "squadron"), (1325, 1050))
        loaned_fr_ship = _piece(
            "sh_fr",
            name="None",
            basic="French squadron",
            props={"ShipType": "French squadron", "Loan": "England", "ForcePoolX": "925", "ForcePoolY": "850"},
        )
        self.assertEqual(resolve_pool_return_coords("England", 1, "squadron", piece=loaned_fr_ship), (925, 850))

        # `build_pool_return_actions(..., power=...)` uses exact canonical coords + resets face
        acts_merc = build_pool_return_actions("fr_4m", 4, "mercenary", "France", power="France", snap=False)
        self.assertEqual(acts_merc[0]["command"], "Regulars")
        self.assertEqual((acts_merc[1]["x"], acts_merc[1]["y"]), (525, 850))

        acts_cor = build_pool_return_actions("ot_cor", 1, "corsair", "Ottoman", power="Ottoman")
        self.assertEqual(acts_cor[0]["command"], "Squadron")
        self.assertEqual((acts_cor[1]["x"], acts_cor[1]["y"]), (925, 250))

    def test_compute_naval_move_reactors(self):
        from his_cli.domain import compute_naval_move_reactors, load_map_json

        map_json = load_map_json()

        def _sp(pid: str, loc: str, basic: str, ship_type: str) -> dict:
            if loc in map_json["spaces"]:
                c = map_json["spaces"][loc]
            else:
                c = map_json["seaZones"][loc]
            return {"id": pid, "basicName": basic, "name": basic, "location": loc, "zone": "", "x": c["x"], "y": c["y"], "properties": {"ShipType": ship_type}}

        # England at war with Hapsburgs ONLY (NOT France).
        # Hapsburg sqdn in Antwerp port (bordering North Sea); French sqdn in Rouen (bordering English Channel).
        live_map = {
            "pieces": [
                {"id": "w_eh", "basicName": "At War", "name": "At War", "location": "England and Hapsburgs", "zone": "MajorPowerDiplomacy", "x": 10, "y": 10, "properties": {}},
                _sp("hap_ant", "Antwerp", "Hapsburg squadron", "Hapsburg squadron"),
                _sp("fr_rou", "Rouen", "French squadron", "French squadron"),
            ]
        }
        # 1. England sailing London -> North Sea: at-war Hapsburg sqdn in Antwerp is legal naval interceptor
        res1 = compute_naval_move_reactors(live_map, map_json, "England", "North Sea", origin="London")
        self.assertEqual(res1["allTargetPowers"], ["Hapsburgs"])
        self.assertEqual(len(res1["interceptors"]), 1)
        self.assertEqual(res1["interceptors"][0]["fromLocation"], "Antwerp")

        # 2. England sailing Portsmouth -> English Channel: neutral France is NOT a target
        res2 = compute_naval_move_reactors(live_map, map_json, "England", "English Channel", origin="Portsmouth")
        self.assertEqual(res2["allTargetPowers"], [])

        # 3. Rule 16.1 Step 2/4: if England already has a squadron in North Sea, arriving ships orient horizontally -> NO interceptors!
        live_map_friendly = {
            "pieces": live_map["pieces"]
            + [_sp("eng_ns", "North Sea", "English squadron", "English squadron")]
        }
        res3 = compute_naval_move_reactors(live_map_friendly, map_json, "England", "North Sea", origin="London")
        self.assertTrue(res3["friendlyPresent"])
        self.assertEqual(res3["interceptors"], [])
        self.assertEqual(res3["allTargetPowers"], [])

        # 4. Enemy-occupied port entry (North Sea -> Antwerp): detects Hapsburgs defender, no adjacent interceptors
        res4 = compute_naval_move_reactors(live_map, map_json, "England", "Antwerp", origin="North Sea")
        self.assertTrue(res4["isPort"])
        self.assertEqual([d["power"] for d in res4["defenders"]], ["Hapsburgs"])
        self.assertEqual(res4["interceptors"], [])

        # 5. Rule 16.1 Atlantic ban: Genoese squadron allied to Hapsburgs in Corunna cannot intercept into Atlantic Ocean
        live_map_atl = {
            "pieces": [
                {"id": "w_eh", "basicName": "At War", "name": "At War", "location": "England and Hapsburgs", "zone": "MajorPowerDiplomacy", "x": 10, "y": 10, "properties": {}},
                {"id": "al_hg", "basicName": "Allied", "name": "Allied", "location": "Hapsburgs and Genoa", "zone": "MinorPowerDiplomacy", "x": 10, "y": 10, "properties": {}},
                _sp("gen_sq", "Corunna", "Genoese squadron", "Genoese squadron"),
            ]
        }
        res5 = compute_naval_move_reactors(live_map_atl, map_json, "England", "Atlantic Ocean", origin="English Channel")
        self.assertEqual(res5["interceptors"], [])

    def test_consolidation_drift_and_contract_regressions(self) -> None:
        import io
        from contextlib import redirect_stdout
        from types import SimpleNamespace
        from his_cli.commands import gm as gm_mod

        # 1. Henry II battle rating = 0 in tables.json & LEADER_RATINGS (matches .vmod SVG)
        henry_tbl = next(l for l in self.tables_json["powers"]["France"]["rulers"] if l["name"] == "Henry II")
        self.assertEqual(henry_tbl["battle"], 0)
        self.assertEqual(domain.LEADER_RATINGS["Henry II"]["battle"], 0)
        self.assertEqual(domain.get_leader_rating("Henry II")["battle"], 0)

        # 2. Andrea Doria owned by Genoa (not hardcoded Hapsburgs) and listed under Genoa's active major ally
        self.assertEqual(domain.LEADER_OWNERS["Andrea Doria"], "Genoa")
        self.assertEqual(domain.LEADER_OWNERS["Doria"], "Genoa")
        self.assertEqual(domain.LEADER_RATINGS["Andrea Doria"]["owner"], "Genoa")
        genoa_c = self.map_json["spaces"]["Genoa"]
        live_doria = {
            "pieces": [
                {"id": "al_fg", "basicName": "Allied", "name": "Allied", "location": "France and Genoa", "zone": "Diplomatic Status", "x": 10, "y": 10, "properties": {}},
                _piece("doria_1", name="Andrea Doria", basic="Andrea Doria", loc="Genoa", x=genoa_c["x"], y=genoa_c["y"]),
                _piece("gen_sq", name="Genoese squadron", basic="Genoese squadron", loc="Genoa", x=genoa_c["x"], y=genoa_c["y"], props={"ShipType": "Genoese squadron"}),
            ]
        }
        dec_d, seas_d = decode_spaces(live_doria, self.map_json)
        diplo_d = DiplomacyState.from_map(live_doria)
        fr_forces = compute_power_forces(dec_d, seas_d, "France", diplo_d)
        hap_forces = compute_power_forces(dec_d, seas_d, "Hapsburgs", diplo_d)
        self.assertTrue(any("Andrea Doria" in a["leaders"] for a in fr_forces["armies"]))
        self.assertFalse(any("Andrea Doria" in a["leaders"] for a in hap_forces["armies"]))

        # 3. plan_transport enforces allied-to-enemy-controlled minor/major port check (shared _check_land_space_entry)
        # England at war with France (NOT explicitly Genoa), Genoa allied to France:
        # Naval transport Palma -> Genoa across Gulf of Lyon must NOT trigger "not at war with Genoa".
        palma_c = self.map_json["spaces"]["Palma"]
        gen_c = self.map_json["spaces"]["Genoa"]
        live_tr = {
            "pieces": [
                {"id": "w_ef", "basicName": "At War", "name": "At War", "location": "England and France", "zone": "MajorPowerDiplomacy", "x": 10, "y": 10, "properties": {}},
                {"id": "al_fg", "basicName": "Allied", "name": "Allied", "location": "France and Genoa", "zone": "Diplomatic Status", "x": 10, "y": 10, "properties": {}},
                _piece("eng_2r", name="2 English regulars", basic="England 2", loc="Palma", x=palma_c["x"], y=palma_c["y"]),
                _piece("eng_sq1", name="English squadron", basic="English squadron", loc="Gulf of Lyon", x=2550, y=2120, props={"ShipType": "English squadron"}),
                _piece("gen_hex", name="Genoa", basic="", loc="Genoa", x=gen_c["x"], y=gen_c["y"], props={"Control_Level": 0, "Status": "9"}),
            ]
        }
        tr_plan = plan_transport(
            live_tr,
            [],
            self.map_json,
            "England",
            "Palma",
            "Genoa",
            unit_spec="2reg",
        )
        # Genoa is allied to at-war France, so England CAN legally enter Genoa (no "not at war with Genoa" blocker!)
        self.assertFalse(any("not at war with Genoa" in b for b in tr_plan["blockers"]), tr_plan["blockers"])

        # 4. compute_field_battle excludes pre-Schmalkaldic Electorate from legal retreats (shared legal_land_retreats)
        witt_c = self.map_json["spaces"]["Wittenberg"]
        magd_c = self.map_json["spaces"]["Magdeburg"]
        live_fb = {
            "pieces": [
                {"id": "w_fh", "basicName": "At War", "name": "At War", "location": "France and Hapsburgs", "zone": "MajorPowerDiplomacy", "x": 10, "y": 10, "properties": {}},
                _piece("fr_2r", name="2 French regulars", basic="France 2", loc="Magdeburg", x=magd_c["x"], y=magd_c["y"]),
                _piece("hap_2r", name="2 Hapsburg regulars", basic="Hapsburg 2", loc="Magdeburg", x=magd_c["x"], y=magd_c["y"]),
                _piece("witt_hex", name="Wittenberg", basic="", loc="Wittenberg", x=witt_c["x"], y=witt_c["y"], props={"Control_Level": 0, "Status": "3"}),
            ]
        }
        fb = compute_field_battle(live_fb, self.map_json, "Magdeburg", "France")
        self.assertNotIn("Wittenberg", fb["defRetreats"])

        # 5. Python <-> Java contracts: cmd_turn set sends "state", cmd_undo reads "undoneCount", cmd_deck send reads "targetDeck"
        ctx = SimpleNamespace(base_url="http://127.0.0.1:18421", viewer="gm", as_json=False, session={}, session_path=None, caller_role="GM", actor="GM")
        with mock.patch.object(gm_mod, "http_post_json", return_value={"ok": True, "turn": {"turn": "3"}, "logSeq": 9}) as m_post:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = gm_mod.cmd_turn(SimpleNamespace(turn_action="set", value="3", no_checkpoint=True, actor="GM"), ctx)
            self.assertEqual(rc, 0)
            self.assertEqual(m_post.call_args[0][2].get("state"), "3")
            self.assertNotIn("value", m_post.call_args[0][2])

        with mock.patch.object(gm_mod, "http_post_json", return_value={"ok": True, "undoneCount": 2, "logSeq": 10}):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = gm_mod.cmd_undo(SimpleNamespace(count=5), ctx)
            self.assertEqual(rc, 0)
            self.assertIn("Undid 2 VASSAL command(s)", buf.getvalue())

        with mock.patch.object(gm_mod, "http_post_json", return_value={"ok": True, "targetDeck": "Cards", "movedCount": 8}):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = gm_mod.cmd_deck(SimpleNamespace(deck_action="send", name="Turn 2", to=None, force=False, actor="GM"), ctx)
            self.assertEqual(rc, 0)
            self.assertIn("-> 'Cards' (moved=8)", buf.getvalue())

        # 6. Shared plan_baton_handoff helper
        rt = {"phase": "action", "activePower": "Ottoman", "consecutivePasses": 0, "batonHistory": [], "impulse": {"power": "Ottoman"}}
        panes = {p: f"%p{i}" for i, p in enumerate(infra.MAJOR_POWERS)}
        handoff = infra.plan_baton_handoff(
            rt,
            from_power="Ottoman",
            phase="action",
            passed=False,
            human_power="Hapsburgs",
            panes=panes,
            hand_counts={p: 5 for p in infra.MAJOR_POWERS},
            summary="Played card",
        )
        self.assertEqual(handoff["baton"]["nextPower"], "Hapsburgs")
        self.assertEqual(handoff["parallelCheckPowers"], [])


    def test_power_card_key_unrest_sync_captures_and_vp_audit(self) -> None:
        from his_cli.domain import (
            compute_vp_audit,
            inspect_power_card_key_slots,
            plan_key_capture,
            plan_power_card_key_unrest_sync,
        )

        # Build realistic 2-row Ottoman (11 slots: 0..5 empty, 6..10 keys) & 3-row Hapsburg (14 slots: 0..9 empty, 10..13 keys)
        def _ott_slots(unrest_idxs: set[int], key_idxs: set[int]) -> list[dict]:
            coords = [
                (99, 615), (211, 615), (324, 615), (436, 615), (549, 615), (661, 615),
                (99, 725), (211, 725), (324, 725), (436, 725), (549, 725),
            ]
            out = []
            for idx, (x, y) in enumerate(coords):
                out.append({
                    "id": f"oslot{idx}", "basicName": "", "name": "", "zone": "Ottoman Keys",
                    "x": x, "y": y, "properties": {"KeyUnrest_Level": 1 if idx in unrest_idxs else 0},
                })
                if idx in key_idxs:
                    out.append({
                        "id": f"okey{idx}", "basicName": "Ottoman Key", "name": "N", "zone": "Ottoman Keys",
                        "x": x, "y": y, "properties": {"Power": "Ottoman", "Religion": "1", "Unrest": "N"},
                    })
            return out

        def _hap_slots(unrest_idxs: set[int], key_idxs: set[int]) -> list[dict]:
            coords = [
                (1372, 499), (1485, 499), (1599, 499), (1712, 499), (1825, 499),
                (1372, 612), (1485, 612), (1599, 612), (1712, 612), (1825, 612),
                (1372, 725), (1485, 725), (1599, 725), (1712, 725),
            ]
            out = []
            for idx, (x, y) in enumerate(coords):
                out.append({
                    "id": f"hslot{idx}", "basicName": "", "name": "", "zone": "Hapsburg Keys",
                    "x": x, "y": y, "properties": {"KeyUnrest_Level": 1 if idx in unrest_idxs else 0},
                })
                if idx in key_idxs:
                    out.append({
                        "id": f"hkey{idx}", "basicName": "Hapsburg Key", "name": "N", "zone": "Hapsburg Keys",
                        "x": x, "y": y, "properties": {"Power": "Hapsburg", "Religion": "1", "Unrest": "N"},
                    })
            return out

        def _map_key(pid: str, loc: str, owner: str, unrest: bool = False) -> dict:
            bn = "Hapsburg Key" if owner == "Hapsburgs" else f"{owner} Key"
            return _piece(
                pid, name="Y" if unrest else "N", basic=bn, loc=loc,
                props={"Power": owner, "Religion": "1", "Unrest": "Y" if unrest else "N"},
            )

        # 1. Inspect slot sorting across 2 rows (Ottoman)
        pc_2u = {"pieces": _ott_slots(unrest_idxs=set(), key_idxs={6, 7, 8, 9, 10})}
        insp = inspect_power_card_key_slots(pc_2u, "Ottoman")
        self.assertEqual([s["id"] for s in insp["slots"]], [f"oslot{i}" for i in range(11)])
        self.assertEqual([s["slotIdx"] for s in insp["slots"] if s["hasKey"]], [6, 7, 8, 9, 10])

        # 2. 2 Ottoman keys in unrest (Athens & Salonika) -> covers rightmost 2 empty slots (oslot4, oslot5)
        live_2u = {"pieces": [
            _map_key("ok_ist", "Istanbul", "Ottoman", False),
            _map_key("ok_ath", "Athens", "Ottoman", True),
            _map_key("ok_sal", "Salonika", "Ottoman", True),
            _map_key("ok_bud", "Buda", "Ottoman", False),
        ]}
        sync2 = plan_power_card_key_unrest_sync(live_2u, pc_2u, self.map_json, powers=["Ottoman"], actor="Hapsburgs")
        self.assertFalse(sync2["inSync"])
        self.assertEqual(
            sync2["actions"],
            [
                {"op": "command", "pieceId": "oslot4", "command": "ToggleUnrest", "actor": "Hapsburgs"},
                {"op": "command", "pieceId": "oslot5", "command": "ToggleUnrest", "actor": "Hapsburgs"},
            ],
        )

        # 3. Clearing 1 unrest key -> clears leftmost covered slot (oslot4), leaves oslot5 covered
        pc_covered2 = {"pieces": _ott_slots(unrest_idxs={4, 5}, key_idxs={6, 7, 8, 9, 10})}
        live_1u = {"pieces": [
            _map_key("ok_ist", "Istanbul", "Ottoman", False),
            _map_key("ok_ath", "Athens", "Ottoman", False),
            _map_key("ok_sal", "Salonika", "Ottoman", True),
            _map_key("ok_bud", "Buda", "Ottoman", False),
        ]}
        sync1 = plan_power_card_key_unrest_sync(live_1u, pc_covered2, self.map_json, powers=["Ottoman"], actor="Ottoman")
        self.assertEqual(
            sync1["actions"],
            [{"op": "command", "pieceId": "oslot4", "command": "ToggleUnrest", "actor": "Ottoman"}],
        )

        # 4. Clearing ALL unrest keys (0 unrest) -> clears all covered slots (guards against empty[-0:])
        live_0u = {"pieces": [_map_key("ok_ist", "Istanbul", "Ottoman", False)]}
        sync0 = plan_power_card_key_unrest_sync(live_0u, pc_covered2, self.map_json, powers=["Ottoman"], actor="Ottoman")
        self.assertEqual(
            sync0["actions"],
            [
                {"op": "command", "pieceId": "oslot4", "command": "ToggleUnrest", "actor": "Ottoman"},
                {"op": "command", "pieceId": "oslot5", "command": "ToggleUnrest", "actor": "Ottoman"},
            ],
        )

        # 5. Self-healing: stale unrest on a slot holding a Key marker is cleared while true unrest shifts to empty slot
        pc_drifted = {"pieces": _ott_slots(unrest_idxs={6}, key_idxs={6, 7, 8, 9, 10})}
        sync_heal = plan_power_card_key_unrest_sync(live_1u, pc_drifted, self.map_json, powers=["Ottoman"], actor="GM")
        self.assertEqual(
            sync_heal["actions"],
            [
                {"op": "command", "pieceId": "oslot6", "command": "ToggleUnrest", "actor": "GM"},
                {"op": "command", "pieceId": "oslot5", "command": "ToggleUnrest", "actor": "GM"},
            ],
        )

        # 6. Capture CLEAN Ottoman key (Buda) by Hapsburgs (who already has 1 unrest key on hslot9):
        #    - Ottoman (2 unrest keys on oslot4,5): key returns to oslot5 -> clear oslot5, cover oslot3!
        #    - Hapsburgs (1 unrest key on hslot9, keys on 10..13): hkey10 leaves -> clear hslot9, cover hslot10!
        live_cap_clean = {"pieces": [
            _map_key("ok_ath", "Athens", "Ottoman", True),
            _map_key("ok_sal", "Salonika", "Ottoman", True),
            _map_key("ok_bud", "Buda", "Ottoman", False),
            _map_key("hk_vie", "Vienna", "Hapsburgs", True),
        ]}
        pc_both = {"pieces": _ott_slots({4, 5}, {6, 7, 8, 9, 10}) + _hap_slots({9}, {10, 11, 12, 13})}
        cap_clean = plan_key_capture(live_cap_clean, pc_both, self.map_json, "Buda", "Hapsburgs", actor="Hapsburgs")
        toggle_ids = [a["pieceId"] for a in cap_clean["actions"] if a.get("command") == "ToggleUnrest"]
        self.assertEqual(toggle_ids, ["oslot5", "oslot3", "hslot9", "hslot10"])

        # 7. Capture UNRESTED Ottoman key (Athens) by Hapsburgs (0 prior unrest keys):
        #    - Ottoman clears Remove Unrest on ok_ath, returns to oslot5 -> clears oslot5, keeps oslot4!
        #    - Hapsburgs places hkey10 on Athens, adds Unrest -> covers hslot10!
        pc_both_h0 = {"pieces": _ott_slots({4, 5}, {6, 7, 8, 9, 10}) + _hap_slots(set(), {10, 11, 12, 13})}
        live_cap_unr = {"pieces": [
            _map_key("ok_ath", "Athens", "Ottoman", True),
            _map_key("ok_sal", "Salonika", "Ottoman", True),
            _map_key("ok_bud", "Buda", "Ottoman", False),
        ]}
        cap_unr = plan_key_capture(live_cap_unr, pc_both_h0, self.map_json, "Athens", "Hapsburgs", actor="Hapsburgs")
        self.assertIn({"op": "command", "pieceId": "ok_ath", "command": "Remove Unrest", "actor": "Hapsburgs"}, cap_unr["actions"])
        self.assertIn({"op": "command", "pieceId": "hkey10", "command": "Unrest", "actor": "Hapsburgs"}, cap_unr["actions"])
        toggle_ids_u = [a["pieceId"] for a in cap_unr["actions"] if a.get("command") == "ToggleUnrest"]
        self.assertEqual(toggle_ids_u, ["oslot5", "hslot10"])

        # 8. Capture UNRESTED Independent key (Florence base IndKey with Unrest='Y') by Hapsburgs:
        #    clears Remove Unrest on IndKey, sets Unrest on Hapsburg Key, covers hslot10!
        live_ind_u = {"pieces": [
            _piece("flor_ind", name="Y", basic="", loc="Florence", props={"Status": "1", "Unrest": "Y"}),
        ]}
        cap_ind = plan_key_capture(live_ind_u, pc_both_h0, self.map_json, "Florence", "Hapsburgs", actor="Hapsburgs")
        self.assertIn({"op": "command", "pieceId": "flor_ind", "command": "Remove Unrest", "actor": "Hapsburgs"}, cap_ind["actions"])
        self.assertIn({"op": "command", "pieceId": "hkey10", "command": "Unrest", "actor": "Hapsburgs"}, cap_ind["actions"])
        self.assertIn({"op": "command", "pieceId": "hslot10", "command": "ToggleUnrest", "actor": "Hapsburgs"}, cap_ind["actions"])

        # 9. vp-audit detects Power Card KeyUnrest drift when Map unrest keys != Power Card overlays, and clears once synced
        vp_state_drift = {
            "turn": {"turn": 2},
            "globalProperties": {"OttomanVP": 0, "HapsburgVP": 0, "EnglandVP": 0, "FranceVP": 0, "PapacyVP": 15, "ProtestantVP": 0, "ProtestantSpaces": 0},
            "maps": {"Map": live_2u, "Power Cards": pc_2u, "Religion": {"pieces": []}},
        }
        aud_drift = compute_vp_audit(vp_state_drift, self.map_json)
        self.assertTrue(any("Ottoman Power Card KeyUnrest" in d and "--sync-key-unrest" in d for d in aud_drift["drifts"]))
        self.assertFalse(aud_drift["keyUnrestCardSync"]["Ottoman"]["inSync"])

        vp_state_ok = {**vp_state_drift, "maps": {"Map": live_2u, "Power Cards": pc_covered2, "Religion": {"pieces": []}}}
        aud_ok = compute_vp_audit(vp_state_ok, self.map_json)
        self.assertFalse(any("Power Card KeyUnrest" in d for d in aud_ok["drifts"]))
        self.assertTrue(aud_ok["keyUnrestCardSync"]["Ottoman"]["inSync"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
