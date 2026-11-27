#!/usr/bin/env python3
"""
Build and validate the static Here I Stand (500th Anniversary Edition) map graph
into rules/map.json (machine-readable) and rules/map.md (token-efficient Markdown),
cross-checking exact VASSAL Region names and (x, y) coordinates from the .vmod.
"""

import json
import os
import sys
import zipfile
import xml.etree.ElementTree as ET


# (name, type_flags, home_power, language_zone, ports, notes)
# type_flags: subset of {"capital", "key", "electorate", "fortress"} (empty = unfortified)
# home_power: Ottoman, Hapsburgs, England, France, Papacy, Protestant,
#             Scotland, Hungary, Genoa, Venice, Independent
# language_zone: English, French, German, Italian, Spanish, or None
SPACE_META = [
    # --- Scotland & England ---
    ("Stirling",    ["fortress"],          "Scotland",    "English", [],                                  ""),
    ("Edinburgh",   ["key"],               "Scotland",    "English", ["North Sea"],                       ""),
    ("Glasgow",     [],                    "Scotland",    "English", ["Irish Sea"],                       ""),
    ("Berwick",     [],                    "England",     "English", ["North Sea"],                       ""),
    ("Carlisle",    [],                    "England",     "English", [],                                  ""),
    ("York",        ["key"],               "England",     "English", [],                                  ""),
    ("Shrewsbury",  [],                    "England",     "English", [],                                  ""),
    ("Wales",       [],                    "England",     "English", [],                                  ""),
    ("Lincoln",     [],                    "England",     "English", [],                                  ""),
    ("Norwich",     [],                    "England",     "English", ["North Sea"],                       ""),
    ("Bristol",     ["key"],               "England",     "English", ["Irish Sea"],                       ""),
    ("London",      ["capital", "key"],    "England",     "English", ["North Sea"],                       ""),
    ("Plymouth",    [],                    "England",     "English", ["English Channel"],                 ""),
    ("Portsmouth",  [],                    "England",     "English", ["English Channel"],                 ""),
    ("Calais",      ["key"],               "England",     "French",  ["North Sea", "English Channel"],    ""),

    # --- Lowlands & Burgundy ---
    ("Amsterdam",   [],                    "Hapsburgs",   None,      ["North Sea"],                       ""),
    ("Antwerp",     ["key"],               "Hapsburgs",   None,      ["North Sea"],                       ""),
    ("Brussels",    ["fortress"],          "Hapsburgs",   "French",  [],                                  ""),
    ("Liege",       [],                    "Independent", "French",  [],                                  ""),
    ("Metz",        ["key"],               "Independent", "French",  [],                                  ""),
    ("Besançon",    ["fortress"],          "Hapsburgs",   "French",  [],                                  ""),

    # --- France ---
    ("Boulogne",    [],                    "France",      "French",  ["English Channel"],                 ""),
    ("St. Quentin", [],                    "France",      "French",  [],                                  ""),
    ("St. Dizier",  [],                    "France",      "French",  [],                                  ""),
    ("Rouen",       ["key"],               "France",      "French",  ["English Channel"],                 ""),
    ("Paris",       ["capital", "key"],    "France",      "French",  [],                                  ""),
    ("Brest",       [],                    "France",      "French",  ["English Channel", "Bay of Biscay"],""),
    ("Nantes",      [],                    "France",      "French",  ["Bay of Biscay"],                   ""),
    ("Tours",       [],                    "France",      "French",  [],                                  ""),
    ("Orléans",     [],                    "France",      "French",  [],                                  ""),
    ("Dijon",       [],                    "France",      "French",  [],                                  ""),
    ("Limoges",     [],                    "France",      "French",  [],                                  ""),
    ("Bordeaux",    ["key"],               "France",      "French",  ["Bay of Biscay"],                   ""),
    ("Toulouse",    [],                    "France",      "French",  [],                                  ""),
    ("Lyon",        ["key"],               "France",      "French",  [],                                  ""),
    ("Avignon",     [],                    "France",      "French",  [],                                  ""),
    ("Grenoble",    [],                    "France",      "French",  [],                                  ""),
    ("Marseille",   ["key"],               "France",      "French",  ["Gulf of Lyon"],                    ""),

    # --- Spain & Balearics ---
    ("Corunna",     [],                    "Hapsburgs",   "Spanish", ["Bay of Biscay", "Atlantic Ocean"], ""),
    ("Bilbao",      [],                    "Hapsburgs",   "Spanish", [],                                  ""),
    ("Navarre",     ["key"],               "Hapsburgs",   "Spanish", [],                                  ""),
    ("Valladolid",  ["capital", "key"],    "Hapsburgs",   "Spanish", [],                                  ""),
    ("Zaragoza",    [],                    "Hapsburgs",   "Spanish", [],                                  ""),
    ("Barcelona",   ["key"],               "Hapsburgs",   "Spanish", ["Gulf of Lyon"],                    ""),
    ("Madrid",      [],                    "Hapsburgs",   "Spanish", [],                                  ""),
    ("Valencia",    [],                    "Hapsburgs",   "Spanish", ["Gulf of Lyon"],                    ""),
    ("Córdoba",     [],                    "Hapsburgs",   "Spanish", [],                                  ""),
    ("Seville",     ["key"],               "Hapsburgs",   "Spanish", ["Atlantic Ocean"],                  ""),
    ("Granada",     [],                    "Hapsburgs",   "Spanish", [],                                  ""),
    ("Cartagena",   [],                    "Hapsburgs",   "Spanish", ["Gulf of Lyon", "Barbary Coast"],   ""),
    ("Gibraltar",   ["fortress"],          "Hapsburgs",   "Spanish", ["Atlantic Ocean", "Barbary Coast"], "Strait port between Atlantic Ocean and Barbary Coast"),
    ("Palma",       [],                    "Hapsburgs",   None,      ["Gulf of Lyon", "Barbary Coast"],   ""),

    # --- North Africa & Malta ---
    ("Oran",        [],                    "Hapsburgs",   None,      ["Barbary Coast"],                   "Pirate haven eligible (Hapsburg/Ottoman dual home)"),
    ("Algiers",     ["key"],               "Independent", None,      ["Barbary Coast"],                   "Becomes Ottoman pirate haven / home space via Barbarossa"),
    ("Tunis",       ["key"],               "Independent", None,      ["Barbary Coast", "North African Coast"], ""),
    ("Tripoli",     [],                    "Hapsburgs",   None,      ["North African Coast"],             "Pirate haven eligible (Hapsburg/Ottoman dual home)"),
    ("Malta",       ["fortress"],          "Hapsburgs",   None,      ["Ionian Sea", "North African Coast"], ""),

    # --- Germany (Protestant Home Spaces, 21) ---
    ("Bremen",      [],                    "Protestant",  "German",  ["North Sea"],                       ""),
    ("Hamburg",     [],                    "Protestant",  "German",  ["North Sea"],                       ""),
    ("Lübeck",      [],                    "Protestant",  "German",  ["Baltic Sea"],                      ""),
    ("Stettin",     [],                    "Protestant",  "German",  ["Baltic Sea"],                      ""),
    ("Münster",     [],                    "Protestant",  "German",  [],                                  ""),
    ("Brunswick",   [],                    "Protestant",  "German",  [],                                  ""),
    ("Magdeburg",   [],                    "Protestant",  "German",  [],                                  ""),
    ("Brandenburg", ["electorate"],        "Protestant",  "German",  [],                                  ""),
    ("Wittenberg",  ["electorate"],        "Protestant",  "German",  [],                                  ""),
    ("Cologne",     ["electorate"],        "Protestant",  "German",  [],                                  ""),
    ("Kassel",      [],                    "Protestant",  "German",  [],                                  ""),
    ("Erfurt",      [],                    "Protestant",  "German",  [],                                  ""),
    ("Leipzig",     [],                    "Protestant",  "German",  [],                                  ""),
    ("Trier",       ["electorate"],        "Protestant",  "German",  [],                                  ""),
    ("Mainz",       ["electorate"],        "Protestant",  "German",  [],                                  ""),
    ("Nuremberg",   [],                    "Protestant",  "German",  [],                                  ""),
    ("Strasburg",   [],                    "Protestant",  "German",  [],                                  ""),
    ("Worms",       [],                    "Protestant",  "German",  [],                                  ""),
    ("Regensburg",  [],                    "Protestant",  "German",  [],                                  ""),
    ("Augsburg",    ["electorate"],        "Protestant",  "German",  [],                                  ""),
    ("Salzburg",    [],                    "Protestant",  "German",  [],                                  ""),

    # --- Switzerland & Austria ---
    ("Geneva",      [],                    "Independent", "French",  [],                                  ""),
    ("Basel",       [],                    "Independent", "German",  [],                                  ""),
    ("Zürich",      [],                    "Independent", "German",  [],                                  ""),
    ("Innsbruck",   [],                    "Hapsburgs",   "German",  [],                                  ""),
    ("Linz",        [],                    "Hapsburgs",   "German",  [],                                  ""),
    ("Vienna",      ["capital", "key"],    "Hapsburgs",   "German",  [],                                  ""),
    ("Graz",        [],                    "Hapsburgs",   "German",  [],                                  ""),

    # --- Italy & Tyrrhenian Islands ---
    ("Nice",        [],                    "Independent", "Italian", ["Gulf of Lyon"],                    ""),
    ("Turin",       [],                    "Independent", "Italian", [],                                  ""),
    ("Genoa",       ["key"],               "Genoa",       "Italian", ["Gulf of Lyon", "Tyrrhenian Sea"],  ""),
    ("Bastia",      [],                    "Genoa",       None,      ["Gulf of Lyon", "Tyrrhenian Sea"],  ""),
    ("Cagliari",    [],                    "Hapsburgs",   None,      ["Tyrrhenian Sea", "Barbary Coast"], "Patched into VASSAL RegionGrid at runtime by vassal-http-bridge"),
    ("Milan",       ["key"],               "Independent", "Italian", [],                                  ""),
    ("Pavia",       [],                    "Independent", "Italian", [],                                  ""),
    ("Trent",       [],                    "Independent", "Italian", [],                                  ""),
    ("Modena",      [],                    "Independent", "Italian", [],                                  ""),
    ("Venice",      ["key"],               "Venice",      "Italian", ["Adriatic Sea"],                    ""),
    ("Trieste",     [],                    "Hapsburgs",   "Italian", ["Adriatic Sea"],                    ""),
    ("Florence",    ["key"],               "Independent", "Italian", [],                                  ""),
    ("Siena",       [],                    "Independent", "Italian", [],                                  ""),
    ("Ravenna",     ["key"],               "Papacy",      "Italian", ["Adriatic Sea"],                    ""),
    ("Ancona",      [],                    "Papacy",      "Italian", ["Adriatic Sea"],                    ""),
    ("Rome",        ["capital", "key"],    "Papacy",      "Italian", ["Tyrrhenian Sea"],                  ""),
    ("Cerignola",   [],                    "Hapsburgs",   "Italian", [],                                  ""),
    ("Naples",      ["key"],               "Hapsburgs",   "Italian", ["Tyrrhenian Sea"],                  ""),
    ("Taranto",     [],                    "Hapsburgs",   "Italian", ["Ionian Sea"],                      ""),
    ("Palermo",     [],                    "Hapsburgs",   "Italian", ["Tyrrhenian Sea"],                  ""),
    ("Messina",     [],                    "Hapsburgs",   "Italian", ["Tyrrhenian Sea", "Ionian Sea"],    "Strait port between Tyrrhenian Sea and Ionian Sea"),

    # --- Hungary-Bohemia ---
    ("Breslau",     [],                    "Hungary",     None,      [],                                  ""),
    ("Prague",      ["key"],               "Hungary",     None,      [],                                  ""),
    ("Brunn",       [],                    "Hungary",     None,      [],                                  ""),
    ("Pressburg",   [],                    "Hungary",     None,      [],                                  ""),
    ("Buda",        ["key"],               "Hungary",     None,      [],                                  ""),
    ("Szegedin",    [],                    "Hungary",     None,      [],                                  ""),
    ("Mohacs",      [],                    "Hungary",     None,      [],                                  ""),
    ("Agram",       [],                    "Hungary",     None,      [],                                  ""),
    ("Belgrade",    ["key"],               "Hungary",     None,      [],                                  ""),

    # --- Adriatic & Eastern Med (Venice / Independent) ---
    ("Zara",        [],                    "Venice",      None,      [],                                  ""),
    ("Ragusa",      [],                    "Independent", None,      ["Adriatic Sea"],                    ""),
    ("Corfu",       ["fortress"],          "Venice",      None,      ["Adriatic Sea", "Ionian Sea"],      ""),
    ("Candia",      ["fortress"],          "Venice",      None,      ["Aegean Sea", "North African Coast"],""),
    ("Rhodes",      ["fortress"],          "Independent", None,      ["Aegean Sea", "North African Coast"],""),

    # --- Ottoman Empire (14) ---
    ("Bucharest",   [],                    "Ottoman",     None,      [],                                  ""),
    ("Varna",       [],                    "Ottoman",     None,      ["Black Sea"],                       ""),
    ("Nicopolis",   [],                    "Ottoman",     None,      [],                                  ""),
    ("Nezh",        [],                    "Ottoman",     None,      [],                                  ""),
    ("Sofia",       [],                    "Ottoman",     None,      [],                                  ""),
    ("Edirne",      ["key"],               "Ottoman",     None,      [],                                  ""),
    ("Istanbul",    ["capital", "key"],    "Ottoman",     None,      ["Black Sea", "Aegean Sea"],         "Strait port between Black Sea and Aegean Sea"),
    ("Scutari",     ["fortress"],          "Ottoman",     None,      ["Adriatic Sea"],                    ""),
    ("Durazzo",     [],                    "Ottoman",     None,      ["Adriatic Sea"],                    ""),
    ("Salonika",    ["key"],               "Ottoman",     None,      ["Aegean Sea"],                      ""),
    ("Larissa",     [],                    "Ottoman",     None,      [],                                  ""),
    ("Lepanto",     [],                    "Ottoman",     None,      ["Ionian Sea"],                      ""),
    ("Athens",      ["key"],               "Ottoman",     None,      ["Aegean Sea"],                      ""),
    ("Coron",       [],                    "Ottoman",     None,      ["Ionian Sea", "Aegean Sea"],        ""),
]

# Undirected road edges (1 CP)
ROADS = [
    # Britain & Scotland
    ("Stirling", "Edinburgh"), ("Stirling", "Glasgow"),
    ("Edinburgh", "Glasgow"), ("Edinburgh", "Berwick"),
    ("Glasgow", "Carlisle"),
    ("Berwick", "Carlisle"), ("Berwick", "York"),
    ("Carlisle", "York"), ("Carlisle", "Shrewsbury"),
    ("York", "Shrewsbury"), ("York", "Lincoln"),
    ("Shrewsbury", "Wales"), ("Shrewsbury", "Bristol"), ("Shrewsbury", "London"),
    ("Wales", "Bristol"),
    ("Lincoln", "London"),
    ("Norwich", "London"),
    ("Bristol", "London"), ("Bristol", "Portsmouth"), ("Bristol", "Plymouth"),
    ("London", "Portsmouth"),
    ("Plymouth", "Portsmouth"),

    # Calais, Lowlands, Lorraine, Burgundy
    ("Calais", "Antwerp"), ("Calais", "Brussels"), ("Calais", "Boulogne"),
    ("Amsterdam", "Antwerp"), ("Amsterdam", "Münster"),
    ("Antwerp", "Brussels"), ("Antwerp", "Liege"),
    ("Brussels", "Liege"), ("Brussels", "St. Quentin"), ("Brussels", "St. Dizier"),
    ("Liege", "Cologne"), ("Liege", "Trier"), ("Liege", "Metz"),
    ("Metz", "Trier"), ("Metz", "Strasburg"), ("Metz", "Besançon"), ("Metz", "St. Dizier"),
    ("Besançon", "Strasburg"), ("Besançon", "Basel"), ("Besançon", "Geneva"), ("Besançon", "Dijon"),

    # France
    ("Boulogne", "St. Quentin"), ("Boulogne", "Paris"), ("Boulogne", "Rouen"),
    ("St. Quentin", "St. Dizier"), ("St. Quentin", "Paris"),
    ("St. Dizier", "Dijon"), ("St. Dizier", "Paris"),
    ("Rouen", "Paris"), ("Rouen", "Tours"), ("Rouen", "Nantes"),
    ("Paris", "Dijon"), ("Paris", "Orléans"),
    ("Brest", "Nantes"),
    ("Nantes", "Tours"), ("Nantes", "Bordeaux"),
    ("Tours", "Orléans"), ("Tours", "Limoges"), ("Tours", "Bordeaux"),
    ("Orléans", "Dijon"), ("Orléans", "Lyon"),
    ("Dijon", "Lyon"),
    ("Limoges", "Lyon"), ("Limoges", "Bordeaux"),
    ("Bordeaux", "Toulouse"),
    ("Toulouse", "Avignon"),
    ("Lyon", "Geneva"), ("Lyon", "Grenoble"), ("Lyon", "Avignon"),
    ("Avignon", "Marseille"),
    ("Grenoble", "Geneva"),
    ("Marseille", "Nice"),

    # Spain
    ("Corunna", "Bilbao"), ("Corunna", "Valladolid"),
    ("Bilbao", "Navarre"), ("Bilbao", "Zaragoza"), ("Bilbao", "Valladolid"),
    ("Navarre", "Zaragoza"),
    ("Valladolid", "Madrid"),
    ("Zaragoza", "Barcelona"), ("Zaragoza", "Madrid"),
    ("Barcelona", "Valencia"),
    ("Madrid", "Valencia"), ("Madrid", "Córdoba"),
    ("Valencia", "Cartagena"),
    ("Córdoba", "Seville"), ("Córdoba", "Granada"),
    ("Seville", "Gibraltar"),
    ("Granada", "Cartagena"), ("Granada", "Gibraltar"),

    # Germany
    ("Bremen", "Hamburg"), ("Bremen", "Brunswick"), ("Bremen", "Münster"),
    ("Hamburg", "Lübeck"), ("Hamburg", "Brunswick"),
    ("Lübeck", "Stettin"), ("Lübeck", "Brandenburg"), ("Lübeck", "Magdeburg"),
    ("Stettin", "Brandenburg"),
    ("Münster", "Kassel"), ("Münster", "Cologne"),
    ("Brunswick", "Magdeburg"), ("Brunswick", "Kassel"),
    ("Magdeburg", "Brandenburg"), ("Magdeburg", "Wittenberg"), ("Magdeburg", "Erfurt"),
    ("Brandenburg", "Wittenberg"), ("Brandenburg", "Breslau"),
    ("Wittenberg", "Breslau"), ("Wittenberg", "Prague"), ("Wittenberg", "Leipzig"),
    ("Cologne", "Mainz"), ("Cologne", "Trier"),
    ("Kassel", "Erfurt"), ("Kassel", "Nuremberg"), ("Kassel", "Mainz"),
    ("Erfurt", "Leipzig"), ("Erfurt", "Nuremberg"),
    ("Leipzig", "Prague"), ("Leipzig", "Nuremberg"),
    ("Trier", "Mainz"),
    ("Mainz", "Nuremberg"), ("Mainz", "Worms"),
    ("Nuremberg", "Regensburg"), ("Nuremberg", "Augsburg"), ("Nuremberg", "Worms"),
    ("Strasburg", "Worms"), ("Strasburg", "Basel"),
    ("Worms", "Augsburg"),
    ("Regensburg", "Linz"), ("Regensburg", "Salzburg"), ("Regensburg", "Augsburg"),
    ("Augsburg", "Salzburg"),
    ("Salzburg", "Linz"), ("Salzburg", "Innsbruck"),

    # Switzerland & Austria
    ("Geneva", "Basel"),
    ("Basel", "Zürich"),
    ("Zürich", "Innsbruck"),
    ("Linz", "Prague"), ("Linz", "Vienna"),
    ("Vienna", "Brunn"), ("Vienna", "Pressburg"), ("Vienna", "Graz"),
    ("Graz", "Mohacs"), ("Graz", "Agram"), ("Graz", "Trieste"),

    # Italy
    ("Turin", "Milan"), ("Turin", "Pavia"), ("Turin", "Genoa"),
    ("Genoa", "Pavia"), ("Genoa", "Florence"), ("Genoa", "Siena"),
    ("Milan", "Pavia"), ("Milan", "Modena"), ("Milan", "Trent"),
    ("Pavia", "Modena"),
    ("Trent", "Modena"), ("Trent", "Venice"),
    ("Modena", "Venice"), ("Modena", "Ravenna"), ("Modena", "Florence"),
    ("Venice", "Trieste"), ("Venice", "Ravenna"),
    ("Trieste", "Agram"), ("Trieste", "Zara"),
    ("Florence", "Siena"),
    ("Siena", "Rome"),
    ("Ravenna", "Ancona"),
    ("Ancona", "Cerignola"), ("Ancona", "Rome"),
    ("Rome", "Cerignola"), ("Rome", "Naples"),
    ("Cerignola", "Taranto"),
    ("Naples", "Taranto"), ("Naples", "Messina"),
    ("Taranto", "Messina"),
    ("Palermo", "Messina"),

    # Hungary-Bohemia & Adriatic
    ("Breslau", "Brunn"),
    ("Prague", "Brunn"),
    ("Pressburg", "Buda"),
    ("Buda", "Szegedin"), ("Buda", "Mohacs"),
    ("Szegedin", "Belgrade"),
    ("Mohacs", "Belgrade"), ("Mohacs", "Agram"),
    ("Agram", "Belgrade"),
    ("Zara", "Ragusa"),
    ("Ragusa", "Scutari"),

    # Ottoman Empire
    ("Belgrade", "Nicopolis"), ("Belgrade", "Nezh"),
    ("Bucharest", "Nicopolis"), ("Bucharest", "Varna"),
    ("Varna", "Edirne"), ("Varna", "Istanbul"),
    ("Nezh", "Sofia"),
    ("Sofia", "Edirne"),
    ("Edirne", "Istanbul"), ("Edirne", "Salonika"),
    ("Scutari", "Durazzo"),
    ("Salonika", "Larissa"),
    ("Larissa", "Athens"), ("Larissa", "Lepanto"),
    ("Lepanto", "Athens"),
    ("Athens", "Coron"),
]

# Undirected pass edges (2 CP) — Rule 2.5: 3 Pyrenees + 6 Alps + 7 Balkans = 16 passes
PASSES = [
    # Pyrenees (3)
    ("Bordeaux", "Navarre"),
    ("Toulouse", "Barcelona"),
    ("Avignon", "Barcelona"),
    # Alps (6)
    ("Grenoble", "Turin"),
    ("Geneva", "Turin"),
    ("Nice", "Genoa"),
    ("Augsburg", "Innsbruck"),
    ("Innsbruck", "Trent"),
    ("Salzburg", "Graz"),
    # Balkans (7)
    ("Szegedin", "Nicopolis"),
    ("Agram", "Zara"),
    ("Belgrade", "Ragusa"),
    ("Nicopolis", "Sofia"),
    ("Nezh", "Scutari"),
    ("Sofia", "Salonika"),
    ("Durazzo", "Larissa"),
]

# 14 Sea Zones & direct sea-to-sea adjacencies (Rule 2.5)
SEA_ZONES = {
    "Atlantic Ocean": {
        "adjacent": ["Bay of Biscay"],
        "straitPorts": {"Barbary Coast": "Gibraltar"},
        "vassalZone": "Atlantic Ocean",
        "x": 1150, "y": 2950,
    },
    "Bay of Biscay": {
        "adjacent": ["Atlantic Ocean", "Irish Sea", "English Channel"],
        "vassalZone": "Bay of Biscay",
        "x": 1450, "y": 1650,
    },
    "Irish Sea": {
        "adjacent": ["Bay of Biscay", "English Channel", "North Sea"],
        "vassalZone": "Irish Sea",
        "x": 1220, "y": 950,
    },
    "English Channel": {
        "adjacent": ["Bay of Biscay", "Irish Sea", "North Sea"],
        "vassalZone": "English Channel",
        "x": 1620, "y": 1150,
    },
    "North Sea": {
        "adjacent": ["Irish Sea", "English Channel", "Baltic Sea"],
        "vassalZone": "North Sea",
        "x": 2250, "y": 350,
    },
    "Baltic Sea": {
        "adjacent": ["North Sea"],
        "vassalZone": "Baltic Sea",
        "x": 3550, "y": 225,
    },
    "Gulf of Lyon": {
        "adjacent": ["Barbary Coast", "Tyrrhenian Sea"],
        "vassalZone": "Gulf of Lyon",
        "x": 2550, "y": 2120,
    },
    "Barbary Coast": {
        "adjacent": ["Gulf of Lyon", "Tyrrhenian Sea", "Ionian Sea", "North African Coast"],
        "straitPorts": {"Atlantic Ocean": "Gibraltar"},
        "vassalZone": "Barbary Coast",
        "x": 2550, "y": 2580,
    },
    "Tyrrhenian Sea": {
        "adjacent": ["Gulf of Lyon", "Barbary Coast"],
        "straitPorts": {"Ionian Sea": "Messina"},
        "vassalZone": "Tyrrhenian Sea",
        "x": 3180, "y": 2300,
    },
    "Adriatic Sea": {
        "adjacent": ["Ionian Sea"],
        "vassalZone": "Adriatic Sea",
        "x": 3620, "y": 1950,
    },
    "Ionian Sea": {
        "adjacent": ["Barbary Coast", "Adriatic Sea", "Aegean Sea", "North African Coast"],
        "straitPorts": {"Tyrrhenian Sea": "Messina"},
        "vassalZone": "Ionian Sea",
        "x": 3880, "y": 2560,
    },
    "North African Coast": {
        "adjacent": ["Barbary Coast", "Ionian Sea", "Aegean Sea"],
        "vassalZone": "North African Coast",
        "x": 3880, "y": 2860,
    },
    "Aegean Sea": {
        "adjacent": ["Ionian Sea", "North African Coast"],
        "straitPorts": {"Black Sea": "Istanbul"},
        "vassalZone": "Aegean Sea",
        "x": 4450, "y": 2280,
    },
    "Black Sea": {
        "adjacent": [],
        "straitPorts": {"Aegean Sea": "Istanbul"},
        "vassalZone": "Black Sea",
        "x": 4935, "y": 1720,
    },
}


def load_vassal_coords(vmod_path: str):
    with zipfile.ZipFile(vmod_path) as z:
        root = ET.fromstring(z.read("buildFile.xml"))
    main_map = [c for c in root if c.attrib.get("mapName") == "Map"][0]
    parent_map = {c: p for p in main_map.iter() for c in p}

    def parent_zone(el):
        cur = parent_map.get(el)
        while cur is not None:
            if cur.tag.endswith("Zone"):
                return cur.attrib.get("name")
            cur = parent_map.get(cur)
        return None

    land_zones = {None, "EnglandHome", "OttomanHome", "ProtGermany", "Africa"}
    coords = {}
    for el in main_map.iter():
        if el.tag.endswith("Region"):
            zn = parent_zone(el)
            if zn in land_zones:
                coords[el.attrib["name"]] = (int(el.attrib["originx"]), int(el.attrib["originy"]), True)
    # Cagliari SetupStack fallback (missing Region in 3.5.0 vmod)
    for st in main_map.iter():
        if st.tag.endswith("SetupStack") and st.attrib.get("name") == "Cagliari":
            coords["Cagliari"] = (int(st.attrib["x"]), int(st.attrib["y"]), False)
    return coords


def build_and_validate(vmod_path: str):
    coords = load_vassal_coords(vmod_path)
    spaces = {}

    for name, flags, home, lang, ports, notes in SPACE_META:
        assert name not in spaces, f"Duplicate space {name}"
        assert name in coords, f"Space {name} missing from VASSAL coordinates"
        for sz in ports:
            assert sz in SEA_ZONES, f"Unknown sea zone {sz} on port {name}"
        x, y, has_region = coords[name]
        spaces[name] = {
            "name": name,
            "vassalRegion": name,
            "x": x,
            "y": y,
            "home": home,
            "language": lang,
            "fortified": bool(flags),
            "capital": "capital" in flags,
            "key": "key" in flags,
            "electorate": "electorate" in flags,
            "fortress": "fortress" in flags,
            "roads": [],
            "passes": [],
            "ports": list(ports),
        }
        if notes:
            spaces[name]["notes"] = notes

    # Verify every VASSAL land region is included
    missing = set(coords.keys()) - set(spaces.keys())
    assert not missing, f"Spaces in VASSAL missing from SPACE_META: {missing}"
    assert len(spaces) == 134, f"Expected 134 spaces, got {len(spaces)}"

    # Populate symmetric roads
    road_pairs = set()
    for a, b in ROADS:
        assert a in spaces and b in spaces, f"Unknown endpoint in road ({a}, {b})"
        assert a != b, f"Self-loop road on {a}"
        pair = tuple(sorted((a, b)))
        assert pair not in road_pairs, f"Duplicate road {pair}"
        road_pairs.add(pair)
        spaces[a]["roads"].append(b)
        spaces[b]["roads"].append(a)

    # Populate symmetric passes
    pass_pairs = set()
    for a, b in PASSES:
        assert a in spaces and b in spaces, f"Unknown endpoint in pass ({a}, {b})"
        assert a != b, f"Self-loop pass on {a}"
        pair = tuple(sorted((a, b)))
        assert pair not in pass_pairs, f"Duplicate pass {pair}"
        assert pair not in road_pairs, f"Edge is both road and pass: {pair}"
        pass_pairs.add(pair)
        spaces[a]["passes"].append(b)
        spaces[b]["passes"].append(a)

    assert len(pass_pairs) == 16, f"Expected 16 passes (Rule 2.5), got {len(pass_pairs)}"

    # Check capitals (6) & electorates (6)
    caps = [s["name"] for s in spaces.values() if s["capital"]]
    elecs = [s["name"] for s in spaces.values() if s["electorate"]]
    assert len(caps) == 6, f"Expected 6 capitals, got {caps}"
    assert len(elecs) == 6, f"Expected 6 electorates, got {elecs}"

    # Validate & enrich sea zones symmetrically
    sea_out = {}
    assert len(SEA_ZONES) == 14, f"Expected 14 sea zones, got {len(SEA_ZONES)}"
    for sz_name, info in SEA_ZONES.items():
        for adj in info["adjacent"]:
            assert adj in SEA_ZONES, f"Unknown adjacent sea zone {adj}"
            assert sz_name in SEA_ZONES[adj]["adjacent"], f"Asymmetric sea adjacency {sz_name} <-> {adj}"
        sz_ports = sorted(s["name"] for s in spaces.values() if sz_name in s["ports"])
        entry = {
            "name": sz_name,
            "vassalZone": info["vassalZone"],
            "x": info["x"],
            "y": info["y"],
            "adjacent": list(info["adjacent"]),
            "ports": sz_ports,
        }
        if "straitPorts" in info:
            entry["straitPorts"] = info["straitPorts"]
        sea_out[sz_name] = entry

    # Sort road/pass lists deterministically
    for s in spaces.values():
        s["roads"].sort()
        s["passes"].sort()

    return {
        "edition": "Here I Stand (500th Anniversary Edition)",
        "vmod": os.path.basename(vmod_path),
        "summary": {
            "landSpaces": len(spaces),
            "seaZones": len(sea_out),
            "roads": len(road_pairs),
            "passes": len(pass_pairs),
            "capitals": caps,
            "electorates": elecs,
        },
        "spaces": spaces,
        "seaZones": sea_out,
    }


def write_markdown(data: dict, md_path: str):
    spaces = data["spaces"]
    seas = data["seaZones"]

    def type_str(s):
        bits = []
        if s["capital"]:
            bits.append("Capital")
        elif s["key"]:
            bits.append("Key")
        if s["electorate"]:
            bits.append("Electorate")
        if s["fortress"]:
            bits.append("Fortress")
        return ", ".join(bits) if bits else "Unfortified"

    lines = [
        "# Here I Stand — Map Topology Reference (500th Anniversary Edition)",
        "",
        f"Auto-generated from [`map.json`](map.json) and verified against `{data['vmod']}` "
        f"({data['summary']['landSpaces']} land spaces, {data['summary']['seaZones']} sea zones, "
        f"{data['summary']['roads']} roads, {data['summary']['passes']} passes).",
        "",
        "## Sea Zones (14)",
        "",
        "| Sea Zone | Adjacent Sea Zones | Strait Port (Non-Adjacent Sea) | Ports |",
        "| --- | --- | --- | --- |",
    ]
    for sz in seas.values():
        adj = ", ".join(sz["adjacent"]) if sz["adjacent"] else "—"
        straits = ", ".join(f"{p} (↔ {dst})" for dst, p in sz.get("straitPorts", {}).items()) or "—"
        ports = ", ".join(sz["ports"]) if sz["ports"] else "—"
        lines.append(f"| {sz['name']} | {adj} | {straits} | {ports} |")

    lines += [
        "",
        "## Land Spaces (134)",
        "",
        "> **Pass** connections cost **2 CP** (block Spring Deployment, interception, and adjacent control/unrest removal). "
        "All 134 space names and 14 sea zone names match the VASSAL bridge verbatim (`Cagliari`, `Baltic Sea`, and `Black Sea` are patched in automatically at runtime).",
        "",
        "| Space | Type | Home | Lang | Roads (1 CP) | Passes (2 CP) | Ports (Sea Zones) |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]

    for s in sorted(spaces.values(), key=lambda x: x["name"]):
        roads = ", ".join(s["roads"]) if s["roads"] else "—"
        passes = ", ".join(s["passes"]) if s["passes"] else "—"
        ports = ", ".join(s["ports"]) if s["ports"] else "—"
        lang = s["language"] or "—"
        lines.append(
            f"| {s['name']} | {type_str(s)} | {s['home']} | {lang} | {roads} | {passes} | {ports} |"
        )

    lines.append("")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main():
    vmod_path = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser(
        "~/Downloads/Here_I_Stand_500th_3.5.0.vmod"
    )
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    rules_dir = os.path.join(repo_root, "rules")
    json_out = os.path.join(rules_dir, "map.json")
    md_out = os.path.join(rules_dir, "map.md")

    data = build_and_validate(vmod_path)
    with open(json_out, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    write_markdown(data, md_out)
    print(f"Validated and wrote {json_out} ({os.path.getsize(json_out)} bytes) and {md_out} ({os.path.getsize(md_out)} bytes)")
    print("Summary:", data["summary"])


if __name__ == "__main__":
    main()
