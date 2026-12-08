#!/usr/bin/env python3
"""
Offline unit & integration test suite for the unified `./his` CLI, `his_cli/`
(`commands/`, `domain/`, `infra/`), and `chat_watcher.py`.

Runs entirely against an in-process mock HTTP VASSAL bridge and temp directories
(never touches live VASSAL or live tmux).
"""

from __future__ import annotations

import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import his_cli.domain as board
import his_cli.infra as bridge_common
import chat_watcher
import his
import his_cli.commands as his_commands
import his_cli.commands.gm as gm_cmds
import his_cli.commands.orchestration as orchestration
import his_cli.infra as his_infra


def _make_mock_state():
    """Build a realistic miniature VASSAL state snapshot matching HIS 3.5.0 piece layouts."""
    map_pieces = [
        # Milan: French Key (Protestant + Unrest) + base hex marker + 4 French regulars + 2 French mercs
        {
            "id": "milan_hex",
            "basicName": "",
            "name": "N",
            "location": "Milan",
            "zone": "",
            "x": 2868,
            "y": 1499,
            "properties": {"Control_Level": 0, "Status": "1", "Unrest": "N"},
        },
        {
            "id": "milan_key",
            "basicName": "French Key",
            "name": "N",
            "location": "Milan",
            "zone": "",
            "x": 2868,
            "y": 1499,
            "properties": {"Power": "France", "Religion": "2", "Control": "Protestant", "Unrest": "Y"},
        },
        {
            "id": "fr_4reg",
            "basicName": "France 4",
            "name": "4 French regulars",
            "location": "Milan",
            "zone": "",
            "x": 2868,
            "y": 1499,
            "properties": {"Type": "4 French regulars"},
            "commands": [{"name": "Mercenaries"}, {"name": "Eliminate"}],
        },
        {
            "id": "fr_2merc",
            "basicName": "France 2",
            "name": "2 French mercenaries",
            "location": "Milan",
            "zone": "",
            "x": 2868,
            "y": 1499,
            "properties": {"Type": "2 French mercenaries"},
            "commands": [{"name": "Regulars"}, {"name": "Eliminate"}],
        },
        # Glasgow: Scottish minor space with Status=7 (Independent)
        {
            "id": "glasgow_hex",
            "basicName": "",
            "name": "N",
            "location": "Glasgow",
            "zone": "",
            "x": 1570,
            "y": 355,
            "properties": {"Control_Level": 6, "Status": "7", "Unrest": "N"},
        },
        # Vienna: Hapsburg Key + 4 Hapsburg regulars (within MAX_BOARD_SNAP_DIST_PX=85 of map.json Vienna 3594,1144)
        {
            "id": "vienna_key",
            "basicName": "Hapsburg Key",
            "name": "N",
            "location": "Vienna",
            "zone": "",
            "x": 3594,
            "y": 1144,
            "properties": {"Power": "Hapsburg", "Religion": "1", "Control": "Catholic", "Unrest": "N"},
        },
        {
            "id": "hap_4reg",
            "basicName": "Hapsburg 4",
            "name": "4 Hapsburg regulars",
            "location": "Vienna",
            "zone": "",
            "x": 3594,
            "y": 1144,
            "properties": {"Type": "4 Hapsburg regulars"},
        },
        # Wittenberg: Protestant Electorate; other 5 Electorates start Hapsburg-controlled
        {
            "id": "witt_hex",
            "basicName": "Wittenberg",
            "name": "N",
            "location": "Wittenberg",
            "zone": "",
            "x": 3241,
            "y": 647,
            "properties": {"Electorate": "true", "Status": "16", "Unrest": "N"},
        },
        {"id": "aug_hex", "basicName": "Augsburg", "name": "N", "location": "Augsburg", "zone": "", "x": 3100, "y": 1100, "properties": {"Electorate": "true", "Status": "2", "Unrest": "N"}},
        {"id": "bra_hex", "basicName": "Brandenburg", "name": "N", "location": "Brandenburg", "zone": "", "x": 3250, "y": 540, "properties": {"Electorate": "true", "Status": "2", "Unrest": "N"}},
        {"id": "col_hex", "basicName": "Cologne", "name": "N", "location": "Cologne", "zone": "", "x": 2700, "y": 780, "properties": {"Electorate": "true", "Status": "2", "Unrest": "N"}},
        {"id": "mai_hex", "basicName": "Mainz", "name": "N", "location": "Mainz", "zone": "", "x": 2840, "y": 900, "properties": {"Electorate": "true", "Status": "2", "Unrest": "N"}},
        {"id": "tri_hex", "basicName": "Trier", "name": "N", "location": "Trier", "zone": "", "x": 2690, "y": 900, "properties": {"Electorate": "true", "Status": "2", "Unrest": "N"}},
        # Diplomacy: France at war with Hapsburgs
        {
            "id": "war_fh",
            "basicName": "At War",
            "name": "At War",
            "location": "France and Hapsburgs",
            "zone": "MajorPowerDiplomacy",
            "x": 100,
            "y": 100,
            "properties": {},
        },
    ]

    power_cards_pieces = [
        {"id": "r_eng", "basicName": "EngRuler", "name": "Henry", "zone": "English Ruler", "location": "English Ruler", "x": 1, "y": 1, "properties": {}},
        {"id": "r_fr", "basicName": "FrRuler", "name": "Francis", "zone": "French Ruler", "location": "French Ruler", "x": 1, "y": 1, "properties": {}},
        {"id": "r_pap", "basicName": "Pope", "name": "Paul III", "zone": "Pope", "location": "Pope", "x": 1, "y": 1, "properties": {"CurrentPope": "Paul III"}},
        {"id": "r_prot", "basicName": "ProtRuler", "name": "Luther", "zone": "Protestant Ruler", "location": "Protestant Ruler", "x": 1, "y": 1, "properties": {}},
        # French Keys slots (3 slots; slot 0 & 1 empty, slot 2 occupied)
        {"id": "fslot0", "basicName": "", "name": "", "zone": "French Keys", "x": 110, "y": 1443, "properties": {"KeyUnrest_Level": 0}},
        {"id": "fslot1", "basicName": "", "name": "", "zone": "French Keys", "x": 216, "y": 1443, "properties": {"KeyUnrest_Level": 0}},
        {"id": "fslot2", "basicName": "", "name": "", "zone": "French Keys", "x": 321, "y": 1443, "properties": {"KeyUnrest_Level": 0}},
        {"id": "fkey_card2", "basicName": "French Key", "name": "N", "zone": "French Keys", "x": 321, "y": 1443, "properties": {"Power": "France", "Religion": "1", "Unrest": "N"}},
        # Hapsburg Keys slots (3 slots; slot 0 empty, slot 1 & 2 occupied)
        {"id": "hslot0", "basicName": "", "name": "", "zone": "Hapsburg Keys", "x": 1372, "y": 499, "properties": {"KeyUnrest_Level": 0}},
        {"id": "hslot1", "basicName": "", "name": "", "zone": "Hapsburg Keys", "x": 1485, "y": 499, "properties": {"KeyUnrest_Level": 0}},
        {"id": "hslot2", "basicName": "", "name": "", "zone": "Hapsburg Keys", "x": 1599, "y": 499, "properties": {"KeyUnrest_Level": 0}},
        {"id": "hkey_card1", "basicName": "Hapsburg Key", "name": "N", "zone": "Hapsburg Keys", "x": 1485, "y": 499, "properties": {"Power": "Hapsburg", "Religion": "1", "Unrest": "N"}},
        {"id": "hkey_card2", "basicName": "Hapsburg Key", "name": "N", "zone": "Hapsburg Keys", "x": 1599, "y": 499, "properties": {"Power": "Hapsburg", "Religion": "1", "Unrest": "N"}},
    ]

    pool_pieces = [
        {"id": "p_fr_1a", "basicName": "France 1", "name": "1 French regular", "properties": {"Type": "1 French regular"}},
        {"id": "p_fr_1b", "basicName": "France 1", "name": "1 French regular", "properties": {"Type": "1 French regular"}},
        {"id": "p_fr_2a", "basicName": "France 2", "name": "2 French regulars", "properties": {"Type": "2 French regulars"}},
        {"id": "p_fr_4a", "basicName": "France 4", "name": "4 French regulars", "properties": {"Type": "4 French regulars"}},
        {"id": "p_fr_ship1", "basicName": "French squadron", "name": "None", "properties": {"ShipType": "French squadron"}},
        {"id": "p_ot_1a", "basicName": "Ottoman 1", "name": "1 Ottoman regular", "properties": {"Type": "1 Ottoman regular"}},
        {"id": "p_ot_2a", "basicName": "Ottoman 2", "name": "2 Ottoman regulars", "properties": {"Type": "2 Ottoman regulars"}},
        {"id": "p_ot_ship1", "basicName": "Ottoman squadron", "name": "None", "properties": {"ShipType": "Ottoman squadron"}},
    ]

    france_hand = [
        {
            "id": "card_patron",
            "name": "Patron of the Arts",
            "basicName": "Patron of the Arts",
            "image": "HIS-004.svg",
            "properties": {"CP": "5", "Home": "1", "Card": "0"},
            "cardText": "Francis I chateaux roll.",
            "commands": [
                {"name": "Flip"},
                {"name": "Play for CP"},
                {"name": "Play as Event"},
            ],
        },
        {
            "id": "card_fw",
            "name": "Foul Weather",
            "basicName": "Foul Weather",
            "image": "HIS-031.svg",
            "properties": {"CP": "2", "Home": "0", "Card": "1"},
            "cardText": "Play during another power's impulse.",
            "commands": [
                {"name": "Flip"},
                {"name": "Play for CP"},
                {"name": "Play as Response"},
                {"name": "Give to Ottoman"},
            ],
        },
    ]

    return map_pieces, power_cards_pieces, pool_pieces, france_hand


class MockBridgeServer:
    """Ephemeral local HTTP mock of the VASSAL bridge."""

    def __init__(self) -> None:
        self.map_pieces, self.pc_pieces, self.pool_pieces, self.france_hand = _make_mock_state()
        self.religion_pieces: list[dict] = []
        self.global_props: dict = {
            "OttomanVP": "10", "HapsburgVP": "11", "EnglandVP": "9",
            "FranceVP": "12", "PapacyVP": "14", "ProtestantVP": "4",
            "ProtestantSpaces": "6", "ProtEngSpaces": "0",
            "StPetersCP": "2", "StPetersVP": "1",
        }
        self.requests: list[tuple[str, str, dict]] = []
        self.log_entries = [
            {"seq": 1, "text": "* Turn 1 begins"},
            {"seq": 2, "text": "* Ottoman moves Suleiman to Edirne"},
            {"seq": 3, "text": "* France plays Patron of the Arts for 5 CP"},
        ]
        self.dialogs: list[dict] = []
        self.eligible_sides: list[str] = ["England"]
        self.hand_counts = {"Ottoman": 4, "Hapsburgs": 5, "England": 0, "France": 2, "Papacy": 3, "Protestant": 4}
        self.dice_queue: list[list[int]] = []
        self.meta_palettes: list[dict] | None = None
        self.locations_by_map: dict[str, list[dict]] = {
            "Power Cards": [
                *[{"name": str(i), "zone": "New Testament", "x": 100 + i * 40, "y": 200} for i in range(7)],
                *[{"name": str(i), "zone": "Bibles", "x": 100 + i * 40, "y": 500} for i in range(11)],
            ]
        }
        self._server = self._build_server()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _build_server(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _send(self, code: int, obj: dict):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
                parent.requests.append(("GET", parsed.path, qs))

                if parsed.path == "/api/health":
                    self._send(200, {
                        "ok": True,
                        "seatedSide": "Hapsburgs",
                        "turn": {"turn": "2"},
                        "logSeq": parent.log_entries[-1]["seq"],
                        "handCounts": parent.hand_counts,
                    })
                elif parsed.path == "/api/log":
                    since = int(qs.get("since", "0"))
                    entries = [e for e in parent.log_entries if e["seq"] > since]
                    self._send(200, {"ok": True, "latestSeq": parent.log_entries[-1]["seq"], "entries": entries})
                elif parsed.path == "/api/hand":
                    side = qs.get("side", "")
                    viewer = qs.get("viewer", "")
                    extra = getattr(parent, "extra_hands", {})
                    if side == "France" and viewer in ("France", "gm"):
                        self._send(200, {"ok": True, "side": "France", "count": len(parent.france_hand), "pieces": parent.france_hand})
                    elif side in extra and viewer in (side, "gm"):
                        self._send(200, {"ok": True, "side": side, "count": len(extra[side]), "pieces": extra[side]})
                    else:
                        self._send(403, {"ok": False, "error": "Unauthorized hand access"})
                elif parsed.path == "/api/map":
                    name = qs.get("name", "Map")
                    if name == "Map":
                        self._send(200, {"ok": True, "map": "Map", "pieces": parent.map_pieces})
                    elif name == "Power Cards":
                        self._send(200, {"ok": True, "map": "Power Cards", "pieces": parent.pc_pieces})
                    elif name == "Land/Naval Units":
                        self._send(200, {"ok": True, "map": "Land/Naval Units", "pieces": parent.pool_pieces})
                    elif name == "Religion":
                        self._send(200, {"ok": True, "map": "Religion", "pieces": parent.religion_pieces})
                    else:
                        self._send(200, {"ok": True, "map": name, "pieces": []})
                elif parsed.path == "/api/state":
                    viewer = qs.get("viewer", "gm")
                    hands = {}
                    for p, cnt in parent.hand_counts.items():
                        hm = {"count": cnt, "accessible": (p == "France" and viewer in ("France", "gm"))}
                        if hm["accessible"]:
                            hm["pieces"] = parent.france_hand
                        hands[p] = hm
                    self._send(200, {
                        "ok": True,
                        "turn": {"turn": "2"},
                        "seatedSide": "Hapsburgs",
                        "logSeq": parent.log_entries[-1]["seq"],
                        "globalProperties": parent.global_props,
                        "hands": hands,
                        "decks": [
                            {"name": "Cards", "map": "Map", "count": 40, "faceDown": True, "contentsVisible": False},
                            {"name": "Discard Pile", "map": "Map", "count": len(getattr(parent, "discard_pieces", [])) or 5, "faceDown": False, "contentsVisible": True, "pieces": getattr(parent, "discard_pieces", [])},
                            {"name": "Removed From Game", "map": "Map", "count": len(getattr(parent, "removed_pieces", [])), "faceDown": False, "contentsVisible": True, "pieces": getattr(parent, "removed_pieces", [])},
                        ],
                        "maps": {
                            "Map": {"pieces": parent.map_pieces},
                            "Power Cards": {"pieces": parent.pc_pieces},
                            "Land/Naval Units": {"pieces": parent.pool_pieces},
                            "Religion": {"pieces": parent.religion_pieces},
                        },
                    })
                elif parsed.path == "/api/dialogs":
                    self._send(200, {"ok": True, "count": len(parent.dialogs), "dialogs": parent.dialogs})
                elif parsed.path == "/api/screenshot":
                    self._send(200, {"ok": True, "path": qs.get("saveTo", ""), "width": 1600, "height": 1000})
                elif parsed.path == "/api/meta":
                    if parent.meta_palettes is not None:
                        self._send(200, {"ok": True, "maps": [{"name": "Map"}], "buttons": ["End Turn"], "palettes": parent.meta_palettes})
                    else:
                        self._send(200, {"ok": True, "maps": [{"name": "Map"}], "buttons": ["End Turn"], "pieceSlots": [{"name": "Fortress"}]})
                elif parsed.path == "/api/locations":
                    mname = qs.get("map", "Map")
                    self._send(200, {"ok": True, "map": mname, "regions": parent.locations_by_map.get(mname, [])})
                elif parsed.path == "/api/piece":
                    pid = qs.get("id", "")
                    found = None
                    for lst in (parent.map_pieces, parent.pc_pieces, parent.pool_pieces, parent.religion_pieces):
                        found = next((x for x in lst if x.get("id") == pid), None)
                        if found is not None:
                            break
                    if found is None:
                        self._send(404, {"ok": False, "error": f"Piece '{pid}' not found"})
                    else:
                        self._send(200, {"ok": True, "piece": found})
                else:
                    self._send(404, {"ok": False, "error": f"Unknown GET {parsed.path}"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8") if length else "{}"
                body = json.loads(raw)
                parsed = urllib.parse.urlparse(self.path)
                parent.requests.append(("POST", parsed.path, body))

                if parsed.path == "/api/reactions/eligible":
                    excl = body.get("excludeCardsBySide") or {}
                    sides = [s for s in parent.eligible_sides if "*" not in (excl.get(s) or []) and "foul weather" not in (excl.get(s) or [])]
                    self._send(200, {"ok": True, "trigger": body.get("trigger"), "eligibleSides": sides})
                elif parsed.path == "/api/decks/purge-diplomacy":
                    self._send(200, {"ok": True, "deck": body.get("deck", "Cards"), "purgedCount": 1, "remainingCount": 39})
                elif parsed.path == "/api/decks/draw":
                    self._send(200, {"ok": True, "drawnCount": body.get("count", 0), "remainingInDeck": 20})
                elif parsed.path == "/api/decks/send":
                    self._send(200, {"ok": True, "toDeck": body.get("toDeck", "Cards"), "movedCount": 8})
                elif parsed.path == "/api/decks/shuffle":
                    self._send(200, {"ok": True, "logSeq": 99})
                elif parsed.path == "/api/dialogs/respond":
                    self._send(200, {"ok": True, "title": "Confirm", "clickedButton": body.get("button"), "dismissed": bool(body.get("dismiss"))})
                elif parsed.path == "/api/turn":
                    self._send(200, {"ok": True, "turn": {"turn": "3"}, "logSeq": 100})
                elif parsed.path == "/api/undo":
                    self._send(200, {"ok": True, "undone": body.get("count", 1), "logSeq": 101})
                elif parsed.path == "/api/dice/roll":
                    if parent.dice_queue:
                        vals = parent.dice_queue.pop(0)
                        actor = body.get("actor") or "France"
                        vals_s = ", ".join(str(v) for v in vals)
                        self._send(200, {"ok": True, "newLogLines": [f"** {actor} rolls {len(vals)} d6: {vals_s}"], "logSeq": 102})
                    else:
                        self._send(200, {"ok": True, "newLogLines": ["** France rolls 2 d6: 6, 4"], "logSeq": 102})
                elif parsed.path == "/api/map/sort-stacks":
                    spaces = list(body.get("spaces") or [])
                    snap = bool(body.get("snap", True))
                    consolidate = bool(body.get("consolidate", True))
                    self._send(200, {
                        "ok": True,
                        "map": body.get("map", "Map"),
                        "sortedStacks": len(spaces) or 2,
                        "movedPieces": 5 if snap else 3,
                        "consolidatedStacks": 1 if snap else 0,
                        "consolidatedChitGroups": 1 if consolidate else 0,
                        "chitsReduced": 2 if consolidate else 0,
                        "spaces": spaces or ["Milan", "Paris"],
                        "dryRun": bool(body.get("dryRun", False)),
                    })
                elif parsed.path in ("/api/pieces/move", "/api/pieces/command", "/api/pieces/delete"):
                    viewer = body.get("viewer") or ""
                    ids = list(body.get("pieceIds") or ([body["pieceId"]] if body.get("pieceId") else []))
                    france_ids = {p["id"] for p in parent.france_hand}
                    if viewer and viewer.lower() not in ("gm", "omni") and viewer != "France":
                        if any(pid in france_ids for pid in ids):
                            self._send(403, {"ok": False, "error": f"Fog-of-war violation: viewer '{viewer}' cannot mutate hidden piece"})
                            return
                    self._send(200, {"ok": True, "logSeq": 103, "newLogLines": [f"* OK {parsed.path}"]})
                elif parsed.path == "/api/hands/transfer-random":
                    to_deck = body.get("toDeck")
                    self._send(200, {
                        "ok": True,
                        "fromSide": body.get("fromSide"),
                        "toSide": body.get("toSide"),
                        "toDeck": to_deck,
                        "transferredCount": body.get("count", 1),
                        "fromRemainingCount": 3,
                        "redacted": not bool(to_deck),
                    })
                else:
                    self._send(200, {"ok": True, "logSeq": 103, "newLogLines": [f"* OK {parsed.path}"]})

        return http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def _run_his(argv, env_extra=None):
    buf_out = io.StringIO()
    buf_err = io.StringIO()
    env_patch = dict(env_extra or {})
    # Clear TMUX_PANE so host tmux never interferes with tests
    env_patch.setdefault("TMUX_PANE", "")
    with mock.patch.dict(os.environ, env_patch, clear=False):
        if "HIS_ROLE" not in (env_extra or {}):
            os.environ.pop("HIS_ROLE", None)
        with redirect_stdout(buf_out), redirect_stderr(buf_err):
            rc = his.main(argv)
    return rc, buf_out.getvalue(), buf_err.getvalue()


class TestBoardDomain(unittest.TestCase):
    def setUp(self):
        self.map_json = board.load_map_json()
        self.tables_json = board.load_tables_json()
        self.map_pieces, self.pc_pieces, self.pool_pieces, _ = _make_mock_state()
        self.live_map = {"pieces": self.map_pieces}
        self.pc_map = {"pieces": self.pc_pieces}

    def test_minor_power_status7_decoding(self):
        decoded, _ = board.decode_spaces(self.live_map, self.map_json)
        self.assertEqual(decoded["Glasgow"]["controller"], "Scotland")
        self.assertEqual(decoded["Milan"]["controller"], "France")
        self.assertEqual(decoded["Milan"]["religion"], "Protestant")
        self.assertTrue(decoded["Milan"]["unrest"])

    def test_unit_adjustment_making_change_and_flips(self):
        decoded, _ = board.decode_spaces(self.live_map, self.map_json)
        # Remove 1 French regular from 4 French regulars -> drop 4, add 2 + 1 from pool
        plan = board.plan_unit_adjustment(
            decoded["Milan"], None, self.pool_pieces, "France", "regular", -1,
            dest_payload={"map": "Map", "region": "Milan"}, actor="France",
        )
        self.assertEqual(plan["currentTotal"], 4)
        self.assertEqual(plan["targetTotal"], 3)
        self.assertEqual(len(plan["removed"]), 1)
        self.assertEqual(len(plan["added"]), 2)
        ops = [a["op"] for a in plan["actions"]]
        self.assertEqual(ops.count("move"), 3)

        # Remove 1 French merc from 2 French mercs -> flip 2 back to Regulars, return to pool, flip 1 to Mercenary, place
        plan_m = board.plan_unit_adjustment(
            decoded["Milan"], None, self.pool_pieces, "France", "merc", -1,
            dest_payload={"map": "Map", "region": "Milan"}, actor="France",
            commands_by_id={"fr_2merc": ["Regulars", "Eliminate"]},
        )
        self.assertEqual(plan_m["targetTotal"], 1)
        cmds = [a["command"] for a in plan_m["actions"] if a["op"] == "command"]
        self.assertIn("Regulars", cmds)
        self.assertIn("Mercenary", cmds)

        # Ottoman cavalry recruit flips Ottoman regular -> Cavalry
        plan_ot = board.plan_unit_adjustment(
            decoded["Vienna"], None, self.pool_pieces, "Ottoman", "cavalry", 2,
            dest_payload={"map": "Map", "region": "Vienna"}, actor="Ottoman",
        )
        self.assertEqual(plan_ot["targetTotal"], 2)
        self.assertTrue(any(a.get("command") == "Cavalry" for a in plan_ot["actions"]))

        # Ottoman mercenary is illegal
        with self.assertRaises(ValueError):
            board.plan_unit_adjustment(
                decoded["Vienna"], None, self.pool_pieces, "Ottoman", "merc", 1,
                dest_payload={"map": "Map", "region": "Vienna"}, actor="Ottoman",
            )

    def test_key_capture_preserves_religion_and_unrest(self):
        plan = board.plan_key_capture(self.live_map, self.pc_map, self.map_json, "Milan", "Hapsburgs", actor="Hapsburgs")
        self.assertEqual(plan["oldController"], "France")
        self.assertEqual(plan["newController"], "Hapsburgs")
        actions = plan["actions"]
        # Old French key converted to Catholic & cleared of unrest, returned to rightmost empty slot (slot #1 -> x=216)
        self.assertEqual(actions[0], {"op": "command", "pieceId": "milan_key", "command": "Convert to Catholic", "actor": "Hapsburgs"})
        self.assertEqual(actions[1], {"op": "command", "pieceId": "milan_key", "command": "Remove Unrest", "actor": "Hapsburgs"})
        self.assertEqual(actions[2]["map"], "Power Cards")
        self.assertEqual(actions[2]["x"], 216)
        # Leftmost Hapsburg key (hkey_card1) moved to Milan, then restored to Protestant & Unrest,
        # and Hapsburgs' newly vacated Power Card slot (hslot1) is covered with KeyUnrest (Rule 12.4)
        self.assertEqual(actions[3]["pieceId"], "hkey_card1")
        self.assertEqual(actions[3]["region"], "Milan")
        self.assertEqual(actions[4]["command"], "Convert to Protestant")
        self.assertEqual(actions[5]["command"], "Unrest")
        self.assertEqual(actions[6], {"op": "command", "pieceId": "hslot1", "command": "ToggleUnrest", "actor": "Hapsburgs"})

    def test_turn_draw_counts_and_battle_facts(self):
        calc = board.compute_turn_draw_counts(self.live_map, self.pc_map, self.map_json, self.tables_json)
        by_p = {r["power"]: r for r in calc["draws"]}
        # Milan is in UNREST so France gets 0 clean keys (base 1) + Francis I (+1) = 2
        self.assertIn("Milan", by_p["France"]["unrestSkipped"])
        self.assertEqual(by_p["France"]["rulerBonus"], 1)
        self.assertEqual(by_p["Papacy"]["rulerBonus"], 1)  # Paul III
        self.assertEqual(by_p["Protestant"]["totalDraw"], 4)

        bf = board.compute_battle_react_facts(self.live_map, self.map_json, "Hapsburgs", dest="Milan", origin="Vienna")
        self.assertTrue(bf["hasMercs"])
        self.assertTrue(bf["hasHapsburgRegulars3"])


class TestUnifiedCliE2E(unittest.TestCase):
    def setUp(self):
        self.bridge = MockBridgeServer()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "savesDir": "saves",
            "memoryDir": ".his-memories/test",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
            "harnesses": {
                "Ottoman": "claude",
                "England": "agy",
                "France": "agy",
                "Papacy": "claude",
                "Protestant": "agy",
            },
        }
        bridge_common.atomic_write_json(self.cfg_path, self.session)
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "diplomacyDone": [],
            "diplomacyWarned60": False,
            "consecutivePasses": 0,
            "phase": "action",
            "impulsePassers": [],
            "watchRules": {},
            "barriers": {},
        })

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_sitrep_hand_play_and_per_viewer_cursors(self):
        rc, out, err = _run_his(["--config", self.cfg_path, "sitrep"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 0, err)
        self.assertIn("France Hand (2 card(s))", out)
        self.assertIn("Patron of the Arts", out)
        self.assertIn("France Forces", out)
        self.assertIn("Milan", out)
        # France cursor advanced, GM cursor still independent
        fr_cursor = bridge_common.cursor_path_for("France", self.cfg_path)
        gm_cursor = bridge_common.cursor_path_for("gm", self.cfg_path)
        self.assertTrue(os.path.isfile(fr_cursor))
        self.assertFalse(os.path.isfile(gm_cursor))

        # Play by substring and by card number
        rc, out, err = _run_his(["--config", self.cfg_path, "play", "Patron", "--as", "cp"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 0, err)
        self.assertIn("Play for CP", out)
        rc, out, err = _run_his(["--config", self.cfg_path, "play", "31", "--as", "response"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 0, err)
        self.assertIn("Play as Response", out)

    def test_role_guardrails(self):
        # Power AI blocked from GM-only session/turn-lifecycle commands and cross-power viewer/sender
        rc, _, err = _run_his(["--config", self.cfg_path, "deal", "Ottoman:5"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 3)
        self.assertIn("GM-only", err)

        rc, _, err = _run_his(["--config", self.cfg_path, "turn", "next"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 3)
        self.assertIn("GM-only", err)

        rc, _, err = _run_his(["--config", self.cfg_path, "hand", "--viewer", "Ottoman"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 3)
        self.assertIn("Fog-of-war", err)

        rc, _, err = _run_his(["--config", self.cfg_path, "send", "--from", "Ottoman", "--to", "GM", "hi"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 3)

        rc, _, err = _run_his(["--config", self.cfg_path, "chat", "--actor", "Ottoman", "hello"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 3)

        # Dialogs respond, roll, and undo are unlocked for Player AIs
        rc, out_d, err = _run_his(["--config", self.cfg_path, "dialogs", "respond", "--button", "OK"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 0, err)
        self.assertIn("button=OK", out_d)

        rc, out, err = _run_his(["--config", self.cfg_path, "roll", "France:2", "GM:1"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 0, err)
        self.assertIn("5-6 hits=", out)

    def test_adjust_capture_key_command_and_gm_tools(self):
        rc, out, err = _run_his(["--config", self.cfg_path, "adjust", "Milan", "--type", "regular", "--delta", "-1"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 0, err)
        self.assertIn("4 -> 3", out)

        rc, out, err = _run_his(["--config", self.cfg_path, "flip", "Milan", "--controller", "Hapsburgs"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc, 0, err)
        self.assertIn("captured Key -> Hapsburgs", out)

        rc, out, err = _run_his(["--config", self.cfg_path, "command", "milan_key", "Unrest"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc, 0, err)
        self.assertIn("Executed 'Unrest'", out)

        rc, out, err = _run_his(["--config", self.cfg_path, "deal-turn"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc, 0, err)
        self.assertIn("Purged 1 stray (D)", out)
        self.assertIn("Dealt:", out)

        rc, out, err = _run_his(["--config", self.cfg_path, "turn", "next"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc, 0, err)
        self.assertIn("Turn 3", out)

        rc, out, err = _run_his(["--config", self.cfg_path, "undo", "2"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc, 0, err)
        self.assertIn("Undid 2", out)

        rc, out, err = _run_his(["--config", self.cfg_path, "dialogs", "respond", "--button", "OK"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc, 0, err)
        self.assertIn("button=OK", out)

    def test_react_impulse_pass_and_next_phases(self):
        # England is eligible for Foul Weather and replies [PASS IMPULSE]
        delivered = []

        def fake_deliver(items, **kwargs):
            delivered.extend(items)
            return []

        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=fake_deliver):
            rc, out, err = _run_his(
                ["--config", self.cfg_path, "react", "--trigger", "move", "--dest", "Paris", "--announce", "Step 1"],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("[WAITING]", out)
            self.assertIn("[PASS IMPULSE]", delivered[-1][2])

            # England replies [PASS IMPULSE] -> masked summary delivered to France & England added to impulsePassers
            rc, out, err = _run_his(
                ["--config", self.cfg_path, "send", "--to", "France", "[PASS IMPULSE]"],
                {"HIS_ROLE": "England"},
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("Responses: all passed", delivered[-1][2])

            # Step 2 move in same impulse -> England auto-skipped -> ALL CLEAR!
            rc, out, err = _run_his(
                ["--config", self.cfg_path, "react", "--trigger", "move", "--dest", "Lyon", "--announce", "Step 2"],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("[ALL CLEAR]", out)

            # Baton handoff clears impulsePassers & auto-skips 0-card England!
            rc, out, err = _run_his(["--config", self.cfg_path, "next", "Finished impulse."], {"HIS_ROLE": "France"})
            self.assertEqual(rc, 0, err)
            self.assertIn("@Papacy", out)
            rt = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertEqual(rt["impulsePassers"], [])

            # Passing mismatched --phase spring during 'action' phase emits advisory WARN (does not hard-block)
            rc_bad_ph, _, err_bad_ph = _run_his(["--config", self.cfg_path, "next", "--phase", "spring", "--dry-run", "Deployed"], {"HIS_ROLE": "Papacy"})
            self.assertEqual(rc_bad_ph, 0)
            self.assertIn("WARN: Phase check", err_bad_ph)

            # Spring phase baton from Papacy ends round (skips Protestant!)
            bridge_common.update_impulse_runtime(
                self.cfg_path, self.session, lambda rt: bridge_common.set_active_power(rt, "Papacy", phase="spring")
            )
            rc, out, err = _run_his(["--config", self.cfg_path, "next", "--phase", "spring", "Deployed"], {"HIS_ROLE": "Papacy"})
            self.assertEqual(rc, 0, err)
            self.assertIn("SPRING complete", out)

    def test_diplomacy_early_done_and_reset_with_strategy(self):
        delivered = []
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc, _, err = _run_his(["--config", self.cfg_path, "diplomacy", "open", "--minutes", "5"], {"HIS_ROLE": "GM"})
            self.assertEqual(rc, 0, err)
            for p in ("Ottoman", "England", "France", "Papacy", "Protestant"):
                rc, _, err = _run_his(["--config", self.cfg_path, "diplomacy", "done"], {"HIS_ROLE": p})
                self.assertEqual(rc, 0, err)
            self.assertTrue(any("[DIPLOMACY READY]" in msg for _, _, msg in delivered))

        # Verify reset --turn 4 --with-strategy produces lean brief with zero curl/msg.py references
        with mock.patch("his_cli.commands.orchestration.get_pane_command", return_value="claude"):
            rc, out, err = _run_his(
                ["--config", self.cfg_path, "reset", "--turn", "4", "--with-strategy", "--dry-run"],
                {"HIS_ROLE": "GM"},
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("turn-3.md", out)
            self.assertIn("./his sitrep", out)
            self.assertIn("[STRATEGY UPDATED]", out)
            self.assertNotIn("msg.py", out)
            self.assertNotIn("vassal-bridge/README.md", out)

        # Verify bootstrap --dry-run sets HIS_ROLE per pane
        rc, out, err = _run_his(
            [
                "--config", self.cfg_path, "bootstrap",
                "--window", "test:2",
                "--harness", "Ottoman=claude,England=agy,France=agy,Papacy=claude,Protestant=agy",
                "--dry-run",
            ],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("HIS_ROLE=Ottoman", out)
        self.assertIn("HIS_ROLE=Protestant", out)


class TestChatWatcherSupervisor(unittest.TestCase):
    def setUp(self):
        self.bridge = MockBridgeServer()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "France": "test:2.2",
            },
        }
        bridge_common.atomic_write_json(self.cfg_path, self.session)
        self.cfg = chat_watcher.WatcherConfig(
            url=self.bridge.url,
            panes=dict(self.session["panes"]),
            human_power="Hapsburgs",
            react_nudge_sec=60.0,
            escalate_after_sec=60.0,
            dialog_poll_sec=0.0,
        )

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_human_quick_commands_route_to_gm_only(self):
        targets, formatted = chat_watcher.route_chat(
            42, "Hapsburgs", "/done moved Charles V", self.cfg,
            recent_engine_lines=["* Hapsburgs plays Mercenaries for 3 CP", "* Charles V moves Vienna -> Graz"],
        )
        self.assertEqual(targets, [("GM", "test:1.1")])
        self.assertIn("[HUMAN /done #42]", formatted)
        self.assertIn("Charles V moves Vienna -> Graz", formatted)

    def test_diplomacy_auto_warning_and_auto_close(self):
        sent = []
        sup = chat_watcher.SessionSupervisor(self.cfg, self.cfg_path, lambda t, p: sent.append((t, p)))

        # 45s left -> sends 1-minute warning to non-done AI panes
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": True,
            "diplomacyDeadline": time.time() + 45.0,
            "diplomacyDone": ["Ottoman"],
            "diplomacyWarned60": False,
            "barriers": {},
        })
        sup.check_diplomacy_timer()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], [("France", "test:2.2")])
        self.assertIn("[DIPLOMACY TIMER]", sent[0][1])

        # Timer expired -> auto-closes diplomacyOpen and wakes GM
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": True,
            "diplomacyDeadline": time.time() - 5.0,
            "diplomacyDone": [],
            "diplomacyWarned60": True,
            "barriers": {},
        })
        sup.check_diplomacy_timer()
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertFalse(rt["diplomacyOpen"])
        self.assertEqual(sent[-1][0], [("GM", "test:1.1")])
        self.assertIn("[DIPLOMACY CLOSED]", sent[-1][1])

    def test_barrier_watchdog_nudge_and_escalation(self):
        sent = []
        sup = chat_watcher.SessionSupervisor(self.cfg, self.cfg_path, lambda t, p: sent.append((t, p)))
        old_ts = time.time() - 130.0  # past both 60s nudge and 120s escalation
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "barriers": {
                "Ottoman": {
                    "kind": "react",
                    "owner": "Ottoman",
                    "label": "Ottoman move -> Buda",
                    "pending": ["France"],
                    "order": ["France"],
                    "replies": {},
                    "createdAt": old_ts,
                    "expiresAt": time.time() + 300.0,
                }
            },
        })
        with mock.patch("chat_watcher.extract_pane_prompt_draft", return_value=None), \
             mock.patch("chat_watcher.is_pane_idle", return_value=True):
            sup.check_barrier_watchdog()

        # Both 1x nudge to France and escalation to GM fired, and second tick doesn't duplicate
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0][0], [("France", "test:2.2")])
        self.assertIn("[WATCHDOG] Still waiting", sent[0][1])
        self.assertEqual(sent[1][0], [("GM", "test:1.1")])
        self.assertIn("has not replied", sent[1][1])

        with mock.patch("chat_watcher.extract_pane_prompt_draft", return_value=None), \
             mock.patch("chat_watcher.is_pane_idle", return_value=True):
            sup.check_barrier_watchdog()
        self.assertEqual(len(sent), 2)

    def test_modal_dialog_alert_deduplication(self):
        sent = []
        sup = chat_watcher.SessionSupervisor(self.cfg, self.cfg_path, lambda t, p: sent.append((t, p)))
        self.bridge.dialogs = [{"title": "Select Target", "modal": True, "buttons": ["OK", "Cancel"], "texts": ["Pick one"]}]
        sup.check_dialogs()
        sup.check_dialogs()
        self.assertEqual(len(sent), 1)
        self.assertIn("[DIALOG ALERT]", sent[0][1])
        # Dialog disappears then reappears -> alerts again
        self.bridge.dialogs = []
        sup.check_dialogs()
        self.bridge.dialogs = [{"title": "Select Target", "modal": True, "buttons": ["OK", "Cancel"], "texts": ["Pick one"]}]
        sup.check_dialogs()
        self.assertEqual(len(sent), 2)

    def test_dropped_enter_recovery_in_watchdog(self):
        sent = []
        sup = chat_watcher.SessionSupervisor(self.cfg, self.cfg_path, lambda t, p: sent.append((t, p)))
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "barriers": {
                "Ottoman": {
                    "kind": "react",
                    "owner": "Ottoman",
                    "label": "Ottoman move -> Buda",
                    "pending": ["France"],
                    "order": ["France"],
                    "replies": {},
                    "createdAt": time.time() - 25.0,
                    "expiresAt": time.time() + 300.0,
                }
            },
        })
        with mock.patch("chat_watcher.extract_pane_prompt_draft", return_value="[REACT from Ottoman | ...]"), \
             mock.patch("chat_watcher.run_tmux") as mock_run:
            sup.check_barrier_watchdog()
            mock_run.assert_called_once_with("send-keys", "-t", "test:2.2", "Enter")

    def test_root_his_executable_smoke(self):
        root_his = os.path.join(os.path.dirname(_SCRIPT_DIR), "his")
        env = dict(os.environ, HIS_ROLE="France", TMUX_PANE="")
        proc = subprocess.run(
            [root_his, "--config", self.cfg_path, "hand"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Patron of the Arts", proc.stdout)


class TestV2GameplayAndSupervisor(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.bridge = MockBridgeServer()
        # Add Religion debaters, Chateaux VP track piece, and Venetian spaces to mock bridge
        self.bridge.religion_pieces.extend([
            {
                "id": "deb_eck",
                "name": "Uncommitted",
                "basicName": "Eck",
                "location": "Catholic Uncommitted",
                "zone": "Debaters",
                "properties": {"DebateVal": "3", "Religion": "Catholic", "Commitment": "Uncommitted"},
            },
            {
                "id": "deb_carl",
                "name": "Uncommitted",
                "basicName": "Carlstadt",
                "location": "Lutheran Uncommitted",
                "zone": "Debaters",
                "properties": {"DebateVal": "1", "Religion": "Lutheran", "Commitment": "Uncommitted"},
            },
        ])
        self.bridge.pc_pieces.append({
            "id": "tr_chat",
            "name": "Chateaux VP",
            "basicName": "Chateaux VP",
            "location": "1C",
            "zone": "French Chateaux",
            "properties": {"ChateauxVP": "1"},
        })
        self.bridge.map_pieces.extend([
            {"id": "hex_zara", "name": "N", "basicName": "", "location": "Zara", "properties": {"Status": "7", "Control_Level": 0}},
            {"id": "hex_corfu", "name": "N", "basicName": "", "location": "Corfu", "properties": {"Status": "7", "Control_Level": 0}},
            {"id": "hex_candia", "name": "N", "basicName": "", "location": "Candia", "properties": {"Status": "7", "Control_Level": 0}},
            {"id": "u_fr_4", "name": "4 French regulars", "basicName": "France 4", "location": "Paris", "properties": {}},
            {"id": "ldr_fr", "name": "Francis I", "basicName": "Francis I", "location": "Paris", "properties": {}},
            {"id": "nw_exp", "name": "Hapsburg Exploration", "basicName": "Hapsburg Exploration", "location": "Crossing Atlantic", "zone": "Crossing Atlantic", "properties": {}},
            {"id": "hex_leip", "name": "N", "basicName": "", "location": "Leipzig", "properties": {"Status": "2", "Control_Level": 0}},
            {"id": "hex_witt", "name": "N", "basicName": "", "location": "Wittenberg", "properties": {"Status": "16", "Control_Level": 0}},
            {"id": "ref_luth", "name": "Luther", "basicName": "Luther", "location": "Wittenberg", "properties": {}},
        ])
        self.bridge.pool_pieces.extend([
            {"id": "pool_fr_2a", "name": "2 French regulars", "basicName": "France 2", "location": "offboard", "properties": {}},
            {"id": "pool_fr_2b", "name": "2 French regulars", "basicName": "France 2", "location": "offboard", "properties": {}},
        ])
        self.bridge.global_props["ChateauxVP"] = 1
        self.bridge.global_props["FranceVP"] = 99  # intentional drift for vp-audit test
        self.bridge.hand_counts["England"] = 3  # England non-empty for fast human /done test

        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
            "paneIds": {"GM": "%1", "Ottoman": "%2", "England": "%3", "France": "%4", "Papacy": "%5", "Protestant": "%6"},
            "savesDir": os.path.join(self.tmpdir.name, "saves"),
            "memoryDir": os.path.join(self.tmpdir.name, "memories"),
        }
        bridge_common.atomic_write_json(self.cfg_path, self.session)
        self.cfg = chat_watcher.WatcherConfig(
            url=self.bridge.url,
            panes=dict(self.session["panes"]),
            human_power="Hapsburgs",
        )

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_ai_pane_typing_guard_during_diplomacy(self):
        bridge_common.save_runtime_atomic(self.cfg_path, {"diplomacyOpen": True, "barriers": {}})
        with mock.patch("his_cli.infra.tmux.extract_pane_prompt_draft", return_value="partial human text"), \
             mock.patch("his_cli.infra.tmux._send_locked_deliveries") as mock_send:
            errs = bridge_common.deliver_tmux(
                [("England", "test:2.2", "[SECRET DIPLO: France -> England] Deal?")],
                session_path=self.cfg_path,
                log_fn=None,
            )
            self.assertEqual(errs, [])
            mock_send.assert_not_called()
            self.assertTrue(bridge_common.any_pane_queue_has_items(self.cfg_path, ["GM", "England"]))

        # Once prompt clears, flush_all_pane_queues delivers the deferred message
        with mock.patch("his_cli.infra.tmux.extract_pane_prompt_draft", return_value=None), \
             mock.patch("his_cli.infra.tmux._send_locked_deliveries", return_value=[]) as mock_send:
            flushed, errs = bridge_common.flush_all_pane_queues(self.session["panes"], self.cfg_path, log_fn=None)
            self.assertEqual(errs, [])
            self.assertEqual(flushed, 1)
            mock_send.assert_called_once()
            self.assertFalse(bridge_common.any_pane_queue_has_items(self.cfg_path, ["GM", "England"]))

    def test_leading_mention_baton_routing(self):
        # Leading @France with incidental @Papacy in body -> ONLY France wakes!
        targets, _ = chat_watcher.route_chat(
            65, "England", "@France Spring Deployment done (pass to @Papacy next, who reports [DONE] to GM)!", self.cfg
        )
        self.assertEqual(targets, [("France", "test:2.3")])

        # Multiple leading mentions -> both wake
        targets2, _ = chat_watcher.route_chat(
            66, "Ottoman", "@France @Papacy let us coordinate!", self.cfg
        )
        self.assertEqual({r for r, _ in targets2}, {"France", "Papacy"})

    def test_diplo_mark_and_activate_minor(self):
        # DOW during Action Phase emits advisory Phase check WARN (still executes for Event DOWs)
        rc_blk, _, err_blk = _run_his(
            ["--config", self.cfg_path, "diplo-mark", "England", "Scotland", "--war"],
            env_extra={"HIS_ROLE": "England"},
        )
        self.assertEqual(rc_blk, 0)
        self.assertIn("WARN: Phase check", err_blk)

        # During DOW phase, England can declare war on Scotland cleanly
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.set_active_power(rt, "England", phase="dow")
        )
        rc, out, err = _run_his(
            ["--config", self.cfg_path, "diplo-mark", "England", "Scotland", "--war"],
            env_extra={"HIS_ROLE": "England"},
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("England and Scotland", out)
        self.assertIn("Phony War", out)
        batch_reqs = [b for m, p, b in self.bridge.requests if p == "/api/batch"]
        self.assertTrue(any(a.get("slot") == "At War" and a.get("region") == "England and Scotland" for b in batch_reqs for a in b.get("actions", [])))

        rc2, out2, err2 = _run_his(
            ["--config", self.cfg_path, "activate-minor", "Venice", "--by", "Hapsburgs"],
            env_extra={"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc2, 0, err2)
        self.assertIn("Activated Venice for Hapsburgs", out2)
        self.assertIn("Zara", out2)

    def test_self_only_draw_guardrails(self):
        # France draws 1 card into own hand directly (no stateful drawAllowed gate)
        rc, out, err = _run_his(["--config", self.cfg_path, "draw", "1"], env_extra={"HIS_ROLE": "France"})
        self.assertEqual(rc, 0, err)
        self.assertIn("Drew 1 card(s)", out)

        # France draws 3 cards -> executes with advisory Large draw WARN
        rc2, out2, err2 = _run_his(["--config", self.cfg_path, "draw", "3"], env_extra={"HIS_ROLE": "France"})
        self.assertEqual(rc2, 0, err2)
        self.assertIn("Drew 3 card(s)", out2)
        self.assertIn("WARN: Large draw", err2)

        # France draws into Ottoman hand -> executes with advisory Cross-power draw WARN (and preserves fog-of-war)
        rc3, out3, err3 = _run_his(["--config", self.cfg_path, "draw", "1", "--to", "Ottoman"], env_extra={"HIS_ROLE": "France"})
        self.assertEqual(rc3, 0, err3)
        self.assertIn("WARN: Cross-power draw", err3)
        self.assertNotIn("Ottoman hand now has", out3)

    def test_two_stage_and_ai_debate(self):
        self.bridge.eligible_sides = ["Protestant"]
        # Explicit --attacker/--defender is permitted directly (e.g., Leipzig Debate / Here I Stand)
        rc_exp, out_exp, err_exp = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "German", "--attacker", "Eck", "--defender", "Carlstadt", "--dry-run"],
            env_extra={"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_exp, 0, err_exp)
        self.assertIn("Eck", out_exp)
        self.assertIn("Carlstadt", out_exp)

        # Papacy runs stateful random AI-vs-AI debate --draw when Human is Hapsburgs
        rc, out, err = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "German", "--draw"],
            env_extra={"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("[DRAW]", out)
        self.assertIn("Here I Stand", out)
        rt_drawn = bridge_common.load_runtime(self.cfg_path, self.session)
        pd = (rt_drawn.get("impulse") or {}).get("pendingDebate")
        self.assertIsNotNone(pd)

        # Stage 2: --resolve automatically resolves & applies the persisted pendingDebate pair!
        rc2, out2, err2 = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "German", "--resolve"],
            env_extra={"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc2, 0, err2)
        self.assertIn(pd["attacker"], out2)
        self.assertIn(pd["defender"], out2)

        # If Human plays Papacy, non-GM caller is blocked with PAUSE
        sess_pap = dict(self.session, humanPower="Papacy")
        bridge_common.atomic_write_json(self.cfg_path, sess_pap)
        rc3, _, err3 = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "German", "--draw"],
            env_extra={"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc3, 2)
        self.assertIn("PAUSE", err3)

    def test_spaces_reach_spring_march_sail(self):
        rc, out, err = _run_his(["--config", self.cfg_path, "spaces", "--home", "Venice"], env_extra={"HIS_ROLE": "GM"})
        self.assertEqual(rc, 0, err)
        self.assertIn("Venice", out)
        self.assertIn("Candia", out)

        rc2, out2, err2 = _run_his(["--config", self.cfg_path, "reach", "Paris", "--steps", "1"], env_extra={"HIS_ROLE": "France"})
        self.assertEqual(rc2, 0, err2)
        self.assertIn("Dijon", out2)

        rc3, out3, err3 = _run_his(["--config", self.cfg_path, "spring-targets"], env_extra={"HIS_ROLE": "France"})
        self.assertEqual(rc3, 0, err3)
        self.assertIn("Capital Paris", out3)

        # March 2 of 4 French regulars from Paris -> Dijon (triggers automatic 4 -> 2+2 pool split!)
        rc4, out4, err4 = _run_his(
            ["--config", self.cfg_path, "march", "Paris", "Dijon", "--units", "2reg", "--leaders", "Francis I"],
            env_extra={"HIS_ROLE": "France"},
        )
        self.assertEqual(rc4, 0, err4)
        self.assertIn("Split:", out4)
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt["impulse"]["cpSpent"], 1)

        # Sail catches non-adjacent sea zones Ionian Sea <-> Tyrrhenian Sea
        rc5, _, err5 = _run_his(
            ["--config", self.cfg_path, "sail", "Ionian Sea", "Tyrrhenian Sea", "--all"],
            env_extra={"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc5, 2)
        self.assertIn("NOT directly adjacent", err5)

    def test_refo_roll_apply_and_per_impulse_guardrails(self):
        # First attempt on Leipzig (adjacent to Protestant Wittenberg) succeeds & records Leipzig in impulse ledger
        rc, out, err = _run_his(
            ["--config", self.cfg_path, "refo", "Leipzig", "--roll", "--debater-bonus", "Carlstadt"],
            env_extra={"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("Reformation at Leipzig", out)

        # Second attempt on same space in same impulse emits advisory WARN (does not hard-block)
        rc2, _, err2 = _run_his(
            ["--config", self.cfg_path, "refo", "Leipzig", "--roll"],
            env_extra={"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc2, 0, err2)
        self.assertIn("already targeted", err2)

    def test_battle_assault_same_impulse_block_and_piracy(self):
        # Assault without valid LOC is still blocked pre-execution (physical/map check)
        rc, _, err = _run_his(
            ["--config", self.cfg_path, "assault", "Milan", "--roll"],
            env_extra={"HIS_ROLE": "France"},
        )
        self.assertEqual(rc, 2)
        self.assertIn("Rule 15.1 LOC failed", err)

        # Ottoman piracy roll with 0 corsairs -> blocked pre-execution!
        rc_no_cor, _, err_no_cor = _run_his(
            ["--config", self.cfg_path, "piracy", "Ionian Sea", "--target", "Hapsburgs", "--roll"],
            env_extra={"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_no_cor, 2)
        self.assertIn("no corsairs", err_no_cor)

        # With BarbaryPirates active and a corsair in Ionian Sea, piracy roll succeeds!
        self.bridge.global_props["BarbaryPirates"] = "True"
        self.bridge.map_pieces.append(
            {"id": "ot_cor_ion", "basicName": "Ottoman corsair", "name": "None", "zone": "Ionian Sea", "location": "Ionian Sea"}
        )
        rc2, out2, err2 = _run_his(
            ["--config", self.cfg_path, "piracy", "Ionian Sea", "--target", "Hapsburgs", "--roll"],
            env_extra={"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc2, 0, err2)
        self.assertIn("Ottoman Piracy: Ionian Sea vs Hapsburgs", out2)

    def test_track_vp_audit_new_world_and_turn_advance(self):
        # Ottoman editing France's Chateaux VP track emits advisory Cross-power WARN (no hard-block)
        rc_blk, _, err_blk = _run_his(["--config", self.cfg_path, "track", "chateaux", "+1", "--dry-run"], env_extra={"HIS_ROLE": "Ottoman"})
        self.assertEqual(rc_blk, 0)
        self.assertIn("WARN: Cross-power action", err_blk)

        rc, out, err = _run_his(["--config", self.cfg_path, "track", "chateaux", "+1"], env_extra={"HIS_ROLE": "France"})
        self.assertEqual(rc, 0, err)
        self.assertIn("1 -> 2", out)

        rc2, out2, err2 = _run_his(["--config", self.cfg_path, "vp-audit"], env_extra={"HIS_ROLE": "GM"})
        self.assertEqual(rc2, 0, err2)
        self.assertIn("DRIFT", out2)  # catches FranceVP=99 drift

        rc3, out3, err3 = _run_his(["--config", self.cfg_path, "new-world", "--roll", "--explorer", "Magellan"], env_extra={"HIS_ROLE": "GM"})
        self.assertEqual(rc3, 0, err3)
        self.assertIn("[EXPLORATION] Hapsburgs (Magellan)", out3)

        rc4, out4, err4 = _run_his(["--config", self.cfg_path, "turn-advance", "--to", "2"], env_extra={"HIS_ROLE": "GM"})
        self.assertEqual(rc4, 0, err4)
        self.assertIn("[DRY-RUN] Turn Advance Pipeline", out4)

    def test_illegal_pass_guard_route_react_and_sitrep_compact(self):
        # France holds Home Card (Patron of the Arts) -> `--passed` BLOCKED!
        rc, _, err = _run_his(["--config", self.cfg_path, "next", "--passed", "Pass"], env_extra={"HIS_ROLE": "France"})
        self.assertEqual(rc, 2)
        self.assertIn("Illegal Pass", err)
        self.assertIn("Home Card", err)

        # `--force` overrides the illegal-pass guardrail when authorized by a special event
        rc_force, out_force, err_force = _run_his(
            ["--config", self.cfg_path, "next", "--passed", "--force", "--dry-run", "Forced pass"],
            env_extra={"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_force, 0, err_force)
        self.assertIn("Papacy", out_force)

        # Sitrep --compact shows Alerts: and omits Forces
        rc3, out3, err3 = _run_his(["--config", self.cfg_path, "sitrep", "--compact"], env_extra={"HIS_ROLE": "France"})
        self.assertEqual(rc3, 0, err3)
        self.assertIn("Alerts:", out3)
        self.assertIn("Cannot pass yet", out3)
        self.assertNotIn("=== France Forces ===", out3)

        # When France holds only 1 non-Home/non-Mandatory card (<= Admin Rating 1), `--passed` succeeds & advances activePower=Papacy
        orig_hand = list(self.bridge.france_hand)
        self.bridge.france_hand = [
            {"id": "c_save", "name": "Foul Weather", "basicName": "Foul Weather", "properties": {"CP": "2", "Home": "0", "Card": "1"}, "commands": []}
        ]
        try:
            with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
                rc2, out2, err2 = _run_his(
                    ["--config", self.cfg_path, "next", "--passed", "Legal pass"],
                    env_extra={"HIS_ROLE": "France"},
                )
            self.assertEqual(rc2, 0, err2)
            rt = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertEqual(rt["activePower"], "Papacy")
        finally:
            self.bridge.france_hand = orig_hand

        # Route-level react aggregates legs in 1 call
        self.bridge.eligible_sides = []
        rc4, out4, err4 = _run_his(
            ["--config", self.cfg_path, "react", "--trigger", "move", "--route", "Paris,Dijon,Lyon"],
            env_extra={"HIS_ROLE": "France"},
        )
        self.assertEqual(rc4, 0, err4)
        self.assertIn("Paris->Dijon->Lyon", out4)

    def test_active_turn_watchdog_and_fast_human_done(self):
        sent = []
        sup = chat_watcher.SessionSupervisor(self.cfg, self.cfg_path, lambda t, p: sent.append((t, p)))
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "phase": "action",
            "activePower": "France",
            "activeSince": time.time() - 250.0,
            "barriers": {},
        })
        with mock.patch("chat_watcher.extract_pane_prompt_draft", return_value=None), \
             mock.patch("chat_watcher.is_pane_idle", return_value=True):
            sup.check_active_turn_watchdog()
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0][0], [("France", "test:2.3")])
        self.assertIn("active action baton", sent[0][1])
        self.assertEqual(sent[1][0], [("GM", "test:1.1")])
        self.assertIn("without calling `./his next`", sent[1][1])

        # Fast-path Human /done passes baton directly to @England and notifies GM async!
        targets, formatted = chat_watcher.route_chat(
            99, "Hapsburgs", "/done moved Charles V", self.cfg,
            recent_engine_lines=["* Charles V -> Graz"],
            config_path=self.cfg_path,
        )
        self.assertEqual(targets, [("GM", "test:1.1")])
        self.assertIn("FAST-PASSED @England", formatted)
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt["activePower"], "England")
        chat_posts = [b for m, p, b in self.bridge.requests if p == "/api/chat"]
        self.assertTrue(any(b.get("message", "").startswith("@England") for b in chat_posts))

        # `/done --gm` skips fast-path and routes strictly to GM
        targets2, formatted2 = chat_watcher.route_chat(
            100, "Hapsburgs", "/done --gm need rules check", self.cfg, config_path=self.cfg_path
        )
        self.assertEqual(targets2, [("GM", "test:1.1")])
        self.assertNotIn("FAST-PASSED", formatted2)


class TestOrthogonalFixes(unittest.TestCase):
    def setUp(self):
        self.bridge = MockBridgeServer()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
            "paneIds": {"GM": "%1", "Ottoman": "%2", "England": "%3", "France": "%4", "Papacy": "%5", "Protestant": "%6"},
            "harnesses": {"GM": "agy", "Ottoman": "agy", "England": "agy", "France": "agy", "Papacy": "agy", "Protestant": "agy"},
        }
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(self.session, f)
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "phase": "action",
            "impulsePassers": [],
            "watchRules": {},
            "barriers": {},
        })

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_pre_sl_diplo_anchors_ignored_and_electorate_guardrails(self):
        # Add VASSAL's permanent invisible SendToLocation anchors + Protestant Electorate regulars
        self.bridge.map_pieces.extend([
            {"id": "anc_hp", "basicName": "HapsProtWar", "name": "HapsProtWar", "zone": "MajorPowerDiplomacy", "location": "Hapsburgs and the Protestants"},
            {"id": "anc_pp", "basicName": "PapacyProtWar", "name": "PapacyProtWar", "zone": "MajorPowerDiplomacy", "location": "Papacy and the Protestants"},
            {"id": "hex_mainz", "basicName": "", "name": "N", "location": "Mainz", "properties": {"Status": "12", "Unrest": "N"}},
            {"id": "prot_mainz", "basicName": "Protestant 1/2", "name": "1 Protestant regular", "location": "Mainz", "properties": {}},
            {"id": "hex_worms", "basicName": "", "name": "N", "location": "Worms", "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "hex_trier", "basicName": "", "name": "N", "location": "Trier", "properties": {"Status": "2", "Unrest": "N"}},
        ])
        live_map = {"pieces": self.bridge.map_pieces}
        wars, _allies = board.extract_diplomacy(live_map)
        self.assertNotIn("Hapsburgs and the Protestants", wars)
        self.assertNotIn("Papacy and the Protestants", wars)

        # Hapsburgs -> Worms must NOT flag Protestant in Mainz as a legal interceptor pre-SL
        rc, out, err = _run_his(["--config", self.cfg_path, "interceptors", "Worms", "--mover", "Hapsburgs"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc, 0, err)
        self.assertIn("Legal Interceptors: (none)", out)
        self.assertIn("Direct board target power(s): (none)", out)

        # Hapsburgs -> Trier warns on Rule 21.6 pre-SL electorate entry
        rc2, out2, err2 = _run_his(["--config", self.cfg_path, "interceptors", "Trier", "--mover", "Hapsburgs"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc2, 0, err2)
        self.assertIn("Rule 21.6", out2)

        # Once Schmalkaldic League places real "At War" markers, wars ARE detected!
        self.bridge.map_pieces.append(
            {"id": "real_hp_war", "basicName": "At War", "name": "At War", "zone": "MajorPowerDiplomacy", "location": "Hapsburgs and the Protestants"}
        )
        wars2, _ = board.extract_diplomacy({"pieces": self.bridge.map_pieces})
        self.assertIn("Hapsburgs and the Protestants", wars2)

    def test_sitrep_full_log_delta_compact_cursor_and_status_tracks(self):
        # Populate 65 log entries (> old 40-line cap) and NTCP + religious Protestant electorate (Hapsburg-controlled Mainz)
        self.bridge.log_entries = [{"seq": i, "text": f"* Log entry #{i}"} for i in range(1, 66)]
        self.bridge.global_props["GermanNTCP"] = 6
        for p in self.bridge.map_pieces:
            if p.get("id") == "mai_hex":
                p["properties"]["Status"] = "12"
        # Seed France cursor at #5
        cpath = bridge_common.cursor_path_for("France", self.cfg_path)
        os.makedirs(os.path.dirname(cpath), exist_ok=True)
        with open(cpath, "w", encoding="utf-8") as f:
            f.write("5\n")

        # 1. `--compact` shows <=12 lines with explicit omission hint AND does NOT advance cursor!
        rc_c, out_c, err_c = _run_his(["--config", self.cfg_path, "sitrep", "--compact"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_c, 0, err_c)
        self.assertIn("ProtElec 1pol/2rel", out_c)
        self.assertIn("NT(G/E/F)=6/0/0", out_c)
        self.assertIn("older omitted", out_c)
        self.assertNotIn("=== Other Forces on Map ===", out_c)
        with open(cpath, "r", encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "5")

        # 2. Full `sitrep` returns ALL 60 entries (#6..#65) without dropping a single line + shows Other Forces!
        rc, out, err = _run_his(["--config", self.cfg_path, "sitrep"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 0, err)
        self.assertIn("#6: * Log entry #6", out)
        self.assertIn("#65: * Log entry #65", out)
        self.assertIn("=== Other Forces on Map ===", out)
        with open(cpath, "r", encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "65")

    def test_forces_multi_card_and_discards(self):
        self.bridge.discard_pieces = [
            {"id": "disc1", "basicName": "The Wartburg", "name": "The Wartburg", "properties": {"CP": "2", "Card": "1"}},
            {"id": "disc2", "basicName": "Tercios", "name": "Tercios", "properties": {"CP": "2", "Card": "1"}},
        ]
        self.bridge.removed_pieces = [
            {"id": "rem1", "basicName": "John Zapolya", "name": "John Zapolya", "properties": {"CP": "3", "Card": "1"}},
        ]
        self.bridge.pc_pieces.append(
            {"id": "home1", "basicName": "Patron of the Arts", "name": "Patron of the Arts", "zone": "French Ruler", "location": "French Ruler", "properties": {"CP": "5", "Home": "1", "Card": "0"}}
        )

        # `./his forces` shows compact all-powers summary
        rc_f, out_f, err_f = _run_his(["--config", self.cfg_path, "forces"], {"HIS_ROLE": "Ottoman"})
        self.assertEqual(rc_f, 0, err_f)
        self.assertIn("=== All Forces on Map ===", out_f)
        self.assertIn("Milan:4r+2m", out_f)

        # `./his card` multi-query (space-separated and comma-separated)
        rc_c, out_c, err_c = _run_his(["--config", self.cfg_path, "card", "Foul Weather", "Gout", "The Wartburg"], {"HIS_ROLE": "Ottoman"})
        self.assertEqual(rc_c, 0, err_c)
        self.assertIn("Found 3 card(s):", out_c)
        self.assertIn("Foul Weather", out_c)
        self.assertIn("The Wartburg", out_c)

        rc_c2, out_c2, err_c2 = _run_his(["--config", self.cfg_path, "card", "31,32"], {"HIS_ROLE": "Ottoman"})
        self.assertEqual(rc_c2, 0, err_c2)
        self.assertIn("Found 2 card(s):", out_c2)

        # `./his discards` lists Discard Pile, Removed From Game, and Played Home Cards (and supports --category)
        rc_d, out_d, err_d = _run_his(["--config", self.cfg_path, "discards"], {"HIS_ROLE": "Ottoman"})
        self.assertEqual(rc_d, 0, err_d)
        self.assertIn("The Wartburg", out_d)
        self.assertIn("John Zapolya", out_d)
        self.assertIn("Patron of the Arts", out_d)

        rc_d2, out_d2, err_d2 = _run_his(["--config", self.cfg_path, "discards", "--category", "Response"], {"HIS_ROLE": "Ottoman"})
        self.assertEqual(rc_d2, 0, err_d2)
        self.assertIn("The Wartburg", out_d2)
        self.assertNotIn("Tercios", out_d2)

    def test_flip_auto_deploys_electorate_regulars_pre_and_post_sl(self):
        self.bridge.global_props["SLeague"] = "no"
        self.bridge.map_pieces.extend([
            {"id": "hex_trier", "basicName": "", "name": "N", "location": "Trier", "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "elec_trier", "basicName": "Protestant 1/2", "name": "1 Protestant regular", "zone": "Electorate Display", "location": "ElecTrier", "properties": {}},
        ])
        # Pre-SL religious flip succeeds directly and auto-deploys Electorate regular (no stateful debateFlips gate)
        rc, out, err = _run_his(["--config", self.cfg_path, "flip", "Trier", "--religion", "Protestant"], {"HIS_ROLE": "Protestant"})
        self.assertEqual(rc, 0, err)
        self.assertIn("deployed Electorate troops", out)
        move_reqs = [b for m, p, b in self.bridge.requests if p == "/api/pieces/move"]
        self.assertTrue(any(b.get("pieceIds") == ["elec_trier"] and b.get("region") == "Trier" for b in move_reqs))

        # Post-SL: Hapsburg-controlled Electorate withholds regular until Protestant political control (Rule 21.6)
        self.bridge.requests.clear()
        self.bridge.global_props["SLeague"] = "yes"
        rc2, out2, err2 = _run_his(["--config", self.cfg_path, "flip", "Trier", "--religion", "Protestant"], {"HIS_ROLE": "Protestant"})
        self.assertEqual(rc2, 0, err2)
        self.assertIn("withheld until under Protestant political control", out2)
        self.assertFalse(any(p == "/api/pieces/move" for _, p, _ in self.bridge.requests))

    def test_play_event_with_react_precheck_and_mandatory_cp_ledger(self):
        # Add a removable Event card and a Mandatory Event card to France's mock hand
        self.bridge.france_hand.extend([
            {
                "id": "card_zapolya",
                "name": "John Zapolya",
                "basicName": "John Zapolya",
                "properties": {"CP": "3", "Home": "0", "Card": "1"},
                "cardText": "Add 4 Ottoman regulars in Buda.",
                "commands": [
                    {"name": "Play for CP", "enabled": True},
                    {"name": "Play as Event", "enabled": True},
                    {"name": "Discard", "enabled": True},
                ],
            },
            {
                "id": "card_clement",
                "name": "Clement VII",
                "basicName": "Clement VII",
                "properties": {"CP": "2", "Home": "0", "Card": "1"},
                "cardText": "Clement VII becomes Pope.",
                "commands": [
                    {"name": "Play Mandatory Event", "enabled": True},
                ],
            },
        ])

        # 1. Eligible Wartburg holder -> HOLD (must NOT execute Play as Event in VASSAL!)
        self.bridge.eligible_sides = ["Protestant"]
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc1, out1, err1 = _run_his(
                ["--config", self.cfg_path, "play", "John Zapolya", "--as", "event", "--react", "--announce", "Playing John Zapolya!"],
                {"HIS_ROLE": "France"},
            )
        self.assertEqual(rc1, 0, err1)
        self.assertIn("[WAITING]", out1)
        self.assertIn("[HOLD]", out1)
        cmd_reqs = [b for m, p, b in self.bridge.requests if p == "/api/pieces/command"]
        self.assertEqual(cmd_reqs, [])

        # 2. All-clear (no Wartburg) -> auto-executes Play as Event!
        self.bridge.requests.clear()
        self.bridge.eligible_sides = []
        rc2, out2, err2 = _run_his(
            ["--config", self.cfg_path, "play", "Patron of the Arts", "--as", "event", "--react", "--announce", "Patron of the Arts!"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc2, 0, err2)
        self.assertIn("[ALL CLEAR]", out2)
        self.assertIn("France executed 'Play as Event'", out2)
        # Verify isNonPapalHome=True was auto-derived for France's Home Card!
        elig_reqs = [b for m, p, b in self.bridge.requests if p == "/api/reactions/eligible"]
        self.assertTrue(elig_reqs and elig_reqs[0].get("isNonPapalHome") is True)

        # 3. Playing a second impulse card in the same impulse emits advisory WARN (does not hard-block)
        rc_dup, _, err_dup = _run_his(["--config", self.cfg_path, "play", "Clement VII", "--as", "mandatory"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_dup, 0)
        self.assertIn("WARN:", err_dup)
        self.assertIn("already played", err_dup)

        # On a fresh impulse, Mandatory Event seeds impulse CP ledger cleanly
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.reset_impulse_ledger(rt, active_power="France")
        )
        rc3, out3, err3 = _run_his(["--config", self.cfg_path, "play", "Clement VII", "--as", "mandatory"], {"HIS_ROLE": "France"})
        self.assertEqual(rc3, 0, err3)
        self.assertIn("Impulse CP budget initialized: 2 CP", out3)
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual((rt.get("impulse") or {}).get("cpBudget"), 2)


class TestPyInfraAndSupervisor(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": "http://127.0.0.1:1",
            "humanPower": "Hapsburgs",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
        }
        his_infra.atomic_write_json(self.cfg_path, self.session)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_parse_dice_results_primary_and_fallback(self):
        self.assertEqual(his_infra.parse_dice_results(["** France rolls 2 d6: 6, 4"]), [6, 4])
        # Primary match must NOT also run the `=...` fallback on the same line
        self.assertEqual(
            his_infra.parse_dice_results(["** France rolls 2 d6: 6, 4 (total = 10)"]),
            [6, 4],
        )
        # Fallback applies only when primary pattern does not match
        self.assertEqual(
            his_infra.parse_dice_results(["Battle roll = 5, 2", "* Unrelated line", "Bonus = 6"]),
            [5, 2, 6],
        )
        self.assertEqual(his_infra.parse_dice_results([]), [])

    def test_fetch_hand_counts_and_post_act_silent(self):
        bridge = MockBridgeServer()
        try:
            # Complete health handCounts skips /api/state fallback
            counts = his_infra.fetch_hand_counts(bridge.url, viewer="gm")
            self.assertEqual(counts["France"], 2)
            self.assertFalse(any(p == "/api/state" for _, p, _ in bridge.requests))

            # Incomplete health handCounts triggers /api/state?maps=none fallback
            bridge.requests.clear()
            orig_fn = his_infra.http.http_request_status

            def fake_incomplete(method, base_url, path, **kw):
                if path == "/api/health":
                    return 200, {"ok": True, "handCounts": {"Ottoman": 4}}
                return orig_fn(method, base_url, path, **kw)

            with mock.patch("his_cli.infra.http.http_request_status", side_effect=fake_incomplete):
                counts2 = his_infra.fetch_hand_counts(bridge.url, viewer="France")
            self.assertEqual(counts2["France"], 2)
            self.assertEqual(counts2["Protestant"], 4)
            self.assertTrue(any(p == "/api/state" and q.get("maps") == "none" for _, p, q in bridge.requests))

            # post_act_silent adds [ACT] prefix when absent and swallows connection failures
            bridge.requests.clear()
            his_infra.post_act_silent(bridge.url, "France", "Moves to Dijon.")
            his_infra.post_act_silent(bridge.url, "France", "[ACT] Already prefixed.")
            chat_msgs = [b["message"] for _, p, b in bridge.requests if p == "/api/chat"]
            self.assertEqual(chat_msgs, ["[ACT] Moves to Dijon.", "[ACT] Already prefixed."])
            his_infra.post_act_silent("http://127.0.0.1:1", "France", "Unreachable bridge")
        finally:
            bridge.close()

    def test_advance_baton_phases_skips_and_six_passes(self):
        # Spring Deployment skips Protestant and ends on Papacy
        rt = his_infra.load_runtime(self.cfg_path, self.session)
        rt["impulsePassers"] = ["England"]
        res_pap = his_infra.advance_baton(
            rt, from_power="France", phase="spring", passed=False, human_power="Hapsburgs", now=100.0
        )
        self.assertEqual(res_pap["nextPower"], "Papacy")
        self.assertFalse(res_pap["phaseEnded"])
        self.assertEqual(rt["impulsePassers"], [])
        self.assertEqual(rt["activePower"], "Papacy")
        self.assertEqual(rt["activeSince"], 100.0)

        res_end = his_infra.advance_baton(
            rt, from_power="Papacy", phase="spring", passed=False, human_power="Hapsburgs", now=101.0
        )
        self.assertTrue(res_end["phaseEnded"])
        self.assertIsNone(res_end["nextPower"])
        self.assertIsNone(rt["activePower"])

        # DoW includes Protestant after Papacy
        res_dow = his_infra.advance_baton(
            rt, from_power="Papacy", phase="dow", passed=False, human_power="Hapsburgs", now=102.0
        )
        self.assertEqual(res_dow["nextPower"], "Protestant")
        self.assertFalse(res_dow["phaseEnded"])

        # Action Phase: 0-card non-human AI auto-skipped, human NEVER auto-skipped even with 0 cards
        rt["consecutivePasses"] = 0
        counts = {"Ottoman": 2, "Hapsburgs": 0, "England": 0, "France": 2, "Papacy": 0, "Protestant": 1}
        res_act = his_infra.advance_baton(
            rt,
            from_power="Ottoman",
            phase="action",
            passed=True,
            human_power="Hapsburgs",
            hand_counts=counts,
            skip_empty=True,
            now=200.0,
        )
        self.assertEqual(res_act["nextPower"], "Hapsburgs")
        self.assertEqual(res_act["skipped"], [])
        self.assertEqual(res_act["consecutivePasses"], 1)

        # Action Phase: Hapsburgs passes with England & Papacy empty -> skips England, lands on France
        res_act2 = his_infra.advance_baton(
            rt,
            from_power="Hapsburgs",
            phase="action",
            passed=True,
            human_power="Hapsburgs",
            hand_counts=counts,
            skip_empty=True,
            now=201.0,
        )
        self.assertEqual(res_act2["nextPower"], "France")
        self.assertEqual(res_act2["skipped"], ["England"])
        self.assertEqual(res_act2["consecutivePasses"], 3)
        self.assertEqual(rt["consecutivePasses"], 3)

        # skip_empty=False stops on 0-card England
        rt["consecutivePasses"] = 1
        res_noskip = his_infra.advance_baton(
            rt,
            from_power="Hapsburgs",
            phase="action",
            passed=True,
            human_power="Hapsburgs",
            hand_counts=counts,
            skip_empty=False,
            now=202.0,
        )
        self.assertEqual(res_noskip["nextPower"], "England")
        self.assertEqual(res_noskip["skipped"], [])

        # 6 consecutive passes ends Action Phase and resets runtime["consecutivePasses"] to 0
        rt["consecutivePasses"] = 4
        res_6 = his_infra.advance_baton(
            rt,
            from_power="France",
            phase="action",
            passed=True,
            human_power="Hapsburgs",
            hand_counts=counts,
            skip_empty=True,
            now=203.0,
        )
        self.assertTrue(res_6["phaseEnded"])
        self.assertIsNone(res_6["nextPower"])
        self.assertEqual(res_6["skipped"], ["Papacy"])
        self.assertEqual(res_6["consecutivePasses"], 6)
        self.assertEqual(rt["consecutivePasses"], 0)
        self.assertIsNone(rt["activePower"])

    def test_supervisor_single_load_tick_and_unified_watchdog(self):
        sent = []
        cfg = chat_watcher.WatcherConfig(
            url="http://127.0.0.1:1",
            panes=dict(self.session["panes"]),
            human_power="Hapsburgs",
            dialog_watch_enabled=False,
            turn_nudge_sec=60.0,
            escalate_after_sec=60.0,
        )
        sup = chat_watcher.SessionSupervisor(cfg, self.cfg_path, lambda t, p: sent.append((t, p)))
        his_infra.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "phase": "action",
            "activePower": "France",
            "activeSince": time.time() - 25.0,
            "barriers": {},
        })

        with mock.patch("chat_watcher.load_session", wraps=chat_watcher.load_session) as m_sess, \
             mock.patch("chat_watcher.load_runtime", wraps=chat_watcher.load_runtime) as m_rt, \
             mock.patch("chat_watcher.extract_pane_prompt_draft", return_value="@France Your impulse!"), \
             mock.patch("chat_watcher.run_tmux") as m_tmux:
            sup.tick()
            self.assertEqual(m_sess.call_count, 1)
            self.assertEqual(m_rt.call_count, 1)
            m_tmux.assert_called_once_with("send-keys", "-t", "test:2.3", "Enter")
            # Retry suppressed within 15s cooldown
            sup.tick()
            self.assertEqual(m_tmux.call_count, 1)

        # Below 8s threshold does not trigger dropped-Enter recovery
        sup2 = chat_watcher.SessionSupervisor(cfg, self.cfg_path, lambda t, p: sent.append((t, p)))
        his_infra.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "phase": "action",
            "activePower": "France",
            "activeSince": time.time() - 5.0,
            "barriers": {},
        })
        with mock.patch("chat_watcher.extract_pane_prompt_draft", return_value="[REACT ESCALATION]"), \
             mock.patch("chat_watcher.run_tmux") as m_tmux2:
            sup2.tick()
            m_tmux2.assert_not_called()

    def test_run_tmux_queues_and_bridge_common_facade(self):
        with mock.patch("his_cli.infra.tmux.subprocess.run") as mock_sub:
            mock_sub.return_value = subprocess.CompletedProcess(["tmux", "list-panes"], 0, "ok\n", "")
            proc = his_infra.run_tmux("list-panes", input_text="hello")
            self.assertEqual(proc.returncode, 0)
            mock_sub.assert_called_once_with(
                ["tmux", "list-panes"], input="hello", capture_output=True, text=True
            )

        qpath = his_infra.pane_queue_path_for(self.cfg_path, "France")
        self.assertFalse(his_infra.pane_queue_has_items(qpath))
        his_infra.enqueue_pane_message(qpath, "msg 1")
        self.assertTrue(his_infra.gm_queue_has_items(qpath))
        self.assertEqual(his_infra.peek_gm_queue(qpath), ["msg 1"])
        self.assertEqual(his_infra.drain_gm_queue(qpath), ["msg 1"])
        self.assertFalse(his_infra.pane_queue_has_items(qpath))

        # Core infra invariants
        self.assertTrue(os.path.isfile(os.path.join(his_infra.repo_root(), "rules", "map.json")))
        self.assertTrue(his_infra._is_barrier_expired({"expiresAt": 10.0}, 20.0))


class TestLiveGameBugFixes(unittest.TestCase):
    """Regression suite for the 5+ live Turn 1 GM bugs."""

    def setUp(self):
        self.bridge = MockBridgeServer()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
            "paneIds": {"GM": "%1", "Ottoman": "%2", "England": "%3", "France": "%4", "Papacy": "%5", "Protestant": "%6"},
            "harnesses": {"GM": "agy", "Ottoman": "agy", "England": "agy", "France": "agy", "Papacy": "agy", "Protestant": "agy"},
        }
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(self.session, f)
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "phase": "action",
            "consecutivePasses": 0,
            "impulsePassers": [],
            "watchRules": {},
            "barriers": {},
        })

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_bug1_react_escalation_and_pause_clear_watchdog_and_gm_resumes(self):
        old_ts = time.time() - 300.0
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "phase": "action",
            "activePower": "France",
            "activeSince": old_ts,
            "impulse": {
                "power": "France",
                "card": "Patron of the Arts",
                "cpBudget": 5,
                "cpSpent": 1,
                "refoSpaces": [],
                "debaterBonusUsed": False,
                "siegesStarted": [],
                "battleLosers": [],
            },
            "barriers": {},
        })

        # 1. Explicit GM react escalation to Human clears activePower while preserving impulse ledger
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc, out, err = _run_his(
                ["--config", self.cfg_path, "react", "--trigger", "move", "--to", "Hapsburgs", "--include-human", "--label", "France -> Genoa"],
                {"HIS_ROLE": "France"},
            )
        self.assertEqual(rc, 0, err)
        self.assertIn("[ESCALATED TO GM]", out)
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertIsNone(rt.get("activePower"))
        self.assertEqual((rt.get("impulse") or {}).get("cpSpent"), 1)

        # Active-turn watchdog must NOT fire while escalated to GM!
        sent = []
        cfg = chat_watcher.WatcherConfig(
            url=self.bridge.url,
            panes=self.session["panes"],
            human_power="Hapsburgs",
            turn_nudge_sec=60.0,
            escalate_after_sec=60.0,
        )
        sup = chat_watcher.SessionSupervisor(cfg, self.cfg_path, lambda t, p: sent.append((t, p)))
        with mock.patch("chat_watcher.extract_pane_prompt_draft", return_value=None), \
             mock.patch("chat_watcher.is_pane_idle", return_value=True):
            sup.check_active_turn_watchdog()
        self.assertEqual(sent, [])

        # 2. GM clears France to proceed -> re-arms activePower without wiping impulse ledger
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc2, _, err2 = _run_his(
                ["--config", self.cfg_path, "send", "--to", "France", "Hapsburgs declines to intercept — proceed."],
                {"HIS_ROLE": "GM"},
            )
        self.assertEqual(rc2, 0, err2)
        rt2 = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt2.get("activePower"), "France")
        self.assertEqual((rt2.get("impulse") or {}).get("cpSpent"), 1)

        # 3. AI sending [PAUSE] to GM also pauses activePower
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc3, _, err3 = _run_his(
                ["--config", self.cfg_path, "send", "--to", "GM", "[PAUSE] Need rules check on Genoa"],
                {"HIS_ROLE": "France"},
            )
        self.assertEqual(rc3, 0, err3)
        rt3 = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertIsNone(rt3.get("activePower"))

        # 4. Completing a react barrier refreshes activeSince for the active power
        rt_bar = {
            "activePower": "France",
            "activeSince": 100.0,
            "barriers": {},
            "impulsePassers": [],
        }
        bridge_common.open_barrier(
            rt_bar, kind="react", owner="France", label="test", order=["England"],
            timeout_sec=300.0, mask_secret_passes=True, now=150.0,
        )
        handled, delivery, _, _ = bridge_common.record_barrier_reply(rt_bar, "France", "England", "[PASS]", now=250.0)
        self.assertTrue(handled)
        self.assertIsNotNone(delivery)
        self.assertEqual(rt_bar["activeSince"], 250.0)

    def test_bug2_winter_check_exempts_pre_sl_protestant_electorates(self):
        # Clean out default Vienna/Paris units so only our Electorate test pieces exist
        self.bridge.map_pieces = [
            {"id": "mai_hex", "basicName": "Mainz", "name": "N", "location": "Mainz", "zone": "", "properties": {"Electorate": "true", "Status": "12", "Unrest": "N"}},
            {"id": "tri_hex", "basicName": "Trier", "name": "N", "location": "Trier", "zone": "", "properties": {"Electorate": "true", "Status": "12", "Unrest": "N"}},
            {"id": "prot_mai", "basicName": "Protestant 1", "name": "1 Protestant regular", "location": "Mainz", "zone": "", "properties": {}},
            {"id": "prot_tri", "basicName": "Protestant 1", "name": "1 Protestant regular", "location": "Trier", "zone": "", "properties": {}},
        ]
        self.bridge.global_props["SLeague"] = "no"

        # Pre-SL: Protestant Electorate regulars in converted Electorates are CLEAN
        rc, out, err = _run_his(["--config", self.cfg_path, "winter-check"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc, 0, err)
        self.assertIn("CLEAN", out)

        # Pre-SL: A French regular in Hapsburg-controlled Mainz is STILL flagged as hostile!
        self.bridge.map_pieces.append(
            {"id": "fr_mai", "basicName": "France 1", "name": "1 French regular", "location": "Mainz", "zone": "", "properties": {}}
        )
        rc2, out2, err2 = _run_his(["--config", self.cfg_path, "winter-check"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc2, 0, err2)
        self.assertIn("HOSTILE OCCUPANTS Mainz", out2)

        # Post-SL: Protestant troops in Hapsburg-controlled Electorates ARE flagged as hostile!
        self.bridge.map_pieces.pop()
        self.bridge.global_props["SLeague"] = "yes"
        rc3, out3, err3 = _run_his(["--config", self.cfg_path, "winter-check"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc3, 0, err3)
        self.assertIn("HOSTILE OCCUPANTS Mainz", out3)
        self.assertIn("HOSTILE OCCUPANTS Trier", out3)

    def test_bug3_new_world_uncharted_pool_draw_roll_cascade_and_circumnav(self):
        self.bridge.global_props.update({
            "MississippiDiscovery": "France",
            "IncaConquered": "Hapsburg",
        })
        self.bridge.map_pieces.extend([
            {
                "id": "nw_he",
                "basicName": "Hapsburg Exploration",
                "name": "Hapsburg Exploration",
                "zone": "Crossing Atlantic",
                "location": "Crossing Atlantic",
                "commands": [{"name": "Charts Available"}, {"name": "Delete"}],
            },
            {
                "id": "nw_fe",
                "basicName": "French Exploration",
                "name": "French Exploration",
                "zone": "Crossing Atlantic",
                "location": "Crossing Atlantic",
                "commands": [{"name": "Delete"}],
            },
            {
                "id": "nw_hc",
                "basicName": "Hapsburg Conquest",
                "name": "Hapsburg Conquest",
                "zone": "Crossing Atlantic",
                "location": "Crossing Atlantic",
                "commands": [{"name": "Delete"}],
            },
            {
                "id": "nw_merc",
                "basicName": "+2 Mercator",
                "name": "+2 Mercator",
                "zone": "Crossing Atlantic",
                "location": "Crossing Atlantic",
                "commands": [],
            },
            {
                "id": "exp_desoto",
                "basicName": "DeSoto",
                "name": "DeSoto",
                "location": "Seville",
                "zone": "",
                "properties": {"Nationality": "Hapsburg"},
                "commands": [{"name": "Circumnavigates"}, {"name": "Pacific Strait"}, {"name": "Great Lakes"}, {"name": "Amazon River"}, {"name": "Lost at Sea"}],
            },
            {
                "id": "exp_devaca",
                "basicName": "De Vaca",
                "name": "De Vaca",
                "location": "Seville",
                "zone": "",
                "properties": {"Nationality": "Hapsburg"},
                "commands": [{"name": "Lost at Sea"}],
            },
            {
                "id": "exp_cartier",
                "basicName": "Cartier",
                "name": "Cartier",
                "location": "Corunna",
                "zone": "",
                "properties": {"Nationality": "French"},
                "commands": [{"name": "Circumnavigates"}, {"name": "Great Lakes"}, {"name": "Amazon River"}, {"name": "Lost at Sea"}],
            },
            {
                "id": "conq_pizarro",
                "basicName": "Pizarro",
                "name": "Pizarro",
                "location": "Seville",
                "zone": "",
                "properties": {"Nationality": "Hapsburg"},
                "commands": [{"name": "Aztecs"}, {"name": "Maya"}, {"name": "Killed by Natives"}],
            },
        ])

        # 1. Status detects -1 Uncharted via 'Charts Available' command + De Vaca(0) in Seville pool
        rc, out, err = _run_his(["--config", self.cfg_path, "new-world", "--json"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        exps_by_p = {e["power"]: e for e in data["explorations"]}
        self.assertTrue(exps_by_p["Hapsburgs"]["uncharted"])
        self.assertEqual(exps_by_p["Hapsburgs"]["chartsCmd"], "Charts Available")
        self.assertFalse(exps_by_p["France"]["uncharted"])
        haps_pool = {x["name"]: x["rating"] for x in data["availableExplorers"]["Hapsburgs"]}
        self.assertEqual(haps_pool.get("De Vaca"), 0)
        self.assertEqual(haps_pool.get("DeSoto"), 2)

        # 2. --draw sorts highest Explorer rating first (Cartier +3 before DeSoto +2) & transitions phase
        rc2, out2, err2 = _run_his(
            ["--config", self.cfg_path, "new-world", "--draw", "--explorer", "Hapsburgs=DeSoto,France=Cartier", "--conquistador", "Hapsburgs=Pizarro"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc2, 0, err2)
        draw_section = out2.split("=== Random Draw & Resolution Order", 1)[1]
        self.assertLess(draw_section.index("Cartier"), draw_section.index("DeSoto"))
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt.get("phase"), "newworld")
        self.assertIsNone(rt.get("activePower"))

        # 3. --roll applies -1 Uncharted and +2 Mercator (net +1 for Hapsburgs; mock dice=[6,4]=10 -> 13) + prints flip command
        rc3, out3, err3 = _run_his(
            ["--config", self.cfg_path, "new-world", "--roll", "--explorer", "Hapsburgs=DeSoto,France=Cartier", "--conquistador", "Hapsburgs=Pizarro"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc3, 0, err3)
        self.assertIn("[EXPLORATION] Hapsburgs (DeSoto): 2d6=[6, 4] + rating(+2) + mod(+1) = 13", out3)
        self.assertIn("Charts Available", out3)
        self.assertIn("10+ CHOICE", out3)
        self.assertIn("--circumnavigate Hapsburgs=DeSoto", out3)

        # 4. --circumnavigate never includes -1 Uncharted (mock dice=[6,4]=10 + 2 rating + 2 Mercator = 14 -> Circumnav 12+!)
        rc4, out4, err4 = _run_his(
            ["--config", self.cfg_path, "new-world", "--circumnavigate", "Hapsburgs=DeSoto"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc4, 0, err4)
        self.assertIn("[CIRCUMNAV] Hapsburgs (DeSoto): 2d6=[6, 4] + rating(+2) + mod(+2) = 14", out4)
        self.assertIn("./his draw 1 --to Hapsburgs", out4)

        # 5. Pure outcome cascade checks (claimed Mississippi -> Great Lakes; claimed Inca -> Aztecs; 14 -> 12+)
        o_exp = board.resolve_new_world_outcome("exploration", 9, {"MississippiDiscovery"}, ["Great Lakes", "Lost at Sea"])
        self.assertEqual(o_exp["claimedProp"], "GreatLakesDiscovery")
        self.assertEqual(o_exp["command"], "Great Lakes")
        o_conq = board.resolve_new_world_outcome("conquest", 11, {"IncaConquered"}, ["Aztecs", "Incas"])
        self.assertEqual(o_conq["claimedProp"], "AztecsConquered")
        self.assertEqual(o_conq["command"], "Aztecs")
        o_circ = board.resolve_new_world_outcome("circumnavigation", 14, set(), ["Circumnavigates"])
        self.assertEqual(o_circ["status"], "circumnavigated_card")
        self.assertTrue(o_circ["drawCard"])

    def test_bug4_vp_audit_electorates_and_maya_1vp(self):
        map_json = board.load_map_json()
        # Mock state has Wittenberg (Protestant ctrl & rel = 1 clean Electorate) + 5 Hapsburg Electorates
        base_state = {
            "turn": {"turn": 1},
            "globalProperties": {
                "SLeague": "no",
                "MayaConquered": "Hapsburg",
                "OttomanVP": "0", "HapsburgVP": "3", "EnglandVP": "0",
                "FranceVP": "2", "PapacyVP": "15", "ProtestantVP": "2",
                "ProtestantSpaces": "1",
            },
            "maps": {
                "Map": {"pieces": self.bridge.map_pieces},
                "Power Cards": {"pieces": self.bridge.pc_pieces},
                "Religion": {"pieces": []},
            },
        }
        audit_pre = board.compute_vp_audit(base_state, map_json)
        # Protestant gets 2 VP for 1 clean Protestant-controlled & Protestant-religion Electorate
        self.assertEqual(audit_pre["breakdown"]["Protestant"]["parts"]["electorates"], 2)
        # Hapsburgs gets 0 Electorate VP pre-SL, and MayaConquered = 1 VP (NOT 2!)
        self.assertNotIn("electorates", audit_pre["breakdown"]["Hapsburgs"]["parts"])
        self.assertEqual(audit_pre["breakdown"]["Hapsburgs"]["parts"]["newWorld"], 1)
        haps_keys_vp = audit_pre["breakdown"]["Hapsburgs"]["parts"]["keys"]
        self.assertEqual(audit_pre["breakdown"]["Hapsburgs"]["computed"], haps_keys_vp + 1)

        # Post-SL: Hapsburgs gets +1 VP per clean Hapsburg-controlled Electorate (5 clean -> +5 VP!)
        base_state["globalProperties"]["SLeague"] = "yes"
        audit_post = board.compute_vp_audit(base_state, map_json)
        self.assertEqual(audit_post["breakdown"]["Hapsburgs"]["parts"]["electorates"], 5)
        self.assertEqual(audit_post["breakdown"]["Hapsburgs"]["computed"], haps_keys_vp + 5 + 1)

        # Bonus VP marker for Maya also scores +1 (not +2)
        base_state["maps"]["Power Cards"]["pieces"] = list(self.bridge.pc_pieces) + [
            {"id": "b_maya", "basicName": "Maya", "name": "Maya", "zone": "Hapsburg Bonus VP"}
        ]
        audit_bonus = board.compute_vp_audit(base_state, map_json)
        self.assertEqual(audit_bonus["breakdown"]["Hapsburgs"]["parts"]["bonusMarkers"], 1)
        self.assertNotIn("newWorld", audit_bonus["breakdown"]["Hapsburgs"]["parts"])

    def test_bug5_phase_transitions_clear_stale_runtime(self):
        def _seed_stale():
            bridge_common.save_runtime_atomic(self.cfg_path, {
                "diplomacyOpen": False,
                "phase": "action",
                "consecutivePasses": 5,
                "activePower": "Hapsburgs",
                "activeSince": time.time() - 60.0,
                "impulse": {"power": "Hapsburgs", "card": "Charles V", "cpBudget": 5, "cpSpent": 3, "refoSpaces": [], "debaterBonusUsed": False, "siegesStarted": [], "battleLosers": []},
                "impulsePassers": ["France"],
                "barriers": {},
            })

        # 1. Winter poll clears activePower, passes & phase
        _seed_stale()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc, _, err = _run_his(["--config", self.cfg_path, "poll", "--to", "all", "--label", "Winter 19.3", "Return troops"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc, 0, err)
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt["phase"], "winter")
        self.assertEqual(rt["consecutivePasses"], 0)
        self.assertIsNone(rt["activePower"])

        # 2. winter-cleanup resets phase/passes/activePower/impulse
        _seed_stale()
        rc2, _, err2 = _run_his(["--config", self.cfg_path, "winter-cleanup", "--no-checkpoint"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc2, 0, err2)
        rt2 = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt2["phase"], "winter")
        self.assertEqual(rt2["consecutivePasses"], 0)
        self.assertIsNone(rt2["activePower"])
        self.assertEqual(rt2["impulse"]["cpSpent"], 0)

        # 3. turn next resets to card_draw
        _seed_stale()
        rc3, _, err3 = _run_his(["--config", self.cfg_path, "turn", "next", "--no-checkpoint"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc3, 0, err3)
        rt3 = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt3["phase"], "card_draw")
        self.assertEqual(rt3["consecutivePasses"], 0)
        self.assertIsNone(rt3["activePower"])

        # 4. memory resets to end_of_turn
        _seed_stale()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc4, _, err4 = _run_his(["--config", self.cfg_path, "memory", "--turn", "1"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc4, 0, err4)
        rt4 = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt4["phase"], "end_of_turn")
        self.assertEqual(rt4["consecutivePasses"], 0)
        self.assertIsNone(rt4["activePower"])


class TestPyCliRefactorRegression(unittest.TestCase):
    """Regression suite for the `refactor/py-cli` bug fixes and zero-Namespace-forgery contract."""

    def setUp(self):
        self.bridge = MockBridgeServer()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "savesDir": "saves",
            "memoryDir": os.path.join(self.tmpdir.name, "memories"),
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
            "paneIds": {"GM": "%1", "Ottoman": "%2", "England": "%3", "France": "%4", "Papacy": "%5", "Protestant": "%6"},
            "harnesses": {"GM": "agy", "Ottoman": "claude", "England": "agy", "France": "claude", "Papacy": "claude", "Protestant": "agy"},
        }
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(self.session, f)
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "phase": "action",
            "consecutivePasses": 0,
            "impulsePassers": [],
            "watchRules": {},
            "barriers": {},
        })

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_dice_roll_parsing_in_battle_assault_piracy_and_new_world(self):
        # Configure Milan (battle) and Besancon (assault with road LOC Paris -> Dijon -> Besancon)
        for p in self.bridge.map_pieces:
            if p.get("id") == "milan_key":
                p["properties"] = {"Power": "Hapsburg", "Religion": "1", "Control": "Catholic", "Unrest": "N"}
            elif p.get("id") == "milan_hex":
                p["properties"]["Status"] = "2"
                p["properties"]["Unrest"] = "N"
        self.bridge.map_pieces.extend([
            {"id": "turin_hex", "basicName": "Turin", "name": "N", "location": "Turin", "zone": "", "properties": {"Status": "1", "Unrest": "N"}},
            {"id": "hap_milan_1", "basicName": "Hapsburg 1", "name": "1 Hapsburg regular", "location": "Milan", "zone": "", "properties": {"Type": "1 Hapsburg regular"}},
            {"id": "fr_bes_4", "basicName": "France 4", "name": "4 French regulars", "location": "Besançon", "zone": "", "properties": {"Type": "4 French regulars"}},
            {"id": "hap_bes_1", "basicName": "Hapsburg 1", "name": "1 Hapsburg regular", "location": "Besançon", "zone": "", "properties": {"Type": "1 Hapsburg regular"}},
            # Add Ottoman corsairs in Ionian Sea and a Hapsburg-controlled Ionian port (Messina) for piracy dice
            {"id": "ot_cor_1", "basicName": "Ottoman corsair", "name": "None", "location": "Ionian Sea", "zone": "Ionian Sea", "properties": {"ShipType": "Ottoman corsair"}},
            {"id": "ot_cor_2", "basicName": "Ottoman corsair", "name": "None", "location": "Ionian Sea", "zone": "Ionian Sea", "properties": {"ShipType": "Ottoman corsair"}},
            {"id": "messina_hex", "basicName": "Messina", "name": "N", "location": "Messina", "zone": "", "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "war_oh", "basicName": "At War", "name": "At War", "location": "Ottoman and Hapsburgs", "zone": "MajorPowerDiplomacy", "x": 100, "y": 100, "properties": {}},
            {"id": "nw_exp", "name": "Hapsburg Exploration", "basicName": "Hapsburg Exploration", "location": "Crossing Atlantic", "zone": "Crossing Atlantic", "properties": {}},
        ])

        # 1. Field battle `--roll` parses `** France rolls 2 d6: 6, 4` -> [6, 4], 1 hit
        rc_b, out_b, err_b = _run_his(
            ["--config", self.cfg_path, "--json", "battle", "Milan", "--origin", "Turin", "--roll"],
            env_extra={"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_b, 0, err_b)
        data_b = json.loads(out_b)
        self.assertEqual(data_b["roll"]["attRolls"], [6, 4])
        self.assertEqual(data_b["roll"]["attHits"], 1)
        self.assertEqual(data_b["roll"]["defRolls"], [6, 4])
        self.assertEqual(data_b["roll"]["defHits"], 1)

        # 2. Siege assault `--roll` parses `** France rolls 2 d6: 6, 4` -> [6, 4], 1 hit
        rc_a, out_a, err_a = _run_his(
            ["--config", self.cfg_path, "--json", "assault", "Besancon", "--roll"],
            env_extra={"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_a, 0, err_a)
        data_a = json.loads(out_a)
        self.assertEqual(data_a["roll"]["attRolls"], [6, 4])
        self.assertEqual(data_a["roll"]["attHits"], 1)
        self.assertEqual(data_a["roll"]["defRolls"], [6, 4])
        self.assertEqual(data_a["roll"]["defHits"], 1)

        # 3. Ottoman piracy `--roll` parses real VASSAL dice log -> [6, 4], 1 hit
        rc_p, out_p, err_p = _run_his(
            ["--config", self.cfg_path, "--json", "piracy", "Ionian Sea", "--target", "Hapsburgs", "--roll"],
            env_extra={"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_p, 0, err_p)
        data_p = json.loads(out_p)
        self.assertEqual(data_p["roll"]["piracyRolls"], [6, 4])
        self.assertEqual(data_p["roll"]["piracyHits"], 1)

        # 4. New World `--roll` parses real VASSAL dice log -> [6, 4], total = 10 + 4 = 14
        rc_n, out_n, err_n = _run_his(
            ["--config", self.cfg_path, "--json", "new-world", "--roll", "--explorer", "Magellan"],
            env_extra={"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_n, 0, err_n)
        data_n = json.loads(out_n)
        self.assertEqual(data_n["rolls"][0]["dice"], [6, 4])
        self.assertEqual(data_n["rolls"][0]["total"], 14)

    def test_march_2merc_and_structured_blockers(self):
        # Clear unrest on Milan and give Turin to France so 2 French mercs can march cleanly
        for p in self.bridge.map_pieces:
            if p.get("id") in ("milan_hex", "milan_key"):
                p["properties"]["Unrest"] = "N"
        self.bridge.map_pieces.append(
            {"id": "turin_hex", "basicName": "Turin", "name": "N", "location": "Turin", "zone": "", "properties": {"Status": "4", "Unrest": "N"}}
        )

        # `2merc` must succeed as land unit movement (not rejected as naval)
        rc, out, err = _run_his(
            ["--config", self.cfg_path, "--json", "march", "Milan", "Turin", "--units", "2merc"],
            env_extra={"HIS_ROLE": "France"},
        )
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertEqual(data["blockers"], [])
        self.assertEqual(data["movingTotal"], 2)
        batch_reqs = [b for m, p, b in self.bridge.requests if m == "POST" and p == "/api/batch"]
        self.assertTrue(any(
            any(a.get("op") == "move" and a.get("pieceId") == "fr_2merc" and a.get("region") == "Turin" for a in (req.get("actions") or []))
            for req in batch_reqs
        ))

        # Structured `plan["blockers"]`: marching 6 units without a leader exceeds cap 4 -> rc=2
        rc_blk, _, err_blk = _run_his(
            ["--config", self.cfg_path, "march", "Milan", "Turin", "--units", "4reg,2merc"],
            env_extra={"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_blk, 2)
        self.assertIn("command cap", err_blk.lower())

    def test_track_uses_batch_property_op(self):
        self.bridge.pc_pieces.append(
            {"id": "tr_ger_nt", "basicName": "German New Testament", "name": "German New Testament", "zone": "New Testament", "location": "0", "properties": {}}
        )
        rc, out, err = _run_his(
            ["--config", self.cfg_path, "--json", "track", "german-nt", "+2"],
            env_extra={"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertEqual(data["newVal"], 2)
        batch_reqs = [b for m, p, b in self.bridge.requests if m == "POST" and p == "/api/batch"]
        self.assertTrue(batch_reqs)
        actions = batch_reqs[-1]["actions"]
        self.assertIn({"op": "property", "name": "GermanNTCP", "value": 2, "actor": "Protestant"}, actions)

    def test_no_namespace_forgery_across_cli_play_turn_advance_and_bootstrap(self):
        # Static hygiene assertions: 0 forged argparse.Namespace calls, 0 raw tmux subprocess calls in commands/
        py_files = [os.path.join(_SCRIPT_DIR, "his.py")]
        for root, _, names in os.walk(os.path.join(_SCRIPT_DIR, "his_cli")):
            for nm in names:
                if nm.endswith(".py"):
                    py_files.append(os.path.join(root, nm))
        for fp in py_files:
            with open(fp, encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn("argparse.Namespace(", src, f"Unexpected argparse.Namespace forgery in {fp}")
            if os.path.sep + "commands" + os.path.sep in fp:
                self.assertNotIn('subprocess.run(["tmux"', src, f"Raw tmux subprocess in {fp}")

        # 1. `play --react` direct call (HOLD then ALL CLEAR execution)
        self.bridge.france_hand.append({
            "id": "card_zapolya",
            "name": "John Zapolya",
            "basicName": "John Zapolya",
            "properties": {"CP": "3", "Home": "0", "Card": "1"},
            "cardText": "Add 4 Ottoman regulars in Buda.",
            "commands": [{"name": "Play for CP", "enabled": True}, {"name": "Play as Event", "enabled": True}],
        })
        self.bridge.eligible_sides = ["Protestant"]
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc_hold, out_hold, err_hold = _run_his(
                ["--config", self.cfg_path, "play", "John Zapolya", "--as", "event", "--react", "--announce", "Zapolya!"],
                env_extra={"HIS_ROLE": "France"},
            )
        self.assertEqual(rc_hold, 0, err_hold)
        self.assertIn("[HOLD]", out_hold)

        self.bridge.eligible_sides = []
        rc_go, out_go, err_go = _run_his(
            ["--config", self.cfg_path, "play", "Patron of the Arts", "--as", "event", "--react", "--announce", "Patron!"],
            env_extra={"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_go, 0, err_go)
        self.assertIn("[ALL CLEAR]", out_go)
        self.assertIn("France executed 'Play as Event'", out_go)

        # 2. `turn-advance --execute` calls `reset_panes` directly without Namespace forgery
        with mock.patch("his_cli.commands.orchestration.get_pane_command", return_value="claude"), \
             mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]), \
             mock.patch("his_cli.commands.orchestration.tag_tmux_panes", return_value=[]), \
             mock.patch("his_cli.commands.orchestration.time.sleep"):
            rc_ta, out_ta, err_ta = _run_his(
                ["--config", self.cfg_path, "turn-advance", "--to", "2", "--execute", "--no-checkpoint", "--summary", "Turn 2 start"],
                env_extra={"HIS_ROLE": "GM"},
            )
        self.assertEqual(rc_ta, 0, err_ta)
        self.assertIn("Pane reset + Turn 2 strategy update launched", out_ta)
        rt_ta = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt_ta["phase"], "card_draw")
        self.assertEqual((rt_ta.get("barriers") or {}).get("GM", {}).get("label"), "Turn 2 strategy")

        # 3. `bootstrap` calls `init_session` directly without Namespace forgery
        boot_dir = tempfile.TemporaryDirectory()
        self.addCleanup(boot_dir.cleanup)
        boot_cfg = os.path.join(boot_dir.name, ".his-session.json")
        cmd_calls = {"count": 0}

        def fake_run_tmux(*t_args, **kwargs):
            if t_args[:1] == ("list-panes",):
                return subprocess.CompletedProcess(["tmux", *t_args], 0, "his:2.1\nhis:2.2\nhis:2.3\nhis:2.4\nhis:2.5\n", "")
            if t_args[:1] == ("display-message",):
                fmt = t_args[-1]
                if "pane_id" in fmt:
                    return subprocess.CompletedProcess(["tmux", *t_args], 0, "%9", "")
                if "pane_current_command" in fmt:
                    cmd_calls["count"] += 1
                    return subprocess.CompletedProcess(["tmux", *t_args], 0, "zsh" if cmd_calls["count"] <= 5 else "claude", "")
                return subprocess.CompletedProcess(["tmux", *t_args], 0, "his:1.1", "")
            return subprocess.CompletedProcess(["tmux", *t_args], 0, "", "")

        with mock.patch("his_cli.infra.tmux.run_tmux", side_effect=fake_run_tmux), \
             mock.patch("his_cli.commands.orchestration.run_tmux", side_effect=fake_run_tmux), \
             mock.patch("his_cli.commands.orchestration.get_pane_command", return_value="zsh"), \
             mock.patch("his_cli.commands.orchestration.is_tui_ready", return_value=True), \
             mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]), \
             mock.patch("his_cli.commands.orchestration.time.sleep"):
            rc_boot, out_boot, err_boot = _run_his(
                [
                    "--config", boot_cfg,
                    "--url", self.bridge.url,
                    "bootstrap",
                    "--window", "his:2",
                    "--harness", "Ottoman=claude,England=agy,France=codex,Papacy=claude,Protestant=agy",
                    "--gm-pane", "his:1.1",
                    "--human", "Hapsburgs",
                    "--poll-ready",
                ],
                env_extra={"HIS_ROLE": "GM"},
            )
        self.assertEqual(rc_boot, 0, err_boot)
        self.assertIn("Bootstrapped and briefed 5 Power AIs", out_boot)
        with open(boot_cfg, encoding="utf-8") as f:
            boot_sess = json.load(f)
        self.assertEqual(boot_sess["humanPower"], "Hapsburgs")
        self.assertEqual(set(boot_sess["panes"].keys()), {"GM", "Ottoman", "England", "France", "Papacy", "Protestant"})
        boot_rt = bridge_common.load_runtime(boot_cfg, boot_sess)
        self.assertEqual((boot_rt.get("barriers") or {}).get("GM", {}).get("label"), "Turn 1 ready")

    def test_sort_stacks_aliases_flags_and_json(self):
        # 1. Power AI can call `./his sort-stacks` on default Map (not blocked by GM_ONLY_COMMANDS)
        rc1, out1, err1 = _run_his(
            ["--config", self.cfg_path, "sort-stacks"],
            env_extra={"HIS_ROLE": "France"},
        )
        self.assertEqual(rc1, 0, err1)
        self.assertIn("Sorted 2 stack(s) on 'Map'", out1)
        self.assertIn("consolidated=1, moved=5, chitGroups=1, chitsReduced=2", out1)
        self.assertNotIn("[DRY-RUN]", out1)
        reqs1 = [b for m, p, b in self.bridge.requests if m == "POST" and p == "/api/map/sort-stacks"]
        self.assertEqual(len(reqs1), 1)
        self.assertEqual(reqs1[0], {"map": "Map", "snap": True, "consolidate": True, "dryRun": False, "actor": "France"})

        # 2. `./his tidy Besancon,Paris Milan --dry-run --no-snap --no-consolidate` resolves canonical names & flags
        rc2, out2, err2 = _run_his(
            ["--config", self.cfg_path, "tidy", "Besancon,Paris", "Milan", "--dry-run", "--no-snap", "--no-consolidate"],
            env_extra={"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc2, 0, err2)
        self.assertTrue(out2.startswith("[DRY-RUN] Sorted 3 stack(s) on 'Map'"))
        self.assertIn("Besançon, Paris, Milan", out2)
        self.assertNotIn("chitGroups=", out2)
        reqs2 = [b for m, p, b in self.bridge.requests if m == "POST" and p == "/api/map/sort-stacks"]
        self.assertEqual(reqs2[-1], {
            "map": "Map",
            "snap": False,
            "consolidate": False,
            "dryRun": True,
            "actor": "GM",
            "spaces": ["Besançon", "Paris", "Milan"],
        })

        # 3. `--json` + `sort` alias + sea zone resolution + custom fallback
        rc3, out3, err3 = _run_his(
            ["--config", self.cfg_path, "--json", "sort", "Ionian Sea", "--map", "Map"],
            env_extra={"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc3, 0, err3)
        data3 = json.loads(out3)
        self.assertTrue(data3["ok"])
        self.assertEqual(data3["spaces"], ["Ionian Sea"])
        self.assertEqual(data3["sortedStacks"], 1)


class TestTier1And2AndPostHocValidation(unittest.TestCase):
    """Coverage for Tier 1 + Tier 2 commands and unified post-hoc validation."""

    def setUp(self):
        self.bridge = MockBridgeServer()
        self.bridge.map_pieces.append(
            {"id": "fr_paris_2reg", "basicName": "France 2", "name": "2 French regulars", "location": "Paris", "zone": "", "properties": {}}
        )
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
            "paneIds": {"GM": "%1", "Ottoman": "%2", "England": "%3", "France": "%4", "Papacy": "%5", "Protestant": "%6"},
            "harnesses": {"GM": "agy", "Ottoman": "agy", "England": "agy", "France": "agy", "Papacy": "agy", "Protestant": "agy"},
        }
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(self.session, f)
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "phase": "action",
            "consecutivePasses": 0,
            "impulsePassers": [],
            "watchRules": {},
            "barriers": {},
        })

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_deploy_spring_and_winter_with_posthoc_validation(self):
        # Spring Deployment during 'action' phase emits advisory Phase check WARN (does not hard-block)
        rc_ph, _, err_ph = _run_his(
            ["--config", self.cfg_path, "deploy", "Paris", "Dijon", "--units", "2reg"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_ph, 0)
        self.assertIn("WARN: Phase check", err_ph)

        # In 'spring' phase: legal Spring Deployment Paris -> Dijon (1-hop friendly road, 2/4 cap)
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.set_active_power(rt, "France", phase="spring")
        )
        rc, out, err = _run_his(
            ["--config", self.cfg_path, "deploy", "Paris", "Dijon", "--units", "2reg"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("Spring Deployment France: Paris -> Dijon", out)
        self.assertNotIn("[VALIDATION VIOLATION]", out)

        # Illegal Spring Deployment from non-capital (Dijon) -> BLOCKED for Power AI, GM still executes with violation
        self.bridge.map_pieces.append(
            {"id": "fr_dij", "basicName": "France 2", "name": "2 French regulars", "location": "Dijon", "zone": "", "properties": {}}
        )
        rc2_blk, _, err2_blk = _run_his(
            ["--config", self.cfg_path, "deploy", "Dijon", "Lyon", "--units", "2reg"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc2_blk, 2)
        self.assertIn("friendly capital", err2_blk)

        rc2, out2, err2 = _run_his(
            ["--config", self.cfg_path, "deploy", "Dijon", "Lyon", "--units", "2reg", "--power", "France"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc2, 0, err2)
        self.assertIn("[VALIDATION VIOLATION]", out2)
        self.assertIn("friendly capital", out2)

        # Winter return into unfortified space (St. Dizier) -> BLOCKED for Power AI, GM executes with violation
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.transition_runtime_phase(rt, "winter")
        )
        rc3_blk, _, err3_blk = _run_his(
            ["--config", self.cfg_path, "deploy", "Dijon", "St. Dizier", "--units", "2reg", "--winter"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc3_blk, 2)
        self.assertIn("NOT fortified", err3_blk)

        rc3, out3, err3 = _run_his(
            ["--config", self.cfg_path, "deploy", "Dijon", "St. Dizier", "--units", "2reg", "--winter", "--power", "France"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc3, 0, err3)
        self.assertIn("[VALIDATION VIOLATION]", out3)
        self.assertIn("NOT fortified", out3)

    def test_build_cp_and_raw_move_adjust_flip_posthoc_validation(self):
        # Seed impulse card with 3 CP budget for France
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.record_impulse_card(rt, "France", "Test Card", 3)
        )
        # 1. Legal build: 1 regular (2 CP) + 1 merc (1 CP) = 3/3 CP -> clean (no violation footer)
        rc, out, err = _run_his(
            ["--config", self.cfg_path, "build", "Paris", "--units", "1reg,1merc"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("Built France at Paris", out)
        self.assertIn("3 CP", out)
        self.assertNotIn("[VALIDATION VIOLATION]", out)
        self.assertNotIn("Validation: OK", out)

        # 2. Second build pushing CP to 5/3 emits advisory Rule 11 CP check WARN (does not hard-block)
        rc2, _, err2 = _run_his(
            ["--config", self.cfg_path, "build", "Paris", "--units", "1reg"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc2, 0)
        self.assertIn("WARN: Rule 11 CP check", err2)

        # 3. Raw `./his move` and `./his adjust +1` execute cleanly for Power AI without noisy post-hoc footers
        rc3, out3, err3 = _run_his(
            ["--config", self.cfg_path, "move", "fr_paris_2reg", "--to", "Calais"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc3, 0, err3)
        self.assertNotIn("[VALIDATION VIOLATION]", out3)

        rc4, out4, err4 = _run_his(
            ["--config", self.cfg_path, "adjust", "Vienna", "--type", "regular", "--delta", "+1"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc4, 0, err4)
        self.assertNotIn("[VALIDATION VIOLATION]", out4)

        # 4. `./his flip` giving Protestant political control pre-SL -> advisory Rule 21.6 WARN without --force, silent with --force
        self.bridge.global_props["SLeague"] = "no"
        self.bridge.map_pieces.append(
            {"id": "hex_worms", "basicName": "", "name": "N", "location": "Worms", "zone": "", "properties": {"Status": "2", "Unrest": "N"}}
        )
        rc5_warn, _, err5_warn = _run_his(
            ["--config", self.cfg_path, "flip", "Worms", "--control", "Protestant"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc5_warn, 0, err5_warn)
        self.assertIn("Rule 21.6", err5_warn)

        rc5, out5, err5 = _run_his(
            ["--config", self.cfg_path, "flip", "Worms", "--control", "Protestant", "--force"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc5, 0, err5)
        self.assertIn("controller -> Protestant", out5)
        self.assertNotIn("Rule 21.6", err5)

        # 6. Regression: `./his march --units 1merc` works cleanly with `--free` (0 CP) AND with CP budget for Power AI!
        self.bridge.map_pieces.append(
            {"id": "fr_1merc", "basicName": "France 1", "name": "1 French mercenary", "location": "Paris", "zone": "", "properties": {}}
        )
        rc6_free, out6_free, err6_free = _run_his(
            ["--config", self.cfg_path, "march", "Paris", "Dijon", "--units", "1merc", "--free"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc6_free, 0, err6_free)
        self.assertIn("Marched France: Paris -> Dijon", out6_free)

        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.record_impulse_card(rt, "France", "Fresh Card", 4)
        )
        rc6, out6, err6 = _run_his(
            ["--config", self.cfg_path, "march", "Paris", "Dijon", "--units", "1merc"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc6, 0, err6)
        self.assertIn("Marched France: Paris -> Dijon", out6)

    def test_new_world_launch_and_riches(self):
        self.bridge.map_pieces.extend([
            {
                "id": "nw_spawner",
                "basicName": "Crossing Atlantic",
                "name": "Crossing Atlantic",
                "zone": "Crossing Atlantic",
                "location": "Crossing Atlantic",
                "commands": [
                    {"name": "French Exploration (Uncharted)"},
                    {"name": "French Exploration (Charted)"},
                    {"name": "Hapsburg Conquest"},
                ],
            },
            {"id": "exp_cart", "basicName": "Cartier", "name": "Cartier", "location": "Corunna", "zone": "", "properties": {"Nationality": "French"}},
            {"id": "exp_verr", "basicName": "Verrazano", "name": "Verrazano", "location": "Corunna", "zone": "", "properties": {"Nationality": "French"}},
            {"id": "exp_rob", "basicName": "Roberval", "name": "Roberval", "location": "Corunna", "zone": "", "properties": {"Nationality": "French"}},
            {"id": "col_mont", "basicName": "Montreal", "name": "Montreal", "location": "Corunna", "zone": "", "properties": {}},
            {"id": "conq_fc1", "basicName": "French Conquest", "name": "French Conquest", "location": "Corunna", "zone": "", "properties": {}},
            {"id": "maya_act", "basicName": "Maya", "name": "Maya", "zone": "New World Conquests", "location": "New World Conquests", "commands": [{"name": "Depleted"}]},
            {"id": "raider_fr", "basicName": "French Raider", "name": "French Raider", "zone": "Galleons", "location": "Galleons", "properties": {"Nationality": "French"}},
        ])
        self.bridge.global_props["MayaConquered"] = "Hapsburg"

        # 1. Launch Exploration (3/3 explorers still in Corunna -> auto-detects Uncharted!)
        rc, out, err = _run_his(["--config", self.cfg_path, "new-world", "--launch", "explore"], {"HIS_ROLE": "France"})
        self.assertEqual(rc, 0, err)
        self.assertIn("French Exploration (Uncharted)", out)
        self.assertNotIn("[VALIDATION VIOLATION]", out)

        # 2. Launch Colonize (moves Montreal -> Crossing Atlantic, 3 CP)
        rc2, out2, err2 = _run_his(["--config", self.cfg_path, "new-world", "--launch", "colonize"], {"HIS_ROLE": "France"})
        self.assertEqual(rc2, 0, err2)
        self.assertIn("Montreal", out2)
        self.assertIn("3 CP", out2)

        # 3. Launch Conquer (moves French Conquest counter -> Crossing Atlantic, 4 CP)
        rc3, out3, err3 = _run_his(["--config", self.cfg_path, "new-world", "--launch", "conquer"], {"HIS_ROLE": "France"})
        self.assertEqual(rc3, 0, err3)
        self.assertIn("French Conquest", out3)
        self.assertIn("4 CP", out3)

        # 4. Phase 2 New World Riches + Raider check (mock rolls [6,4]=10 -> Card; Raider rolls 6 -> Card STOLEN!)
        rc4, out4, err4 = _run_his(["--config", self.cfg_path, "new-world", "--riches"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc4, 0, err4)
        self.assertIn("[Maya] Hapsburgs Maya", out4)
        self.assertIn("Card STOLEN!", out4)
        self.assertIn("./his draw 1 --to France", out4)

    def test_parallel_ai_react_during_human_escalation(self):
        # Case A: 0 eligible AI cards -> GM gets ALL CLEAR inline, no barrier created
        self.bridge.eligible_sides = []
        sent_a = []
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda d, **kw: (sent_a.extend(d), [])[1]):
            rc, out, err = _run_his(
                ["--config", self.cfg_path, "react", "--trigger", "field_battle_step1", "--to", "Hapsburgs", "--label", "France -> Genoa"],
                {"HIS_ROLE": "France"},
            )
        self.assertEqual(rc, 0, err)
        self.assertIn("[ESCALATED TO GM]", out)
        self.assertTrue(any(r == "GM" and "AI responses: ALL CLEAR" in m for r, _, m in sent_a))
        rt_a = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt_a.get("barriers"), {})

        # Case B: England holds an eligible Response card -> GM-owned barrier opened, zero leak to France!
        self.bridge.eligible_sides = ["England"]
        sent_b = []
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda d, **kw: (sent_b.extend(d), [])[1]):
            rc2, out2, err2 = _run_his(
                ["--config", self.cfg_path, "react", "--trigger", "field_battle_step1", "--to", "Hapsburgs", "--label", "France -> Genoa 2"],
                {"HIS_ROLE": "France"},
            )
        self.assertEqual(rc2, 0, err2)
        self.assertNotIn("England", out2)  # zero fog-of-war leak to France!
        self.assertTrue(any(r == "England" and "--to GM" in m for r, _, m in sent_b))
        self.assertTrue(any(r == "GM" and "Parallel AI gate opened" in m for r, _, m in sent_b))
        rt_b = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertIn("GM", rt_b.get("barriers") or {})
        self.assertNotIn("France", rt_b.get("barriers") or {})

    def test_intercept_avoid_leader_badges_and_table_leaders(self):
        # Add Francis I to Paris so badge & battle rating +1 are exercised
        self.bridge.map_pieces.append(
            {"id": "ldr_francis", "basicName": "Francis I", "name": "Francis I", "location": "Paris", "zone": "", "properties": {"Type": "Army Leader"}}
        )
        rc_tbl, out_tbl, err_tbl = _run_his(["--config", self.cfg_path, "table", "leaders"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_tbl, 0, err_tbl)
        self.assertIn("Suleiman", out_tbl)
        self.assertIn("Barbarossa", out_tbl)

        rc_sp, out_sp, err_sp = _run_his(["--config", self.cfg_path, "space", "Paris"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_sp, 0, err_sp)
        self.assertIn("Francis I[B1/C8]", out_sp)

        # Interception Paris -> Dijon with --roll (mock dice [6,4]=10 + B1 = 11 >= 9 -> SUCCESS & MOVED!)
        rc_ic, out_ic, err_ic = _run_his(
            ["--config", self.cfg_path, "intercept", "Paris", "Dijon", "--roll"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_ic, 0, err_ic)
        self.assertIn("battle=+1", out_ic)
        self.assertIn("SUCCESS! [MOVED IN VASSAL]", out_ic)
        self.assertNotIn("[VALIDATION VIOLATION]", out_ic)

        # Avoid Battle into attacker_origin -> flags post-hoc Rule 13.3 violation!
        rc_av, out_av, err_av = _run_his(
            ["--config", self.cfg_path, "avoid", "Paris", "Dijon", "--attacker-origin", "Dijon"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_av, 0, err_av)
        self.assertIn("[VALIDATION VIOLATION]", out_av)
        self.assertIn("space the attacker moved from", out_av)

    def test_debater_chateau_pregnancy_and_sitrep_turn_start(self):
        self.bridge.religion_pieces = [
            {"id": "deb_bucer", "basicName": "Bucer", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "2", "Religion": "Lutheran", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}, {"name": "Burned at the Stake!"}]},
            {"id": "deb_eck", "basicName": "Eck", "name": "Committed", "location": "Catholic Uncommitted", "properties": {"DebateVal": "3", "Religion": "Catholic", "Commitment": "Committed"}, "commands": [{"name": "Uncommit"}, {"name": "Disgraced!"}]},
            {"id": "deb_bull", "basicName": "Bullinger", "name": "Uncommitted", "location": "offboard", "properties": {"DebateVal": "2", "Religion": "Lutheran", "Commitment": "Uncommitted", "EntryTurn": "3"}, "commands": [{"name": "Return to Pool"}]},
            {"id": "deb_cran", "basicName": "Cranmer", "name": "Uncommitted", "location": "offboard", "properties": {"DebateVal": "3", "Religion": "Anglican", "Commitment": "Uncommitted", "EntryTurn": "4"}, "commands": [{"name": "Return to Pool"}]},
        ]
        # 1. Piece-ID-free debater --commit & GM --turn-setup 3
        rc_d1, out_d1, err_d1 = _run_his(["--config", self.cfg_path, "debater", "Bucer", "--commit"], {"HIS_ROLE": "Protestant"})
        self.assertEqual(rc_d1, 0, err_d1)
        self.assertIn("executed 'Commit'", out_d1)

        rc_d2, out_d2, err_d2 = _run_his(["--config", self.cfg_path, "debater", "--turn-setup", "3"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_d2, 0, err_d2)
        self.assertIn("Uncommitted: Eck", out_d2)
        self.assertIn("Entered:     Bullinger", out_d2)

        # Conditional Turn 4 Cranmer held offboard when HenryDivorced is unset
        rc_d3, out_d3, err_d3 = _run_his(["--config", self.cfg_path, "debater", "--turn-setup", "4", "--dry-run"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_d3, 0, err_d3)
        self.assertIn("Conditional (held offboard): Cranmer", out_d3)

        # 2. Chateau Table: Francis I @ Paris, Milan controlled by France (+2) -> mock 1d6=[6] + 2 = 8 -> +1 VP!
        self.bridge.map_pieces.extend([
            {"id": "ldr_fr", "basicName": "Francis I", "name": "Francis I", "location": "Paris", "zone": "", "properties": {"Type": "Army Leader"}},
            {"id": "key_milan", "basicName": "French Key", "name": "N", "location": "Milan", "zone": "", "properties": {"Power": "France", "Religion": "1", "Unrest": "N"}},
        ])
        self.bridge.pc_pieces.append(
            {"id": "ch_vp", "basicName": "Chateaux VP", "name": "Chateaux VP", "zone": "French Chateaux", "location": "1C", "commands": [{"name": "Add VP"}]}
        )
        rc_ch, out_ch, err_ch = _run_his(["--config", self.cfg_path, "chateau", "--roll"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_ch, 0, err_ch)
        self.assertIn("+2 — Milan controlled by France", out_ch)
        self.assertIn("[ChateauxVP UPDATED]", out_ch)

        # 3. Pregnancy Chart: Jane Seymour (+1), Pregnancy5 occupied -> mock 1d6=[4]+1=5 bumps UP to Line 6 (Healthy Edward)!
        self.bridge.global_props["Pregnancy5"] = "1"
        self.bridge.pc_pieces.extend([
            {"id": "ms_tok", "basicName": "Henry's Marital Status", "name": "Henry's Marital Status", "zone": "Henry's Marital Status", "location": "married to Jane Seymour"},
            {"id": "w_jane", "basicName": "Jane Seymour", "name": "Jane Seymour", "zone": "Henry's Marital Status", "location": "marries Jane Seymour", "properties": {"Wife": "1"}, "commands": [{"name": "5: Sickly Edward"}, {"name": "6: Healthy Edward"}]},
        ])
        # Mock dice returns [6, 4] -> rawDie=6 -> +1=7 -> clamped Line 6; also unit-test bump-up directly!
        rc_pr, out_pr, err_pr = _run_his(["--config", self.cfg_path, "pregnancy", "--roll"], {"HIS_ROLE": "England"})
        self.assertEqual(rc_pr, 0, err_pr)
        self.assertIn("Jane Seymour bonus: +1", out_pr)
        self.assertIn("Line 6", out_pr)
        self.assertIn("[APPLIED IN VASSAL]", out_pr)

        pplan = {"wife": {"id": "w_jane", "commands": ["5: Sickly Edward", "6: Healthy Edward"]}, "janeBonus": 1, "occupiedSlots": [5], "chart": []}
        ev_bump = board.evaluate_pregnancy_roll(4, pplan)
        self.assertEqual(ev_bump["bumpedFrom"], 5)
        self.assertEqual(ev_bump["resolvedSlot"], 6)
        self.assertEqual(ev_bump["command"], "6: Healthy Edward")

        # 4. sitrep --turn-start bundles VP audit, Debaters, Discards & New World
        rc_ts, out_ts, err_ts = _run_his(["--config", self.cfg_path, "sitrep", "--turn-start"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_ts, 0, err_ts)
        self.assertIn("=== Turn-Start Bundle", out_ts)
        self.assertIn("VP Audit:", out_ts)
        self.assertIn("Debaters:", out_ts)
        self.assertIn("New World:", out_ts)


class TestWave3NavalRetreatTracksValidationAndAudit(unittest.TestCase):
    """Comprehensive tests for Wave 3: sea-zone snap fix, tracks, minor switch, naval combat/intercept/retreat, validators, log --audit, watcher/react, and docs."""

    def setUp(self):
        self.bridge = MockBridgeServer()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
            "paneIds": {"GM": "%1", "Ottoman": "%2", "England": "%3", "France": "%4", "Papacy": "%5", "Protestant": "%6"},
            "harnesses": {"GM": "claude", "Ottoman": "claude", "England": "agy", "France": "agy", "Papacy": "claude", "Protestant": "agy"},
        }
        bridge_common.atomic_write_json(self.cfg_path, self.session)
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "phase": "action",
            "consecutivePasses": 0,
            "impulsePassers": [],
            "watchRules": {},
            "barriers": {},
        })

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_sea_zone_snap_fix_open_water_coords_and_sail_destination(self):
        import math

        map_json = board.load_map_json()
        # All 14 seaZones open-water coordinates must sit >= 170px from any land space
        for sname, sz in map_json["seaZones"].items():
            min_d = min(math.hypot(sz["x"] - sv["x"], sz["y"] - sv["y"]) for sv in map_json["spaces"].values())
            self.assertGreaterEqual(min_d, 170.0, f"{sname} too close to port: {min_d:.1f}px")

        # sea_zone_move_payload returns open-water coords with snap=False
        aegean_pay = board.sea_zone_move_payload("Aegean Sea", map_json)
        self.assertEqual(aegean_pay, {"map": "Map", "x": 4450, "y": 2280, "snap": False})

        # build_destination_payload in his.py uses sea_zone_move_payload for sea zones
        self.assertEqual(his.build_destination_payload("Aegean Sea", "Map", False), aegean_pay)
        self.assertEqual(his.build_destination_payload("Aegean Sea", "Map", True), aegean_pay)

        # Ottoman 4 squadrons at Aegean Sea VASSAL center (4532, 2446) even with location='Athens', zone=''
        # must decode into sea_pieces['Aegean Sea'], NOT decoded['Athens']['navalUnits'];
        # off-board Turn Track Barbarossa (3900, 3000) must NOT falsely decode into any sea zone.
        live_map = {
            "pieces": [
                {"id": "ath_key", "basicName": "Ottoman Key", "name": "N", "location": "Athens", "zone": "", "x": 4467, "y": 2475, "properties": {"Power": "Ottoman", "Religion": "3", "Unrest": "N"}},
                {"id": "ot_sq1", "basicName": "Ottoman squadron", "name": "None", "location": "Athens", "zone": "", "x": 4532, "y": 2446, "properties": {"ShipType": "Ottoman squadron"}},
                {"id": "ot_sq2", "basicName": "Ottoman squadron", "name": "None", "location": "Aegean Sea", "zone": "Aegean Sea", "x": 4532, "y": 2446, "properties": {"ShipType": "Ottoman squadron"}},
                {"id": "off_barb", "basicName": "Barbarossa", "name": "Barbarossa", "location": "Candia", "zone": "", "x": 3900, "y": 3000, "properties": {"Type": "Naval Leader"}},
                {"id": "ist_sq", "basicName": "Ottoman squadron", "name": "None", "location": "Istanbul", "zone": "", "x": 4892, "y": 2014, "properties": {"ShipType": "Ottoman squadron"}},
            ]
        }
        decoded, sea_pieces = board.decode_spaces(live_map, map_json)
        self.assertEqual(decoded["Athens"]["navalUnits"], [])
        self.assertEqual({p["id"] for p in sea_pieces["Aegean Sea"]}, {"ot_sq1", "ot_sq2"})
        for sz_list in sea_pieces.values():
            self.assertNotIn("off_barb", [p["id"] for p in sz_list])

        # plan_sail from Istanbul -> Aegean Sea emits open-water x/y/snap=False payload
        sail_plan = board.plan_sail(live_map, map_json, "Ottoman", "Istanbul", "Aegean Sea", count=1)
        self.assertEqual(sail_plan["actions"][0]["x"], 4450)
        self.assertEqual(sail_plan["actions"][0]["y"], 2280)
        self.assertFalse(sail_plan["actions"][0]["snap"])

    def test_track_zone_disambiguation_stpeters_rollover_cp_and_validation(self):
        self.bridge.pc_pieces.extend([
            {"id": "pc_gb", "basicName": "German Bible", "name": "German Bible", "zone": "New Testament", "location": "0", "properties": {}},
            {"id": "pc_gnt", "basicName": "German New Testament", "name": "German New Testament", "zone": "New Testament", "location": "5", "properties": {}},
            {"id": "pc_sp_cp", "basicName": "St. Peter's CP", "name": "St. Peter's CP", "zone": "Papacy St Peter's", "location": "Papacy St Peter's", "properties": {}},
            {"id": "pc_sp_vp", "basicName": "St. Peter's VP", "name": "St. Peter's VP", "zone": "Papacy St Peter's", "location": "Papacy St Peter's", "properties": {}},
        ])
        self.bridge.global_props["GermanBibleCP"] = "0"
        self.bridge.global_props["GermanNTCP"] = "5"
        self.bridge.global_props["StPetersCP"] = "2"
        self.bridge.global_props["StPetersVP"] = "1"

        # 1. Seed Protestant impulse 4 CP: advancing german-bible before german-nt=6/6 is BLOCKED (Rule 18.1)!
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.record_impulse_card(rt, "Protestant", "Here I Stand", 4)
        )
        rc_pre, _, err_pre = _run_his(["--config", self.cfg_path, "track", "german-bible", "+1"], {"HIS_ROLE": "Protestant"})
        self.assertEqual(rc_pre, 2)
        self.assertIn("German New Testament", err_pre)

        # 2. Complete German New Testament (5 -> 6/6) -> completion banner + unlocks 6 German refo attempts
        rc_nt, out_nt, err_nt = _run_his(["--config", self.cfg_path, "track", "german-nt", "+1"], {"HIS_ROLE": "Protestant"})
        self.assertEqual(rc_nt, 0, err_nt)
        self.assertIn("German New Testament COMPLETE (6/6)", out_nt)
        self.assertNotIn("[VALIDATION VIOLATION]", out_nt)

        # Now that GermanNTCP == 6, translate german-bible +1 -> uses Bibles zone (y=500, NOT New Testament y=200!)
        self.bridge.global_props["GermanNTCP"] = "6"
        rc, out, err = _run_his(["--config", self.cfg_path, "track", "german-bible", "+1", "--json"], {"HIS_ROLE": "Protestant"})
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertTrue(data["validation"]["ok"])
        batch_reqs = [b for m, p, b in self.bridge.requests if m == "POST" and p == "/api/batch"]
        self.assertTrue(batch_reqs)
        batch_actions = batch_reqs[-1]["actions"]
        move_reqs = [a for a in batch_actions if a.get("op") == "move"]
        self.assertTrue(move_reqs)
        self.assertEqual(move_reqs[-1]["zone"], "Bibles")
        self.assertEqual(move_reqs[-1]["y"], 500)
        self.assertFalse(move_reqs[-1]["snap"])
        self.assertIn({"op": "property", "name": "GermanBibleCP", "value": 1, "actor": "Protestant"}, batch_actions)
        self.assertEqual(data["cpCost"], 1)

        # 3. St. Peter's 5 CP -> +1 VP rollover: overspending 3 > 2 CP budget emits advisory WARN
        self.bridge.requests.clear()
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.record_impulse_card(rt, "Papacy", "Test Card", 2)
        )
        rc_sp_blk, _, err_sp_blk = _run_his(["--config", self.cfg_path, "track", "stpeters-cp", "+3"], {"HIS_ROLE": "Papacy"})
        self.assertEqual(rc_sp_blk, 0)
        self.assertIn("WARN: Rule 11 CP check", err_sp_blk)

        # With sufficient 4 CP budget on a fresh impulse, cur=2 + 3 rolls over cleanly (2x Remove CP + 1x Add VP; VP 1 -> 2)
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Papacy"),
                bridge_common.record_impulse_card(rt, "Papacy", "Papal Card", 4),
            ),
        )
        rc_sp, out_sp, err_sp = _run_his(["--config", self.cfg_path, "track", "stpeters-cp", "+3", "--json"], {"HIS_ROLE": "Papacy"})
        self.assertEqual(rc_sp, 0, err_sp)
        sp_data = json.loads(out_sp)
        self.assertEqual(sp_data["curVal"], 2)
        self.assertEqual(sp_data["newVal"], 0)
        self.assertEqual(sp_data["rollover"], {"vpGain": 1, "curVP": 1, "newVP": 2})
        batch_sp = [b for m, p, b in self.bridge.requests if m == "POST" and p == "/api/batch"]
        self.assertTrue(batch_sp)
        cmds = [(a["pieceId"], a["command"]) for a in batch_sp[-1]["actions"] if a.get("op") == "command"]
        self.assertEqual(cmds.count(("pc_sp_cp", "Remove CP")), 2)
        self.assertEqual(cmds.count(("pc_sp_vp", "Add VP")), 1)
        self.assertTrue(sp_data["validation"]["ok"])

        # 4. --free works for Power AI too (skips CP ledger debit)
        self.bridge.requests.clear()
        rc_fr_ai, out_fr_ai, err_fr_ai = _run_his(["--config", self.cfg_path, "track", "stpeters-cp", "+3", "--free", "--dry-run", "--json"], {"HIS_ROLE": "Papacy"})
        self.assertEqual(rc_fr_ai, 0, err_fr_ai)
        self.assertEqual(json.loads(out_fr_ai)["cpCost"], 0)

    def test_activate_minor_switches_existing_ally_and_transfers_spaces(self):
        # Genoa & Bastia currently controlled by France via Allied marker in 'France and Genoa'
        self.bridge.map_pieces.extend([
            {"id": "allied_fr_gen", "basicName": "Allied", "name": "Allied", "location": "France and Genoa", "zone": "MajorPowerDiplomacy", "x": 100, "y": 100},
            {"id": "genoa_hex", "basicName": "", "name": "N", "location": "Genoa", "zone": "", "x": 2743, "y": 1732, "properties": {"Status": "1", "Unrest": "N"}},
            {"id": "genoa_key", "basicName": "French Key", "name": "N", "location": "Genoa", "zone": "", "x": 2743, "y": 1732, "properties": {"Power": "France", "Religion": "1", "Unrest": "N"}},
            {"id": "bastia_hex", "basicName": "", "name": "N", "location": "Bastia", "zone": "", "x": 2722, "y": 2033, "properties": {"Status": "4", "Unrest": "N"}},
        ])
        rc, out, err = _run_his(
            ["--config", self.cfg_path, "activate-minor", "Genoa", "--by", "Hapsburgs", "--json"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertEqual(data["prevAllies"], ["France"])
        self.assertTrue(data["validation"]["ok"])
        actions = data["actions"]
        self.assertTrue(any(a["op"] == "delete" and a["pieceId"] == "allied_fr_gen" for a in actions))
        self.assertTrue(any(a["op"] == "spawn" and a["slot"] == "Allied" and a["region"] == "Hapsburgs and Genoa" for a in actions))
        self.assertTrue(any(a["op"] == "move" and a["pieceId"] == "hkey_card1" and a["region"] == "Genoa" for a in actions))
        self.assertTrue(any(a["op"] == "command" and a["pieceId"] == "bastia_hex" and a["command"] == "Hapsburg" for a in actions))

        # Direct At War marker with inactive minor still triggers Rule 9.2 / 22.2 pre-execution block for Power AI
        self.bridge.map_pieces.append(
            {"id": "war_es", "basicName": "At War", "name": "At War", "location": "England and Scotland", "zone": "MajorPowerDiplomacy"}
        )
        rc_dw, _, err_dw = _run_his(
            ["--config", self.cfg_path, "activate-minor", "Scotland", "--by", "England"],
            {"HIS_ROLE": "England"},
        )
        self.assertEqual(rc_dw, 2)
        self.assertIn("directly At War", err_dw)

    def test_naval_combat_intercept_avoid_and_land_naval_retreat(self):
        map_json = board.load_map_json()
        # Setup Aegean Sea battle: Ottoman (Barbarossa[B2], 2 sqdn, 1 cor = 2+4+1 = 7d) vs Hapsburgs + Genoa (Doria[B2], 1 hap sqdn, 1 gen sqdn = 2+4 = 6d)
        self.bridge.map_pieces.extend([
            {"id": "allied_hap_gen", "basicName": "Allied", "name": "Allied", "location": "Hapsburgs and Genoa", "zone": "MajorPowerDiplomacy"},
            {"id": "war_oh", "basicName": "At War", "name": "At War", "location": "Ottoman and Hapsburgs", "zone": "MajorPowerDiplomacy"},
            {"id": "war_og", "basicName": "At War", "name": "At War", "location": "Ottoman and Genoa", "zone": "MajorPowerDiplomacy"},
            {"id": "ot_s1", "basicName": "Ottoman squadron", "name": "None", "zone": "Aegean Sea", "location": "Aegean Sea", "x": 4450, "y": 2280},
            {"id": "ot_s2", "basicName": "Ottoman squadron", "name": "None", "zone": "Aegean Sea", "location": "Aegean Sea", "x": 4450, "y": 2280},
            {"id": "ot_c1", "basicName": "Ottoman corsair", "name": "None", "zone": "Aegean Sea", "location": "Aegean Sea", "x": 4450, "y": 2280},
            {"id": "ldr_barb", "basicName": "Barbarossa", "name": "Barbarossa", "zone": "Aegean Sea", "location": "Aegean Sea", "x": 4450, "y": 2280, "properties": {"Type": "Naval Leader"}},
            {"id": "hap_s1", "basicName": "Hapsburg squadron", "name": "None", "zone": "Aegean Sea", "location": "Aegean Sea", "x": 4450, "y": 2280},
            {"id": "gen_s1", "basicName": "Genoese squadron", "name": "None", "zone": "Aegean Sea", "location": "Aegean Sea", "x": 4450, "y": 2280},
            {"id": "ldr_doria", "basicName": "Andrea Doria", "name": "Andrea Doria", "zone": "Aegean Sea", "location": "Aegean Sea", "x": 4450, "y": 2280, "properties": {"Type": "Naval Leader"}},
            {"id": "ist_hex", "basicName": "", "name": "N", "location": "Istanbul", "x": 4892, "y": 2014, "properties": {"Status": "3", "Unrest": "N"}},
            # Hapsburg squadron in Ionian Sea for naval intercept test
            {"id": "hap_ion", "basicName": "Hapsburg squadron", "name": "None", "zone": "Ionian Sea", "location": "Ionian Sea", "x": 3880, "y": 2560},
        ])

        # 1. Rule 16.2 casualty breakdown checks
        self.assertEqual(board.compute_naval_casualties(2, 1, 3, is_loser=True), {"squadronsLost": 1, "corsairsLost": 1, "ignoredHits": 0})
        self.assertEqual(board.compute_naval_casualties(2, 0, 3, is_loser=True), {"squadronsLost": 2, "corsairsLost": 0, "ignoredHits": 0})
        self.assertEqual(board.compute_naval_casualties(2, 0, 3, is_loser=False), {"squadronsLost": 1, "corsairsLost": 0, "ignoredHits": 1})

        # 2. Naval battle CLI --roll --json (tie goes to defender!)
        self.bridge.dice_queue = [[6, 5, 1, 2, 3, 4, 1], [6, 5, 1, 2, 3, 4]]  # 2 hits vs 2 hits -> defender Hapsburgs wins!
        rc_nb, out_nb, err_nb = _run_his(["--config", self.cfg_path, "battle", "Aegean Sea", "--roll", "--json"], {"HIS_ROLE": "Ottoman"})
        self.assertEqual(rc_nb, 0, err_nb)
        nb = json.loads(out_nb)
        self.assertEqual(nb["attDice"], 7)
        self.assertEqual(nb["defDice"], 6)
        self.assertEqual(nb["defPortBonus"], 0)
        self.assertEqual(nb["roll"]["winner"], "Hapsburgs")
        self.assertEqual(nb["roll"]["attLosses"], {"squadronsLost": 1, "corsairsLost": 0, "ignoredHits": 0})
        self.assertTrue(nb["validation"]["ok"])

        # 3. Naval intercept from Ionian Sea -> Aegean Sea
        rc_ni, out_ni, err_ni = _run_his(
            ["--config", self.cfg_path, "intercept", "Ionian Sea", "Aegean Sea", "--power", "Hapsburgs", "--roll", "--json"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_ni, 0, err_ni)
        ni = json.loads(out_ni)
        self.assertEqual(ni["modeKind"], "naval")
        self.assertEqual(ni["needed2d6"], 9)
        self.assertTrue(ni["validation"]["ok"])
        self.assertEqual(ni["actions"][0]["x"], 4450)
        self.assertFalse(ni["actions"][0]["snap"])

        # 4. Naval avoid from Aegean Sea -> Ionian Sea fails validation (enemy-free check; actually Ionian Sea has no Ottoman, so check Atlantic Ocean w/ Doria!)
        av_bad = board.plan_intercept_or_avoid(
            {"pieces": self.bridge.map_pieces}, self.bridge.pool_pieces, map_json,
            "Ottoman", "Istanbul", "Aegean Sea", mode="avoid",
        )
        self.assertFalse(av_bad["validation"]["ok"])  # cannot avoid from port!
        av_med = board.plan_intercept_or_avoid(
            {"pieces": self.bridge.map_pieces + [{"id": "gen_atl", "basicName": "Genoese squadron", "name": "None", "zone": "Bay of Biscay", "location": "Bay of Biscay"}]},
            self.bridge.pool_pieces, map_json,
            "Hapsburgs", "Bay of Biscay", "Atlantic Ocean", mode="avoid",
        )
        self.assertFalse(av_med["validation"]["ok"])  # Genoese ships cannot enter Atlantic

        # 5. Naval retreat: partial naval retreat is BLOCKED (Rule 16.2); full retreat (--all) succeeds!
        rc_nr_blk, _, err_nr_blk = _run_his(
            ["--config", self.cfg_path, "retreat", "Aegean Sea", "Istanbul", "--units", "1sqdn", "--leaders", "Barbarossa"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_nr_blk, 2)
        self.assertIn("must retreat together", err_nr_blk)

        rc_nr, out_nr, err_nr = _run_his(
            ["--config", self.cfg_path, "retreat", "Aegean Sea", "Istanbul", "--all", "--json"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_nr, 0, err_nr)
        nr = json.loads(out_nr)
        self.assertEqual(nr["mode"], "naval")
        self.assertTrue(nr["validation"]["ok"])
        self.assertEqual(nr["leaders"], ["Barbarossa"])

        # 6. Land retreat: France retreats 2 of 4 regulars from Milan -> Pavia (adjacent, French-controlled; auto counter-split + Validation: OK),
        #    and retreating into unrest Turin catches Rule 14.1 violation!
        self.bridge.map_pieces.extend([
            {"id": "pavia_hex", "basicName": "", "name": "N", "location": "Pavia", "zone": "", "x": 2862, "y": 1599, "properties": {"Status": "4", "Unrest": "N"}},
            {"id": "turin_hex", "basicName": "", "name": "N", "location": "Turin", "zone": "", "x": 2610, "y": 1581, "properties": {"Status": "4", "Unrest": "Y"}},
        ])
        rc_lr, out_lr, err_lr = _run_his(
            ["--config", self.cfg_path, "retreat", "Milan", "Pavia", "--units", "2reg", "--json"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_lr, 0, err_lr)
        lr = json.loads(out_lr)
        self.assertEqual(lr["mode"], "land")
        self.assertTrue(lr["validation"]["ok"])
        self.assertTrue(lr["splitNotes"])

        # Retreat into unrest Turin -> Rule 14.1 violation!
        rc_bad, out_bad, err_bad = _run_his(
            ["--config", self.cfg_path, "retreat", "Milan", "Turin", "--units", "1reg", "--dry-run", "--json"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_bad, 0, err_bad)
        self.assertFalse(json.loads(out_bad)["validation"]["ok"])

    def test_remaining_posthoc_validators_across_all_verbs(self):
        # 1. cmd_play: discarding Home card is BLOCKED for Power AI; GM still executes with validation.ok=False
        rc_pl_ai, _, err_pl_ai = _run_his(
            ["--config", self.cfg_path, "play", "Patron of the Arts", "--as", "discard"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_pl_ai, 2)
        self.assertIn("Home card", err_pl_ai)

        rc_pl, out_pl, err_pl = _run_his(
            ["--config", self.cfg_path, "play", "Patron of the Arts", "--as", "discard", "--actor", "France", "--json"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_pl, 0, err_pl)
        pl = json.loads(out_pl)
        self.assertFalse(pl["validation"]["ok"])
        self.assertTrue(any("Home card" in v for v in pl["validation"]["violations"]))

        # 2. cmd_refo: Power AI auto-charges 2 CP bundle (emits advisory WARN on 1 CP budget); GM `--cp 2` records manual cpCost
        self.bridge.map_pieces.extend([
            {"id": "hex_leip2", "name": "N", "basicName": "", "location": "Leipzig", "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "hex_witt2", "name": "N", "basicName": "", "location": "Wittenberg", "properties": {"Status": "16", "Unrest": "N"}},
        ])
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.record_impulse_card(rt, "Protestant", "Test", 1)
        )
        rc_rf_ai, _, err_rf_ai = _run_his(
            ["--config", self.cfg_path, "refo", "Leipzig", "--roll"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_rf_ai, 0)
        self.assertIn("WARN: Rule 11 CP check", err_rf_ai)

        rc_rf, out_rf, err_rf = _run_his(
            ["--config", self.cfg_path, "refo", "Leipzig", "--roll", "--cp", "2", "--json"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_rf, 0, err_rf)
        rf = json.loads(out_rf)
        self.assertEqual(rf["cpCost"], 2)

        # 3. cmd_debate: stateful --draw charges 3 CP once, --resolve does NOT double-charge & auto-rolls Campeggio 1d6!
        self.bridge.religion_pieces = [
            {"id": "deb_camp", "basicName": "Campeggio", "name": "Uncommitted", "location": "Catholic Uncommitted", "properties": {"DebateVal": "2", "Religion": "Catholic", "Commitment": "Uncommitted"}},
            {"id": "deb_luth", "basicName": "Luther", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "4", "Religion": "Lutheran", "Commitment": "Uncommitted"}},
        ]
        self.bridge.eligible_sides = []
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.record_impulse_card(rt, "Papacy", "Papal Card", 4)
        )
        rc_dd, out_dd, err_dd = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "German", "--draw", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_dd, 0, err_dd)
        self.assertEqual(json.loads(out_dd)["cpCost"], 3)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["cpSpent"], 3)

        self.bridge.dice_queue = [[1, 1], [6, 6, 6, 5], [2]]  # Papacy Campeggio loses to Luther; auto-roll Campeggio 1d6=[2] (loss stands)
        rc_dr, out_dr, err_dr = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "German", "--resolve"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_dr, 0, err_dr)
        self.assertIn("Campeggio: 1d6=[2]", out_dr)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["cpSpent"], 3)  # not 6!

        # 4. cmd_assault: --json includes validation
        self.bridge.map_pieces.append(
            {"id": "haps_milan", "basicName": "Hapsburg 1", "name": "1 Hapsburg regular", "location": "Milan", "properties": {"Type": "1 Hapsburg regular"}}
        )
        rc_as, out_as, err_as = _run_his(["--config", self.cfg_path, "assault", "Milan", "--json"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_as, 0, err_as)
        self.assertIn("validation", json.loads(out_as))

        # 5. cmd_piracy: --json includes validation (0 corsairs -> Rule 16.4 violation)
        rc_pi, out_pi, err_pi = _run_his(["--config", self.cfg_path, "piracy", "Ionian Sea", "--target", "Hapsburgs", "--json"], {"HIS_ROLE": "Ottoman"})
        self.assertEqual(rc_pi, 0, err_pi)
        pi = json.loads(out_pi)
        self.assertFalse(pi["validation"]["ok"])

        # 6. cmd_diplo_mark: Papacy + Ottoman ally -> Rule 9.2 violation in --json
        rc_dm, out_dm, err_dm = _run_his(
            ["--config", self.cfg_path, "diplo-mark", "Papacy", "Ottoman", "--ally", "--dry-run", "--json"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_dm, 0, err_dm)
        dm = json.loads(out_dm)
        self.assertFalse(dm["validation"]["ok"])
        self.assertTrue(any("Papacy and Ottoman" in v for v in dm["validation"]["violations"]))

        # 7. cmd_flip --controller on Key space: --dry-run --json previews atomic Key capture
        rc_ck, out_ck, err_ck = _run_his(
            ["--config", self.cfg_path, "flip", "Milan", "--controller", "Hapsburgs", "--dry-run", "--json"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_ck, 0, err_ck)
        self.assertEqual(json.loads(out_ck)["space"], "Milan")

        # 8. cmd_flip --unrest clear: charges 1 CP (Rule 12.4) unless --free and runs Rule 12.4 validation
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.record_impulse_card(rt, "France", "Test Card", 3)
        )
        rc_fl, out_fl, err_fl = _run_his(
            ["--config", self.cfg_path, "flip", "Milan", "--unrest", "clear", "--json"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_fl, 0, err_fl)
        fl = json.loads(out_fl)
        self.assertEqual(fl["space"], "Milan")
        self.assertTrue(any("unrest -> OFF" in a for a in fl["actions"]))
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["cpSpent"], 1)

    def test_log_audit_grouping_and_vp_summary(self):
        self.bridge.log_entries = [
            {"seq": 10, "text": "* Protestant plays Here I Stand (5 CP)"},
            {"seq": 11, "text": "* [Protestant] Reformation at Leipzig — Protestant"},
            {"seq": 12, "text": "** Protestant rolls 3 d6: 6, 4, 2"},
            {"seq": 13, "text": "* [Papacy] Reformation at Leipzig — Papacy"},
            {"seq": 14, "text": "** Papacy rolls 2 d6: 3, 1"},
            {"seq": 15, "text": "* Leipzig reforms."},
            {"seq": 16, "text": "<Protestant> - @Ottoman [VALIDATION VIOLATION] test warning"},
        ]
        rc, out, err = _run_his(["--config", self.cfg_path, "log", "--audit", "--all", "--no-advance"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc, 0, err)
        self.assertIn("GM Baton-Chain Audit", out)
        self.assertIn("[1] Protestant (#10..#16, 7 line(s))", out)  # Papacy auto-defense kept inside Protestant group!
        self.assertIn("[FLAG]", out)
        self.assertIn("VP Audit Summary", out)

        rc_j, out_j, err_j = _run_his(["--config", self.cfg_path, "log", "--audit", "--all", "--no-advance", "--json"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_j, 0, err_j)
        rep = json.loads(out_j)
        self.assertEqual(len(rep["groups"]), 1)
        self.assertEqual(len(rep["flagged"]), 1)
        self.assertIn("vpAudit", rep)

    def test_orchestrator_react_hints_watcher_defaults_and_docs_size(self):
        # 1. Trigger-specific react hints
        self.assertIn('./his respond --card "Here I Stand"', orchestration._react_reply_hint("debate_german", True, "./his send --to GM"))
        self.assertIn("[COMBAT CARD]", orchestration._react_reply_hint("field_battle_combat", True, "./his send --to France"))
        self.assertIn("Professional Rowers", orchestration._react_reply_hint("naval_intercept", True, "./his send --to Ottoman"))
        self.assertIn("[INTERCEPT]", orchestration._react_reply_hint("naval_move", True, "./his send --to Ottoman"))
        self.assertIn("[COMBAT CARD]", orchestration._react_reply_hint("assault", True, "./his send --to France"))
        self.assertIn("[PASS IMPULSE]", orchestration._react_reply_hint("move", False, "./his send --to France"))

        # 2. Tightened chat_watcher defaults (30s / 45s / 8s) and prefix coverage
        default_cfg = chat_watcher.WatcherConfig(url=self.bridge.url, panes=self.session["panes"])
        self.assertEqual(default_cfg.react_nudge_sec, 30.0)
        self.assertEqual(default_cfg.escalate_after_sec, 45.0)
        self.assertIn("[react escalation", chat_watcher.HARNESS_MSG_PREFIXES)
        parsed = chat_watcher.build_arg_parser().parse_args([])
        self.assertEqual(parsed.react_nudge_sec, 30.0)
        self.assertEqual(parsed.escalate_after_sec, 45.0)

        # Dropped-Enter auto-recovery fires at age=9.0s (>= 8.0s)
        sup = chat_watcher.SessionSupervisor(default_cfg, self.cfg_path, lambda t, p: None)
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "barriers": {
                "Ottoman": {
                    "kind": "react",
                    "owner": "Ottoman",
                    "label": "test",
                    "pending": ["France"],
                    "order": ["France"],
                    "replies": {},
                    "createdAt": time.time() - 9.0,
                    "expiresAt": time.time() + 300.0,
                }
            },
        })
        with mock.patch("chat_watcher.extract_pane_prompt_draft", return_value="[REACT from Ottoman | test]"), \
             mock.patch("chat_watcher.run_tmux") as mock_run:
            sup.check_barrier_watchdog()
            mock_run.assert_called_once_with("send-keys", "-t", "test:2.3", "Enter")

        # 3. AGENTS.md < 20000 bytes and vassal-bridge/CLI.md exists
        root_dir = os.path.dirname(_SCRIPT_DIR)
        agents_path = os.path.join(root_dir, "AGENTS.md")
        cli_doc_path = os.path.join(_SCRIPT_DIR, "CLI.md")
        self.assertTrue(os.path.isfile(agents_path))
        self.assertTrue(os.path.isfile(cli_doc_path))
        self.assertLess(os.path.getsize(agents_path), 20000)


class TestWave2PyCliConsolidation(unittest.TestCase):
    """Regression tests for Wave 2 `his_cli/commands/` consolidation (military split, roll_vassal_dice, new-world)."""

    def setUp(self):
        self.bridge = MockBridgeServer()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
            "paneIds": {"GM": "%1", "Ottoman": "%2", "England": "%3", "France": "%4", "Papacy": "%5", "Protestant": "%6"},
            "harnesses": {"GM": "claude", "Ottoman": "claude", "England": "agy", "France": "agy", "Papacy": "claude", "Protestant": "agy"},
        }
        bridge_common.atomic_write_json(self.cfg_path, self.session)
        bridge_common.save_runtime_atomic(self.cfg_path, {"diplomacyOpen": False, "phase": "action", "barriers": {}})

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_military_subcommands_register_and_reexports_preserved(self):
        import argparse

        parser = his.build_parser()
        sub_action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
        choices = sub_action.choices

        military_cmds = (
            "march", "transport", "sail", "deploy", "build", "intercept", "avoid",
            "retreat", "battle", "assault", "piracy", "adjust",
        )
        action_cmds = (
            "play", "retrieve", "leader", "draw", "flip", "diplo-mark", "activate-minor",
            "track", "sort-stacks", "tidy", "sort", "command", "move", "spawn",
            "delete", "prop", "roll", "chat", "button", "debate", "debater",
            "chateau", "pregnancy",
        )
        self.assertNotIn("recruit", choices)
        self.assertNotIn("capture-key", choices)
        self.assertNotIn("purge-diplomacy", choices)
        self.assertNotIn("watch", choices)
        self.assertIn("respond", choices)
        self.assertEqual(choices["respond"].get_default("func").__module__, "his_cli.commands.orchestration")
        for name in military_cmds:
            self.assertIn(name, choices)
            self.assertEqual(choices[name].get_default("func").__module__, "his_cli.commands.military")
        for name in action_cmds:
            self.assertIn(name, choices)
            self.assertEqual(choices[name].get_default("func").__module__, "his_cli.commands.actions")

        self.assertIn("register_military_subcommands", his_commands.__all__)
        self.assertEqual(len(his_commands.__all__), len(set(his_commands.__all__)))
        self.assertEqual(len(his.__all__), len(set(his.__all__)))
        self.assertIs(his.build_destination_payload, his_commands.build_destination_payload)
        self.assertIs(his.build_destination_payload, his_commands.context.build_destination_payload)
        self.assertIs(his.build_destination_payload, his_commands.actions.build_destination_payload)
        self.assertIs(his.parse_dice_results, his_infra.parse_dice_results)

        for mod in ("context", "queries", "military", "actions", "gm", "orchestration"):
            proc = subprocess.run(
                [sys.executable, "-c", f"import sys; sys.path.insert(0, {_SCRIPT_DIR!r}); import his_cli.commands.{mod}"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_zero_raw_dice_roll_or_legacy_space_lookup_in_commands(self):
        cmd_dir = os.path.join(_SCRIPT_DIR, "his_cli", "commands")
        for fn in sorted(os.listdir(cmd_dir)):
            if not fn.endswith(".py"):
                continue
            fp = os.path.join(cmd_dir, fn)
            with open(fp, encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn("/api/dice/roll", src, f"Raw /api/dice/roll found in {fn}")
            self.assertNotIn("parse_dice_results", src, f"Raw parse_dice_results found in {fn}")
            self.assertNotIn("build_space_lookup", src, f"Legacy build_space_lookup found in {fn}")

        self.bridge.dice_queue = [[6, 3], [5]]
        rc, out, err = _run_his(
            ["--config", self.cfg_path, "--json", "roll", "France:2", "GM:1", "--label", "Siege", "--siege-artillery"],
            env_extra={"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc, 0, err)
        res = json.loads(out)
        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["dice"], [6, 3])
        self.assertEqual(res[0]["hits36"], 2)
        self.assertTrue(res[0]["newLogLines"])
        self.assertEqual(res[1]["dice"], [5])
        dice_reqs = [b for m, p, b in self.bridge.requests if m == "POST" and p == "/api/dice/roll"]
        self.assertEqual(
            dice_reqs,
            [
                {"actor": "France", "count": 2, "label": "Siege (France 2d6)"},
                {"actor": "GM", "count": 1, "label": "Siege (GM 1d6)"},
            ],
        )

    def test_new_world_helper_dispatch_and_circumnavigation(self):
        with mock.patch.object(gm_cmds, "_new_world_launch", return_value=0) as m_launch, \
             mock.patch.object(gm_cmds, "_new_world_riches", return_value=0) as m_riches, \
             mock.patch.object(gm_cmds, "_new_world_circumnavigate", return_value=0) as m_circ, \
             mock.patch.object(gm_cmds, "_new_world_status", return_value=0) as m_status:
            self.assertEqual(_run_his(["--config", self.cfg_path, "new-world", "--launch", "explore"], {"HIS_ROLE": "France"})[0], 0)
            self.assertEqual(_run_his(["--config", self.cfg_path, "new-world", "--riches"], {"HIS_ROLE": "GM"})[0], 0)
            self.assertEqual(_run_his(["--config", self.cfg_path, "new-world", "--circumnavigate", "Hapsburgs=Magellan"], {"HIS_ROLE": "GM"})[0], 0)
            self.assertEqual(_run_his(["--config", self.cfg_path, "new-world"], {"HIS_ROLE": "GM"})[0], 0)
            self.assertEqual(m_launch.call_count, 1)
            self.assertEqual(m_launch.call_args[0][4], "explore")
            self.assertEqual(m_riches.call_count, 1)
            self.assertEqual(m_circ.call_count, 1)
            self.assertEqual(m_circ.call_args[0][4], "Hapsburgs=Magellan")
            self.assertEqual(m_status.call_count, 1)

        # End-to-end circumnavigation roll routed through roll_vassal_dice
        self.bridge.dice_queue = [[6, 5]]
        rc_c, out_c, err_c = _run_his(
            ["--config", self.cfg_path, "--json", "new-world", "--circumnavigate", "Hapsburgs=Magellan"],
            env_extra={"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_c, 0, err_c)
        c_data = json.loads(out_c)
        self.assertEqual(c_data["type"], "circumnavigation")
        self.assertEqual(c_data["dice"], [6, 5])
        self.assertEqual(c_data["total"], 15)
        self.assertEqual(c_data["outcome"]["status"], "circumnavigated_card")


class TestBatonSummaryAccumulation(unittest.TestCase):
    """Tests for rolling 5-impulse baton summary accumulation across next, chat_watcher, send, sitrep, and phase transitions."""

    def setUp(self):
        self.bridge = MockBridgeServer()
        self.bridge.hand_counts = {
            "Ottoman": 4,
            "Hapsburgs": 5,
            "England": 4,
            "France": 4,
            "Papacy": 4,
            "Protestant": 4,
        }
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "savesDir": "saves",
            "memoryDir": os.path.join(self.tmpdir.name, "memories"),
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
            "paneIds": {
                "GM": "%1",
                "Ottoman": "%2",
                "England": "%3",
                "France": "%4",
                "Papacy": "%5",
                "Protestant": "%6",
            },
            "harnesses": {
                "GM": "agy",
                "Ottoman": "agy",
                "England": "agy",
                "France": "agy",
                "Papacy": "agy",
                "Protestant": "agy",
            },
        }
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(self.session, f)
        bridge_common.save_runtime_atomic(
            self.cfg_path,
            {
                "diplomacyOpen": False,
                "phase": "action",
                "consecutivePasses": 0,
                "impulsePassers": [],
                "batonHistory": [],
                "watchRules": {},
                "barriers": {},
            },
        )
        self.cfg = chat_watcher.WatcherConfig(
            url=self.bridge.url,
            panes=dict(self.session["panes"]),
            human_power="Hapsburgs",
        )

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_rolling_five_impulse_window_auto_skips_and_cleaning(self):
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        # Seed Ottoman impulse ledger to verify empty-summary fallback
        bridge_common.record_impulse_card(rt, "Ottoman", "#40 Janissaries", 4)
        bridge_common.record_impulse_cp(rt, "Ottoman", 3)

        r1 = bridge_common.advance_baton(
            rt, from_power="Ottoman", phase="action", passed=False, human_power="Hapsburgs", now=10.0
        )
        self.assertEqual(r1["summary"], "Played #40 Janissaries (3/4 CP)")
        self.assertEqual([e["power"] for e in r1["recentHistory"]], ["Ottoman"])

        # Duplicate trailing cue tail and redundant power prefix stripped cleanly
        r2 = bridge_common.advance_baton(
            rt,
            from_power="Hapsburgs",
            phase="action",
            passed=False,
            human_power="Hapsburgs",
            summary="Hapsburgs: Played #95 Sack of Rome (5 CP): Charles -> Modena. Your impulse! Your impulse!",
            now=20.0,
        )
        self.assertEqual(r2["summary"], "Played #95 Sack of Rome (5 CP): Charles -> Modena.")
        self.assertEqual([e["power"] for e in r2["recentHistory"]], ["Ottoman", "Hapsburgs"])

        # England acts, France has 0 cards -> auto-skipped and recorded as PASS (0 cards)
        counts = {"Ottoman": 3, "Hapsburgs": 4, "England": 2, "France": 0, "Papacy": 2, "Protestant": 2}
        r3 = bridge_common.advance_baton(
            rt,
            from_power="England",
            phase="action",
            passed=False,
            human_power="Hapsburgs",
            hand_counts=counts,
            summary="Played #97 Scots Raid (2 CP): Henry -> Boulogne",
            now=30.0,
        )
        self.assertEqual(r3["nextPower"], "Papacy")
        self.assertEqual(r3["skipped"], ["France"])
        self.assertEqual([e["power"] for e in r3["recentHistory"]], ["Ottoman", "Hapsburgs", "England", "France"])
        self.assertEqual(r3["recentHistory"][-1]["summary"], "PASS (0 cards)")
        self.assertTrue(r3["recentHistory"][-1]["autoSkipped"])

        # Papacy acts -> Protestant sees 5 impulses (Ottoman, Hapsburgs, England, France(skip), Papacy)
        r4 = bridge_common.advance_baton(
            rt,
            from_power="Papacy",
            phase="action",
            passed=False,
            human_power="Hapsburgs",
            hand_counts=counts,
            summary="Played #3 St. Peter's (+3 CP)",
            now=40.0,
        )
        self.assertEqual([e["power"] for e in r4["recentHistory"]], ["Ottoman", "Hapsburgs", "England", "France", "Papacy"])

        # Protestant acts -> Ottoman wakes up and sees strictly AFTER Ottoman's own last turn (5 impulses: Haps..Prot)
        r5 = bridge_common.advance_baton(
            rt,
            from_power="Protestant",
            phase="action",
            passed=False,
            human_power="Hapsburgs",
            hand_counts=counts,
            summary="Played #7 Here I Stand: reformed 3 spaces",
            now=50.0,
        )
        self.assertEqual(r5["nextPower"], "Ottoman")
        self.assertEqual(
            [e["power"] for e in r5["recentHistory"]],
            ["Hapsburgs", "England", "France", "Papacy", "Protestant"],
        )

        # If auto-skipped France later wakes up, its own autoSkipped entry must NOT truncate prior context
        france_view = bridge_common.get_recent_baton_history(rt, for_power="France", limit=5)
        self.assertEqual([e["power"] for e in france_view], ["Hapsburgs", "England", "France", "Papacy", "Protestant"])

    def test_cross_phase_continuity_and_phase_boundary_clearing(self):
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        # Spring Deployment: Ottoman -> Hapsburgs -> England -> France -> Papacy (phase ends)
        for p, s in (
            ("Ottoman", "Suleiman -> Belgrade"),
            ("Hapsburgs", "Alva -> Barcelona"),
            ("England", "Henry -> Calais"),
            ("France", "1m -> Rouen"),
            ("Papacy", "No spring moves"),
        ):
            res = bridge_common.advance_baton(
                rt, from_power=p, phase="spring", passed=False, human_power="Hapsburgs", summary=s
            )
        self.assertTrue(res["phaseEnded"])
        self.assertEqual(len(res["recentHistory"]), 5)

        # Ottoman starting Action Phase sees the 4 Spring Deployments after Ottoman's own Spring Deployment!
        ott_view = bridge_common.get_recent_baton_history(rt, for_power="Ottoman", limit=5)
        self.assertEqual([e["power"] for e in ott_view], ["Hapsburgs", "England", "France", "Papacy"])
        recap_txt = bridge_common.format_baton_recap(ott_view, current_phase="action")
        self.assertIn("[1] Hapsburgs (spring): Alva -> Barcelona", recap_txt)
        self.assertIn("[4] Papacy (spring): No spring moves", recap_txt)

        # Phase boundaries clear batonHistory cleanly
        bridge_common.transition_runtime_phase(rt, "diplomacy")
        self.assertEqual(rt["batonHistory"], [])

        bridge_common.record_baton_entry(rt, power="France", phase="action", summary="Test")
        bridge_common.transition_runtime_phase(rt, "winter")
        self.assertEqual(rt["batonHistory"], [])

        # Diet of Worms inside Action Phase does NOT wipe batonHistory
        bridge_common.record_baton_entry(rt, power="France", phase="action", summary="Before Diet")
        bridge_common.transition_runtime_phase(rt, "diet_of_worms")
        self.assertEqual(len(rt["batonHistory"]), 1)

    def test_next_chat_watcher_human_done_gm_send_and_sitrep(self):
        delivered_gm = []

        def fake_deliver(items, **kwargs):
            delivered_gm.extend(items)
            return []

        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=fake_deliver):
            # 1. Ottoman -> Human (1 impulse: crisp single-line GM handoff)
            rc, out, err = _run_his(
                ["--config", self.cfg_path, "next", "Played #1 Ottoman: Suleiman -> Buda"],
                {"HIS_ROLE": "Ottoman"},
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("Handed back to GM for Hapsburgs", out)
            self.assertIn("Played #1 Ottoman: Suleiman -> Buda", delivered_gm[-1][2])

            # 2. Human types bare `/done` in VASSAL chat -> auto-summarizes recent VASSAL engine lines!
            targets, formatted = chat_watcher.route_chat(
                101,
                "Hapsburgs",
                "/done",
                self.cfg,
                recent_engine_lines=[
                    "- Game Saved",
                    "* Hapsburgs plays #95 Sack of Rome (5 CP)",
                    "* Charles V moves Innsbruck -> Modena",
                ],
                config_path=self.cfg_path,
            )
            self.assertEqual(targets, [("GM", "test:1.1")])
            self.assertIn("FAST-PASSED @England", formatted)
            # The VASSAL chat message posted by fast-handoff stays single-impulse (no O(N^2) bloat!)
            chat_posts = [b["message"] for _, p, b in self.bridge.requests if p == "/api/chat"]
            eng_chat = chat_posts[-1]
            self.assertTrue(eng_chat.startswith("@England "))
            self.assertIn("Charles V moves Innsbruck -> Modena", eng_chat)
            self.assertNotIn("Suleiman -> Buda", eng_chat)

            # 3. chat_watcher routes that `@England` baton chat -> enriches tmux payload with BOTH Ottoman + Hapsburgs!
            eng_targets, eng_payload = chat_watcher.route_chat(
                102, "Hapsburgs", eng_chat, self.cfg, config_path=self.cfg_path
            )
            self.assertEqual(eng_targets, [("England", "test:2.2")])
            self.assertIn("Recent impulses (2):", eng_payload)
            self.assertIn("[1] Ottoman: Played #1 Ottoman: Suleiman -> Buda", eng_payload)
            self.assertIn("[2] Hapsburgs: Hapsburgs plays #95 Sack of Rome (5 CP); Charles V moves Innsbruck -> Modena", eng_payload)

            # Ordinary non-baton chat to @England does NOT get recap attached
            _, plain_payload = chat_watcher.route_chat(
                103, "France", "@England Nice move in Boulogne!", self.cfg, config_path=self.cfg_path
            )
            self.assertNotIn("Recent impulses", plain_payload)
            self.assertNotIn("Prior impulses", plain_payload)

            # 4. England -> France -> Papacy -> Protestant -> Ottoman -> Human (full 5-impulse chain!)
            for pwr, msg in (
                ("England", "Played #97 Scots Raid: Henry -> Boulogne"),
                ("France", "Played #41: built 2 mercs in Paris"),
                ("Papacy", "Played #3: St. Peter's +3 CP"),
                ("Protestant", "Played #7: reformed 3 spaces"),
            ):
                bridge_common.update_impulse_runtime(
                    self.cfg_path, self.session, lambda rt, p=pwr: bridge_common.record_impulse_card(rt, p, "Impulse Card", 3)
                )
                rc_n, out_n, err_n = _run_his(["--config", self.cfg_path, "next", msg], {"HIS_ROLE": pwr})
                self.assertEqual(rc_n, 0, err_n)
                self.assertIn("recap:", out_n)

            # Last VASSAL chat was Protestant -> @Ottoman; verify chat_watcher gives Ottoman all 5 preceding impulses!
            ott_chat = [b["message"] for _, p, b in self.bridge.requests if p == "/api/chat"][-1]
            self.assertTrue(ott_chat.startswith("@Ottoman "))
            self.assertNotIn("Boulogne", ott_chat)  # VASSAL chat stays lean
            ott_targets, ott_payload = chat_watcher.route_chat(
                110, "Protestant", ott_chat, self.cfg, config_path=self.cfg_path
            )
            self.assertEqual(ott_targets, [("Ottoman", "test:2.1")])
            self.assertIn("Recent impulses (5):", ott_payload)
            self.assertIn("[1] Hapsburgs:", ott_payload)
            self.assertIn("[2] England: Played #97 Scots Raid: Henry -> Boulogne", ott_payload)
            self.assertIn("[3] France: Played #41: built 2 mercs in Paris", ott_payload)
            self.assertIn("[4] Papacy: Played #3: St. Peter's +3 CP", ott_payload)
            self.assertIn("[5] Protestant: Played #7: reformed 3 spaces", ott_payload)
            self.assertNotIn("Suleiman -> Buda", ott_payload)  # Ottoman's own earlier turn excluded

            # 5. Ottoman sits down and runs `./his sitrep` -> sees Recent Impulses (5) in text & JSON
            rc_s, out_s, err_s = _run_his(["--config", self.cfg_path, "sitrep"], {"HIS_ROLE": "Ottoman"})
            self.assertEqual(rc_s, 0, err_s)
            self.assertIn("=== Recent Impulses (5) ===", out_s)
            self.assertIn("[5] Protestant: Played #7: reformed 3 spaces", out_s)

            rc_sj, out_sj, err_sj = _run_his(["--config", self.cfg_path, "sitrep", "--json"], {"HIS_ROLE": "Ottoman"})
            self.assertEqual(rc_sj, 0, err_sj)
            sj = json.loads(out_sj)
            self.assertEqual(len(sj["recentImpulses"]), 5)

            # 6. Ottoman -> Human hands off to GM with all 5 impulses in `[DONE]`
            bridge_common.update_impulse_runtime(
                self.cfg_path, self.session, lambda rt: bridge_common.record_impulse_card(rt, "Ottoman", "#42", 4)
            )
            rc_o2, _, err_o2 = _run_his(
                ["--config", self.cfg_path, "next", "Played #42: besieged Vienna"],
                {"HIS_ROLE": "Ottoman"},
            )
            self.assertEqual(rc_o2, 0, err_o2)
            gm_handoff = delivered_gm[-1][2]
            self.assertIn("Next: Hapsburgs (Human)", gm_handoff)
            self.assertIn("Recent impulses (5):", gm_handoff)
            self.assertIn("[1] England:", gm_handoff)
            self.assertIn("[5] Ottoman: Played #42: besieged Vienna", gm_handoff)

            # 7. GM manually cues England via `./his send` (Human didn't use `/done`) ->
            #    England receives prior impulses AND Human's summary is recorded for France!
            rc_g, _, err_g = _run_his(
                [
                    "--config", self.cfg_path, "send", "--to", "England",
                    "Hapsburgs played #15 (4 CP): relieved Vienna. Your impulse!",
                ],
                {"HIS_ROLE": "GM"},
            )
            self.assertEqual(rc_g, 0, err_g)
            eng_gm_cue = delivered_gm[-1][2]
            self.assertIn("Hapsburgs played #15 (4 CP): relieved Vienna.", eng_gm_cue)
            self.assertIn("Prior impulses (4):", eng_gm_cue)
            self.assertIn("[1] France:", eng_gm_cue)
            self.assertIn("[4] Ottoman: Played #42: besieged Vienna", eng_gm_cue)

            # Verify Hapsburgs' turn was recorded into batonHistory so France gets it too!
            rt_after_gm = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertEqual(rt_after_gm["batonHistory"][-1]["power"], "Hapsburgs")
            self.assertIn("relieved Vienna", rt_after_gm["batonHistory"][-1]["summary"])

            # Mid-impulse GM resume ("Finish your impulse!") must NOT reset impulse or attach prior impulses
            bridge_common.record_impulse_card(rt_after_gm, "England", "Henry VIII", 5)
            bridge_common.record_impulse_cp(rt_after_gm, "England", 2)
            bridge_common.set_active_power(rt_after_gm, None)
            bridge_common.save_runtime_atomic(self.cfg_path, rt_after_gm)
            rc_res, _, err_res = _run_his(
                ["--config", self.cfg_path, "send", "--to", "England", "Hapsburgs retreats to Milan. Finish your impulse!"],
                {"HIS_ROLE": "GM"},
            )
            self.assertEqual(rc_res, 0, err_res)
            self.assertNotIn("Prior impulses", delivered_gm[-1][2])
            rt_resumed = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertEqual(rt_resumed["activePower"], "England")
            self.assertEqual(rt_resumed["impulse"]["cpSpent"], 2)


class TestActionSpaceHardening(unittest.TestCase):
    """Comprehensive verification of the 4 action-space hardening pillars."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.bridge = MockBridgeServer()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "savesDir": "saves",
            "memoryDir": ".his-memories",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
        }
        bridge_common.atomic_write_json(self.cfg_path, self.session)
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "phase": "action",
            "consecutivePasses": 0,
            "impulsePassers": [],
            "watchRules": {},
            "barriers": {},
        })

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_gm_only_primitives_strict_actor_and_removed_flags(self):
        # 1. All 7 raw VASSAL primitives + undo + transfer-random + deck + audit-cards are unlocked for Power AIs
        for argv in (
            ["prop", "StPetersCP", "5"],
            ["button", "End Turn"],
            ["delete", "milan_key"],
            ["spawn", "Jesuit University", "--to", "Rome"],
            ["move", "fr_paris_2reg", "--to", "Dijon"],
            ["command", "milan_key", "Unrest"],
            ["roll", "France:3"],
            ["undo", "1"],
            ["transfer-random", "--from", "Ottoman", "--to", "France"],
            ["deck", "shuffle", "Cards"],
            ["audit-cards"],
        ):
            rc, _, err = _run_his(["--config", self.cfg_path] + argv, {"HIS_ROLE": "France"})
            self.assertEqual(rc, 0, f"Expected rc=0 for AI `{argv}`, got {rc}: {err}")

        # 2. Fog-of-war still blocks mutating a hidden card in another power's hand or moving directly into a rival hand
        rc_fow, _, err_fow = _run_his(["--config", self.cfg_path, "command", "card_patron", "Flip"], {"HIS_ROLE": "Ottoman"})
        self.assertNotEqual(rc_fow, 0)
        self.assertIn("Fog-of-war", err_fow)

        rc_mh, _, err_mh = _run_his(["--config", self.cfg_path, "move", "milan_key", "--to", "Ottoman", "--map", "Ottoman"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_mh, 3)
        self.assertIn("Fog-of-war", err_mh)

        # 3. Player AIs CAN pass --actor / --free / --force on board verbs
        rc_sp, out_sp, err_sp = _run_his(
            ["--config", self.cfg_path, "flip", "Milan", "--unrest", "on", "--force", "--actor", "Ottoman"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_sp, 0, err_sp)
        self.assertIn("Updated Milan", out_sp)

        # 4. Removed flags remain rejected by argparse (SystemExit 2)
        for bad_argv in (
            ["next", "--no-skip-empty", "x"],
            ["send", "--to", "GM", "--bypass-poll", "hi"],
            ["flip", "Wittenberg", "--religion", "Protestant", "--no-electorate-troops"],
            ["refo", "Leipzig", "--roll", "--no-electorate-troops"],
        ):
            with self.assertRaises(SystemExit) as cm:
                _run_his(["--config", self.cfg_path] + bad_argv, {"HIS_ROLE": "GM"})
            self.assertEqual(cm.exception.code, 2, f"Expected SystemExit(2) for {bad_argv}")

    def test_cross_power_ownership_allied_minor_turn_order_and_cp_gate(self):
        # Set up Edinburgh -> Stirling Scottish units + France-Scotland alliance + French units in Paris
        self.bridge.map_pieces.extend([
            {"id": "allied_fr_sc", "basicName": "Allied", "name": "Allied", "location": "France and Scotland", "zone": "MajorPowerDiplomacy"},
            {"id": "scot_ed_2", "basicName": "Scotland 2", "name": "2 Scottish regulars", "location": "Edinburgh", "zone": "", "properties": {}},
            {"id": "hex_stir", "basicName": "", "name": "N", "location": "Stirling", "zone": "", "properties": {"Status": "7", "Unrest": "N"}},
            {"id": "hap_vie_2", "basicName": "Hapsburg 2", "name": "2 Hapsburg regulars", "location": "Vienna", "zone": "", "properties": {}},
            {"id": "fr_par_2", "basicName": "France 2", "name": "2 French regulars", "location": "Paris", "zone": "", "properties": {}},
            {"id": "hex_dij", "basicName": "", "name": "N", "location": "Dijon", "zone": "", "properties": {"Status": "4", "Unrest": "N"}},
        ])

        # 1. Cross-power march of non-allied Hapsburgs emits advisory WARN (and still blocks on physical war legality)
        rc_x, _, err_x = _run_his(
            ["--config", self.cfg_path, "march", "Vienna", "Pressburg", "--units", "2reg", "--power", "Hapsburgs"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_x, 2)
        self.assertIn("WARN: Cross-power action", err_x)

        # 2. Out-of-turn action when activePower == Ottoman emits advisory Turn-order WARN
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.set_active_power(rt, "Ottoman", phase="action")
        )
        rc_oot, _, err_oot = _run_his(
            ["--config", self.cfg_path, "march", "Paris", "Dijon", "--units", "2reg"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_oot, 0)
        self.assertIn("WARN: Turn-order check", err_oot)

        # 3. Active impulse without playing a card -> spending CP & `next` (non-pass) emit advisory Rule 11 WARNs
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.reset_impulse_ledger(rt, active_power="France")
        )
        rc_nc, _, err_nc = _run_his(
            ["--config", self.cfg_path, "march", "Paris", "Dijon", "--units", "2reg"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_nc, 0)
        self.assertIn("WARN: Rule 11 CP check", err_nc)

        rc_nx, _, err_nx = _run_his(["--config", self.cfg_path, "next", "--dry-run", "Done"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_nx, 0)
        self.assertIn("WARN: Rule 11 check: no impulse card recorded", err_nx)

        # 4. Allied minor march: with France 2-CP card played on fresh impulse, France CAN march Scotland and France pays 1 CP!
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="France"),
                bridge_common.record_impulse_card(rt, "France", "Card", 2, card_mode="cp"),
            ),
        )
        rc_am, out_am, err_am = _run_his(
            ["--config", self.cfg_path, "march", "Edinburgh", "Stirling", "--units", "2reg", "--power", "Scotland"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_am, 0, err_am)
        self.assertIn("Marched Scotland: Edinburgh -> Stirling", out_am)
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt["impulse"]["power"], "France")
        self.assertEqual(rt["impulse"]["cpSpent"], 1)

        # 5. Playing card as Event (0 CP) emits advisory WARN on subsequent CP-spending march, while --free stays quiet!
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="France"),
                bridge_common.record_impulse_card(rt, "France", "Patron of the Arts", None, card_mode="event"),
            ),
        )
        rc_ev, _, err_ev = _run_his(
            ["--config", self.cfg_path, "march", "Paris", "Dijon", "--units", "2reg"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_ev, 0)
        self.assertIn("WARN: Rule 11 CP check", err_ev)
        self.assertIn("as Event", err_ev)

        rc_ev_free, out_ev_free, err_ev_free = _run_his(
            ["--config", self.cfg_path, "march", "Paris", "Dijon", "--units", "2reg", "--free"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_ev_free, 0, err_ev_free)
        self.assertEqual(err_ev_free, "")
        self.assertIn("Marched France: Paris -> Dijon", out_ev_free)

    def test_naval_cp_tracking_cav_auto_mod_and_rule13_avoid_fix(self):
        # 1. Rule 16.1 Naval Move CP tracking: 2 distinct ships share 1 CP; re-moving 1st ship costs another 1 CP!
        self.bridge.map_pieces.extend([
            {"id": "fr_sq_1", "basicName": "French Squadron", "name": "1 French Squadron", "location": "Brest", "zone": "", "properties": {"ShipType": "French Squadron"}},
            {"id": "fr_sq_2", "basicName": "French Squadron", "name": "1 French Squadron", "location": "Marseille", "zone": "", "properties": {"ShipType": "French Squadron"}},
            {"id": "hex_brest", "basicName": "", "name": "N", "location": "Brest", "zone": "", "properties": {"Status": "4", "Unrest": "N"}},
            {"id": "hex_mars", "basicName": "", "name": "N", "location": "Marseille", "zone": "", "properties": {"Status": "4", "Unrest": "N"}},
        ])
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.record_impulse_card(rt, "France", "Sail Card", 2, card_mode="cp")
        )
        rc_s1, out_s1, err_s1 = _run_his(["--config", self.cfg_path, "sail", "Brest", "Bay of Biscay", "--all"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_s1, 0, err_s1)
        self.assertIn("1 CP", out_s1)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["cpSpent"], 1)

        rc_s2, out_s2, err_s2 = _run_his(["--config", self.cfg_path, "sail", "Marseille", "Gulf of Lyon", "--all"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_s2, 0, err_s2)
        self.assertIn("0 CP (same Naval Move)", out_s2)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["cpSpent"], 1)

        # Move fr_sq_1 a second time (after moving it in mock bridge) -> starts 2nd Naval Move (+1 CP = 2/2)
        for p in self.bridge.map_pieces:
            if p["id"] == "fr_sq_1":
                p["location"] = "Bay of Biscay"
                p["zone"] = "Bay of Biscay"
        rc_s3, out_s3, err_s3 = _run_his(["--config", self.cfg_path, "sail", "Bay of Biscay", "English Channel", "--all"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_s3, 0, err_s3)
        self.assertIn("1 CP", out_s3)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["cpSpent"], 2)

        # 2. Ottoman cavalry auto +1 on land intercept, manual --mod ALSO allowed for AI, Rule 13.3 Avoid >4 units allowed!
        self.bridge.map_pieces.extend([
            {"id": "ot_cav_sof", "basicName": "Ottoman 2", "name": "2 Ottoman cavalry", "location": "Sofia", "zone": "", "properties": {"Type": "2 Ottoman cavalry"}},
            {"id": "hex_sof", "basicName": "", "name": "N", "location": "Sofia", "zone": "", "properties": {"Status": "1", "Unrest": "N"}},
            {"id": "hex_edi", "basicName": "", "name": "N", "location": "Edirne", "zone": "", "properties": {"Status": "1", "Unrest": "N"}},
            {"id": "fr_5reg", "basicName": "France 6", "name": "6 French regulars", "location": "Dijon", "zone": "", "properties": {}},
        ])
        self.bridge.dice_queue = [[4, 3]]  # 7 + 1 cavMod + 1 manual --mod = 9 -> SUCCESS!
        rc_mod_ok, out_mod_ok, err_mod_ok = _run_his(
            ["--config", self.cfg_path, "intercept", "Sofia", "Edirne", "--mod", "1", "--roll", "--json"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_mod_ok, 0, err_mod_ok)
        self.assertTrue(json.loads(out_mod_ok)["roll"]["success"])

        self.bridge.dice_queue = [[4, 4]]  # 8 + 0 battle + 1 cavMod = 9 -> SUCCESS!
        rc_cav, out_cav, err_cav = _run_his(
            ["--config", self.cfg_path, "intercept", "Sofia", "Edirne", "--roll", "--json"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_cav, 0, err_cav)
        cav_d = json.loads(out_cav)
        self.assertEqual(cav_d["cavMod"], 1)
        self.assertEqual(cav_d["roll"]["total"], 9)
        self.assertTrue(cav_d["roll"]["success"])

        # Rule 13.3 Step 3: Land Avoid Battle with 6 units (no leader, > cap 4) is LEGAL!
        av_plan = board.plan_intercept_or_avoid(
            {"pieces": self.bridge.map_pieces}, self.bridge.pool_pieces, board.load_map_json(),
            "France", "Dijon", "Paris", mode="avoid",
        )
        self.assertTrue(av_plan["validation"]["ok"], av_plan["validation"])

    def test_auto_wartburg_gate_and_give_diplomacy_guard(self):
        self.bridge.france_hand.append({
            "id": "card_fuggers",
            "name": "Fuggers",
            "basicName": "Fuggers",
            "properties": {"CP": "3", "Home": "0", "Card": "1"},
            "cardText": "Draw 2 cards from deck.",
            "commands": [
                {"name": "Play for CP", "enabled": True},
                {"name": "Play as Event", "enabled": True},
                {"name": "Give to England", "enabled": True},
            ],
        })
        # 1. --give when diplomacyOpen=False emits advisory Rule 9.1 WARN (still executes for Event card transfers)
        rc_g, _, err_g = _run_his(["--config", self.cfg_path, "play", "Fuggers", "--give", "England"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_g, 0)
        self.assertIn("WARN: Rule 9.1 check", err_g)
        self.bridge.requests.clear()

        # 2. `play Fuggers --as event` WITHOUT `--react` auto-runs zero-leak Wartburg gate & holds!
        self.bridge.eligible_sides = ["Protestant"]
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc_h, out_h, err_h = _run_his(["--config", self.cfg_path, "play", "Fuggers", "--as", "event"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_h, 0, err_h)
        self.assertIn("[HOLD]", out_h)
        self.assertEqual([b for _, p, b in self.bridge.requests if p == "/api/pieces/command"], [])

        # 3. Protestant replies [PASS] -> sets eventReactCleared="Fuggers"; second play executes without re-gating!
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc_p, _, err_p = _run_his(["--config", self.cfg_path, "send", "--to", "France", "[PASS]"], {"HIS_ROLE": "Protestant"})
        self.assertEqual(rc_p, 0, err_p)
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt["impulse"]["eventReactCleared"], "Fuggers")

        rc_go, out_go, err_go = _run_his(["--config", self.cfg_path, "play", "Fuggers", "--as", "event"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_go, 0, err_go)
        self.assertIn("France executed 'Play as Event'", out_go)
        rt2 = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt2["impulse"]["card"], "Fuggers")
        self.assertEqual(rt2["impulse"]["cardMode"], "event")

    def test_refo_debater_validation_auto_bundles_jesuit_and_track_debater(self):
        self.bridge.map_pieces.extend([
            {"id": "hex_leip", "basicName": "", "name": "N", "location": "Leipzig", "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "hex_witt", "basicName": "", "name": "N", "location": "Wittenberg", "properties": {"Status": "16", "Unrest": "N"}},
            {"id": "hex_mag", "basicName": "", "name": "N", "location": "Magdeburg", "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "hex_erf", "basicName": "", "name": "N", "location": "Erfurt", "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "hex_rome", "basicName": "", "name": "N", "location": "Rome", "properties": {"Status": "5", "Unrest": "N"}},
        ])
        self.bridge.religion_pieces = [
            {"id": "deb_buc", "basicName": "Bucer", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "2", "Religion": "Lutheran", "Commitment": "Uncommitted"}},
            {"id": "deb_carl", "basicName": "Carlstadt", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "1", "Religion": "Lutheran", "Commitment": "Uncommitted"}},
            {"id": "deb_luth", "basicName": "Luther", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "4", "Religion": "Lutheran", "Commitment": "Uncommitted"}},
            {"id": "deb_loy", "basicName": "Loyola", "name": "Uncommitted", "location": "Catholic Uncommitted", "properties": {"DebateVal": "4", "Religion": "Catholic", "Commitment": "Uncommitted"}},
        ]
        self.bridge.pc_pieces.append(
            {"id": "pc_gnt", "basicName": "German New Testament", "name": "German New Testament", "zone": "New Testament", "location": "0", "properties": {}}
        )
        self.bridge.global_props["GermanNTCP"] = "0"

        # 1. Bucer (>2 spaces from Strasburg) is BLOCKED on Leipzig before rolling!
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.record_impulse_card(rt, "Protestant", "Prot Card", 3, card_mode="cp")
        )
        rc_b, _, err_b = _run_his(
            ["--config", self.cfg_path, "refo", "Leipzig", "--roll", "--debater-bonus", "Bucer"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_b, 2)
        self.assertIn("within 2 spaces of Strasburg", err_b)

        # 2. Carlstadt on German Leipzig grants +1 extra attempt (3 total for 2 CP!): 1st costs 2 CP, 2nd & 3rd cost 0 CP!
        rc_r1, out_r1, err_r1 = _run_his(
            ["--config", self.cfg_path, "refo", "Leipzig", "--roll", "--debater-bonus", "Carlstadt", "--json"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_r1, 0, err_r1)
        d1 = json.loads(out_r1)
        self.assertEqual(d1["cpCost"], 2)
        self.assertEqual(d1["attemptsRemaining"], 2)
        self.assertEqual(d1["committedDebater"], "Carlstadt")

        rc_r2, out_r2, err_r2 = _run_his(
            ["--config", self.cfg_path, "refo", "Magdeburg", "--roll", "--json"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_r2, 0, err_r2)
        d2 = json.loads(out_r2)
        self.assertEqual(d2["cpCost"], 0)
        self.assertEqual(d2["attemptsRemaining"], 1)

        # 3. `track german-nt +2 --debater-bonus Luther` charges only 1 CP and commits Luther atomically!
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Protestant"),
                bridge_common.record_impulse_card(rt, "Protestant", "Trans Card", 2, card_mode="cp"),
            ),
        )
        rc_tr, out_tr, err_tr = _run_his(
            ["--config", self.cfg_path, "track", "german-nt", "+2", "--debater-bonus", "Luther", "--json"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_tr, 0, err_tr)
        d_tr = json.loads(out_tr)
        self.assertEqual(d_tr["cpCost"], 1)
        self.assertEqual(d_tr["committedDebater"], "Luther")

        # 4. New `./his jesuit Rome --debater-bonus Loyola` for Papacy: 2 CP (instead of 3 CP), blocked on Protestant space!
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Papacy"),
                bridge_common.record_impulse_card(rt, "Papacy", "Papal Card", 3, card_mode="cp"),
            ),
        )
        rc_j_bad, _, err_j_bad = _run_his(["--config", self.cfg_path, "jesuit", "Wittenberg"], {"HIS_ROLE": "Papacy"})
        self.assertEqual(rc_j_bad, 2)
        self.assertIn("Catholic Christian space", err_j_bad)

        rc_j_ok, out_j_ok, err_j_ok = _run_his(
            ["--config", self.cfg_path, "jesuit", "Rome", "--debater-bonus", "Loyola", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_j_ok, 0, err_j_ok)
        d_j = json.loads(out_j_ok)
        self.assertEqual(d_j["cpCost"], 2)
        self.assertEqual(d_j["committedDebater"], "Loyola")

    def test_stateful_debate_campeggio_auto_ignore_new_world_draw_and_react_auto_leader(self):
        # 1a. Map space 'Augsburg' alone must NOT falsely trigger Augsburg Confession (-1d6)
        self.bridge.religion_pieces = [
            {"id": "deb_camp", "basicName": "Campeggio", "name": "Uncommitted", "location": "Catholic Uncommitted", "properties": {"DebateVal": "2", "Religion": "Catholic", "Commitment": "Uncommitted"}},
            {"id": "deb_luth", "basicName": "Luther", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "4", "Religion": "Lutheran", "Commitment": "Uncommitted"}},
        ]
        self.bridge.eligible_sides = []
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Papacy"),
                bridge_common.record_impulse_card(rt, "Papacy", "Debate Card", 4, card_mode="cp"),
            ),
        )
        rc_d0, out_d0, err_d0 = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "German", "--attacker", "Campeggio", "--defender", "Luther", "--dry-run", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_d0, 0, err_d0)
        dd0 = json.loads(out_d0)
        self.assertEqual(dd0["attDice"], 5)  # 2 + 3 = 5 (Augsburg map space is NOT Augsburg Confession!)

        # 1b. Debate: Augsburg Confession Map marker gives Papal attacker -1d6; Campeggio 5-6 ignores Papal loss automatically!
        self.bridge.map_pieces.append({
            "id": "mk_augs_conf",
            "basicName": "Augsburg Confession",
            "name": "Augsburg Confession",
            "location": "Augsburg Confession",
            "zone": "",
            "properties": {},
        })
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Papacy"),
                bridge_common.record_impulse_card(rt, "Papacy", "Debate Card", 4, card_mode="cp"),
            ),
        )
        rc_d1, out_d1, err_d1 = _run_his(["--config", self.cfg_path, "debate", "--zone", "German", "--draw", "--json"], {"HIS_ROLE": "Papacy"})
        self.assertEqual(rc_d1, 0, err_d1)
        dd1 = json.loads(out_d1)
        self.assertEqual(dd1["attDice"], 4)  # 2 + 3 - 1 (Augsburg Confession) = 4!

        # Re-drawing in same impulse emits advisory Rule 18.5 WARN (does not hard-block)
        rc_d2, _, err_d2 = _run_his(["--config", self.cfg_path, "debate", "--zone", "German", "--draw"], {"HIS_ROLE": "Papacy"})
        self.assertEqual(rc_d2, 0)
        self.assertIn("WARN: Rule 18.5 check", err_d2)
        self.assertIn("already drawn", err_d2)

        # Resolve with Campeggio rolling [5] -> Papal loss IGNORED (0 flips, no Disgraced!)
        self.bridge.requests.clear()
        self.bridge.dice_queue = [[1, 1, 1, 1], [6, 6, 6, 6, 6, 6], [5]]
        rc_res, out_res, err_res = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "German", "--resolve", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_res, 0, err_res)
        dres = json.loads(out_res)
        self.assertTrue(dres["campeggioIgnored"])
        self.assertEqual(dres["campeggioRoll"], 5)
        self.assertEqual(dres["flips"], 0)
        self.assertFalse(dres["fateApplied"])
        disg_cmds = [b for _, p, b in self.bridge.requests if p == "/api/pieces/command" and "disgrac" in str(b.get("command", "")).lower()]
        self.assertEqual(disg_cmds, [])

        # 2. New World: Player AI or GM can run --draw (persists) and --roll (consumes it)!
        self.bridge.map_pieces.extend([
            {"id": "exp_haps_ua", "basicName": "Hapsburg Exploration", "name": "Hapsburg Exploration (-1: Uncharted)", "zone": "Crossing Atlantic", "location": "Crossing Atlantic", "properties": {}},
            {"id": "exp_mag", "basicName": "Magellan", "name": "Magellan", "location": "Seville", "zone": "", "properties": {"Nationality": "Hapsburg"}},
        ])
        rc_nwd, out_nwd, err_nwd = _run_his(["--config", self.cfg_path, "new-world", "--draw", "--json"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_nwd, 0, err_nwd)
        drawn_leader = json.loads(out_nwd)["drawnExplorations"][0]["leader"]
        rt_nw = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual((rt_nw.get("pendingNewWorldDraw") or {}).get("explorers", {}).get("Hapsburgs"), drawn_leader)

        self.bridge.dice_queue = [[5, 4]]
        rc_nwr, out_nwr, err_nwr = _run_his(["--config", self.cfg_path, "new-world", "--roll", "--json"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_nwr, 0, err_nwr)
        self.assertEqual(json.loads(out_nwr)["rolls"][0]["leader"], drawn_leader)
        self.assertIsNone(bridge_common.load_runtime(self.cfg_path, self.session).get("pendingNewWorldDraw"))

        # 3. Barrier cancel/flush: non-owner AI blocked, owner AI (or GM) succeeds + react auto-detects army leader for Gout!
        self.bridge.map_pieces.append(
            {"id": "ldr_fr_auto", "basicName": "Francis I", "name": "Francis I", "location": "Paris", "zone": "", "properties": {"Type": "Army Leader"}}
        )
        self.bridge.requests.clear()
        self.bridge.eligible_sides = ["England"]
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc_al, out_al, err_al = _run_his(
                ["--config", self.cfg_path, "react", "--trigger", "move", "--origin", "Paris", "--dest", "Dijon"],
                {"HIS_ROLE": "France"},
            )
        self.assertEqual(rc_al, 0, err_al)
        elig_reqs = [b for _, p, b in self.bridge.requests if p == "/api/reactions/eligible"]
        self.assertTrue(elig_reqs and elig_reqs[-1].get("hasLeader") is True)

        rc_canc_other, _, err_canc_other = _run_his(["--config", self.cfg_path, "react", "cancel"], {"HIS_ROLE": "Ottoman"})
        self.assertEqual(rc_canc_other, 3)
        self.assertIn("Barrier ownership guardrail", err_canc_other)

        rc_canc_own, out_canc_own, err_canc_own = _run_his(["--config", self.cfg_path, "react", "cancel"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_canc_own, 0, err_canc_own)
        self.assertIn("Cancelled active reaction window", out_canc_own)

    def test_player_ai_self_service_event_overrides(self):
        self.bridge.map_pieces.extend([
            {"id": "hap_vie_2", "basicName": "Hapsburg 2", "name": "2 Hapsburg regulars", "location": "Vienna", "zone": "", "properties": {}},
            {"id": "hex_rome", "basicName": "", "name": "N", "location": "Rome", "properties": {"Status": "5", "Unrest": "N"}},
        ])
        self.bridge.religion_pieces = [
            {
                "id": "deb_buc",
                "basicName": "Bucer",
                "name": "Committed",
                "location": "Lutheran Committed",
                "properties": {"DebateVal": "2", "Religion": "Lutheran", "Commitment": "Committed"},
                "commands": [{"name": "Uncommit"}, {"name": "Burned at the Stake!"}],
            },
        ]

        # 1. adjust +N works directly for event unit placement
        rc_adj, out_adj, err_adj = _run_his(
            ["--config", self.cfg_path, "adjust", "Milan", "--type", "regular", "--delta", "+2"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_adj, 0, err_adj)
        self.assertIn("4 -> 6", out_adj)

        # 2. Cross-power march warns on ownership + blocks on physical war legality, succeeds with --force
        rc_m_blk, _, err_m_blk = _run_his(
            ["--config", self.cfg_path, "march", "Vienna", "Pressburg", "--units", "2reg", "--power", "Hapsburgs"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_m_blk, 2)
        self.assertIn("WARN: Cross-power action", err_m_blk)

        rc_m_ok, out_m_ok, err_m_ok = _run_his(
            ["--config", self.cfg_path, "march", "Vienna", "Pressburg", "--units", "2reg", "--power", "Hapsburgs", "--force", "--free"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_m_ok, 0, err_m_ok)
        self.assertIn("Marched Hapsburgs", out_m_ok)

        # 3. Debater --uncommit / --burn works for Player AIs
        rc_db, out_db, err_db = _run_his(
            ["--config", self.cfg_path, "debater", "Bucer", "--burn"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_db, 0, err_db)
        self.assertIn("Burned at the Stake!", out_db)

        # 4. Jesuit --free (e.g. Society of Jesus) charges 0 CP for Papacy
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Papacy"),
                bridge_common.record_impulse_card(rt, "Papacy", "Society of Jesus", None, card_mode="event"),
            ),
        )
        rc_js, out_js, err_js = _run_his(
            ["--config", self.cfg_path, "jesuit", "Rome", "--free", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_js, 0, err_js)
        self.assertEqual(json.loads(out_js)["cpCost"], 0)

        # 5. Track VP adjustment & >2 card event draw with --force
        rc_vp, out_vp, err_vp = _run_his(
            ["--config", self.cfg_path, "track", "piracy", "+1"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_vp, 0, err_vp)
        self.assertIn("PiracyVP", out_vp)

        rc_dr, out_dr, err_dr = _run_his(
            ["--config", self.cfg_path, "draw", "3", "--force"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_dr, 0, err_dr)
        self.assertIn("Drew 3 card(s)", out_dr)

        # 6. `next --force` overrides unplayed-card impulse guardrail when needed
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.reset_impulse_ledger(rt, active_power="France")
        )
        rc_nx, out_nx, err_nx = _run_his(
            ["--config", self.cfg_path, "next", "--force", "--dry-run", "Event resolved via command"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_nx, 0, err_nx)


class TestStreamlinedHarnessActions(unittest.TestCase):
    """End-to-end tests for streamlined harness verbs, smart defaults, token diet, audit, and opt-in on-deck."""

    def setUp(self):
        self.bridge = MockBridgeServer()
        self.bridge.extra_hands = {}
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
            "paneIds": {"GM": "%1", "Ottoman": "%2", "England": "%3", "France": "%4", "Papacy": "%5", "Protestant": "%6"},
            "harnesses": {"GM": "claude", "Ottoman": "claude", "England": "agy", "France": "agy", "Papacy": "claude", "Protestant": "agy"},
        }
        bridge_common.atomic_write_json(self.cfg_path, self.session)
        bridge_common.save_runtime_atomic(self.cfg_path, {
            "diplomacyOpen": False,
            "phase": "action",
            "activePower": "France",
            "consecutivePasses": 0,
            "impulse": bridge_common.default_impulse_ledger("France"),
            "impulsePassers": [],
            "watchRules": {},
            "barriers": {},
        })

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_march_route_flip_react_transport_sail_units_and_multi_adjust(self):
        map_j = board.load_map_json()
        lyon = map_j["spaces"]["Lyon"]
        dijon = map_j["spaces"]["Dijon"]
        stdiz = map_j["spaces"]["St. Dizier"]
        mars = map_j["spaces"]["Marseille"]
        palma = map_j["spaces"]["Palma"]
        gulf = map_j["seaZones"]["Gulf of Lyon"]
        self.bridge.map_pieces = [
            {"id": "war_fh", "basicName": "At War", "name": "At War", "location": "Hapsburgs and France", "zone": "MajorPowerDiplomacy", "properties": {}},
            {"id": "key_lyon", "basicName": "French Key", "name": "N", "location": "Lyon", "zone": "", "x": lyon["x"], "y": lyon["y"], "properties": {"Power": "France", "Religion": "1", "Unrest": "N"}},
            {"id": "hex_dij", "basicName": "", "name": "N", "location": "Dijon", "zone": "", "x": dijon["x"], "y": dijon["y"], "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "hex_std", "basicName": "", "name": "N", "location": "St. Dizier", "zone": "", "x": stdiz["x"], "y": stdiz["y"], "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "fr_4r", "basicName": "France 4", "name": "4 French regulars", "location": "Lyon", "zone": "", "x": lyon["x"], "y": lyon["y"], "properties": {}},
            {"id": "fr_ldr", "basicName": "Francis I", "name": "Francis I", "location": "Lyon", "zone": "", "x": lyon["x"], "y": lyon["y"], "properties": {"Type": "Army Leader"}},
            {"id": "key_mars", "basicName": "French Key", "name": "N", "location": "Marseille", "zone": "", "x": mars["x"], "y": mars["y"], "properties": {"Power": "France", "Religion": "1", "Unrest": "N"}},
            {"id": "hex_palma", "basicName": "", "name": "N", "location": "Palma", "zone": "", "x": palma["x"], "y": palma["y"], "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "fr_m4", "basicName": "France 4", "name": "4 French regulars", "location": "Marseille", "zone": "", "x": mars["x"], "y": mars["y"], "properties": {}},
            {"id": "fr_m2m", "basicName": "France 2", "name": "2 French mercenaries", "location": "Marseille", "zone": "", "x": mars["x"], "y": mars["y"], "properties": {}},
            {"id": "fr_sq1", "basicName": "French Squadron", "name": "1 French Squadron", "location": "Gulf of Lyon", "zone": "Gulf of Lyon", "x": gulf["x"], "y": gulf["y"], "properties": {"ShipType": "French Squadron"}},
            {"id": "fr_sq2", "basicName": "French Squadron", "name": "1 French Squadron", "location": "Gulf of Lyon", "zone": "Gulf of Lyon", "x": gulf["x"], "y": gulf["y"], "properties": {"ShipType": "French Squadron"}},
        ]
        self.bridge.pool_pieces = [
            {"id": "p_fr2", "basicName": "France 2", "name": "2 French regulars", "location": "offboard", "properties": {}},
            {"id": "p_fr1m", "basicName": "France 1", "name": "1 French mercenary", "location": "offboard", "properties": {}},
        ]
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: bridge_common.record_impulse_card(rt, "France", "Test 5CP", 5, card_mode="cp"),
        )

        # 1. Multi-step march + --flip + inline --react (exact hasLeader=True)
        self.bridge.eligible_sides = []
        rc_m, out_m, err_m = _run_his(
            ["--config", self.cfg_path, "march", "Lyon", "Dijon", "St. Dizier", "--units", "4reg", "--leaders", "Francis I", "--flip", "--react"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_m, 0, err_m)
        self.assertIn("Auto-flipped unfortified space(s) -> France: Dijon, St. Dizier", out_m)
        self.assertIn("4/5 (1 left)", out_m)  # 2 CP move + 2 CP flips
        elig = [b for _, p, b in self.bridge.requests if p == "/api/reactions/eligible"]
        self.assertTrue(elig and elig[-1].get("hasLeader") is True)
        # Verify post_batch propagated viewer
        batches = [b for _, p, b in self.bridge.requests if p == "/api/batch"]
        self.assertEqual(batches[-1].get("viewer"), "France")

        # 2. Rule 16.3 transport with --flip + --react
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="France"),
                bridge_common.record_impulse_card(rt, "France", "Test 5CP", 5, card_mode="cp"),
            ),
        )
        rc_t, out_t, err_t = _run_his(
            ["--config", self.cfg_path, "transport", "Marseille", "Palma", "--units", "4reg", "--flip", "--react"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_t, 0, err_t)
        self.assertIn("Transported France: Marseille -> [Gulf of Lyon] -> Palma (3 CP)", out_t)
        self.assertIn("Auto-flipped", out_t)

        # 3. sail --units + --react
        rc_s, out_s, err_s = _run_his(
            ["--config", self.cfg_path, "sail", "Gulf of Lyon", "Barbary Coast", "--units", "1sqdn", "--react"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_s, 0, err_s)
        self.assertIn("Sailed France: Gulf of Lyon -> Barbary Coast (1 ship(s)", out_s)

        # 4. Multi-type adjust --units -1merc,-2reg in single batch + naval default Turn Track vs --to-pool
        rc_a, out_a, err_a = _run_his(
            ["--config", self.cfg_path, "adjust", "Marseille", "--units", "-1merc,-2reg"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_a, 0, err_a)
        self.assertIn("-1 mercenary", out_a)
        self.assertIn("-2 regular", out_a)

        self.bridge.requests.clear()
        rc_an, out_an, err_an = _run_his(
            ["--config", self.cfg_path, "adjust", "Gulf of Lyon", "--units", "-1sqdn"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_an, 0, err_an)
        nav_batch = [b for _, p, b in self.bridge.requests if p == "/api/batch"][-1]
        self.assertTrue(any(a.get("op") == "command" and a.get("command") == "Eliminated" for a in nav_batch["actions"]))

    def test_flip_key_delegation_respond_verb_post_roll_gates_and_piracy(self):
        map_j = board.load_map_json()
        milan = map_j["spaces"]["Milan"]
        turin = map_j["spaces"]["Turin"]
        gren = map_j["spaces"]["Grenoble"]
        lyon = map_j["spaces"]["Lyon"]
        paris = map_j["spaces"]["Paris"]
        dijon = map_j["spaces"]["Dijon"]
        ionian = map_j["seaZones"]["Ionian Sea"]
        self.bridge.map_pieces = [
            {"id": "war_fh", "basicName": "At War", "name": "At War", "location": "Hapsburgs and France", "zone": "MajorPowerDiplomacy", "properties": {}},
            {"id": "war_oh", "basicName": "At War", "name": "At War", "location": "Ottoman and Hapsburgs", "zone": "MajorPowerDiplomacy", "properties": {}},
            {"id": "key_mil", "basicName": "Hapsburg Key", "name": "N", "location": "Milan", "zone": "", "x": milan["x"], "y": milan["y"], "properties": {"Power": "Hapsburgs", "Religion": "1", "Unrest": "N"}},
            {"id": "hex_tur", "basicName": "", "name": "N", "location": "Turin", "zone": "", "x": turin["x"], "y": turin["y"], "properties": {"Status": "4", "Unrest": "N"}},
            {"id": "hex_gren", "basicName": "", "name": "N", "location": "Grenoble", "zone": "", "x": gren["x"], "y": gren["y"], "properties": {"Status": "4", "Unrest": "N"}},
            {"id": "key_lyon", "basicName": "French Key", "name": "N", "location": "Lyon", "zone": "", "x": lyon["x"], "y": lyon["y"], "properties": {"Power": "France", "Religion": "1", "Unrest": "N"}},
            {"id": "fr_mil4", "basicName": "France 4", "name": "4 French regulars", "location": "Milan", "zone": "", "x": milan["x"], "y": milan["y"], "properties": {}},
            {"id": "key_par", "basicName": "French Key", "name": "N", "location": "Paris", "zone": "", "x": paris["x"], "y": paris["y"], "properties": {"Power": "France", "Religion": "1", "Unrest": "N"}},
            {"id": "fr_par4", "basicName": "France 4", "name": "4 French regulars", "location": "Paris", "zone": "", "x": paris["x"], "y": paris["y"], "properties": {}},
            {"id": "fr_par_ldr", "basicName": "Francis I", "name": "Francis I", "location": "Paris", "zone": "", "x": paris["x"], "y": paris["y"], "properties": {"Type": "Army Leader"}},
            {"id": "hex_dij", "basicName": "", "name": "N", "location": "Dijon", "zone": "", "x": dijon["x"], "y": dijon["y"], "properties": {"Status": "4", "Unrest": "N"}},
            {"id": "ott_cor1", "basicName": "Ottoman Corsair", "name": "1 Ottoman Corsair", "location": "Ionian Sea", "zone": "Ionian Sea", "x": ionian["x"], "y": ionian["y"], "properties": {"ShipType": "Ottoman Corsair"}},
            {"id": "ott_cor2", "basicName": "Ottoman Corsair", "name": "1 Ottoman Corsair", "location": "Ionian Sea", "zone": "Ionian Sea", "x": ionian["x"], "y": ionian["y"], "properties": {"ShipType": "Ottoman Corsair"}},
            {"id": "hap_sq_ion", "basicName": "Hapsburg Squadron", "name": "1 Hapsburg Squadron", "location": "Ionian Sea", "zone": "Ionian Sea", "x": ionian["x"], "y": ionian["y"], "properties": {"ShipType": "Hapsburg Squadron"}},
        ]
        self.bridge.pc_pieces = [
            {"id": "pc_fr_slot1", "basicName": "", "name": "", "zone": "French Keys", "location": "French Keys", "x": 100, "y": 200, "properties": {}},
            {"id": "pc_fr_key", "basicName": "French Key", "name": "N", "zone": "French Keys", "location": "French Keys", "x": 100, "y": 200, "properties": {"Power": "France"}},
            {"id": "pc_hap_slot1", "basicName": "", "name": "", "zone": "Hapsburg Keys", "location": "Hapsburg Keys", "x": 100, "y": 100, "properties": {}},
            {"id": "pc_hap_slot2", "basicName": "", "name": "", "zone": "Hapsburg Keys", "location": "Hapsburg Keys", "x": 150, "y": 100, "properties": {}},
            {"id": "pc_hap_key", "basicName": "Hapsburg Key", "name": "N", "zone": "Hapsburg Keys", "location": "Hapsburg Keys", "x": 100, "y": 100, "properties": {"Power": "Hapsburgs"}},
            {"id": "pir_m1", "basicName": "Piracy", "name": "Piracy", "location": "offboard", "zone": "", "x": 720, "y": 430, "properties": {}},
        ]
        self.bridge.france_hand = [
            {"id": "c_mb", "name": "Mercenaries Bribed", "basicName": "Mercenaries Bribed", "image": "HIS-026.png", "properties": {"CP": "3"}, "commands": [{"name": "Play as Combat"}, {"name": "Play for CP"}]},
        ]

        # 1. `flip <Key> --controller` auto-delegates Key swap
        rc_fk, out_fk, err_fk = _run_his(
            ["--config", self.cfg_path, "flip", "Milan", "--controller", "France"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_fk, 0, err_fk)
        self.assertIn("captured Key -> France", out_fk)

        # 2. `./his respond` covers pass, pass-impulse, --card, --intercept, --withdraw (auto-targeting barrier owner)
        def _open_fr_barrier(trigger="move"):
            bridge_common.update_impulse_runtime(
                self.cfg_path, self.session,
                lambda rt: bridge_common.open_barrier(
                    rt, kind="react", owner="Ottoman", label=f"test-{trigger}",
                    trigger=trigger, explicit_targets=["France"], order=["France"],
                    timeout_sec=300.0,
                ),
            )

        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]) as mock_del:
            _open_fr_barrier("move")
            rc_r1, out_r1, err_r1 = _run_his(["--config", self.cfg_path, "respond", "pass-impulse"], {"HIS_ROLE": "France"})
            self.assertEqual(rc_r1, 0, err_r1)
            self.assertIn("France", bridge_common.load_runtime(self.cfg_path, self.session).get("impulsePassers", []))
            self.assertEqual(mock_del.call_count, 1)

            _open_fr_barrier("field_battle_combat")
            rc_r2, out_r2, err_r2 = _run_his(["--config", self.cfg_path, "respond", "--card", "Mercenaries Bribed"], {"HIS_ROLE": "France"})
            self.assertEqual(rc_r2, 0, err_r2)
            self.assertIn("Mercenaries Bribed", out_r2)
            sent_payload = mock_del.call_args[0][0][0][2]
            self.assertIn("[COMBAT CARD] Played #26 Mercenaries Bribed", sent_payload)

            _open_fr_barrier("move")
            self.bridge.dice_queue = [[5, 4]]  # 9 + B1 = 10 -> SUCCESS
            rc_r3, out_r3, err_r3 = _run_his(
                ["--config", self.cfg_path, "respond", "--intercept", "Paris", "Dijon", "--units", "4reg", "--leaders", "Francis I"],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc_r3, 0, err_r3)
            self.assertIn("MOVED IN VASSAL", out_r3)
            sent_int = mock_del.call_args[0][0][0][2]
            self.assertIn("[INTERCEPT] France Paris -> Dijon", sent_int)
            self.assertIn("SUCCESS (moved)", sent_int)

            _open_fr_barrier("move")
            rc_r4, out_r4, err_r4 = _run_his(["--config", self.cfg_path, "respond", "--withdraw", "Paris"], {"HIS_ROLE": "France"})
            self.assertEqual(rc_r4, 0, err_r4)
            sent_wd = mock_del.call_args[0][0][0][2]
            self.assertIn("[WITHDRAW] France withdraws into fortifications at Paris", sent_wd)

        # 3. Assault --roll triggers post-roll gate & auto-captures fallen Key when [ALL CLEAR]
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="France"),
                bridge_common.record_impulse_card(rt, "France", "Test 4CP", 4, card_mode="cp"),
            ),
        )
        self.bridge.map_pieces.append({"id": "hap_mil1", "basicName": "Hapsburg 1", "name": "1 Hapsburg regular", "location": "Milan", "zone": "", "x": milan["x"], "y": milan["y"], "properties": {}})
        self.bridge.eligible_sides = []
        self.bridge.dice_queue = [[6, 5], [2]]  # Attacker gets 2 hits (>= 1 defender) -> fort falls!
        self.bridge.requests.clear()
        rc_as, out_as, err_as = _run_his(["--config", self.cfg_path, "assault", "Milan", "--roll"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_as, 0, err_as)
        self.assertIn("Post-Roll: [ALL CLEAR]", out_as)
        self.assertIn("RESULT: Milan FALLS to France! (Control/Key captured!)", out_as)
        as_batches = [b for _, p, b in self.bridge.requests if p == "/api/batch"]
        self.assertTrue(any(any(a.get("pieceId") == "pc_fr_key" for a in b["actions"]) for b in as_batches))

        # 4. Piracy --roll places Piracy marker & eliminates anti-piracy corsair hit to Turn Track
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Ottoman"),
                bridge_common.record_impulse_card(rt, "Ottoman", "Test 3CP", 3, card_mode="cp"),
            ),
        )
        self.bridge.requests.clear()
        self.bridge.dice_queue = [[6], [5]]  # Anti-piracy 1 hit (sinks 1 corsair), piracy 1 hit
        rc_pir, out_pir, err_pir = _run_his(
            ["--config", self.cfg_path, "piracy", "Ionian Sea", "--target", "Hapsburgs", "--roll"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_pir, 0, err_pir)
        self.assertIn("[1 corsair(s) sent to Turn Track]", out_pir)
        self.assertIn("[Piracy marker placed]", out_pir)
        pir_batch = [b for _, p, b in self.bridge.requests if p == "/api/batch"][-1]
        self.assertTrue(any(a.get("pieceId") == "pir_m1" and a.get("map") == "Map" for a in pir_batch["actions"]))
        self.assertTrue(any(a.get("op") == "command" and a.get("command") == "Eliminated" for a in pir_batch["actions"]))

    def test_refo_carlstadt_tetzel_home_cards_retrieve_leader_and_auto_apply(self):
        map_j = board.load_map_json()
        witt = map_j["spaces"]["Wittenberg"]
        leip = map_j["spaces"]["Leipzig"]
        magd = map_j["spaces"]["Magdeburg"]
        vienna = map_j["spaces"]["Vienna"]
        vall = map_j["spaces"]["Valladolid"]
        self.bridge.map_pieces = [
            {"id": "key_witt", "basicName": "Hapsburg Key", "name": "N", "location": "Wittenberg", "zone": "", "x": witt["x"], "y": witt["y"], "properties": {"Power": "Hapsburgs", "Religion": "2", "Unrest": "N"}},
            {"id": "hex_leip", "basicName": "", "name": "N", "location": "Leipzig", "zone": "", "x": leip["x"], "y": leip["y"], "properties": {"Status": "2", "Religion": "1", "Unrest": "N"}, "commands": [{"name": "Unrest"}, {"name": "Convert to Protestant"}]},
            {"id": "hex_magd", "basicName": "", "name": "N", "location": "Magdeburg", "zone": "", "x": magd["x"], "y": magd["y"], "properties": {"Status": "2", "Religion": "1", "Unrest": "N"}},
            {"id": "key_vie", "basicName": "Hapsburg Key", "name": "N", "location": "Vienna", "zone": "", "x": vienna["x"], "y": vienna["y"], "properties": {"Power": "Hapsburgs", "Religion": "1", "Unrest": "N"}},
            {"id": "key_val", "basicName": "Hapsburg Key", "name": "N", "location": "Valladolid", "zone": "", "x": vall["x"], "y": vall["y"], "properties": {"Power": "Hapsburgs", "Religion": "1", "Unrest": "N"}},
            {"id": "ldr_cv", "basicName": "Charles V", "name": "Charles V", "location": "Valladolid", "zone": "", "x": vall["x"], "y": vall["y"], "properties": {"Type": "Army Leader"}, "commands": [{"name": "Excommunicate"}, {"name": "Captured by France"}]},
            {"id": "ldr_alva", "basicName": "Duke of Alva", "name": "Duke of Alva", "location": "Valladolid", "zone": "", "x": vall["x"], "y": vall["y"], "properties": {"Type": "Army Leader"}},
        ]
        self.bridge.pc_pieces = [
            {"id": "stp_cp", "basicName": "St. Peter's CP", "name": "St. Peter's CP", "zone": "StPeters", "location": "4", "commands": [{"name": "Add CP"}, {"name": "Remove CP"}]},
            {"id": "stp_vp", "basicName": "St. Peter's VP", "name": "St. Peter's VP", "zone": "StPeters", "location": "0", "commands": [{"name": "Add VP"}]},
        ]
        self.bridge.global_props["StPetersCP"] = "4"
        self.bridge.global_props["StPetersVP"] = "0"
        self.bridge.religion_pieces = [
            {"id": "deb_carl", "basicName": "Carlstadt", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "1", "Religion": "Lutheran", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}]},
            {"id": "deb_tetz", "basicName": "Tetzel", "name": "Uncommitted", "location": "Catholic Uncommitted", "properties": {"DebateVal": "1", "Religion": "Catholic", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}]},
            {"id": "deb_luth", "basicName": "Luther", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "4", "Religion": "Lutheran", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}]},
        ]

        # 1. Carlstadt auto-Unrest on failed attempt + Next eligible printed
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Protestant"),
                bridge_common.record_impulse_card(rt, "Protestant", "Test 3CP", 3, card_mode="cp"),
            ),
        )
        self.bridge.dice_queue = [[1, 2], [6, 5]]  # Protestant fails -> Carlstadt places Unrest on Leipzig
        rc_rc, out_rc, err_rc = _run_his(
            ["--config", self.cfg_path, "refo", "Leipzig", "--roll", "--debater-bonus", "Carlstadt"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_rc, 0, err_rc)
        self.assertIn("Carlstadt:  Placed Unrest on Leipzig", out_rc)
        self.assertIn("Next eligible (German):", out_rc)

        # 2. Tetzel auto +1 StPetersCP (4 -> 0 with +1 StPetersVP rollover!)
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Papacy"),
                bridge_common.record_impulse_card(rt, "Papacy", "Test 3CP", 3, card_mode="cp"),
            ),
        )
        self.bridge.dice_queue = [[6, 5], [1]]
        rc_rt, out_rt, err_rt = _run_his(
            ["--config", self.cfg_path, "refo", "Wittenberg", "--counter", "--roll", "--debater-bonus", "Tetzel"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_rt, 0, err_rt)
        self.assertIn("Tetzel:     +1 StPetersCP (4 -> 0) (+1 StPetersVP -> 1/5!)", out_rt)
        self.assertIn("CONVERTED to Catholic!", out_rt)

        # 3. Home cards: #2 Holy Roman Emperor (5 CP), #3 Six Wives --dow Scotland (At War + 5 CP), #37 Wartburg (Luther commit)
        self.bridge.extra_hands["Hapsburgs"] = [
            {"id": "c_hre", "name": "Holy Roman Emperor", "basicName": "Holy Roman Emperor", "image": "HIS-002.png", "properties": {"CP": "5", "Home": "1"}, "commands": [{"name": "Play as Event"}]},
        ]
        self.bridge.extra_hands["England"] = [
            {"id": "c_6w", "name": "Six Wives of Henry VIII", "basicName": "Six Wives of Henry VIII", "image": "HIS-003.png", "properties": {"CP": "5", "Home": "1"}, "commands": [{"name": "Play as Event"}]},
        ]
        self.bridge.extra_hands["Protestant"] = [
            {"id": "c_wart", "name": "The Wartburg", "basicName": "The Wartburg", "image": "HIS-037.png", "properties": {"CP": "4"}, "commands": [{"name": "Play as Response"}]},
            {"id": "c_his", "name": "Here I Stand", "basicName": "Here I Stand", "image": "HIS-007.png", "properties": {"CP": "5", "Home": "1"}, "commands": [{"name": "Play as Event"}]},
        ]
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.reset_impulse_ledger(rt, active_power="Hapsburgs")
        )
        rc_hre, out_hre, err_hre = _run_his(
            ["--config", self.cfg_path, "play", "Holy Roman Emperor", "--as", "event"],
            {"HIS_ROLE": "Hapsburgs"},
        )
        self.assertEqual(rc_hre, 0, err_hre)
        self.assertIn("Impulse CP budget initialized: 5 CP", out_hre)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["cpBudget"], 5)

        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.reset_impulse_ledger(rt, active_power="England")
        )
        rc_6w, out_6w, err_6w = _run_his(
            ["--config", self.cfg_path, "play", "Six Wives", "--as", "event", "--dow", "Scotland"],
            {"HIS_ROLE": "England"},
        )
        self.assertEqual(rc_6w, 0, err_6w)
        self.assertIn("Declared war on Scotland", out_6w)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["cpBudget"], 5)

        rc_wb, out_wb, err_wb = _run_his(
            ["--config", self.cfg_path, "play", "The Wartburg", "--as", "response"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_wb, 0, err_wb)
        self.assertIn("Committed Luther on Religion board (The Wartburg)", out_wb)

        # 4. `./his retrieve` pulls card from Discard Pile under Here I Stand
        self.bridge.discard_pieces = [
            {"id": "disc_75", "basicName": "Erasmus", "name": "Erasmus", "image": "HIS-075.png", "properties": {"CP": "2"}},
        ]
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Protestant"),
                bridge_common.record_impulse_card(rt, "Protestant", "Here I Stand", None, card_mode="event", event_effects=["here_i_stand"]),
            ),
        )
        rc_ret, out_ret, err_ret = _run_his(["--config", self.cfg_path, "retrieve", "Erasmus"], {"HIS_ROLE": "Protestant"})
        self.assertEqual(rc_ret, 0, err_ret)
        self.assertIn("Retrieved #75 Erasmus", out_ret)

        # 5. `./his leader` --to --with and --capture
        rc_l1, out_l1, err_l1 = _run_his(
            ["--config", self.cfg_path, "leader", "Charles V", "--to", "Vienna", "--with", "Alva"],
            {"HIS_ROLE": "Hapsburgs"},
        )
        self.assertEqual(rc_l1, 0, err_l1)
        self.assertIn("Relocated Charles V -> Vienna", out_l1)
        self.assertIn("Relocated Duke of Alva -> Vienna", out_l1)

        rc_l2, out_l2, err_l2 = _run_his(
            ["--config", self.cfg_path, "leader", "Charles V", "--capture", "France"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_l2, 0, err_l2)
        self.assertIn("Captured by France", out_l2)

        # 6. chateau --roll auto-updates VP AND auto-draws cards + prints discard reminder
        self.bridge.map_pieces.append({"id": "fr_ch_ldr", "basicName": "Francis I", "name": "Francis I", "location": "Paris", "zone": "", "properties": {"Type": "Army Leader"}})
        self.bridge.pc_pieces.append({"id": "ch_vp", "basicName": "Chateaux VP", "name": "Chateaux VP", "zone": "French Chateaux", "location": "1C", "commands": [{"name": "Add VP"}]})
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="France"),
                bridge_common.record_impulse_card(rt, "France", "Patron of the Arts", None, card_mode="event", event_effects=["patron_of_the_arts"]),
            ),
        )
        self.bridge.dice_queue = [[6]]  # 6 + 2 (Paris? actually 0) -> 6 -> +1 VP, Draw 1; pass --mod +2 -> 8 -> +1 VP, Draw 2, discard 1
        self.bridge.requests.clear()
        rc_ch, out_ch, err_ch = _run_his(["--config", self.cfg_path, "chateau", "--roll", "--mod", "2"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_ch, 0, err_ch)
        self.assertIn("[ChateauxVP UPDATED]", out_ch)
        self.assertIn("[DREW 2 CARD(S)]", out_ch)
        self.assertIn("Discard 1 card", out_ch)
        draw_reqs = [b for _, p, b in self.bridge.requests if p == "/api/decks/draw"]
        self.assertTrue(draw_reqs and draw_reqs[-1]["count"] == 2 and draw_reqs[-1]["toSide"] == "France")

    def test_role_help_token_diet_seen_cards_override_audit_and_on_deck(self):
        # 1. Role-scoped --help hides GM-only & raw primitives for Power AI; --all-commands exposes them
        p_ai = his.build_parser(caller_role="France", show_all_commands=False)
        help_ai = p_ai.format_help()
        self.assertNotIn("==SUPPRESS==", help_ai)
        self.assertNotIn("deal-turn", help_ai)
        self.assertNotIn("capture-key", help_ai)
        self.assertIn("transport", help_ai)
        self.assertIn("respond", help_ai)
        self.assertIn("leader", help_ai)
        # Hidden commands remain parseable when explicitly invoked
        parsed_hidden = p_ai.parse_args(["move", "p1", "--to", "Paris"])
        self.assertEqual(parsed_hidden.command, "move")

        p_all = his.build_parser(caller_role="France", show_all_commands=True)
        help_all = p_all.format_help()
        self.assertIn("deal-turn", help_all)

        # 2. Token diet: hand, space, sitrep hide piece IDs for Power AI & deduplicate seen card text
        rc_h, out_h, err_h = _run_his(["--config", self.cfg_path, "hand"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_h, 0, err_h)
        self.assertNotIn("id=card_patron", out_h)

        rc_h_ids, out_h_ids, _ = _run_his(["--config", self.cfg_path, "hand", "--ids"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_h_ids, 0)
        self.assertIn("id=card_patron", out_h_ids)

        rc_sp, out_sp, err_sp = _run_his(["--config", self.cfg_path, "space", "Milan"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_sp, 0, err_sp)
        self.assertNotIn("Markers:", out_sp)
        self.assertNotIn("(fr4)", out_sp)

        rc_s1, out_s1, err_s1 = _run_his(["--config", self.cfg_path, "sitrep"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_s1, 0, err_s1)
        self.assertNotIn("previously seen card text(s) omitted", out_s1)

        rc_s2, out_s2, err_s2 = _run_his(["--config", self.cfg_path, "sitrep"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_s2, 0, err_s2)
        self.assertIn("previously seen card text(s) omitted", out_s2)

        rc_s3, out_s3, err_s3 = _run_his(["--config", self.cfg_path, "sitrep", "--full-hand"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_s3, 0, err_s3)
        self.assertNotIn("previously seen card text(s) omitted", out_s3)

        # 3. --override "<reason>" emits [OVERRIDE] chat + runtime + appears in log --audit
        self.bridge.requests.clear()
        rc_ov, out_ov, err_ov = _run_his(
            ["--config", self.cfg_path, "draw", "3", "--override", "Test Card: draw 3"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_ov, 0, err_ov)
        chat_reqs = [b["message"] for _, p, b in self.bridge.requests if p == "/api/chat"]
        self.assertTrue(any("[OVERRIDE France draw] Test Card: draw 3" in m for m in chat_reqs))
        rt_after = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertTrue(any(o["reason"] == "Test Card: draw 3" for o in rt_after["impulse"]["overrides"]))

        self.bridge.log_entries.append({
            "seq": 50,
            "text": "<France> - [ACT] [OVERRIDE France draw] Test Card: draw 3",
        })
        rc_aud, out_aud, err_aud = _run_his(["--config", self.cfg_path, "log", "--all", "--audit"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_aud, 0, err_aud)
        self.assertIn("--- Overrides (1) ---", out_aud)
        self.assertIn("Test Card: draw 3", out_aud)

        # 4. Opt-in `onDeck` triggers [ON-DECK] prep ping in `./his next`
        self.session["onDeck"] = True
        bridge_common.atomic_write_json(self.cfg_path, self.session)
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="England"),
                bridge_common.record_impulse_card(rt, "England", "Test Card", 3, card_mode="cp"),
            ),
        )
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]) as mock_od:
            rc_nx, out_nx, err_nx = _run_his(
                ["--config", self.cfg_path, "next", "Played Test Card"],
                {"HIS_ROLE": "England"},
            )
            self.assertEqual(rc_nx, 0, err_nx)
            self.assertIn("Baton passed -> @France", out_nx)
            self.assertEqual(mock_od.call_count, 1)
            od_role, _od_pane, od_msg = mock_od.call_args[0][0][0]
            self.assertEqual(od_role, "Papacy")
            self.assertIn("[ON-DECK]", od_msg)
            self.assertIn("READ-ONLY ONLY", od_msg)

    def test_game7_fixes_and_simplification_regressions(self):
        # 1. Codex launch command isolates from shared app-server-daemon and injects HIS_ROLE via shell_environment_policy
        codex_cmd = orchestration._relaunch_cmd_for_harness("codex", "England", "/tmp/his")
        self.assertIn("--no-daemon", codex_cmd)
        self.assertIn('shell_environment_policy.set.HIS_ROLE="England"', codex_cmd)

        # 2. 2P Variant card filter: card_meta_index() and `./his card` return 6P text for all 7 duplicate cards
        by_num, _by_title = board.card_meta_index()
        for num in (5, 13, 60, 63, 70, 71, 95):
            self.assertFalse(by_num[num].get("variant2P"), f"Card #{num} should be 6P entry, not variant2P")
        rc_c5, out_c5, err_c5 = _run_his(["--config", self.cfg_path, "card", "Papal Bull"], {"HIS_ROLE": "Papacy"})
        self.assertEqual(rc_c5, 0, err_c5)
        self.assertIn("Excommunicate", out_c5)
        self.assertNotIn("2P Variant", out_c5)

        # 3. Smart-quote normalization: typographic apostrophe matches ASCII card title
        self.assertEqual(his_infra.norm_key("Luther\u2019s 95 Theses"), his_infra.norm_key("Luther's 95 Theses"))
        rc_sq, out_sq, err_sq = _run_his(["--config", self.cfg_path, "card", "Luther\u2019s 95 Theses"], {"HIS_ROLE": "Protestant"})
        self.assertEqual(rc_sq, 0, err_sq)
        self.assertIn("Luther's 95 Theses", out_sq)

        # 4. #8 Luther's 95 Theses: `--as mandatory` falls back to 'Play as Event', suppresses 0-CP note,
        #    and seeds refoBonusDice=1 visible in `./his refo` preview BEFORE `--roll`!
        self.bridge.extra_hands = {
            "Protestant": [
                {
                    "id": "card_95t",
                    "name": "Luther's 95 Theses",
                    "basicName": "Luther's 95 Theses",
                    "properties": {"CP": "0", "Home": "0", "Card": "1"},
                    "cardText": "5 Reformation attempts in German zone with +1 die.",
                    "commands": [{"name": "Play as Event", "enabled": True}],
                },
                {
                    "id": "card_his",
                    "name": "Here I Stand",
                    "basicName": "Here I Stand",
                    "properties": {"CP": "5", "Home": "1", "Card": "0"},
                    "cardText": "Substitute Luther into a German debate.",
                    "commands": [{"name": "Play for CP", "enabled": True}, {"name": "Play as Event", "enabled": True}],
                },
            ],
            "Papacy": [
                {
                    "id": "card_pap4",
                    "name": "Papal Decree",
                    "basicName": "Papal Decree",
                    "properties": {"CP": "4", "Home": "0", "Card": "1"},
                    "cardText": "4 CP test card.",
                    "commands": [{"name": "Play for CP", "enabled": True}],
                },
            ],
        }
        self.bridge.map_pieces.extend([
            {"id": "hex_leip_g7", "name": "N", "basicName": "", "location": "Leipzig", "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "hex_witt_g7", "name": "N", "basicName": "", "location": "Wittenberg", "properties": {"Status": "16", "Unrest": "N"}},
        ])
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.reset_impulse_ledger(rt, active_power="Protestant")
        )
        rc_95, out_95, err_95 = _run_his(
            ["--config", self.cfg_path, "play", "Luther\u2019s 95 Theses", "--as", "mandatory"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_95, 0, err_95)
        self.assertIn("Play as Event", out_95)
        self.assertNotIn("ensure both Event and CP are applied", out_95)

        rc_rp, out_rp, err_rp = _run_his(
            ["--config", self.cfg_path, "refo", "Leipzig", "--json"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_rp, 0, err_rp)
        rp_data = json.loads(out_rp)
        self.assertEqual(rp_data["eventBonusDice"], 1)  # seeded by #8 Luther's 95 Theses!
        self.assertEqual(rp_data["protestantTotalDice"], rp_data["protestantBaseDice"] + rp_data["protestantBonusDice"])

        # 5. Off-turn `respond --card "Here I Stand"` uses Play as Event fallback & does NOT clobber active Papacy impulse!
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Papacy"),
                bridge_common.record_impulse_card(rt, "Papacy", "Papal Decree", 4, card_mode="cp"),
            ),
        )
        self.bridge.eligible_sides = ["Protestant"]
        delivered = []
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc_dr, out_dr, err_dr = _run_his(
                ["--config", self.cfg_path, "react", "--trigger", "debate_german", "--announce", "Papacy debates in German zone?"],
                {"HIS_ROLE": "Papacy"},
            )
            self.assertEqual(rc_dr, 0, err_dr)
            # No double punctuation ('?.' or '..' after announce) in react prompt!
            self.assertTrue(delivered)
            self.assertNotIn("?.", delivered[-1][2])
            self.assertIn("Papacy debates in German zone? Do you play", delivered[-1][2])

            rc_his, out_his, err_his = _run_his(
                ["--config", self.cfg_path, "respond", "--card", "Here I Stand"],
                {"HIS_ROLE": "Protestant"},
            )
            self.assertEqual(rc_his, 0, err_his)
            self.assertIn("[HERE I STAND]", delivered[-1][2])

        rt_after_his = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt_after_his["impulse"]["power"], "Papacy")
        self.assertEqual(rt_after_his["impulse"]["card"], "Papal Decree")
        self.assertEqual(rt_after_his["impulse"]["cpBudget"], 4)
        self.assertTrue(any(c["power"] == "Protestant" and c["card"] == "Here I Stand" for c in rt_after_his["impulse"]["combatCards"]))

        # Papacy's `./his next` succeeds with zero warnings and clean single punctuation!
        self.bridge.requests.clear()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc_pn, out_pn, err_pn = _run_his(
                ["--config", self.cfg_path, "next", "Debate done"],
                {"HIS_ROLE": "Papacy"},
            )
        self.assertEqual(rc_pn, 0, err_pn)
        self.assertEqual(err_pn, "")
        chat_msgs = [b["message"] for _, p, b in self.bridge.requests if p == "/api/chat"]
        self.assertTrue(any("Debate done." in m and ".." not in m for m in chat_msgs))

        # 6. `leader Luther --excommunicate` targets Map Reformer (no DebateVal), NOT Religion Debater!
        self.bridge.map_pieces.append({
            "id": "ref_luth_map",
            "basicName": "Luther",
            "name": "Luther",
            "location": "Wittenberg",
            "zone": "",
            "properties": {},
            "commands": [{"name": "Excommunicate"}],
        })
        self.bridge.religion_pieces.append({
            "id": "deb_luth_rel",
            "basicName": "Luther",
            "name": "Uncommitted",
            "location": "Lutheran Uncommitted",
            "zone": "Debaters",
            "properties": {"DebateVal": "4", "Religion": "Lutheran", "Commitment": "Uncommitted"},
            "commands": [{"name": "Excommunicate"}],
        })
        self.bridge.requests.clear()
        rc_ex, out_ex, err_ex = _run_his(
            ["--config", self.cfg_path, "leader", "Luther", "--excommunicate"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_ex, 0, err_ex)
        batch_acts = [a for _, p, b in self.bridge.requests if p == "/api/batch" for a in (b.get("actions") or [])]
        self.assertTrue(any(a.get("pieceId") == "ref_luth_map" and a.get("command") == "Excommunicate" for a in batch_acts))
        self.assertFalse(any(a.get("pieceId") == "deb_luth_rel" for a in batch_acts))

        # 7. 2-sided minor counter flip (`Hungary 2/4` -> Flip to 2 with empty pool; `-4reg` -> Eliminate)
        self.bridge.map_pieces.extend([
            {"id": "hex_buda", "name": "N", "basicName": "", "location": "Buda", "properties": {"Status": "7", "Unrest": "N"}},
            {"id": "hun_24", "basicName": "Hungary 2/4", "name": "4 Hungarian regulars", "location": "Buda", "zone": "", "properties": {}},
        ])
        decoded_b, _ = board.decode_spaces({"pieces": self.bridge.map_pieces}, board.load_map_json())
        plan_flip = board.plan_unit_adjustment(
            decoded_b["Buda"], None, [], "Hungary", "regular", -2,
            dest_payload={"map": "Map", "region": "Buda"}, actor="Ottoman",
            commands_by_id={"hun_24": ["Flip", "Eliminate"]},
        )
        self.assertEqual(plan_flip["targetTotal"], 2)
        self.assertEqual(plan_flip["flipped"], ["4->2 (hun_24)"])
        self.assertEqual(plan_flip["actions"], [{"op": "command", "pieceId": "hun_24", "command": "Flip", "actor": "Ottoman"}])

        plan_elim = board.plan_unit_adjustment(
            decoded_b["Buda"], None, [], "Hungary", "regular", -4,
            dest_payload={"map": "Map", "region": "Buda"}, actor="Ottoman",
            commands_by_id={"hun_24": ["Flip", "Eliminate"]},
        )
        self.assertEqual(plan_elim["targetTotal"], 0)
        self.assertEqual(plan_elim["actions"], [{"op": "command", "pieceId": "hun_24", "command": "Eliminate", "actor": "Ottoman"}])

        # 8. `--side` alias on `forces` & `pool`
        rc_fs, out_fs, err_fs = _run_his(["--config", self.cfg_path, "forces", "--side", "France"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_fs, 0, err_fs)
        self.assertIn("France", out_fs)
        rc_ps, out_ps, err_ps = _run_his(["--config", self.cfg_path, "pool", "--side", "France"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_ps, 0, err_ps)
        self.assertIn("French regular", out_ps)
        self.assertNotIn("Ottoman", out_ps)

        # 9. `Cannot pass yet` sitrep alert is gated to phase=='action' only
        al_spring = board.compute_sitrep_alerts(
            "France", self.bridge.france_hand, {}, {},
            runtime={"phase": "spring", "activePower": "France"},
        )
        self.assertFalse(any("Cannot pass yet" in a for a in al_spring))
        al_action = board.compute_sitrep_alerts(
            "France", self.bridge.france_hand, {}, {},
            runtime={"phase": "action", "activePower": "France"},
        )
        self.assertTrue(any("Cannot pass yet" in a for a in al_action))

        # 10. Professional Rowers timing hint says "after rolling" (not "before rolling")
        with open(os.path.join(_SCRIPT_DIR, "his_cli", "commands", "military.py"), "r", encoding="utf-8") as mf:
            mil_src = mf.read()
        self.assertIn("may be played after rolling", mil_src)
        self.assertNotIn("before rolling", mil_src)

    def test_debate_and_refo_rules_fixes(self):
        map_j = board.load_map_json()

        # 1. Bullinger Round 2 insertion in English zone (fails without --round2, succeeds with --round2!)
        self.bridge.religion_pieces = [
            {"id": "deb_camp", "basicName": "Campeggio", "name": "Uncommitted", "location": "Catholic Uncommitted", "properties": {"DebateVal": "2", "Religion": "Catholic", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}]},
            {"id": "deb_tetz", "basicName": "Tetzel", "name": "Uncommitted", "location": "Catholic Uncommitted", "properties": {"DebateVal": "1", "Religion": "Catholic", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}]},
            {"id": "deb_tyn", "basicName": "Tyndale", "name": "Uncommitted", "location": "Anglican Uncommitted", "properties": {"DebateVal": "2", "Religion": "Anglican", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}]},
            {"id": "deb_bul", "basicName": "Bullinger", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "2", "Religion": "Lutheran", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}]},
        ]
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Papacy"),
                bridge_common.record_impulse_card(rt, "Papacy", "Pirate Haven", 3, card_mode="cp"),
            ),
        )
        rc_b_bad, _, err_b_bad = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "English", "--attacker", "Tetzel", "--defender", "Bullinger", "--dry-run"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertNotEqual(rc_b_bad, 0)
        self.assertIn("--round2", err_b_bad)

        self.bridge.dice_queue = [[1, 1, 5, 3], [5, 6, 1, 2]]
        rc_b_ok, out_b_ok, err_b_ok = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "English", "--attacker", "Tetzel", "--defender", "Bullinger", "--round2", "--resolve", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_b_ok, 0, err_b_ok)
        db_ok = json.loads(out_b_ok)
        self.assertEqual(db_ok["zone"], "English")
        self.assertEqual(db_ok["defender"], "Bullinger")
        self.assertEqual(db_ok["defDice"], 4)

        # 2. Round 2 tiebreaker pool fallback: sole committed Tyndale is drawn automatically instead of crashing;
        #    and if R1 targeted committed, R2 still picks uncommitted first!
        self.bridge.religion_pieces = [
            {"id": "deb_tetz", "basicName": "Tetzel", "name": "Uncommitted", "location": "Catholic Uncommitted", "properties": {"DebateVal": "1", "Religion": "Catholic", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}]},
            {"id": "deb_camp", "basicName": "Campeggio", "name": "Committed", "location": "Catholic Uncommitted", "properties": {"DebateVal": "2", "Religion": "Catholic", "Commitment": "Committed"}, "commands": [{"name": "Uncommit"}]},
            {"id": "deb_tyn", "basicName": "Tyndale", "name": "Committed", "location": "Anglican Uncommitted", "properties": {"DebateVal": "2", "Religion": "Anglican", "Commitment": "Committed"}, "commands": [{"name": "Uncommit"}]},
        ]
        rc_r2_fb, out_r2_fb, err_r2_fb = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "English", "--round2", "--draw", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_r2_fb, 0, err_r2_fb)
        dr2 = json.loads(out_r2_fb)
        self.assertEqual(dr2["attacker"]["name"], "Tetzel")
        self.assertEqual(dr2["defender"]["name"], "Tyndale")
        self.assertEqual(dr2["defDice"], 3)  # committed Tyndale: 2 + 1 = 3d6

        # If R1 targeted committed Carlstadt (tied) and uncommitted Bucer exists, R2 picks uncommitted Bucer (ignoring --target committed)!
        self.bridge.religion_pieces = [
            {"id": "deb_tetz", "basicName": "Tetzel", "name": "Uncommitted", "location": "Catholic Uncommitted", "properties": {"DebateVal": "1", "Religion": "Catholic", "Commitment": "Uncommitted"}},
            {"id": "deb_carl", "basicName": "Carlstadt", "name": "Committed", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "1", "Religion": "Lutheran", "Commitment": "Committed"}},
            {"id": "deb_buc", "basicName": "Bucer", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "2", "Religion": "Lutheran", "Commitment": "Uncommitted"}},
        ]
        rc_r2_u, out_r2_u, err_r2_u = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "German", "--target", "committed", "--round2", "--draw", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_r2_u, 0, err_r2_u)
        self.assertEqual(json.loads(out_r2_u)["defender"]["name"], "Bucer")

        # 3. Mary I doubles Papal ATTACKER value in English zone ONLY (not Papal defender!)
        self.bridge.pc_pieces = [
            {"id": "rul_mary", "basicName": "EngRuler", "name": "Mary I", "zone": "England Ruler", "location": "England Ruler", "properties": {"EngRuler": "Mary I"}},
        ]
        self.bridge.religion_pieces = [
            {"id": "deb_camp", "basicName": "Campeggio", "name": "Uncommitted", "location": "Catholic Uncommitted", "properties": {"DebateVal": "2", "Religion": "Catholic", "Commitment": "Uncommitted"}},
            {"id": "deb_tyn", "basicName": "Tyndale", "name": "Uncommitted", "location": "Anglican Uncommitted", "properties": {"DebateVal": "2", "Religion": "Anglican", "Commitment": "Uncommitted"}},
        ]
        rc_m_pap, out_m_pap, err_m_pap = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "English", "--side", "Papacy", "--attacker", "Campeggio", "--defender", "Tyndale", "--dry-run", "--json"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_m_pap, 0, err_m_pap)
        self.assertEqual(json.loads(out_m_pap)["attDice"], 7)  # 2*2 + 3 = 7d6
        rc_m_prot, out_m_prot, err_m_prot = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "English", "--side", "Protestant", "--attacker", "Tyndale", "--defender", "Campeggio", "--dry-run", "--json"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_m_prot, 0, err_m_prot)
        self.assertEqual(json.loads(out_m_prot)["defDice"], 4)  # 2 + 2 = 4d6 (NOT doubled when defending!)

        # 4. Here I Stand commits the replaced debater, AND burning Luther removes Luther Reformer from Map!
        witt = map_j["spaces"]["Wittenberg"]
        self.bridge.pc_pieces = []
        self.bridge.map_pieces = [
            {"id": "ref_luth_map", "basicName": "Luther", "name": "Luther", "location": "Wittenberg", "zone": "", "x": witt["x"], "y": witt["y"], "properties": {}},
        ]
        self.bridge.religion_pieces = [
            {"id": "deb_eck", "basicName": "Eck", "name": "Uncommitted", "location": "Catholic Uncommitted", "properties": {"DebateVal": "3", "Religion": "Catholic", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}]},
            {"id": "deb_carl", "basicName": "Carlstadt", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "1", "Religion": "Lutheran", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}]},
            {"id": "deb_luth", "basicName": "Luther", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "4", "Religion": "Lutheran", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}, {"name": "Burned at the Stake!"}]},
        ]
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Papacy"),
                bridge_common.record_impulse_card(rt, "Papacy", "Leipzig Debate", None, card_mode="event"),
            ),
        )
        rc_hd, out_hd, err_hd = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "German", "--attacker", "Eck", "--defender", "Carlstadt", "--draw", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_hd, 0, err_hd)
        self.bridge.requests.clear()
        # Eck rolls 5 hits vs Luther 0 hits (margin 5 > 4 -> Luther BURNED!)
        self.bridge.dice_queue = [[6, 6, 5, 5, 5, 1, 1], [1, 1, 1, 1, 1, 1]]
        rc_hr, out_hr, err_hr = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "German", "--defender", "Luther", "--resolve", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_hr, 0, err_hr)
        dhr = json.loads(out_hr)
        self.assertEqual(dhr["replacedDebaterCommitted"], "Carlstadt")
        self.assertEqual(dhr["reformerRemoved"], "Luther")
        cmds_sent = [(b.get("pieceId"), b.get("command")) for _, p, b in self.bridge.requests if p == "/api/pieces/command"]
        self.assertIn(("deb_carl", "Commit"), cmds_sent)
        self.assertIn(("deb_luth", "Burned at the Stake!"), cmds_sent)
        del_reqs = [b.get("pieceIds") for _, p, b in self.bridge.requests if p == "/api/pieces/delete"]
        self.assertIn(["ref_luth_map"], del_reqs)

        # 5. Debater Turn 4 setup handles EntryTurn="PostDivorce" (Cranmer, Coverdale, Latimer)
        self.bridge.religion_pieces = [
            {"id": "deb_cran", "basicName": "Cranmer", "name": "Uncommitted", "location": "offboard", "properties": {"DebateVal": "3", "Religion": "Anglican", "Commitment": "Uncommitted", "EntryTurn": "PostDivorce"}, "commands": [{"name": "Return to Pool"}]},
            {"id": "deb_cov", "basicName": "Coverdale", "name": "Uncommitted", "location": "offboard", "properties": {"DebateVal": "2", "Religion": "Anglican", "Commitment": "Uncommitted", "EntryTurn": "PostDivorce"}, "commands": [{"name": "Return to Pool"}]},
            {"id": "deb_calv", "basicName": "Calvin", "name": "Uncommitted", "location": "offboard", "properties": {"DebateVal": "4", "Religion": "Calvinist", "Commitment": "Uncommitted", "EntryTurn": "4"}, "commands": [{"name": "Return to Pool"}]},
        ]
        self.bridge.global_props["HenryDivorced"] = "False"
        rc_t4_no, out_t4_no, err_t4_no = _run_his(
            ["--config", self.cfg_path, "debater", "--turn-setup", "4", "--dry-run", "--json"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_t4_no, 0, err_t4_no)
        dt4_no = json.loads(out_t4_no)
        self.assertEqual(dt4_no["entered"], ["Calvin"])
        self.assertEqual(len(dt4_no["skippedConditional"]), 2)

        self.bridge.global_props["HenryDivorced"] = "True"
        rc_t4_yes, out_t4_yes, err_t4_yes = _run_his(
            ["--config", self.cfg_path, "debater", "--turn-setup", "4", "--dry-run", "--json"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_t4_yes, 0, err_t4_yes)
        self.assertEqual(set(json.loads(out_t4_yes)["entered"]), {"Calvin", "Cranmer", "Coverdale"})

        # 6. Counter-Reformation: Augsburg Confession gives -1 per Papal die (Paul III 6-1=5 loses to Prot 6!)
        zur = map_j["spaces"]["Zürich"]
        basel = map_j["spaces"]["Basel"]
        inns = map_j["spaces"]["Innsbruck"]
        leip = map_j["spaces"]["Leipzig"]
        prague = map_j["spaces"]["Prague"]
        self.bridge.pc_pieces = [
            {"id": "rul_paul", "basicName": "Pope", "name": "Paul III", "zone": "Papacy Ruler", "location": "Papacy Ruler", "properties": {"CurrentPope": "Paul III"}},
            {"id": "pc_gb", "basicName": "German Bible", "name": "German Bible", "zone": "Bibles", "location": "8", "properties": {}},
        ]
        self.bridge.map_pieces = [
            {"id": "hex_witt", "basicName": "", "name": "N", "location": "Wittenberg", "x": witt["x"], "y": witt["y"], "properties": {"Status": "16", "Unrest": "N"}},
            {"id": "hex_leip", "basicName": "", "name": "N", "location": "Leipzig", "x": leip["x"], "y": leip["y"], "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "hex_prag", "basicName": "", "name": "N", "location": "Prague", "x": prague["x"], "y": prague["y"], "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "hex_zur", "basicName": "", "name": "N", "location": "Zürich", "x": zur["x"], "y": zur["y"], "properties": {"Status": "17", "Unrest": "N"}},
            {"id": "hex_basel", "basicName": "", "name": "N", "location": "Basel", "x": basel["x"], "y": basel["y"], "properties": {"Status": "7", "Unrest": "N"}},
            {"id": "hex_inns", "basicName": "", "name": "N", "location": "Innsbruck", "x": inns["x"], "y": inns["y"], "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "mk_aug", "basicName": "Augsburg Confession", "name": "Augsburg Confession", "location": "Turn 3", "zone": "Turn Track", "properties": {}},
        ]
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Papacy"),
                bridge_common.record_impulse_card(rt, "Papacy", "Burn Card", 3, card_mode="cp"),
            ),
        )
        self.bridge.dice_queue = [[6, 5], [6]]  # Papal 6 -> 5 vs Prot 6 -> Protestant HOLDS!
        rc_aug, out_aug, err_aug = _run_his(
            ["--config", self.cfg_path, "refo", "Zürich", "--counter", "--roll", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_aug, 0, err_aug)
        daug = json.loads(out_aug)
        self.assertEqual(daug["attDieMod"], -1)
        self.assertEqual(daug["attHighRaw"], 6)
        self.assertEqual(daug["attHigh"], 5)
        self.assertTrue(daug["attackerWinsTies"])  # Paul III + defaulted targetZone=German!
        self.assertFalse(daug["attackerWins"])

        # 7. Full Bible completion sets refoDieMod=+1 (not extra die!): 5+1=6 beats/ties 6 in German zone, NOT in Prague!
        self.bridge.global_props["GermanNTCP"] = "6"
        self.bridge.global_props["GermanBibleCP"] = "8"
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Protestant"),
                bridge_common.record_impulse_card(rt, "Protestant", "Bible Card", 2, card_mode="cp"),
            ),
        )
        rc_gb, out_gb, err_gb = _run_his(
            ["--config", self.cfg_path, "track", "german-bible", "+2"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_gb, 0, err_gb)
        self.assertIn("for these 6 attempts", out_gb)
        rt_gb = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt_gb["impulse"]["refoDieMod"], 1)
        self.assertEqual(rt_gb["impulse"]["refoBonusDice"], 0)

        self.bridge.dice_queue = [[5], [6]]  # In German Leipzig: 5+1=6 ties 6 -> Protestant WINS!
        rc_b1, out_b1, err_b1 = _run_his(
            ["--config", self.cfg_path, "refo", "Leipzig", "--roll", "--json"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_b1, 0, err_b1)
        db1 = json.loads(out_b1)
        self.assertEqual(db1["attDieMod"], 1)
        self.assertEqual(db1["attHigh"], 6)
        self.assertTrue(db1["attackerWins"])

        self.bridge.dice_queue = [[5], [6]]  # Outside German (Prague): attDieMod=0 -> 5 vs 6 -> HOLDS!
        rc_b2, out_b2, err_b2 = _run_his(
            ["--config", self.cfg_path, "refo", "Prague", "--roll", "--json"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_b2, 0, err_b2)
        db2 = json.loads(out_b2)
        self.assertEqual(db2["attDieMod"], 0)
        self.assertEqual(db2["attHigh"], 5)
        self.assertFalse(db2["attackerWins"])

        # 8. Omitting --target-zone defaults to target space's language + Zwingli carries across bundle + clears at bundle end!
        self.bridge.religion_pieces = [
            {"id": "deb_zwi", "basicName": "Zwingli", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "3", "Religion": "Lutheran", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}]},
            {"id": "deb_carl", "basicName": "Carlstadt", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "1", "Religion": "Lutheran", "Commitment": "Uncommitted"}, "commands": [{"name": "Commit"}]},
        ]
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Protestant"),
                bridge_common.record_impulse_card(rt, "Protestant", "Treatise Card", 2, card_mode="cp"),
            ),
        )
        self.bridge.dice_queue = [[4, 1], [4, 2]]  # Tie 4 vs 4 -> wins because targetZone defaulted to German!
        rc_z1, out_z1, err_z1 = _run_his(
            ["--config", self.cfg_path, "refo", "Basel", "--roll", "--debater-bonus", "Zwingli", "--json"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_z1, 0, err_z1)
        dz1 = json.loads(out_z1)
        self.assertEqual(dz1["targetZone"], "German")
        self.assertTrue(dz1["attackerWinsTies"])
        self.assertTrue(dz1["attackerWins"])
        self.assertEqual(dz1["committedDebater"], "Zwingli")
        self.assertEqual(dz1["attDice"], 2)  # 1 base (adj Zürich) + 1 Zwingli = 2!

        # Mark Zwingli committed in mock bridge & verify Attempt #2 on Innsbruck STILL gets Zwingli's +1d6!
        self.bridge.religion_pieces[0]["name"] = "Committed"
        self.bridge.religion_pieces[0]["properties"]["Commitment"] = "Committed"
        self.bridge.dice_queue = [[5, 2], [3]]
        rc_z2, out_z2, err_z2 = _run_his(
            ["--config", self.cfg_path, "refo", "Innsbruck", "--roll", "--json"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_z2, 0, err_z2)
        dz2 = json.loads(out_z2)
        self.assertEqual(dz2["cpCost"], 0)
        self.assertEqual(dz2["attDice"], 2)  # 1 base (adj Zürich) + 1 carried Zwingli = 2!
        self.assertEqual(dz2["attemptsRemaining"], 0)
        rt_after_z = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertIsNone(rt_after_z["impulse"]["refoTargetZone"])
        self.assertIsNone(rt_after_z["impulse"]["refoDebater"])

        # 9. Cross-power CR event (#11 Defender of the Faith played by Protestant -> Papacy free CR preserves Protestant's impulse!)
        self.bridge.extra_hands["Protestant"] = [
            {
                "id": "card_dof",
                "name": "Defender of the Faith",
                "basicName": "Defender of the Faith",
                "image": "HIS-011.svg",
                "properties": {"CP": "2", "Home": "0"},
                "commands": [{"name": "Play Mandatory Event"}],
            }
        ]
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.reset_impulse_ledger(rt, active_power="Protestant")
        )
        rc_dof, out_dof, err_dof = _run_his(
            ["--config", self.cfg_path, "play", "Defender of the Faith", "--as", "mandatory"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_dof, 0, err_dof)
        self.bridge.dice_queue = [[3, 2], [4]]
        rc_pcr, out_pcr, err_pcr = _run_his(
            ["--config", self.cfg_path, "refo", "Zürich", "--counter", "--roll", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_pcr, 0, err_pcr)
        dpcr = json.loads(out_pcr)
        self.assertEqual(dpcr["cpCost"], 0)
        self.assertEqual(dpcr["attemptsRemaining"], 2)
        rt_dof = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt_dof["impulse"]["power"], "Protestant")
        self.assertEqual(rt_dof["impulse"]["cpBudget"], 2)
        self.assertEqual(rt_dof["impulse"]["cpSpent"], 0)

    def test_g7_pane_fixes_events_sail_winter_dow_react_and_audit_noise(self):
        # 1. #40 Machiavelli: The Prince (--as event --dow Hapsburgs) places At War & seeds 2 CP (no --free needed on march!)
        self.bridge.extra_hands["Ottoman"] = [
            {
                "id": "card_mach",
                "name": "Machiavelli: The Prince",
                "basicName": "Machiavelli: The Prince",
                "image": "HIS-040.svg",
                "properties": {"CP": "3", "Home": "0"},
                "commands": [{"name": "Play as Event"}],
            },
            {
                "id": "card_jan",
                "name": "Janissaries",
                "basicName": "Janissaries",
                "image": "HIS-001.svg",
                "properties": {"CP": "5", "Home": "1"},
                "commands": [{"name": "Play as Event"}],
            },
        ]
        self.bridge.eligible_sides = []
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.reset_impulse_ledger(rt, active_power="Ottoman")
        )
        self.bridge.requests.clear()
        rc_m, out_m, err_m = _run_his(
            ["--config", self.cfg_path, "play", "Machiavelli", "--as", "event", "--dow", "Hapsburgs"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_m, 0, err_m)
        self.assertIn("initialized 2 CP budget", out_m)
        rt_m = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt_m["impulse"]["cpBudget"], 2)
        self.assertTrue(
            any(
                p == "/api/batch"
                and any(a.get("op") == "spawn" and a.get("slot") == "At War" and a.get("region") == "Ottomans and Hapsburgs" for a in (b.get("actions") or []))
                for _, p, b in self.bridge.requests
            )
        )

        # 2. #1 Janissaries Event seeds 4 free Ottoman regulars -> `build` charges 0 CP & no [OVERRIDE] even with defensive --free!
        self.bridge.map_pieces.append(
            {"id": "key_ist", "basicName": "Ottoman Key", "name": "N", "location": "Istanbul", "properties": {"Power": "Ottoman", "Unrest": "N"}}
        )
        self.bridge.pool_pieces.append(
            {"id": "pool_ott_4", "basicName": "Ottoman 4", "name": "4 Ottoman regulars", "location": "offboard", "properties": {}}
        )
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.reset_impulse_ledger(rt, active_power="Ottoman")
        )
        rc_j, out_j, err_j = _run_his(
            ["--config", self.cfg_path, "play", "Janissaries", "--as", "event"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_j, 0, err_j)
        self.assertIn("up to 4 free regular(s)", out_j)
        self.bridge.requests.clear()
        rc_jb, out_jb, err_jb = _run_his(
            ["--config", self.cfg_path, "build", "Istanbul", "--units", "4reg", "--free", "--json"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_jb, 0, err_jb)
        djb = json.loads(out_jb)
        self.assertEqual(djb["cpCost"], 0)
        self.assertEqual(djb["eventFreeUsed"], 4)
        rt_jb = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt_jb["impulse"]["freeBuildRemaining"], 0)
        self.assertEqual(rt_jb["impulse"]["overrides"], [])

        # 3. Cross-power free Event debate (#58 Spanish Inquisition played by Hapsburgs -> Papacy debates at 0 CP, preserves Hapsburgs' impulse)
        self.bridge.religion_pieces = [
            {"id": "deb_eck", "basicName": "Eck", "name": "Uncommitted", "location": "Catholic Uncommitted", "properties": {"DebateVal": "3", "Religion": "Catholic", "Commitment": "Uncommitted"}},
            {"id": "deb_buc", "basicName": "Bucer", "name": "Uncommitted", "location": "Lutheran Uncommitted", "properties": {"DebateVal": "2", "Religion": "Lutheran", "Commitment": "Uncommitted"}},
        ]
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Hapsburgs"),
                bridge_common.record_impulse_card(rt, "Hapsburgs", "Spanish Inquisition", None, card_mode="event"),
            ),
        )
        self.bridge.dice_queue = [[6, 5, 1, 1, 1, 1, 1], [1, 1, 1, 1]]
        rc_si, out_si, err_si = _run_his(
            ["--config", self.cfg_path, "debate", "--zone", "German", "--attacker", "Eck", "--defender", "Bucer", "--free", "--resolve", "--json"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_si, 0, err_si)
        dsi = json.loads(out_si)
        self.assertEqual(dsi["cpCost"], 0)
        rt_si = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt_si["impulse"]["power"], "Hapsburgs")
        self.assertEqual(rt_si["impulse"]["card"], "Spanish Inquisition")
        self.assertEqual(rt_si["impulse"]["overrides"], [])

        # 4. Off-turn Here I Stand does NOT clobber Papacy's impulse even if activePower is None
        self.bridge.extra_hands["Protestant"] = [
            {
                "id": "card_his",
                "name": "Here I Stand",
                "basicName": "Here I Stand",
                "image": "HIS-007.svg",
                "properties": {"CP": "5", "Home": "1"},
                "commands": [{"name": "Play as Event"}],
            }
        ]
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Papacy"),
                bridge_common.record_impulse_card(rt, "Papacy", "Papal Bull", None, card_mode="event"),
                bridge_common.set_active_power(rt, None),
            ),
        )
        rc_his, _, err_his = _run_his(
            ["--config", self.cfg_path, "play", "Here I Stand", "--as", "event"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_his, 0, err_his)
        rt_his = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt_his["impulse"]["power"], "Papacy")
        self.assertEqual(rt_his["impulse"]["card"], "Papal Bull")

        # 5. Spurious --free audit suppressed on 0-CP flip --religion & track piracy, but KEPT on 2-CP unrest clear
        self.bridge.map_pieces.extend([
            {"id": "hex_augs", "basicName": "", "name": "N", "location": "Augsburg", "properties": {"Status": "16", "Unrest": "N"}},
            {"id": "hex_erf_u", "basicName": "", "name": "N", "location": "Erfurt", "properties": {"Status": "2", "Unrest": "Y"}},
        ])
        self.bridge.pc_pieces.append(
            {"id": "pc_pir", "basicName": "Piracy VP", "name": "Piracy VP", "zone": "Ottoman Piracy", "location": "0", "properties": {}}
        )
        self.bridge.global_props["PiracyVP"] = "0"
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.reset_impulse_ledger(rt, active_power="Papacy")
        )
        rc_fl, _, err_fl = _run_his(
            ["--config", self.cfg_path, "flip", "Augsburg", "--religion", "Catholic", "--free"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_fl, 0, err_fl)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["overrides"], [])

        rc_tp, _, err_tp = _run_his(
            ["--config", self.cfg_path, "track", "piracy", "+1", "--free"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_tp, 0, err_tp)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["overrides"], [])

        rc_un, _, err_un = _run_his(
            ["--config", self.cfg_path, "flip", "Erfurt", "--unrest", "clear", "--free"],
            {"HIS_ROLE": "Papacy"},
        )
        self.assertEqual(rc_un, 0, err_un)
        self.assertTrue(len(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["overrides"]) >= 1)

        # 6. `sail --winter` works in winter phase at 0 CP, and non-sail CP spend resets `navalMovedIds`
        self.bridge.map_pieces.extend([
            {"id": "key_tun_w", "basicName": "Ottoman Key", "name": "N", "location": "Tunis", "properties": {"Power": "Ottoman"}},
            {"id": "cor_nac_w", "basicName": "Ottoman corsair", "name": "Ottoman corsair", "zone": "North African Coast", "location": "North African Coast", "properties": {"ShipType": "Ottoman corsair"}},
        ])
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.transition_runtime_phase(rt, "winter")
        )
        rc_sw, out_sw, err_sw = _run_his(
            ["--config", self.cfg_path, "sail", "North African Coast", "Tunis", "--all", "--winter", "--json"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_sw, 0, err_sw)
        self.assertEqual(json.loads(out_sw)["cpCost"], 0)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["overrides"], [])

        # Intervening non-sail CP spend clears navalMovedIds
        rt_nm = bridge_common.load_runtime(self.cfg_path, self.session)
        rt_nm["impulse"]["power"] = "Ottoman"
        rt_nm["impulse"]["navalMovedIds"] = ["ship_a"]
        bridge_common.record_impulse_cp(rt_nm, "Ottoman", 1)
        self.assertEqual(rt_nm["impulse"]["navalMovedIds"], [])

        # 7. GM Segment 9.6 DOW cue updates activePower -> England passes `next --phase dow` cleanly!
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.set_active_power(rt, "Hapsburgs", phase="dow")
        )
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc_cue, _, err_cue = _run_his(
                [
                    "--config", self.cfg_path, "send", "--to", "England",
                    "Turn 3 Segment 9.6 (Declarations of War): Ottoman passed; Hapsburgs passed. "
                    "Your turn in DOW order (England -> France -> Papacy -> Protestant). Hand off via ./his next --phase dow.",
                ],
                {"HIS_ROLE": "GM"},
            )
        self.assertEqual(rc_cue, 0, err_cue)
        rt_dow = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt_dow["activePower"], "England")
        self.assertEqual(rt_dow["phase"], "dow")
        rc_nx, out_nx, err_nx = _run_his(
            ["--config", self.cfg_path, "next", "--phase", "dow", "--passed", "England declares no wars."],
            {"HIS_ROLE": "England"},
        )
        self.assertEqual(rc_nx, 0, err_nx)
        self.assertIn("Baton passed (dow) -> @France", out_nx)

        # 8. `react --trigger debate_round2` and `--board-only` without `--trigger` open barrier without calling /api/reactions/eligible
        self.bridge.requests.clear()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc_r2, out_r2, err_r2 = _run_his(
                [
                    "--config", self.cfg_path, "react", "--trigger", "debate_round2", "--to", "Protestant",
                    "--label", "English Debate R2 (Bullinger)", "Insert Bullinger?",
                ],
                {"HIS_ROLE": "Papacy"},
            )
        self.assertEqual(rc_r2, 0, err_r2)
        self.assertIn("[WAITING]", out_r2)
        self.assertFalse(any(p == "/api/reactions/eligible" for _, p, _ in self.bridge.requests))
        _run_his(["--config", self.cfg_path, "react", "cancel"], {"HIS_ROLE": "Papacy"})

        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc_bo, out_bo, err_bo = _run_his(
                ["--config", self.cfg_path, "react", "--board-only", "--to", "Protestant", "--label", "Board Check", "Confirm?"],
                {"HIS_ROLE": "Papacy"},
            )
        self.assertEqual(rc_bo, 0, err_bo)
        self.assertIn("[WAITING]", out_bo)
        _run_his(["--config", self.cfg_path, "react", "cancel"], {"HIS_ROLE": "Papacy"})

        # 9. CLI ergonomics aliases: `spaces --owner/--zone`, `forces <Power>`, `pool <Power>`
        rc_sp, _, err_sp = _run_his(["--config", self.cfg_path, "spaces", "--owner", "France", "--zone", "French"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_sp, 0, err_sp)
        rc_fr, _, err_fr = _run_his(["--config", self.cfg_path, "forces", "France"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_fr, 0, err_fr)
        rc_pl, _, err_pl = _run_his(["--config", self.cfg_path, "pool", "France"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_pl, 0, err_pl)

    def test_foreign_war_cli_lifecycle_and_readouts(self):
        # 1. France plays #110 War in Persia --as event -> auto-stages card on Map with 4 Persians, -1 Card, War Winner 1VP reminder
        self.bridge.eligible_sides = []
        self.bridge.france_hand.append({
            "id": "card_persia_110",
            "name": "War in Persia",
            "basicName": "War in Persia",
            "image": "HIS-110.png",
            "properties": {"Card": "1"},
            "commands": [{"name": "Play as Event"}, {"name": "Play for CP"}],
        })
        self.bridge.pool_pieces.extend([
            {"id": f"ind_p{i}", "basicName": "Independent 1", "name": "1 Independent regular", "location": "offboard", "properties": {"Type": "1 Independent regular"}}
            for i in range(1, 6)
        ])
        self.bridge.pool_pieces.extend([
            {"id": "ott_pool_4", "basicName": "Ottoman 4", "name": "4 Ottoman regulars", "location": "offboard"},
            {"id": "ott_pool_1a", "basicName": "Ottoman 1", "name": "1 Ottoman regular", "location": "offboard"},
            {"id": "ott_pool_1b", "basicName": "Ottoman 1", "name": "1 Ottoman regular", "location": "offboard"},
            {"id": "ott_pool_2a", "basicName": "Ottoman 2", "name": "2 Ottoman regulars", "location": "offboard"},
        ])
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.set_active_power(rt, "France", phase="action")
        )
        self.bridge.requests.clear()
        rc_play, out_play, err_play = _run_his(
            ["--config", self.cfg_path, "play", "War in Persia", "--as", "event"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_play, 0, err_play)
        self.assertIn("Foreign War auto-staged on Map", out_play)
        batch_reqs = [b for m, p, b in self.bridge.requests if p == "/api/batch"]
        self.assertTrue(batch_reqs)
        stage_actions = batch_reqs[-1]["actions"]
        self.assertTrue(any(a.get("op") == "move" and a.get("pieceId") == "card_persia_110" and a.get("map") == "Map" for a in stage_actions))
        self.assertTrue(any(a.get("op") == "spawn" and a.get("slot") == "-1 Card" and a.get("map") == "Power Cards" for a in stage_actions))
        self.assertTrue(any(a.get("op") == "spawn" and a.get("slot") == "War Winner 1VP" and a.get("map") == "Map" for a in stage_actions))

        # 2. Populate active War in Persia on Map + Ibrahim (uncaptured) + Ferdinand (captured) -> check status, forces, audit-cards
        mx, my = board.FOREIGN_WAR_SPECS["persia"]["mapCoords"]
        fx, fy = board.FOREIGN_WAR_SPECS["persia"]["friendlyCoords"]
        ex, ey = board.FOREIGN_WAR_SPECS["persia"]["enemyCoords"]
        vx, vy = board.FOREIGN_WAR_SPECS["persia"]["vpCoords"]
        map_json = board.load_map_json()
        ist = map_json["spaces"]["Istanbul"]
        self.bridge.map_pieces.extend([
            {"id": "ist_key_fw", "basicName": "Ottoman Key", "name": "N", "location": "Istanbul", "x": ist["x"], "y": ist["y"], "properties": {"Power": "Ottoman"}},
            {"id": "ott_ist_4r", "basicName": "Ottoman 4", "name": "4 Ottoman regulars", "location": "Istanbul", "x": ist["x"], "y": ist["y"]},
            {"id": "ott_ist_1c", "basicName": "Ottoman 1", "name": "1 Ottoman cavalry", "location": "Istanbul", "x": ist["x"], "y": ist["y"]},
            {"id": "ldr_ibr_ist", "basicName": "Ibrahim", "name": "Ibrahim", "location": "Istanbul", "x": ist["x"], "y": ist["y"], "properties": {"Captured": "false"}},
            {"id": "card_persia_110", "basicName": "War in Persia", "name": "War in Persia", "x": mx, "y": my, "properties": {"Card": "1"}},
            {"id": "ww1_persia", "basicName": "War Winner 1VP", "name": "War Winner 1VP", "x": vx, "y": vy},
            {"id": "ind_p1", "basicName": "Independent 1", "name": "1 Independent regular", "x": ex, "y": ey},
            {"id": "ind_p2", "basicName": "Independent 1", "name": "1 Independent regular", "x": ex, "y": ey},
            {"id": "ind_p3", "basicName": "Independent 1", "name": "1 Independent regular", "x": ex, "y": ey},
            {"id": "ind_p4", "basicName": "Independent 1", "name": "1 Independent regular", "x": ex, "y": ey},
        ])
        self.bridge.pc_pieces.extend([
            {"id": "mk_m1_ott", "basicName": "-1 Card", "name": "-1 Card", "zone": "Ottoman Bonus VP", "location": "Ottoman", "x": 945, "y": 680},
            {"id": "ldr_ibr_pc_test", "basicName": "Suleiman", "name": "Suleiman", "zone": "Ottoman Bonus VP", "location": "Ottoman", "x": 900, "y": 680, "properties": {"Captured": "false"}},
            {"id": "ldr_ferd_cap", "basicName": "Ferdinand", "name": "Ferdinand", "zone": "French Bonus VP", "location": "France", "x": 400, "y": 400, "properties": {"Captured": "true"}},
        ])

        rc_st, out_st, err_st = _run_his(["--config", self.cfg_path, "status"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_st, 0, err_st)
        self.assertIn("ForeignWars=War in Persia", out_st)
        self.assertIn("Captives=Ferdinand (@ France)", out_st)
        self.assertNotIn("Suleiman", out_st.split("Captives=")[1].split("|")[0])

        rc_ac, out_ac, err_ac = _run_his(["--config", self.cfg_path, "audit-cards"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_ac, 0, err_ac)
        self.assertIn("Active Foreign War Cards (1):", out_ac)
        self.assertIn("War in Persia", out_ac)

        rc_fr, out_fr, err_fr = _run_his(["--config", self.cfg_path, "forces", "Ottoman"], {"HIS_ROLE": "Ottoman"})
        self.assertEqual(rc_fr, 0, err_fr)
        self.assertIn("Active Foreign Wars", out_fr)
        self.assertIn("War in Persia", out_fr)

        # 3. Ottoman diverts 4reg,1cav + Ibrahim from Istanbul -> War in Persia
        rc_dv, out_dv, err_dv = _run_his(
            ["--config", self.cfg_path, "foreign-war", "divert", "persia", "--from", "Istanbul:4reg,1cav", "--leader", "Ibrahim", "--json"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_dv, 0, err_dv)
        dv_j = json.loads(out_dv)
        self.assertEqual(dv_j["newFriendlyTotal"], 5)
        self.assertEqual(dv_j["leader"], "Ibrahim")

        # 4. Simulate 3/5 on Persia -> map land build BLOCKED (Rule 21.7), while `build persia` succeeds & honors Janissaries!
        self.bridge.map_pieces.append({"id": "ott_fw_3r", "basicName": "Ottoman 3", "name": "3 Ottoman regulars", "x": fx, "y": fy})
        self.bridge.map_pieces.append({"id": "ldr_ibr_fw", "basicName": "Ibrahim", "name": "Ibrahim", "x": fx, "y": fy, "properties": {"Captured": "false"}})
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.set_active_power(rt, "Ottoman", phase="action")
        )
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.record_impulse_card(
                rt, "Ottoman", "Janissaries", None, card_mode="event", free_build_kind="regular", free_build_remaining=4
            )
        )
        rc_blk, _, err_blk = _run_his(
            ["--config", self.cfg_path, "build", "Istanbul", "--units", "1reg"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_blk, 2)
        self.assertIn("Rule 21.7", err_blk)

        rc_bfw, out_bfw, err_bfw = _run_his(
            ["--config", self.cfg_path, "build", "persia", "--units", "2reg", "--json"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_bfw, 0, err_bfw)
        bfw_j = json.loads(out_bfw)
        self.assertEqual(bfw_j["cpCost"], 0)
        self.assertEqual(bfw_j["eventFreeUsed"], 2)
        self.assertEqual(bfw_j["newFriendlyTotal"], 5)

        # 5. Fight Foreign War --roll (1 CP): round 1 mixed units -> prompts losses; round 2 wipes Persians -> auto victory!
        self.bridge.map_pieces.append({"id": "ott_fw_1c", "basicName": "Ottoman 1", "name": "1 Ottoman cavalry", "x": fx, "y": fy})
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session, lambda rt: bridge_common.record_impulse_card(rt, "Ottoman", "Test Card", 3)
        )
        self.bridge.dice_queue = [[6, 5, 2, 1, 3], [6, 1, 2, 3]]  # Ottoman 2 hits, Persians 1 hit (mixed 3r+1c -> asks choice)
        rc_f1, out_f1, err_f1 = _run_his(
            ["--config", self.cfg_path, "foreign-war", "fight", "persia", "--roll", "--json"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_f1, 0, err_f1)
        f1 = json.loads(out_f1)
        self.assertEqual(f1["cpCost"], 1)
        self.assertEqual(f1["enemyLosses"], 2)
        self.assertEqual(f1["friendlyLosses"], 1)
        self.assertTrue(f1["friendlyNeedsChoice"])
        self.assertFalse(f1["victoryResolved"])
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["cpSpent"], 1)

        # Round 2: remove cavalry + 2 Persians to simulate post-round-1 state, then Ottoman rolls 2 hits -> auto victory!
        self.bridge.map_pieces = [p for p in self.bridge.map_pieces if p["id"] not in ("ott_fw_1c", "ind_p3", "ind_p4")]
        self.bridge.dice_queue = [[6, 5, 4, 2], [2, 3]]  # 2 Persian hits (eliminated!), 0 Ottoman hits -> auto-resolve victory!
        self.bridge.requests.clear()
        rc_f2, out_f2, err_f2 = _run_his(
            ["--config", self.cfg_path, "foreign-war", "fight", "persia", "--roll", "--json"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_f2, 0, err_f2)
        f2 = json.loads(out_f2)
        self.assertTrue(f2["victoryResolved"])
        self.assertEqual(f2["victory"]["returnTo"], "Istanbul")
        vic_actions = [a for _, p, b in self.bridge.requests if p == "/api/batch" for a in b["actions"]]
        self.assertTrue(any(a.get("op") == "move" and a.get("pieceId") == "ww1_persia" and a.get("zone") == "Ottoman Bonus VP" for a in vic_actions))
        self.assertTrue(any(a.get("op") == "delete" and a.get("pieceId") == "mk_m1_ott" for a in vic_actions))
        self.assertTrue(any(a.get("op") == "move" and a.get("pieceId") == "card_persia_110" and a.get("deck") == "Discard Pile" for a in vic_actions))

    def test_main3x_override_fixes_e2e(self):
        map_json = board.load_map_json()

        # 1. Home Card --as discard: dry-run validates & shows Power Cards/French Ruler; event discard succeeds
        #    without --override and NEVER sends the Home Card to Discard Pile!
        bridge_common.update_impulse_runtime(
            self.cfg_path,
            self.session,
            lambda rt: (
                bridge_common.set_active_power(rt, "England", phase="action"),
                bridge_common.record_impulse_card(rt, "England", "Mercenaries Demand Pay", None, card_mode="event"),
            ),
        )
        rc_hd_dry, out_hd_dry, err_hd_dry = _run_his(
            ["--config", self.cfg_path, "play", "Patron of the Arts", "--as", "discard", "--dry-run"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_hd_dry, 0, err_hd_dry)
        self.assertIn("Power Cards/French Ruler", out_hd_dry)
        self.assertNotIn("[VALIDATION VIOLATION]", out_hd_dry)

        self.bridge.requests.clear()
        rc_hd, out_hd, err_hd = _run_his(
            ["--config", self.cfg_path, "play", "Patron of the Arts", "--as", "discard"],
            {"HIS_ROLE": "France"},
        )
        self.assertEqual(rc_hd, 0, err_hd)
        self.assertIn("Power Cards/French Ruler", out_hd)
        move_reqs = [b for _, p, b in self.bridge.requests if p == "/api/pieces/move"]
        self.assertEqual(len(move_reqs), 1)
        self.assertEqual(move_reqs[0].get("map"), "Power Cards")
        self.assertEqual(move_reqs[0].get("zone"), "French Ruler")
        self.assertNotIn("deck", move_reqs[0])
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["overrides"], [])

        # 2. Rule 16.1 Cagliari port sail + CP accounting with --override + naval battle leader formatting
        #    + cross-power adjust override caller attribution!
        cag = map_json["spaces"]["Cagliari"]
        bc = map_json["seaZones"]["Barbary Coast"]
        self.bridge.map_pieces.extend([
            {"id": "war_oh_m3", "name": "At War", "basicName": "At War", "location": "Ottoman and Hapsburg", "zone": "MajorPowerDiplomacy", "properties": {}},
            {"id": "hex_cag_m3", "name": "N", "basicName": "", "location": "Cagliari", "x": cag["x"], "y": cag["y"], "properties": {"Status": "2", "Unrest": "N"}},
            {"id": "pap_cag_m3", "name": "Papal squadron", "basicName": "Papal squadron", "location": "Cagliari", "x": cag["x"], "y": cag["y"], "properties": {"ShipType": "Papal squadron", "Loan": "Hapsburg"}},
            {"id": "ott_sq_m3", "name": "Ottoman squadron", "basicName": "Ottoman squadron", "location": "Barbary Coast", "zone": "Barbary Coast", "x": bc["x"], "y": bc["y"], "properties": {"ShipType": "Ottoman squadron"}},
            {"id": "ldr_barb_m3", "name": "Barbarossa", "basicName": "Barbarossa", "location": "Barbary Coast", "zone": "Barbary Coast", "x": bc["x"], "y": bc["y"], "properties": {}},
        ])
        bridge_common.update_impulse_runtime(
            self.cfg_path,
            self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Ottoman"),
                bridge_common.set_active_power(rt, "Ottoman", phase="action"),
                bridge_common.record_impulse_card(rt, "Ottoman", "Charles Bourbon", 4, card_mode="cp"),
                bridge_common.record_impulse_cp(rt, "Ottoman", 3),
            ),
        )
        rc_sail, out_sail, err_sail = _run_his(
            ["--config", self.cfg_path, "sail", "Barbary Coast", "Cagliari", "--all"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_sail, 0, err_sail)
        self.assertIn("4/4", out_sail)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["cpSpent"], 4)

        # Verify --override WITHOUT --free does NOT zero CP on sail!
        bridge_common.update_impulse_runtime(
            self.cfg_path,
            self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Ottoman"),
                bridge_common.record_impulse_card(rt, "Ottoman", "Charles Bourbon", 4, card_mode="cp"),
                bridge_common.record_impulse_cp(rt, "Ottoman", 3),
            ),
        )
        rc_sail_ov, out_sail_ov, err_sail_ov = _run_his(
            ["--config", self.cfg_path, "sail", "Barbary Coast", "Cagliari", "--all", "--override", "test rule override"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_sail_ov, 0, err_sail_ov)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["cpSpent"], 4)

        # Naval battle prints clean Barbarossa[B2/P1], never raw dict repr
        self.bridge.map_pieces.extend([
            {"id": "ott_sq_cag_b", "name": "Ottoman squadron", "basicName": "Ottoman squadron", "location": "Cagliari", "x": cag["x"], "y": cag["y"], "properties": {"ShipType": "Ottoman squadron"}},
            {"id": "ldr_barb_cag_b", "name": "Barbarossa", "basicName": "Barbarossa", "location": "Cagliari", "x": cag["x"], "y": cag["y"], "properties": {}},
        ])
        rc_nb, out_nb, err_nb = _run_his(
            ["--config", self.cfg_path, "battle", "Cagliari", "--naval", "--attacker", "Ottoman"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_nb, 0, err_nb)
        self.assertIn("Barbarossa[B2/P1]", out_nb)
        self.assertNotIn("{'id':", out_nb)

        # Cross-power adjust --override attributes to caller (Ottoman), NOT target --power (Hapsburgs)!
        self.bridge.requests.clear()
        rc_adj_ov, out_adj_ov, err_adj_ov = _run_his(
            ["--config", self.cfg_path, "adjust", "Cagliari", "--units", "-1sqdn", "--power", "Hapsburgs", "--override", "combat casualty"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_adj_ov, 0, err_adj_ov)
        chat_msgs = [b["message"] for _, p, b in self.bridge.requests if p == "/api/chat"]
        self.assertTrue(any("[OVERRIDE Ottoman adjust] combat casualty" in m for m in chat_msgs), chat_msgs)
        self.assertFalse(any("[OVERRIDE Hapsburgs adjust]" in m for m in chat_msgs), chat_msgs)

        # 3. ./his meta --slots parses real VASSAL `palettes` schema
        self.bridge.meta_palettes = [
            {"name": "Pieces", "slots": ["Fortress", "Unrest", "Pirate Haven"]},
            {"name": "HCMs/Leaders", "slots": ["Charles V"]},
        ]
        rc_m1, out_m1, err_m1 = _run_his(["--config", self.cfg_path, "meta"], {"HIS_ROLE": "Protestant"})
        self.assertEqual(rc_m1, 0, err_m1)
        self.assertIn("Slots:   4", out_m1)
        rc_m2, out_m2, err_m2 = _run_his(["--config", self.cfg_path, "meta", "--slots", "--search", "Fort"], {"HIS_ROLE": "Protestant"})
        self.assertEqual(rc_m2, 0, err_m2)
        self.assertIn("Fortress", out_m2)
        self.assertNotIn("Charles V", out_m2)

        # 4. General space-marker primitive (`flip --marker` / `--remove-marker`), clean event `adjust +N`,
        #    AND declarative free-build grant (`EVENT_CARD_SPECS`: e.g. #104 Trace Italienne)!
        moh = map_json["spaces"]["Mohacs"]
        self.bridge.map_pieces.append(
            {"id": "hex_moh_ti", "name": "N", "basicName": "", "location": "Mohacs", "x": moh["x"], "y": moh["y"], "properties": {"Status": "2", "Unrest": "N"}}
        )
        self.bridge.pool_pieces.append(
            {"id": "pool_hap_1_ti", "basicName": "Hapsburg 1", "name": "1 Hapsburg regular", "properties": {}}
        )
        self.bridge.extra_hands = {
            "Protestant": [
                {
                    "id": "card_ti_104",
                    "name": "Trace Italienne",
                    "basicName": "Trace Italienne",
                    "properties": {"CP": "2", "Home": "0", "Card": "1"},
                    "cardText": "Add a fortress to any unfortified space.",
                    "commands": [{"name": "Play for CP"}, {"name": "Play as Event"}],
                }
            ]
        }
        bridge_common.update_impulse_runtime(
            self.cfg_path,
            self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="Protestant"),
                bridge_common.set_active_power(rt, "Protestant", phase="action"),
            ),
        )
        # `flip --marker Fortress` blocks already-fortified space (Vienna), succeeds on Mohacs & supports --remove-marker
        rc_fm_blk, _, err_fm_blk = _run_his(
            ["--config", self.cfg_path, "flip", "Vienna", "--marker", "Fortress"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_fm_blk, 2)
        self.assertIn("already fortified", err_fm_blk)

        self.bridge.requests.clear()
        rc_fm_ok, out_fm_ok, err_fm_ok = _run_his(
            ["--config", self.cfg_path, "flip", "Mohacs", "--marker", "fortress"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_fm_ok, 0, err_fm_ok)
        self.assertIn("added marker 'Fortress'", out_fm_ok)
        spn_reqs = [b for _, p, b in self.bridge.requests if p == "/api/pieces/spawn"]
        self.assertEqual(len(spn_reqs), 1)
        self.assertEqual(spn_reqs[0].get("slot"), "Fortress")
        self.assertEqual(spn_reqs[0].get("region"), "Mohacs")

        # Also works for any other palette marker (e.g. Pirate Haven) + `--remove-marker`
        self.bridge.map_pieces.append(
            {"id": "mk_ph_m3", "name": "Pirate Haven", "basicName": "Pirate Haven", "location": "Mohacs", "x": moh["x"], "y": moh["y"], "properties": {}}
        )
        self.bridge.requests.clear()
        rc_fm_rm, out_fm_rm, err_fm_rm = _run_his(
            ["--config", self.cfg_path, "flip", "Mohacs", "--remove-marker", "Pirate Haven"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_fm_rm, 0, err_fm_rm)
        self.assertIn("removed marker(s) Pirate Haven", out_fm_rm)
        del_reqs = [b for _, p, b in self.bridge.requests if p == "/api/pieces/delete"]
        self.assertTrue(any("mk_ph_m3" in (d.get("pieceIds") or []) for d in del_reqs))

        # Play Trace Italienne -> BOTH `adjust +1reg` AND `build 1reg` work cleanly at 0 CP with 0 overrides & Validation OK!
        rc_ti2a, out_ti2a, err_ti2a = _run_his(
            ["--config", self.cfg_path, "play", "Trace Italienne", "--as", "event"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_ti2a, 0, err_ti2a)
        self.assertIn("flip <Space> --marker Fortress", out_ti2a)

        rc_adj_ev, out_adj_ev, err_adj_ev = _run_his(
            ["--config", self.cfg_path, "adjust", "Mohacs", "--units", "+1reg", "--power", "Hapsburgs", "--json"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_adj_ev, 0, err_adj_ev)
        self.assertNotIn("WARN: Cross-power", err_adj_ev)
        self.assertEqual(len(json.loads(out_adj_ev)["plan"]["added"]), 1)

        rc_ti2b, out_ti2b, err_ti2b = _run_his(
            ["--config", self.cfg_path, "build", "Mohacs", "--units", "1reg", "--power", "Hapsburgs", "--json"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_ti2b, 0, err_ti2b)
        ti2b_j = json.loads(out_ti2b)
        self.assertEqual(ti2b_j["cpCost"], 0)
        self.assertEqual(ti2b_j["eventFreeUsed"], 1)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["overrides"], [])

        # 5. Winter phase auto-enables multi-hop winter return on `sail` without `--winter`, 0 overrides & no phase warning
        tyr = map_json["seaZones"]["Tyrrhenian Sea"]
        tunis = map_json["spaces"]["Tunis"]
        self.bridge.map_pieces.extend([
            {"id": "key_tun_m3", "name": "N", "basicName": "Ottoman Key", "location": "Tunis", "x": tunis["x"], "y": tunis["y"], "properties": {"Power": "Ottoman"}},
            {"id": "ott_tyr_m3", "name": "Ottoman squadron", "basicName": "Ottoman squadron", "location": "Tyrrhenian Sea", "zone": "Tyrrhenian Sea", "x": tyr["x"], "y": tyr["y"], "properties": {"ShipType": "Ottoman squadron"}},
        ])
        bridge_common.update_impulse_runtime(
            self.cfg_path,
            self.session,
            lambda rt: bridge_common.transition_runtime_phase(rt, "winter"),
        )
        rc_ws, out_ws, err_ws = _run_his(
            ["--config", self.cfg_path, "sail", "Tyrrhenian Sea", "Tunis", "--all", "--free"],
            {"HIS_ROLE": "Ottoman"},
        )
        self.assertEqual(rc_ws, 0, err_ws)
        self.assertIn("Winter Naval Return", out_ws)
        self.assertNotIn("Phase check", err_ws)
        self.assertEqual(bridge_common.load_runtime(self.cfg_path, self.session)["impulse"]["overrides"], [])

        # 6. GM Action Phase cue mentioning Spring Deployment sets phase="action" (NOT "spring") + `load` resets runtime
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", return_value=[]):
            rc_gm_cue, _, err_gm_cue = _run_his(
                [
                    "--config", self.cfg_path, "send", "--to", "Ottoman",
                    "[GM Rewind] Clean rewind to start of Turn 4 Action Phase! Hapsburgs corrected Spring Deployment to Mohacs. Take your fresh Turn 4 Impulse 1, then hand off via ./his next",
                ],
                {"HIS_ROLE": "GM"},
            )
            self.assertEqual(rc_gm_cue, 0, err_gm_cue)
        rt_cue = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt_cue["phase"], "action")
        self.assertEqual(rt_cue["activePower"], "Ottoman")

        bridge_common.update_impulse_runtime(
            self.cfg_path,
            self.session,
            lambda rt: rt.__setitem__("barriers", {"b_stale": {"kind": "react", "waiting": ["France"]}}),
        )
        rc_ld, _, err_ld = _run_his(
            ["--config", self.cfg_path, "load", "t4-rewind", "--phase", "action"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_ld, 0, err_ld)
        rt_ld = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertEqual(rt_ld["phase"], "action")
        self.assertIsNone(rt_ld["activePower"])
        self.assertEqual(rt_ld["barriers"], {})
        self.assertEqual(rt_ld["batonHistory"], [])

        # 7. CLI ergonomics: hand --full-hand, path --from --to, spaces --zone Other, table exploration/vp
        rc_hfh, out_hfh, err_hfh = _run_his(["--config", self.cfg_path, "hand", "--full-hand"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_hfh, 0, err_hfh)
        self.assertIn("Patron of the Arts", out_hfh)

        rc_pf, out_pf, err_pf = _run_his(["--config", self.cfg_path, "path", "--from", "Paris", "--to", "Milan"], {"HIS_ROLE": "France"})
        self.assertEqual(rc_pf, 0, err_pf)
        self.assertIn("Path: Paris -> Milan", out_pf)

        rc_zo, out_zo, err_zo = _run_his(["--config", self.cfg_path, "spaces", "--zone", "Other"], {"HIS_ROLE": "Ottoman"})
        self.assertEqual(rc_zo, 0, err_zo)
        self.assertIn("Istanbul", out_zo)

        rc_te, out_te, err_te = _run_his(["--config", self.cfg_path, "table", "exploration"], {"HIS_ROLE": "England"})
        self.assertEqual(rc_te, 0, err_te)
        self.assertIn("Exploration Table", out_te)

        rc_tv, out_tv, err_tv = _run_his(["--config", self.cfg_path, "table", "vp"], {"HIS_ROLE": "Papacy"})
        self.assertEqual(rc_tv, 0, err_tv)
        self.assertIn("Protestant Spaces Track", out_tv)


class TestParallelReligiousTrack(unittest.TestCase):
    """End-to-end tests for post-France religious-only parallelization (Papacy/Protestant || Ottoman)."""

    def setUp(self):
        self.bridge = MockBridgeServer()
        self.bridge.hand_counts = {
            "Ottoman": 5,
            "Hapsburgs": 5,
            "England": 4,
            "France": 4,
            "Papacy": 4,
            "Protestant": 4,
        }
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
        }
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(self.session, f)
        self._reset_runtime()

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def _reset_runtime(self, *, active_power="France", consec=0):
        rt = {
            "diplomacyOpen": False,
            "diplomacyDone": [],
            "diplomacyWarned60": False,
            "consecutivePasses": consec,
            "phase": "action",
            "activePower": active_power,
            "activeSince": time.time(),
            "impulsePassers": [],
            "batonHistory": [],
            "watchRules": {},
            "barriers": {},
            "parallel": None,
            "impulse": bridge_common.default_impulse_ledger(active_power),
        }
        bridge_common.save_runtime_atomic(self.cfg_path, rt)

    def test_happy_path_parallel_religion_and_ottoman_both_join_orders(self):
        delivered = []

        def fake_deliver(items, **kwargs):
            delivered.extend(items)
            return []

        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=fake_deliver):
            # 1. France finishes -> opens parallel_check for Papacy & Protestant simultaneously
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "France", "Zwingli Dons Armor", 3, card_mode="cp"),
            )
            rc, out, err = _run_his(
                ["--config", self.cfg_path, "next", "Francis I marched to St. Dizier"],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("@Papacy", out)
            self.assertIn("parallel-check: Papacy, Protestant", out)
            roles_woken = [r for r, _, _ in delivered]
            self.assertEqual(roles_woken, ["Papacy", "Protestant"])
            self.assertIn("[PARALLEL CHECK + YOUR IMPULSE]", delivered[0][2])
            self.assertIn("[PARALLEL CHECK]", delivered[1][2])
            self.assertIn("./his respond religious", delivered[0][2])

            # 2. Papacy confirms religious AND already starts spending CP BEFORE Protestant replies!
            rc_pr, out_pr, err_pr = _run_his(
                ["--config", self.cfg_path, "respond", "religious"],
                {"HIS_ROLE": "Papacy"},
            )
            self.assertEqual(rc_pr, 0, err_pr)
            self.assertIn("waiting on Protestant", out_pr)
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: (
                    bridge_common.record_impulse_card(rt, "Papacy", "Revolt of the Communeros", 2, card_mode="cp"),
                    bridge_common.record_impulse_cp(rt, "Papacy", 1),
                ),
            )

            # 3. Protestant confirms religious -> Ottoman launches in parallel AND Papacy's CP ledger is preserved!
            delivered.clear()
            rc_pt, out_pt, err_pt = _run_his(
                ["--config", self.cfg_path, "respond", "--religious"],
                {"HIS_ROLE": "Protestant"},
            )
            self.assertEqual(rc_pt, 0, err_pt)
            self.assertIn("parallel mode ACTIVE", out_pt)
            self.assertEqual(len(delivered), 1)
            self.assertEqual(delivered[0][0], "Ottoman")
            self.assertIn("[PARALLEL IMPULSE]", delivered[0][2])
            self.assertIn("Francis I marched to St. Dizier", delivered[0][2])

            rt_par = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertIsNotNone(rt_par["parallel"])
            self.assertEqual(bridge_common.get_impulse_ledger(rt_par, "Papacy")["cpSpent"], 1)
            self.assertEqual(bridge_common.get_impulse_ledger(rt_par, "Papacy")["cpBudget"], 2)

            # 4. Ottoman plays its own 5 CP card concurrently -> zero clobbering of Papacy's ledger!
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: (
                    bridge_common.record_impulse_card(rt, "Ottoman", "Janissaries", 5, card_mode="cp"),
                    bridge_common.record_impulse_cp(rt, "Ottoman", 3),
                ),
            )
            rt_both = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertEqual(bridge_common.get_impulse_ledger(rt_both, "Papacy")["cpSpent"], 1)
            self.assertEqual(bridge_common.get_impulse_ledger(rt_both, "Ottoman")["cpSpent"], 3)
            self.assertEqual(bridge_common.get_impulse_ledger(rt_both, "Ottoman")["cpBudget"], 5)

            # Session status & GM parallel status both show dual active lanes
            rc_st, out_st, _ = _run_his(["--config", self.cfg_path, "session"], {"HIS_ROLE": "GM"})
            self.assertEqual(rc_st, 0)
            self.assertIn("Parallel mode:", out_st)
            self.assertIn("Papacy", out_st)
            self.assertIn("Ottoman", out_st)

            # 5. Join Order A: Ottoman finishes FIRST -> holds at join barrier (GM NOT woken yet!)
            delivered.clear()
            rc_on, out_on, err_on = _run_his(
                ["--config", self.cfg_path, "next", "Suleiman took Belgrade"],
                {"HIS_ROLE": "Ottoman"},
            )
            self.assertEqual(rc_on, 0, err_on)
            self.assertIn("waiting on Papacy", out_on)
            self.assertEqual(delivered, [])

            # 6. Papacy finishes -> baton passes to Protestant (in religious lane), Ottoman stays done
            rc_pn, out_pn, err_pn = _run_his(
                ["--config", self.cfg_path, "next", "Burned Books in Bristol"],
                {"HIS_ROLE": "Papacy"},
            )
            self.assertEqual(rc_pn, 0, err_pn)
            self.assertIn("Baton passed -> @Protestant", out_pn)
            self.assertEqual(delivered, [])  # No premature GM wakeup or spurious ON-DECK!

            # 7. Protestant passes -> JOIN fires! Exact canonical order & consecutivePasses!
            # Canonical order: Papacy (played) -> Protestant (passed=1) -> Ottoman (played=0) => consec=0!
            rc_prn, out_prn, err_prn = _run_his(
                ["--config", self.cfg_path, "next", "--passed", "--force", "Passed impulse"],
                {"HIS_ROLE": "Protestant"},
            )
            self.assertEqual(rc_prn, 0, err_prn)
            self.assertIn("Handed back to GM for Hapsburgs", out_prn)
            self.assertEqual(len(delivered), 1)
            self.assertEqual(delivered[0][0], "GM")
            gm_msg = delivered[0][2]
            self.assertIn("Parallel impulses complete", gm_msg)
            self.assertIn("Next: Hapsburgs (Human)", gm_msg)

            rt_after = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertIsNone(rt_after["parallel"])
            self.assertEqual(rt_after["activePower"], "Hapsburgs")
            self.assertEqual(rt_after["consecutivePasses"], 0)
            hist_powers = [e["power"] for e in rt_after["batonHistory"]]
            self.assertEqual(hist_powers, ["France", "Papacy", "Protestant", "Ottoman"])

            # 8. Join Order B: Protestant finishes FIRST, then Ottoman passes -> consec=2 (Prot + Ott)!
            self._reset_runtime(active_power="France", consec=0)
            delivered.clear()
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "France", "Card F2", 2, card_mode="cp"),
            )
            _run_his(["--config", self.cfg_path, "next", "France turn 2"], {"HIS_ROLE": "France"})
            _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Papacy"})
            _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Protestant"})
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "Papacy", "Card P2", 2, card_mode="cp"),
            )
            _run_his(["--config", self.cfg_path, "next", "Papacy turn 2"], {"HIS_ROLE": "Papacy"})

            delivered.clear()
            rc_pf, out_pf, err_pf = _run_his(
                ["--config", self.cfg_path, "next", "--passed", "--force", "Prot passes"],
                {"HIS_ROLE": "Protestant"},
            )
            self.assertEqual(rc_pf, 0, err_pf)
            self.assertIn("waiting on Ottoman", out_pf)
            self.assertEqual(delivered, [])

            rc_of, out_of, err_of = _run_his(
                ["--config", self.cfg_path, "next", "--passed", "--force", "Ottoman passes"],
                {"HIS_ROLE": "Ottoman"},
            )
            self.assertEqual(rc_of, 0, err_of)
            self.assertIn("Handed back to GM for Hapsburgs", out_of)
            rt_b = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertIsNone(rt_b["parallel"])
            self.assertEqual(rt_b["consecutivePasses"], 2)  # Protestant passed + Ottoman passed
            self.assertEqual([e["power"] for e in rt_b["batonHistory"]], ["France", "Papacy", "Protestant", "Ottoman"])

    def test_sequential_opt_out_fail_closed_and_fast_papacy_races(self):
        delivered = []

        def fake_deliver(items, **kwargs):
            delivered.extend(items)
            return []

        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=fake_deliver):
            # 1. Ambiguous `respond pass` against parallel_check fails with clear error
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "France", "Card F", 2, card_mode="cp"),
            )
            _run_his(["--config", self.cfg_path, "next", "France done"], {"HIS_ROLE": "France"})
            rc_bad, _, err_bad = _run_his(["--config", self.cfg_path, "respond", "pass"], {"HIS_ROLE": "Protestant"})
            self.assertEqual(rc_bad, 2)
            self.assertIn("./his respond religious", err_bad)

            # 2. Protestant replies `sequential` -> barrier closes, Ottoman NOT woken, late Papacy reply is no-op
            delivered.clear()
            rc_seq, out_seq, err_seq = _run_his(
                ["--config", self.cfg_path, "respond", "sequential", "Moving Schmalkaldic army"],
                {"HIS_ROLE": "Protestant"},
            )
            self.assertEqual(rc_seq, 0, err_seq)
            self.assertIn("resolved sequentially", out_seq)
            self.assertEqual(delivered, [])
            rt_s = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertIsNone(rt_s["parallel"])
            self.assertNotIn(bridge_common.PARALLEL_CHECK_OWNER, rt_s["barriers"])

            rc_late, out_late, err_late = _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Papacy"})
            self.assertEqual(rc_late, 0, err_late)
            self.assertIn("already closed", out_late)

            # 3. Race: Papacy confirms religious AND finishes BEFORE Protestant replies -> Protestant confirms -> Ottoman still launches!
            self._reset_runtime(active_power="France", consec=0)
            delivered.clear()
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "France", "Card F", 2, card_mode="cp"),
            )
            _run_his(["--config", self.cfg_path, "next", "France done"], {"HIS_ROLE": "France"})
            # Intercept accidental `send --to GM "[RELIGIOUS]"` cleanly without waking GM
            delivered.clear()
            rc_sgm, out_sgm, err_sgm = _run_his(
                ["--config", self.cfg_path, "send", "--to", "GM", "[RELIGIOUS]"],
                {"HIS_ROLE": "Papacy"},
            )
            self.assertEqual(rc_sgm, 0, err_sgm)
            self.assertEqual(delivered, [])  # GM was NOT woken!

            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "Papacy", "St Peters", 2, card_mode="cp"),
            )
            rc_pn, out_pn, err_pn = _run_his(["--config", self.cfg_path, "next", "St Peters +2"], {"HIS_ROLE": "Papacy"})
            self.assertEqual(rc_pn, 0, err_pn)
            self.assertIn("parallel-check still open", out_pn)
            self.assertEqual(delivered[-1][0], "Protestant")
            self.assertIn("Parallel check is still open", delivered[-1][2])

            delivered.clear()
            rc_pt, out_pt, err_pt = _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Protestant"})
            self.assertEqual(rc_pt, 0, err_pt)
            self.assertIn("parallel mode ACTIVE", out_pt)
            self.assertEqual(delivered[0][0], "Ottoman")
            rt_race = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertEqual(rt_race["parallel"]["religion"]["current"], "Protestant")
            self.assertIn("Papacy", rt_race["parallel"]["outcomes"])

            # 4. Race 2: Protestant confirms first, then Papacy passes via `--passed` -> auto-activates parallel mode!
            self._reset_runtime(active_power="France", consec=0)
            delivered.clear()
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "France", "Card F", 2, card_mode="cp"),
            )
            _run_his(["--config", self.cfg_path, "next", "France done"], {"HIS_ROLE": "France"})
            _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Protestant"})
            delivered.clear()
            rc_pp, out_pp, err_pp = _run_his(
                ["--config", self.cfg_path, "next", "--passed", "--force", "Papacy passes"],
                {"HIS_ROLE": "Papacy"},
            )
            self.assertEqual(rc_pp, 0, err_pp)
            self.assertEqual(delivered[0][0], "Ottoman")
            self.assertIn("[PARALLEL IMPULSE]", delivered[0][2])
            rt_auto = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertEqual(rt_auto["parallel"]["religion"]["current"], "Protestant")
            self.assertEqual(rt_auto["parallel"]["ottoman"]["current"], "Ottoman")

            # 5. Fail-closed: Papacy plays card & calls `next` WITHOUT confirming -> cancels parallel_check sequentially
            self._reset_runtime(active_power="France", consec=0)
            delivered.clear()
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "France", "Card F", 2, card_mode="cp"),
            )
            _run_his(["--config", self.cfg_path, "next", "France done"], {"HIS_ROLE": "France"})
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "Papacy", "Army Card", 3, card_mode="cp"),
            )
            _run_his(["--config", self.cfg_path, "next", "Marched in Italy"], {"HIS_ROLE": "Papacy"})
            rt_fc = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertIsNone(rt_fc["parallel"])
            self.assertNotIn(bridge_common.PARALLEL_CHECK_OWNER, rt_fc["barriers"])

    def test_zero_cards_pass_cap_human_escalation_and_gm_cancel(self):
        delivered = []

        def fake_deliver(items, **kwargs):
            delivered.extend(items)
            return []

        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=fake_deliver):
            # 1. Papacy has 0 cards -> auto-skipped; only Protestant checked -> Ottoman launches immediately on 1 reply!
            self.bridge.hand_counts["Papacy"] = 0
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "France", "Card F", 2, card_mode="cp"),
            )
            rc, out, err = _run_his(["--config", self.cfg_path, "next", "France done"], {"HIS_ROLE": "France"})
            self.assertEqual(rc, 0, err)
            self.assertIn("parallel-check: Protestant", out)
            self.assertEqual([r for r, _, _ in delivered], ["Protestant"])

            delivered.clear()
            rc_pt, out_pt, err_pt = _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Protestant"})
            self.assertEqual(rc_pt, 0, err_pt)
            self.assertEqual([r for r, _, _ in delivered], ["Ottoman"])
            self.bridge.hand_counts["Papacy"] = 4

            # 2. Protestant has 0 cards -> only Papacy checked -> Papacy finishes -> Protestant auto-skipped & joins!
            self._reset_runtime(active_power="France", consec=0)
            self.bridge.hand_counts["Protestant"] = 0
            delivered.clear()
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "France", "Card F", 2, card_mode="cp"),
            )
            rc, out, err = _run_his(["--config", self.cfg_path, "next", "France done"], {"HIS_ROLE": "France"})
            self.assertEqual(rc, 0, err)
            self.assertIn("parallel-check: Papacy", out)
            _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Papacy"})
            _run_his(["--config", self.cfg_path, "next", "--passed", "--force", "Ott passes"], {"HIS_ROLE": "Ottoman"})
            delivered.clear()
            rc_pj, out_pj, err_pj = _run_his(
                ["--config", self.cfg_path, "next", "--passed", "--force", "Pap passes"],
                {"HIS_ROLE": "Papacy"},
            )
            self.assertEqual(rc_pj, 0, err_pj)
            self.assertIn("Handed back to GM for Hapsburgs", out_pj)
            rt_z = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertEqual(rt_z["consecutivePasses"], 3)  # Papacy + auto-skip Protestant + Ottoman
            self.assertEqual([e["power"] for e in rt_z["batonHistory"]], ["France", "Papacy", "Protestant", "Ottoman"])
            self.bridge.hand_counts["Protestant"] = 4

            # 3. Ottoman has 0 cards -> skips parallel check completely!
            self._reset_runtime(active_power="France", consec=0)
            self.bridge.hand_counts["Ottoman"] = 0
            delivered.clear()
            rc_o0, out_o0, err_o0 = _run_his(
                ["--config", self.cfg_path, "next", "--passed", "--force", "France passes"],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc_o0, 0, err_o0)
            self.assertNotIn("parallel-check", out_o0)
            self.assertEqual(delivered, [])
            self.bridge.hand_counts["Ottoman"] = 5

            # 4. consecutivePasses == 4 after France -> MUST stay sequential (6 passes could end phase before Ottoman!)
            self._reset_runtime(active_power="France", consec=3)
            delivered.clear()
            rc_c4, out_c4, err_c4 = _run_his(
                ["--config", self.cfg_path, "next", "--passed", "--force", "4th pass"],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc_c4, 0, err_c4)
            self.assertNotIn("parallel-check", out_c4)

            # 5. consecutivePasses == 3 after France -> parallel allowed; if Papacy+Prot+Ottoman all pass -> 6 passes END phase!
            self._reset_runtime(active_power="France", consec=2)
            delivered.clear()
            rc_c3, out_c3, err_c3 = _run_his(
                ["--config", self.cfg_path, "next", "--passed", "--force", "3rd pass"],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc_c3, 0, err_c3)
            self.assertIn("parallel-check: Papacy, Protestant", out_c3)
            _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Papacy"})
            _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Protestant"})
            _run_his(["--config", self.cfg_path, "next", "--passed", "--force", "Ott 6th pass"], {"HIS_ROLE": "Ottoman"})
            _run_his(["--config", self.cfg_path, "next", "--passed", "--force", "Pap 4th pass"], {"HIS_ROLE": "Papacy"})
            delivered.clear()
            rc_end, out_end, err_end = _run_his(
                ["--config", self.cfg_path, "next", "--passed", "--force", "Prot 5th pass"],
                {"HIS_ROLE": "Protestant"},
            )
            self.assertEqual(rc_end, 0, err_end)
            self.assertIn("Action Phase ended (6 consecutive passes)", out_end)
            self.assertIn("6 consecutive passes", delivered[0][2])

            # 6. Human escalation pauses ONLY Ottoman's lane; Papacy stays active! GM resume restores Ottoman!
            self._reset_runtime(active_power="France", consec=0)
            bridge_common.update_impulse_runtime(
                self.cfg_path,
                self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "France", "Card F", 2, card_mode="cp"),
            )
            _run_his(["--config", self.cfg_path, "next", "France done"], {"HIS_ROLE": "France"})
            _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Papacy"})
            _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Protestant"})
            self.bridge.eligible_sides = []
            rc_esc, out_esc, err_esc = _run_his(
                ["--config", self.cfg_path, "react", "--trigger", "move", "--to", "Hapsburgs", "--include-human", "--dest", "Buda"],
                {"HIS_ROLE": "Ottoman"},
            )
            self.assertEqual(rc_esc, 0, err_esc)
            self.assertIn("[ESCALATED TO GM]", out_esc)
            rt_esc = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertTrue(rt_esc["parallel"]["ottoman"]["paused"])
            self.assertFalse(rt_esc["parallel"]["religion"]["paused"])
            self.assertEqual(rt_esc["parallel"]["religion"]["current"], "Papacy")

            # GM resumes Ottoman
            rc_res, _, err_res = _run_his(
                ["--config", self.cfg_path, "send", "--to", "Ottoman", "Hapsburgs declines to intercept — proceed!"],
                {"HIS_ROLE": "GM"},
            )
            self.assertEqual(rc_res, 0, err_res)
            rt_res = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertFalse(rt_res["parallel"]["ottoman"]["paused"])
            self.assertIsNotNone(rt_res["parallel"]["ottoman"]["since"])

            # 7. GM `./his parallel status` & `./his parallel cancel`
            rc_ps, out_ps, _ = _run_his(["--config", self.cfg_path, "parallel", "status"], {"HIS_ROLE": "GM"})
            self.assertEqual(rc_ps, 0)
            self.assertIn("Religion lane:     current=Papacy", out_ps)
            self.assertIn("Ottoman lane:      current=Ottoman", out_ps)
            rc_pc, out_pc, _ = _run_his(["--config", self.cfg_path, "parallel", "cancel"], {"HIS_ROLE": "GM"})
            self.assertEqual(rc_pc, 0)
            self.assertIn("Cancelled parallel state", out_pc)
            self.assertIsNone(bridge_common.load_runtime(self.cfg_path, self.session)["parallel"])

            # 8. Opt-out `parallelReligion: false` disables parallel check
            self.session["parallelReligion"] = False
            bridge_common.atomic_write_json(self.cfg_path, self.session)
            self._reset_runtime(active_power="France", consec=0)
            delivered.clear()
            rc_dis, out_dis, err_dis = _run_his(
                ["--config", self.cfg_path, "next", "--passed", "--force", "France passes"],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc_dis, 0, err_dis)
            self.assertNotIn("parallel-check", out_dis)
            self.assertEqual(delivered, [])

    def test_chat_watcher_parallel_watchdog_and_human_france_fast_done(self):
        cfg = chat_watcher.WatcherConfig(
            url=self.bridge.url,
            panes=dict(self.session["panes"]),
            human_power="Hapsburgs",
            react_nudge_sec=30.0,
            poll_nudge_sec=150.0,
            turn_nudge_sec=150.0,
            escalate_after_sec=45.0,
        )
        sent = []
        sup = chat_watcher.SessionSupervisor(cfg, self.cfg_path, lambda targets, msg: sent.append((targets, msg)))

        # 1. `parallel_check` uses fast react_nudge_sec (30s) with religious/sequential reply hint
        now = time.time()
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        bridge_common.open_parallel_religion_check(
            rt,
            from_power="France",
            rel_powers=["Papacy", "Protestant"],
            consec_before_fork=0,
            now=now - 40.0,
        )
        bridge_common.save_runtime_atomic(self.cfg_path, rt)
        with (
            mock.patch("chat_watcher.extract_pane_prompt_draft", return_value=None),
            mock.patch("chat_watcher.is_pane_idle", return_value=True),
        ):
            sup.check_barrier_watchdog()
        self.assertEqual(len(sent), 2)
        self.assertIn("./his respond religious", sent[0][1])
        self.assertIn("./his respond sequential", sent[0][1])

        # 2. Dual-lane active-turn watchdog watches BOTH lanes, deferring only a lane that owns a live react barrier
        sent.clear()
        rt2 = bridge_common.load_runtime(self.cfg_path, self.session)
        bridge_common.record_parallel_check_reply(rt2, "Papacy", "religious", now=now - 200.0)
        bridge_common.record_parallel_check_reply(rt2, "Protestant", "religious", now=now - 200.0)
        rt2["parallel"]["religion"]["since"] = now - 165.0
        rt2["parallel"]["ottoman"]["since"] = now - 165.0
        # Open a react barrier owned by Papacy -> Papacy defers to barrier watchdog, Ottoman still gets turn-nudged!
        bridge_common.open_barrier(
            rt2,
            kind="react",
            owner="Papacy",
            label="Debate German",
            order=["Protestant"],
            timeout_sec=300.0,
            now=now - 5.0,
        )
        bridge_common.save_runtime_atomic(self.cfg_path, rt2)
        with (
            mock.patch("chat_watcher.extract_pane_prompt_draft", return_value=None),
            mock.patch("chat_watcher.is_pane_idle", return_value=True),
        ):
            sup.check_active_turn_watchdog()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], [("Ottoman", "test:2.1")])
        self.assertIn("active action baton", sent[0][1])

        # 3. Human playing France typing `/done` opens parallel_check & wakes Papacy + Protestant!
        fr_session = {
            "url": self.bridge.url,
            "humanPower": "France",
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "Hapsburgs": "test:2.2",
                "England": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
        }
        fr_cfg_path = os.path.join(self.tmpdir.name, ".his-session-fr.json")
        with open(fr_cfg_path, "w", encoding="utf-8") as f:
            json.dump(fr_session, f)
        bridge_common.save_runtime_atomic(
            fr_cfg_path,
            {
                "diplomacyOpen": False,
                "diplomacyDone": [],
                "diplomacyWarned60": False,
                "consecutivePasses": 0,
                "phase": "action",
                "activePower": "France",
                "activeSince": time.time(),
                "impulsePassers": [],
                "batonHistory": [],
                "watchRules": {},
                "barriers": {},
                "parallel": None,
                "impulse": bridge_common.default_impulse_ledger("France"),
            },
        )
        fr_wcfg = chat_watcher.WatcherConfig(
            url=self.bridge.url,
            panes=dict(fr_session["panes"]),
            human_power="France",
        )
        delivered_fr = []
        with mock.patch("chat_watcher.deliver_tmux", side_effect=lambda items, **kw: delivered_fr.extend(items) or []):
            targets, formatted = chat_watcher.route_chat(
                501,
                "France",
                "/done Marched Francis I to Lyon",
                fr_wcfg,
                config_path=fr_cfg_path,
            )
        self.assertEqual(targets, [("GM", "test:1.1")])
        self.assertIn("FAST-PASSED @Papacy", formatted)
        self.assertIn("parallel-check: Papacy, Protestant", formatted)
        self.assertEqual([r for r, _, _ in delivered_fr], ["Papacy", "Protestant"])
        self.assertIn("[PARALLEL CHECK + YOUR IMPULSE]", delivered_fr[0][2])
        self.assertIn("[PARALLEL CHECK]", delivered_fr[1][2])


class TestPipelinedOffTurnReasoningAndWorldModel(unittest.TestCase):
    """Tests for pipelined multi-slot [ON-DECK], sitrep --delta, Win-Clock/Card Intel, sync --wait react, reveal & chronicle."""

    def setUp(self):
        self.bridge = MockBridgeServer()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.mem_dir = os.path.join(self.tmpdir.name, "memories")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Observer",
            "memoryDir": self.mem_dir,
            "onDeck": True,
            "onDeckDepth": 2,
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "Hapsburgs": "test:2.2",
                "England": "test:2.3",
                "France": "test:2.4",
                "Papacy": "test:2.5",
                "Protestant": "test:2.6",
            },
        }
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(self.session, f)
        self.bridge.hand_counts = {p: 4 for p in bridge_common.MAJOR_POWERS}
        bridge_common.save_runtime_atomic(
            self.cfg_path,
            {
                "diplomacyOpen": False,
                "diplomacyDone": [],
                "diplomacyWarned60": False,
                "consecutivePasses": 0,
                "phase": "action",
                "activePower": "Ottoman",
                "activeSince": time.time(),
                "impulsePassers": [],
                "batonHistory": [],
                "watchRules": {},
                "barriers": {},
                "parallel": None,
                "impulse": bridge_common.default_impulse_ledger("Ottoman"),
            },
        )

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def test_pipelined_multi_slot_on_deck_dedup_parallel_and_watcher_recovery(self):
        # 1. `init` defaults onDeck=True, onDeckDepth=2; `--no-on-deck` opts out; `on-deck` live toggle works
        init_cfg = os.path.join(self.tmpdir.name, ".his-init-default.json")
        rc_i, _out_i, err_i = _run_his(
            ["--config", init_cfg, "init", "--pane", "GM=test:1.1", "--pane", "France=test:2.4", "--no-verify", "--no-tag"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_i, 0, err_i)
        sess_def = bridge_common.load_session(init_cfg)
        self.assertTrue(sess_def["onDeck"])
        self.assertEqual(sess_def["onDeckDepth"], 2)

        rc_od, out_od, err_od = _run_his(["--config", self.cfg_path, "on-deck", "depth", "2"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_od, 0, err_od)
        self.assertIn("onDeck=True, onDeckDepth=2", out_od)

        # 2. GM cue to Ottoman wakes Hapsburgs (1 away) & England (2 away) in one pipelined batch!
        delivered = []

        def fake_deliver(items, **kwargs):
            delivered.extend(items)
            return []

        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=fake_deliver):
            rc_gm, _out_gm, err_gm = _run_his(
                ["--config", self.cfg_path, "send", "--to", "Ottoman", "Action Phase Impulse 1 — your impulse!"],
                {"HIS_ROLE": "GM"},
            )
            self.assertEqual(rc_gm, 0, err_gm)
            self.assertEqual([r for r, _, _ in delivered], ["Ottoman", "Hapsburgs", "England"])
            self.assertIn("[ON-DECK]", delivered[1][2])
            self.assertIn("you are next", delivered[1][2])
            self.assertIn("./his sitrep --delta", delivered[1][2])
            self.assertIn("2 impulses away", delivered[2][2])

            # 3. Ottoman -> Hapsburgs consumes Hapsburgs (sets lastPreppedBaton), does NOT re-ping England, wakes France!
            delivered.clear()
            bridge_common.update_impulse_runtime(
                self.cfg_path, self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "Ottoman", "Janissaries", 5, card_mode="cp"),
            )
            rc_nx, out_nx, err_nx = _run_his(
                ["--config", self.cfg_path, "next", "Suleiman marched to Belgrade"],
                {"HIS_ROLE": "Ottoman"},
            )
            self.assertEqual(rc_nx, 0, err_nx)
            self.assertIn("Baton passed -> @Hapsburgs", out_nx)
            self.assertEqual([r for r, _, _ in delivered], ["France"])
            rt_mid = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertEqual(rt_mid.get("lastPreppedBaton"), "Hapsburgs")
            self.assertIn("England", rt_mid.get("onDeckPrepped") or {})
            self.assertIn("France", rt_mid.get("onDeckPrepped") or {})
            self.assertNotIn("Hapsburgs", rt_mid.get("onDeckPrepped") or {})

            # chat_watcher baton enrichment attaches `--delta` fast-path hint for prepped Hapsburgs!
            wcfg = chat_watcher.WatcherConfig(url=self.bridge.url, panes=dict(self.session["panes"]), human_power="Observer")
            _tgts, enriched = chat_watcher.route_chat(
                901, "Ottoman", "@Hapsburgs Suleiman marched to Belgrade. Your impulse!", wcfg, config_path=self.cfg_path
            )
            self.assertIn("Prepped on-deck: run `./his sitrep --delta`", enriched)

            # 4. Parallel religion activation (Papacy & Protestant confirm religious) wakes Ottoman + pre-warms Hapsburgs & England!
            bridge_common.save_runtime_atomic(
                self.cfg_path,
                {
                    "diplomacyOpen": False,
                    "diplomacyDone": [],
                    "diplomacyWarned60": False,
                    "consecutivePasses": 0,
                    "phase": "action",
                    "activePower": "France",
                    "activeSince": time.time(),
                    "impulsePassers": [],
                    "batonHistory": [],
                    "watchRules": {},
                    "barriers": {},
                    "parallel": None,
                    "onDeckPrepped": {},
                    "impulse": bridge_common.default_impulse_ledger("France"),
                },
            )
            bridge_common.update_impulse_runtime(
                self.cfg_path, self.session,
                lambda rt: bridge_common.record_impulse_card(rt, "France", "Patron", 5, card_mode="cp"),
            )
            delivered.clear()
            _run_his(["--config", self.cfg_path, "next", "France marched to Milan"], {"HIS_ROLE": "France"})
            self.assertEqual([r for r, _, _ in delivered], ["Papacy", "Protestant"])
            delivered.clear()
            _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Papacy"})
            _run_his(["--config", self.cfg_path, "respond", "religious"], {"HIS_ROLE": "Protestant"})
            # Ottoman launched in parallel AND Hapsburgs + England pre-warmed on-deck!
            self.assertEqual([r for r, _, _ in delivered], ["Ottoman", "Hapsburgs", "England"])
            self.assertIn("[PARALLEL IMPULSE]", delivered[0][2])
            self.assertIn("[ON-DECK]", delivered[1][2])
            self.assertIn("Papacy/Protestant || Ottoman", delivered[1][2])

        # 5. Watchdog recovers dropped Enter on [ON-DECK] panes without escalating, and `is_pane_idle` ignores "Thought for 4s"
        rt_od = bridge_common.load_runtime(self.cfg_path, self.session)
        rt_od["onDeckPrepped"]["Hapsburgs"]["sentAt"] = time.time() - 12.0
        bridge_common.save_runtime_atomic(self.cfg_path, rt_od)
        sup = chat_watcher.SessionSupervisor(wcfg, self.cfg_path, lambda t, m: None)
        with mock.patch("chat_watcher.extract_pane_prompt_draft", side_effect=lambda tgt: "[ON-DECK] test" if tgt == "test:2.2" else None), \
             mock.patch("chat_watcher.run_tmux") as mock_tm:
            sup.check_on_deck_enter_recovery()
            mock_tm.assert_called_once_with("send-keys", "-t", "test:2.2", "Enter")

        # `is_pane_idle` treats completed "Thought for 4s" above idle `❯` prompt as IDLE
        fake_capture = mock.Mock(returncode=0, stdout="Thought for 4s\nDone!\n❯ \n")
        with mock.patch("his_cli.infra.tmux.run_tmux", return_value=fake_capture):
            self.assertTrue(bridge_common.is_pane_idle("test:2.2"))

    def test_sitrep_win_clock_card_intel_per_power_screenshot_and_delta_mode(self):
        # Set up a crisp Win-Clock (Hapsburgs 20 VP), Discard Pile (Foul Weather), Removed (95 Theses), and France-Hapsburgs war
        self.bridge.global_props["HapsburgVP"] = 20
        self.bridge.global_props["OttomanVP"] = 19
        self.bridge.discard_pieces = [
            {"id": "disc_fw", "name": "Foul Weather", "basicName": "Foul Weather", "image": "HIS-031.svg", "properties": {"CP": "2"}},
        ]
        self.bridge.removed_pieces = [
            {"id": "rem_95t", "name": "Luther's 95 Theses", "basicName": "Luther's 95 Theses", "image": "HIS-008.svg", "properties": {"CP": "0"}},
        ]

        # 1. Full sitrep emits Win-Clock and per-power board-france.png (no Strike Radar or Card Intel clutter)
        rc1, out1, err1 = _run_his(["--config", self.cfg_path, "sitrep"], {"HIS_ROLE": "France"})
        self.assertEqual(rc1, 0, err1)
        self.assertIn("Win-Clock:", out1)
        self.assertIn("Hapsburgs 20/25 VP", out1)
        self.assertNotIn("Card & Deck Intel", out1)
        self.assertNotIn("Threats:", out1)
        self.assertNotIn("In Reach:", out1)
        self.assertIn("board-france.png", out1)

        # 2. Immediate `--delta` shows no changes AND does NOT call `/api/screenshot`
        self.bridge.requests.clear()
        rc2, out2, err2 = _run_his(["--config", self.cfg_path, "sitrep", "--delta"], {"HIS_ROLE": "France"})
        self.assertEqual(rc2, 0, err2)
        self.assertIn("HIS Delta Sitrep", out2)
        self.assertIn("no board changes since your last sitrep", out2)
        self.assertFalse(any(p == "/api/screenshot" for _, p, _ in self.bridge.requests))

        # 3. Mutate board (Hapsburgs VP 20->22, Milan gains Hapsburg 2r) -> `--delta` reports exact semantic diff!
        self.bridge.global_props["HapsburgVP"] = 22
        self.bridge.hand_counts["Hapsburgs"] = 3
        self.bridge.map_pieces.append({
            "id": "hap_2r_milan",
            "basicName": "Hapsburg 2",
            "name": "2 Hapsburg regulars",
            "location": "Milan",
            "zone": "",
            "x": 2868,
            "y": 1499,
            "properties": {"Type": "2 Hapsburg regulars"},
        })
        self.bridge.log_entries.append({"seq": 40, "text": "* Hapsburgs marches 2 regulars into Milan"})
        rc3, out3, err3 = _run_his(["--config", self.cfg_path, "sitrep", "--delta"], {"HIS_ROLE": "France"})
        self.assertEqual(rc3, 0, err3)
        self.assertIn("Hapsburgs 20->22 (+2)", out3)
        self.assertIn("Hapsburgs 4->3", out3)
        self.assertIn("Milan:", out3)
        self.assertIn("Hapsburgs 0->2u", out3)
        self.assertNotIn("=== Other Forces on Map ===", out3)

    def test_sync_wait_react_all_clear_interrupted_and_timeout_fallback(self):
        # Add eligible rival reaction (England holds Foul Weather)
        self.bridge.eligible_sides = ["England"]
        self.bridge.extra_hands = {
            "England": [
                {
                    "id": "card_fw_eng",
                    "name": "Foul Weather",
                    "basicName": "Foul Weather",
                    "image": "HIS-031.svg",
                    "properties": {"CP": "2", "Home": "0", "Card": "1"},
                    "cardText": "Play at start of an impulse.",
                    "commands": [{"name": "Play as Response", "enabled": True}],
                }
            ]
        }
        bridge_common.update_impulse_runtime(
            self.cfg_path, self.session,
            lambda rt: (
                bridge_common.reset_impulse_ledger(rt, active_power="France"),
                bridge_common.record_impulse_card(rt, "France", "Patron", 5, card_mode="cp"),
            ),
        )

        # Case A: Rival replies `pass` while France blocks on `--wait` -> executes march in same call, NO duplicate tmux wakeup!
        def _bg_pass():
            time.sleep(0.35)
            _run_his(["--config", self.cfg_path, "respond", "pass"], {"HIS_ROLE": "England"})

        delivered = []
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            t = threading.Thread(target=_bg_pass)
            t.start()
            rc_a, out_a, err_a = _run_his(
                ["--config", self.cfg_path, "react", "--trigger", "move", "--origin", "Milan", "--dest", "Pavia", "--wait", "--wait-timeout", "5"],
                {"HIS_ROLE": "France"},
            )
            t.join(timeout=5.0)
        self.assertEqual(rc_a, 0, err_a)
        self.assertIn("[REACT COMPLETE:", out_a)
        self.assertIn("Responses: all passed", out_a)
        # Only initial delivery to England; NO redundant tmux wakeup back to France!
        self.assertEqual([r for r, _, _ in delivered], ["England"])

        # Case B: Rival plays Foul Weather during `--wait` -> returns [INTERRUPTED] cleanly in-turn!
        def _bg_play():
            time.sleep(0.35)
            _run_his(["--config", self.cfg_path, "respond", "--card", "Foul Weather"], {"HIS_ROLE": "England"})

        delivered.clear()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            t2 = threading.Thread(target=_bg_play)
            t2.start()
            rc_b, out_b, err_b = _run_his(
                ["--config", self.cfg_path, "react", "--trigger", "move", "--origin", "Milan", "--dest", "Pavia", "--wait", "--wait-timeout", "5"],
                {"HIS_ROLE": "France"},
            )
            t2.join(timeout=5.0)
        self.assertEqual(rc_b, 0, err_b)
        self.assertIn("Foul Weather", out_b)
        self.assertEqual([r for r, _, _ in delivered], ["England"])

        # Case C: Timeout fallback clears syncWait so later reply delivers asynchronously via tmux!
        delivered.clear()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc_c, out_c, err_c = _run_his(
                ["--config", self.cfg_path, "react", "--trigger", "move", "--origin", "Milan", "--dest", "Pavia", "--wait", "--wait-timeout", "1"],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc_c, 0, err_c)
            self.assertIn("[WAITING]", out_c)
            self.assertIn("will wake via tmux", out_c)
            rt_to = bridge_common.load_runtime(self.cfg_path, self.session)
            self.assertFalse(rt_to["barriers"]["France"]["syncWait"])
            rc_late, _, err_late = _run_his(["--config", self.cfg_path, "respond", "pass"], {"HIS_ROLE": "England"})
            self.assertEqual(rc_late, 0, err_late)
            self.assertEqual([r for r, _, _ in delivered], ["England", "France"])

    def test_verifiable_reveal_and_diplomacy_auto_reopen(self):
        # Open Diplomacy and mark England done
        rc_op, _, err_op = _run_his(["--config", self.cfg_path, "diplomacy", "open"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_op, 0, err_op)
        rc_dn, _, err_dn = _run_his(["--config", self.cfg_path, "diplomacy", "done"], {"HIS_ROLE": "England"})
        self.assertEqual(rc_dn, 0, err_dn)
        self.assertIn("England", bridge_common.load_runtime(self.cfg_path, self.session)["diplomacyDone"])

        # France sends verified card reveal to England -> delivers verified text and reopens England's diplomacyDone!
        delivered = []
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc_rv, out_rv, err_rv = _run_his(
                ["--config", self.cfg_path, "reveal", "Patron of the Arts", "--to", "England", "Proof of 5 CP"],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc_rv, 0, err_rv)
            self.assertIn("Verified reveal sent (France -> England)", out_rv)
            self.assertEqual(len(delivered), 1)
            self.assertIn("[VERIFIED CARD REVEAL: France -> England]", delivered[0][2])
            self.assertIn("Patron of the Arts", delivered[0][2])
            self.assertIn("Proof of 5 CP", delivered[0][2])
            self.assertNotIn("England", bridge_common.load_runtime(self.cfg_path, self.session)["diplomacyDone"])

            # Mark England done again, then send [SECRET DIPLO] -> auto-reopens England's diplomacyDone too!
            _run_his(["--config", self.cfg_path, "diplomacy", "done"], {"HIS_ROLE": "England"})
            self.assertIn("England", bridge_common.load_runtime(self.cfg_path, self.session)["diplomacyDone"])
            rc_sd, _, err_sd = _run_his(
                ["--config", self.cfg_path, "send", "--to", "England", "Counter-offer: loan Rouen 1s for peace."],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc_sd, 0, err_sd)
            self.assertNotIn("England", bridge_common.load_runtime(self.cfg_path, self.session)["diplomacyDone"])

    def test_secret_diplo_closed_blocks_power_to_power_send_and_reveal(self):
        # 1. With diplomacyOpen=False, Power-to-Power `./his send` is BLOCKED (must use public `./his chat`)
        delivered = []
        self.bridge.requests.clear()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc_blk, _, err_blk = _run_his(
                ["--config", self.cfg_path, "send", "--to", "France", "Wait to attack Milan."],
                {"HIS_ROLE": "England"},
            )
        self.assertEqual(rc_blk, 3)
        self.assertIn("BLOCKED: Secret tmux diplomacy is CLOSED", err_blk)
        self.assertIn("./his chat", err_blk)
        self.assertEqual(delivered, [])
        self.assertEqual([b for _, p, b in self.bridge.requests if p == "/api/chat"], [])

        # 2. Private `./his reveal` is also BLOCKED outside Diplomacy unless `--override` is passed
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc_rv_blk, _, err_rv_blk = _run_his(
                ["--config", self.cfg_path, "reveal", "Patron of the Arts", "--to", "England"],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc_rv_blk, 3)
            self.assertIn("BLOCKED", err_rv_blk)
            self.assertEqual(delivered, [])

            rc_rv_ov, _, err_rv_ov = _run_his(
                ["--config", self.cfg_path, "reveal", "Patron of the Arts", "--to", "England", "--override", "Event reveal"],
                {"HIS_ROLE": "France"},
            )
            self.assertEqual(rc_rv_ov, 0, err_rv_ov)
            self.assertEqual(len(delivered), 1)

        # 3. Power -> GM and GM -> Power still succeed when diplomacyOpen=False
        delivered.clear()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc_gm1, _, err_gm1 = _run_his(
                ["--config", self.cfg_path, "send", "--to", "GM", "Rules question about Milan."],
                {"HIS_ROLE": "England"},
            )
            rc_gm2, _, err_gm2 = _run_his(
                ["--config", self.cfg_path, "send", "--to", "England", "Go ahead."],
                {"HIS_ROLE": "GM"},
            )
        self.assertEqual(rc_gm1, 0, err_gm1)
        self.assertEqual(rc_gm2, 0, err_gm2)
        self.assertEqual([r for r, _, _ in delivered], ["GM", "England"])

        # 4. Opening Diplomacy permits Power-to-Power `[SECRET DIPLO]` cleanly with no /api/chat noise
        _run_his(["--config", self.cfg_path, "diplomacy", "open"], {"HIS_ROLE": "GM"})
        delivered.clear()
        self.bridge.requests.clear()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc_sd, _, err_sd = _run_his(
                ["--config", self.cfg_path, "send", "--to", "France", "Secret Phase 3 deal: peace in Italy."],
                {"HIS_ROLE": "England"},
            )
        self.assertEqual(rc_sd, 0, err_sd)
        self.assertEqual(len(delivered), 1)
        self.assertIn("[SECRET DIPLO", delivered[0][2])
        self.assertEqual([b for _, p, b in self.bridge.requests if p == "/api/chat"], [])


class TestBestEffortMoveProtocol(unittest.TestCase):
    """Best-effort optimistic move/sail/transport/assault/piracy protocol vs Human (never stalls on GM pre-move)."""

    def setUp(self):
        self.bridge = MockBridgeServer()
        self.bridge.eligible_sides = []
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, ".his-session.json")
        self.mem_dir = os.path.join(self.tmpdir.name, "mem")
        self.session = {
            "url": self.bridge.url,
            "humanPower": "Hapsburgs",
            "memoryDir": self.mem_dir,
            "syncReact": False,
            "panes": {
                "GM": "test:1.1",
                "Ottoman": "test:2.1",
                "England": "test:2.2",
                "France": "test:2.3",
                "Papacy": "test:2.4",
                "Protestant": "test:2.5",
            },
            "paneIds": {"GM": "%1", "Ottoman": "%2", "England": "%3", "France": "%4", "Papacy": "%5", "Protestant": "%6"},
            "harnesses": {"GM": "agy", "Ottoman": "agy", "England": "codex", "France": "agy", "Papacy": "agy", "Protestant": "codex"},
        }
        bridge_common.atomic_write_json(self.cfg_path, self.session)
        self._set_impulse("Ottoman", 5)

    def tearDown(self):
        self.bridge.close()
        self.tmpdir.cleanup()

    def _set_impulse(self, power: str, cp_budget: int = 5):
        bridge_common.save_runtime_atomic(
            self.cfg_path,
            {
                "diplomacyOpen": False,
                "phase": "action",
                "activePower": power,
                "activeSince": time.time(),
                "impulse": {
                    "power": power,
                    "card": "Test Card",
                    "cpBudget": cp_budget,
                    "cpSpent": 0,
                    "refoSpaces": [],
                    "debaterBonusUsed": False,
                    "siegesStarted": [],
                    "battleLosers": [],
                },
                "impulsePassers": [],
                "watchRules": {},
                "barriers": {},
            },
        )

    def _xy(self, loc: str):
        mj = board.load_map_json()
        if loc in (mj.get("spaces") or {}):
            sp = mj["spaces"][loc]
            return sp["x"], sp["y"]
        sz = (mj.get("seaZones") or {}).get(loc) or {}
        return sz.get("x", 100), sz.get("y", 100)

    def _sp_piece(self, pid: str, loc: str, basic: str, name: str, props: dict):
        x, y = self._xy(loc)
        return {"id": pid, "basicName": basic, "name": name, "location": loc, "zone": "", "x": x, "y": y, "properties": props}

    def test_march_react_optimistic_human_intercept_and_outnumbered_fort_withdraw(self):
        # Ottoman at war with Hapsburgs (Human).
        # Ottoman 6reg + Ibrahim in Sofia; Hapsburgs 1reg in Belgrade (fortified Hapsburg Key); Nezh empty Ottoman.
        self.bridge.map_pieces.extend([
            {"id": "war_oh", "basicName": "At War", "name": "At War", "location": "Ottoman and Hapsburgs", "zone": "MajorPowerDiplomacy", "x": 100, "y": 100, "properties": {}},
            self._sp_piece("sofia_hex", "Sofia", "", "N", {"Status": "0", "Unrest": "N"}),
            self._sp_piece("nezh_hex", "Nezh", "", "N", {"Status": "0", "Unrest": "N"}),
            self._sp_piece("belg_key", "Belgrade", "Hapsburg Key", "N", {"Power": "Hapsburg", "Religion": "1", "Unrest": "N"}),
            self._sp_piece("ot_6r", "Sofia", "Ottoman 6", "6 Ottoman regulars", {"Type": "6 Ottoman regulars"}),
            self._sp_piece("ot_ibrahim", "Sofia", "Ibrahim", "Ibrahim", {"Type": "Army Leader"}),
            self._sp_piece("hap_1r_belg", "Belgrade", "Hapsburg 1", "1 Hapsburg regular", {"Type": "1 Hapsburg regular"}),
        ])

        delivered = []
        self.bridge.requests.clear()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            # 1. Sofia -> Nezh: Hapsburgs (Human) in Belgrade can optionally intercept -> MUST NOT escalate to GM, MUST execute immediately!
            rc1, out1, err1 = _run_his(
                ["--config", self.cfg_path, "march", "Sofia", "Nezh", "--all", "--react"],
                {"HIS_ROLE": "Ottoman"},
            )
        self.assertEqual(rc1, 0, err1)
        self.assertIn("[ALL CLEAR (BEST-EFFORT)]", out1)
        self.assertIn("Marched Ottoman: Sofia -> Nezh", out1)
        self.assertNotIn("[ESCALATED TO GM]", out1)
        self.assertNotIn("[HOLD]", out1)
        self.assertEqual(delivered, [])  # ZERO GM wakeups!
        # Verify /api/batch actually executed the move to Nezh in VASSAL!
        batch_ops = [a for _, p, b in self.bridge.requests if p == "/api/batch" for a in (b.get("actions") or [])]
        self.assertTrue(any(a.get("pieceId") == "ot_6r" and a.get("region") == "Nezh" for a in batch_ops), batch_ops)
        # Update mock piece positions so subsequent decode_spaces sees them in Nezh
        nx, ny = self._xy("Nezh")
        for pid in ("ot_6r", "ot_ibrahim"):
            pc = next(p for p in self.bridge.map_pieces if p["id"] == pid)
            pc["location"] = "Nezh"
            pc["x"], pc["y"] = nx, ny
        # Verify silent [ACT] chat includes best-effort + /pause
        chats = [b["message"] for _, p, b in self.bridge.requests if p == "/api/chat"]
        self.assertTrue(any("best-effort" in c.lower() and "/pause" in c for c in chats), chats)

        # 2. Nezh -> Belgrade: Hapsburgs (Human) has 1reg in Belgrade fort (outnumbered 6 vs 1) ->
        #    MUST execute immediately AND assume best-effort Rule 13.4 Withdraw into Fortifications!
        delivered.clear()
        self.bridge.requests.clear()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc2, out2, err2 = _run_his(
                ["--config", self.cfg_path, "march", "Nezh", "Belgrade", "--all", "--react"],
                {"HIS_ROLE": "Ottoman"},
            )
        self.assertEqual(rc2, 0, err2)
        self.assertIn("Marched Ottoman: Nezh -> Belgrade", out2)
        self.assertIn("SIEGE STARTED (BEST-EFFORT)", out2)
        self.assertNotIn("[ESCALATED TO GM]", out2)
        self.assertEqual(delivered, [])  # ZERO GM wakeups!
        batch_ops2 = [a for _, p, b in self.bridge.requests if p == "/api/batch" for a in (b.get("actions") or [])]
        self.assertTrue(any(a.get("pieceId") == "ot_6r" and a.get("region") == "Belgrade" for a in batch_ops2), batch_ops2)
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertIn("Belgrade", (rt.get("impulse") or {}).get("siegesStarted") or [])
        chats2 = [b["message"] for _, p, b in self.bridge.requests if p == "/api/chat"]
        self.assertTrue(any("withdraws 1u into Belgrade fortifications" in c for c in chats2), chats2)

    def test_march_react_field_battle_vs_human_executes_move_first_then_flags_battle(self):
        # France marches 4reg from Milan into unfortified Pavia held by Hapsburgs (Human) 2reg.
        self._set_impulse("France", 5)
        self.bridge.map_pieces.extend([
            self._sp_piece("pavia_hex", "Pavia", "", "N", {"Status": "2", "Unrest": "N"}),
            self._sp_piece("hap_2r_pav", "Pavia", "Hapsburg 2", "2 Hapsburg regulars", {"Type": "2 Hapsburg regulars"}),
        ])
        delivered = []
        self.bridge.requests.clear()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc, out, err = _run_his(
                ["--config", self.cfg_path, "march", "Milan", "Pavia", "--units", "4reg", "--react"],
                {"HIS_ROLE": "France"},
            )
        self.assertEqual(rc, 0, err)
        self.assertIn("Marched France: Milan -> Pavia", out)
        self.assertIn("FIELD BATTLE vs Hapsburgs (Human) in Pavia", out)
        self.assertNotIn("[ESCALATED TO GM]", out)
        self.assertEqual(delivered, [])  # Move executed first; AI can check battle + Step 4 card in 1 turn!
        batch_ops = [a for _, p, b in self.bridge.requests if p == "/api/batch" for a in (b.get("actions") or [])]
        self.assertTrue(any(a.get("pieceId") == "fr_4reg" and a.get("region") == "Pavia" for a in batch_ops), batch_ops)

    def test_transport_react_optimistic_human_withdraw(self):
        # England at war with Hapsburgs (Human); English squadron in North Sea;
        # England transports 4reg London -> [North Sea] -> Antwerp where Hapsburgs (Human) has 1reg in fort.
        self._set_impulse("England", 5)
        self.bridge.map_pieces.extend([
            {"id": "war_eh", "basicName": "At War", "name": "At War", "location": "England and Hapsburgs", "zone": "MajorPowerDiplomacy", "x": 100, "y": 100, "properties": {}},
            self._sp_piece("lon_key", "London", "English Key", "N", {"Power": "England", "Religion": "1", "Unrest": "N"}),
            self._sp_piece("ant_key", "Antwerp", "Hapsburg Key", "N", {"Power": "Hapsburg", "Religion": "1", "Unrest": "N"}),
            self._sp_piece("eng_4r_lon", "London", "England 4", "4 English regulars", {"Type": "4 English regulars"}),
            self._sp_piece("eng_sq_ns", "North Sea", "English squadron", "English squadron", {"ShipType": "English squadron"}),
            self._sp_piece("hap_1r_ant", "Antwerp", "Hapsburg 1", "1 Hapsburg regular", {"Type": "1 Hapsburg regular"}),
        ])
        delivered = []
        self.bridge.requests.clear()
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc, out, err = _run_his(
                ["--config", self.cfg_path, "transport", "London", "Antwerp", "--all", "--react"],
                {"HIS_ROLE": "England"},
            )
        self.assertEqual(rc, 0, err)
        self.assertIn("Transported England: London -> [North Sea] -> Antwerp", out)
        self.assertIn("SIEGE STARTED (BEST-EFFORT)", out)
        self.assertNotIn("[ESCALATED TO GM]", out)
        self.assertEqual(delivered, [])
        batch_ops = [a for _, p, b in self.bridge.requests if p == "/api/batch" for a in (b.get("actions") or [])]
        self.assertTrue(any(a.get("pieceId") == "eng_4r_lon" and a.get("region") == "Antwerp" for a in batch_ops), batch_ops)

    def test_march_react_with_human_and_ai_response_uses_ai_owner_not_gm(self):
        # France marches Milan -> Pavia (Human defenders) while England (AI) holds Foul Weather.
        # Barrier MUST be owned by France (NOT GM!), and GM MUST NOT be woken!
        self._set_impulse("France", 5)
        self.bridge.eligible_sides = ["England"]
        self.bridge.map_pieces.extend([
            self._sp_piece("pavia_hex", "Pavia", "", "N", {"Status": "2", "Unrest": "N"}),
            self._sp_piece("hap_2r_pav", "Pavia", "Hapsburg 2", "2 Hapsburg regulars", {"Type": "2 Hapsburg regulars"}),
        ])
        delivered = []
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc, out, err = _run_his(
                ["--config", self.cfg_path, "march", "Milan", "Pavia", "--units", "4reg", "--react"],
                {"HIS_ROLE": "France"},
            )
        self.assertEqual(rc, 0, err)
        self.assertNotIn("[ESCALATED TO GM]", out)
        self.assertIn("[WAITING]", out)
        self.assertEqual([r for r, _, _ in delivered], ["England"])  # Only England AI pinged; ZERO GM!
        self.assertIn("--to France", delivered[0][2])
        rt = bridge_common.load_runtime(self.cfg_path, self.session)
        self.assertIn("France", rt.get("barriers") or {})
        self.assertNotIn("GM", rt.get("barriers") or {})

    def test_sail_react_ignores_neutral_and_runs_best_effort_vs_human(self):
        # England at war with Hapsburgs (Human), NOT at war with France (AI).
        # English sqdn in Portsmouth & London; Hapsburg sqdn in Antwerp port (bordering North Sea); French sqdn in Rouen (bordering English Channel).
        self._set_impulse("England", 5)
        self.bridge.map_pieces.extend([
            {"id": "war_eh", "basicName": "At War", "name": "At War", "location": "England and Hapsburgs", "zone": "MajorPowerDiplomacy", "x": 100, "y": 100, "properties": {}},
            self._sp_piece("eng_sq1", "Portsmouth", "English squadron", "English squadron", {"ShipType": "English squadron"}),
            self._sp_piece("eng_sq2", "London", "English squadron", "English squadron", {"ShipType": "English squadron"}),
            self._sp_piece("hap_sq_ant", "Antwerp", "Hapsburg squadron", "Hapsburg squadron", {"ShipType": "Hapsburg squadron"}),
            self._sp_piece("fr_sq_rou", "Rouen", "French squadron", "French squadron", {"ShipType": "French squadron"}),
        ])
        delivered = []
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            # 1. Sail London -> North Sea: Hapsburgs in Antwerp port is optional naval intercept -> executes immediately, 0 GM wakeups!
            rc1, out1, err1 = _run_his(
                ["--config", self.cfg_path, "sail", "London", "North Sea", "--all", "--react"],
                {"HIS_ROLE": "England"},
            )
            # 2. Sail Portsmouth -> English Channel: France in Rouen is NOT at war -> France NOT woken!
            rc2, out2, err2 = _run_his(
                ["--config", self.cfg_path, "sail", "Portsmouth", "English Channel", "--all", "--react"],
                {"HIS_ROLE": "England"},
            )
        self.assertEqual(rc1, 0, err1)
        self.assertIn("[ALL CLEAR (BEST-EFFORT)]", out1)
        self.assertIn("Sailed England: London -> North Sea", out1)
        self.assertEqual(rc2, 0, err2)
        self.assertIn("[ALL CLEAR]", out2)
        self.assertIn("Sailed England: Portsmouth -> English Channel", out2)
        self.assertEqual(delivered, [])  # Neither GM nor neutral France woken!

        # 3. Sail North Sea -> Antwerp (enemy-occupied Human port): executes immediately AND flags NAVAL COMBAT!
        ns_x, ns_y = self._xy("North Sea")
        sq2 = next(p for p in self.bridge.map_pieces if p["id"] == "eng_sq2")
        sq2["location"] = "North Sea"
        sq2["x"], sq2["y"] = ns_x, ns_y
        self._set_impulse("England", 5)
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc3, out3, err3 = _run_his(
                ["--config", self.cfg_path, "sail", "North Sea", "Antwerp", "--all", "--react"],
                {"HIS_ROLE": "England"},
            )
        self.assertEqual(rc3, 0, err3)
        self.assertIn("Sailed England: North Sea -> Antwerp", out3)
        self.assertIn("NAVAL COMBAT vs Hapsburgs (Human) in Antwerp", out3)
        self.assertEqual(delivered, [])

    def test_assault_and_piracy_react_never_block_on_gm_or_cardless_ai(self):
        # 1. Assault on Human fort (Belgrade): 0 eligible AI cards -> rolls immediately, 0 GM wakeups!
        self._set_impulse("Ottoman", 5)
        self.bridge.map_pieces.extend([
            {"id": "war_oh", "basicName": "At War", "name": "At War", "location": "Ottoman and Hapsburgs", "zone": "MajorPowerDiplomacy", "x": 100, "y": 100, "properties": {}},
            self._sp_piece("belg_key", "Belgrade", "Hapsburg Key", "N", {"Power": "Hapsburg", "Religion": "1", "Unrest": "N"}),
            self._sp_piece("nezh_hex", "Nezh", "", "N", {"Status": "0", "Unrest": "N"}),
            self._sp_piece("sofia_hex", "Sofia", "", "N", {"Status": "0", "Unrest": "N"}),
            self._sp_piece("edirne_hex", "Edirne", "", "N", {"Status": "0", "Unrest": "N"}),
            self._sp_piece("ot_6r_belg", "Belgrade", "Ottoman 6", "6 Ottoman regulars", {"Type": "6 Ottoman regulars"}),
            self._sp_piece("hap_1r_belg", "Belgrade", "Hapsburg 1", "1 Hapsburg regular", {"Type": "1 Hapsburg regular"}),
        ])
        self.bridge.pc_pieces.extend([
            {"id": "oslot0", "basicName": "", "name": "", "zone": "Ottoman Keys", "x": 110, "y": 500, "properties": {"KeyUnrest_Level": 0}},
            {"id": "okey_card0", "basicName": "Ottoman Key", "name": "N", "zone": "Ottoman Keys", "x": 110, "y": 500, "properties": {"Power": "Ottoman", "Religion": "1", "Unrest": "N"}},
        ])
        delivered = []
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc_a, out_a, err_a = _run_his(
                ["--config", self.cfg_path, "assault", "Belgrade", "--roll", "--react"],
                {"HIS_ROLE": "Ottoman"},
            )
        self.assertEqual(rc_a, 0, err_a)
        self.assertIn("[ALL CLEAR (BEST-EFFORT)]", out_a)
        self.assertIn("Roll Attacker", out_a)
        self.assertNotIn("[ESCALATED TO GM]", out_a)
        self.assertEqual(delivered, [])

        # 2. Assault on AI fort (Milan) when France holds 0 eligible cards -> 0ms ALL CLEAR (France NOT falsely woken!)
        self._set_impulse("Ottoman", 5)
        self.bridge.map_pieces.extend([
            {"id": "war_of", "basicName": "At War", "name": "At War", "location": "Ottoman and France", "zone": "MajorPowerDiplomacy", "x": 100, "y": 100, "properties": {}},
        ])
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc_ai, out_ai, err_ai = _run_his(
                ["--config", self.cfg_path, "react", "--trigger", "assault", "--dest", "Milan"],
                {"HIS_ROLE": "Ottoman"},
            )
        self.assertEqual(rc_ai, 0, err_ai)
        self.assertIn("[ALL CLEAR]", out_ai)
        self.assertEqual(delivered, [])  # Cardless France defender NOT woken!

        # 3. Piracy targeting Human (Hapsburgs) with 0 eligible AI Foul Weather -> rolls immediately, 0 GM wakeups!
        self._set_impulse("Ottoman", 5)
        self.bridge.global_props["BarbaryPirates"] = "true"
        self.bridge.map_pieces.append(
            self._sp_piece("ot_cor1", "Ionian Sea", "Ottoman corsair", "Ottoman corsair", {"ShipType": "Ottoman corsair"})
        )
        self.bridge.pc_pieces.append(
            {"id": "pir_m1", "basicName": "Piracy", "name": "Piracy", "zone": "Ottoman", "x": 10, "y": 10, "properties": {}}
        )
        with mock.patch("his_cli.commands.orchestration.deliver_tmux", side_effect=lambda items, **kw: delivered.extend(items) or []):
            rc_p, out_p, err_p = _run_his(
                ["--config", self.cfg_path, "piracy", "Ionian Sea", "--target", "Hapsburgs", "--roll", "--react"],
                {"HIS_ROLE": "Ottoman"},
            )
        self.assertEqual(rc_p, 0, err_p)
        self.assertIn("[ALL CLEAR]", out_p)
        self.assertIn("Piracy Roll", out_p)
        self.assertNotIn("[ESCALATED TO GM]", out_p)
        self.assertEqual(delivered, [])

    def test_power_card_key_unrest_cli_flip_refo_activate_and_vp_audit_sync(self):
        # Set up clean Ottoman Keys (oslot0..2, okey_card2 on slot 2) and Hapsburg Keys (hslot0..2, hkey_card2 on slot 2)
        self.bridge.map_pieces = [
            self._sp_piece("ath_key", "Athens", "Ottoman Key", "N", {"Power": "Ottoman", "Religion": "1", "Unrest": "N"}),
            self._sp_piece("sal_key", "Salonika", "Ottoman Key", "N", {"Power": "Ottoman", "Religion": "1", "Unrest": "N"}),
            self._sp_piece("sof_hex", "Sofia", "", "N", {"Status": "0", "Unrest": "N"}),
            self._sp_piece("vie_key", "Vienna", "Hapsburg Key", "N", {"Power": "Hapsburg", "Religion": "1", "Unrest": "N"}),
            self._sp_piece("lin_hex", "Linz", "", "N", {"Status": "11", "Unrest": "N"}),  # Protestant neighbor for Carlstadt refo
            self._sp_piece("buda_ind", "Buda", "", "Y", {"Status": "1", "Unrest": "Y"}),  # Unrested Hungary minor key
        ]
        self.bridge.pc_pieces = [
            {"id": "r_ot", "basicName": "OtRuler", "name": "Suleiman", "zone": "Ottoman Ruler", "location": "Ottoman Ruler", "x": 1, "y": 1, "properties": {}},
            {"id": "r_hap", "basicName": "HapRuler", "name": "Charles V", "zone": "Hapsburg Ruler", "location": "Hapsburg Ruler", "x": 1, "y": 1, "properties": {}},
            {"id": "r_prot", "basicName": "ProtRuler", "name": "Luther", "zone": "Protestant Ruler", "location": "Protestant Ruler", "x": 1, "y": 1, "properties": {}},
            {"id": "oslot0", "basicName": "", "name": "", "zone": "Ottoman Keys", "x": 99, "y": 615, "properties": {"KeyUnrest_Level": 0}},
            {"id": "oslot1", "basicName": "", "name": "", "zone": "Ottoman Keys", "x": 211, "y": 615, "properties": {"KeyUnrest_Level": 0}},
            {"id": "oslot2", "basicName": "", "name": "", "zone": "Ottoman Keys", "x": 324, "y": 615, "properties": {"KeyUnrest_Level": 0}},
            {"id": "okey_card2", "basicName": "Ottoman Key", "name": "N", "zone": "Ottoman Keys", "x": 324, "y": 615, "properties": {"Power": "Ottoman", "Religion": "1", "Unrest": "N"}},
            {"id": "hslot0", "basicName": "", "name": "", "zone": "Hapsburg Keys", "x": 1372, "y": 499, "properties": {"KeyUnrest_Level": 0}},
            {"id": "hslot1", "basicName": "", "name": "", "zone": "Hapsburg Keys", "x": 1485, "y": 499, "properties": {"KeyUnrest_Level": 0}},
            {"id": "hslot2", "basicName": "", "name": "", "zone": "Hapsburg Keys", "x": 1599, "y": 499, "properties": {"KeyUnrest_Level": 0}},
            {"id": "hslot3", "basicName": "", "name": "", "zone": "Hapsburg Keys", "x": 1712, "y": 499, "properties": {"KeyUnrest_Level": 0}},
            {"id": "hkey_card1", "basicName": "Hapsburg Key", "name": "N", "zone": "Hapsburg Keys", "x": 1485, "y": 499, "properties": {"Power": "Hapsburg", "Religion": "1", "Unrest": "N"}},
            {"id": "hkey_card2", "basicName": "Hapsburg Key", "name": "N", "zone": "Hapsburg Keys", "x": 1599, "y": 499, "properties": {"Power": "Hapsburg", "Religion": "1", "Unrest": "N"}},
            {"id": "hkey_card3", "basicName": "Hapsburg Key", "name": "N", "zone": "Hapsburg Keys", "x": 1712, "y": 499, "properties": {"Power": "Hapsburg", "Religion": "1", "Unrest": "N"}},
        ]
        self.bridge.religion_pieces = [
            {"id": "deb_carl", "basicName": "Carlstadt", "name": "Carlstadt", "zone": "German", "location": "German", "x": 100, "y": 100, "properties": {"DebateVal": "1", "Committed": "false"}},
        ]

        # 1. flip --unrest on (dry-run and live) on Key space covers rightmost empty Power Card slot (oslot1)
        rc_d, out_d, err_d = _run_his(["--config", self.cfg_path, "flip", "Athens", "--unrest", "on", "--dry-run"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_d, 0, err_d)
        self.assertIn("Cover Ottoman Power Card KeyUnrest slot #2 (oslot1)", out_d)

        self.bridge.requests.clear()
        rc_on, out_on, err_on = _run_his(["--config", self.cfg_path, "flip", "Athens", "--unrest", "on"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_on, 0, err_on)
        self.assertIn("Cover Ottoman Power Card KeyUnrest slot #2 (oslot1)", out_on)
        batches = [body["actions"] for method, path, body in self.bridge.requests if method == "POST" and path == "/api/batch"]
        self.assertEqual(batches[-1], [{"op": "command", "pieceId": "oslot1", "command": "ToggleUnrest", "actor": "GM"}])

        # 2. flip --unrest on on NON-Key space (Sofia) does NOT touch Power Cards
        self.bridge.requests.clear()
        rc_nk, out_nk, err_nk = _run_his(["--config", self.cfg_path, "flip", "Sofia", "--unrest", "on"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_nk, 0, err_nk)
        self.assertFalse(any(method == "POST" and path == "/api/batch" for method, path, _ in self.bridge.requests))

        # 3. flip --unrest off on unrested Key space clears Power Card KeyUnrest slot (oslot1)
        self.bridge.map_pieces[0]["name"] = "Y"
        self.bridge.map_pieces[0]["properties"]["Unrest"] = "Y"
        self.bridge.pc_pieces[4]["properties"]["KeyUnrest_Level"] = 1  # oslot1 covered
        self.bridge.requests.clear()
        rc_off, out_off, err_off = _run_his(["--config", self.cfg_path, "flip", "Athens", "--unrest", "off"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_off, 0, err_off)
        self.assertIn("Clear Ottoman Power Card KeyUnrest slot #2 (oslot1)", out_off)
        batches_off = [body["actions"] for method, path, body in self.bridge.requests if method == "POST" and path == "/api/batch"]
        self.assertEqual(batches_off[-1], [{"op": "command", "pieceId": "oslot1", "command": "ToggleUnrest", "actor": "GM"}])

        # 4. Carlstadt failed German refo on Hapsburg Key (Vienna) places Unrest AND covers hslot0 on Power Cards
        self._set_impulse("Protestant", 5)
        self.bridge.dice_queue = [[1, 1], [6, 6]]  # Protestant fails vs Papacy -> Carlstadt triggers unrest!
        self.bridge.requests.clear()
        rc_rf, out_rf, err_rf = _run_his(
            ["--config", self.cfg_path, "refo", "Vienna", "--roll", "--debater", "Carlstadt", "--free"],
            {"HIS_ROLE": "Protestant"},
        )
        self.assertEqual(rc_rf, 0, err_rf)
        batches_rf = [body["actions"] for method, path, body in self.bridge.requests if method == "POST" and path == "/api/batch"]
        self.assertTrue(any(
            any(a.get("pieceId") == "hslot0" and a.get("command") == "ToggleUnrest" for a in b)
            for b in batches_rf
        ))

        # 5. activate-minor on Hungary (3 keys: Belgrade, unrested Buda, Prague -> Hapsburgs):
        #    transfers all 3 keys, preserves Buda Unrest, and covers ONLY final rightmost slot hslot3 in one atomic batch!
        self.bridge.requests.clear()
        rc_am, out_am, err_am = _run_his(
            ["--config", self.cfg_path, "activate-minor", "Hungary", "--by", "Hapsburgs"],
            {"HIS_ROLE": "GM"},
        )
        self.assertEqual(rc_am, 0, err_am)
        batches_am = [body["actions"] for method, path, body in self.bridge.requests if method == "POST" and path == "/api/batch"]
        toggles_am = [a["pieceId"] for a in batches_am[-1] if a.get("command") == "ToggleUnrest"]
        self.assertEqual(toggles_am, ["hslot3"])

        # 6. vp-audit detects drift (Athens in unrest on Map while oslot1=0) and --sync-key-unrest repairs it
        self.bridge.pc_pieces[4]["properties"]["KeyUnrest_Level"] = 0  # oslot1 drifted back to 0 while Athens is still Unrest='Y'
        rc_va, out_va, err_va = _run_his(["--config", self.cfg_path, "vp-audit"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_va, 0, err_va)
        self.assertIn("Ottoman Power Card KeyUnrest", out_va)
        self.assertIn("--sync-key-unrest", out_va)

        self.bridge.requests.clear()
        rc_vs, out_vs, err_vs = _run_his(["--config", self.cfg_path, "vp-audit", "--sync-key-unrest"], {"HIS_ROLE": "GM"})
        self.assertEqual(rc_vs, 0, err_vs)
        self.assertIn("Synced Power Card KeyUnrest", out_vs)
        batches_vs = [body["actions"] for method, path, body in self.bridge.requests if method == "POST" and path == "/api/batch"]
        self.assertEqual(batches_vs[-1], [{"op": "command", "pieceId": "oslot1", "command": "ToggleUnrest", "actor": "GM"}])


if __name__ == "__main__":
    unittest.main(verbosity=2)
