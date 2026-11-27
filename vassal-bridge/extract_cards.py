#!/usr/bin/env python3
"""
Extract all Here I Stand cards (metadata from buildFile.xml + verbatim rules text
from images/HIS-*.svg) into rules/cards.json and rules/cards.md.
"""

import json
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET


def clean_text(s: str) -> str:
    s = re.sub(r"([A-Za-z])-\s+([a-z])", r"\1\2", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def extract_svg_blocks(svg_bytes: bytes) -> list[str]:
    root = ET.fromstring(svg_bytes)
    blocks = []
    for t in root.iter():
        if t.tag.endswith("text"):
            tspans = ["".join(ts.itertext()).strip() for ts in t if ts.tag.endswith("tspan")]
            raw = " ".join(x for x in tspans if x) if tspans else "".join(t.itertext()).strip()
            cleaned = clean_text(raw)
            if cleaned:
                blocks.append(cleaned)
    return blocks


def parse_buildfile_cards(build_xml: bytes) -> dict[str, dict]:
    """Map SVG filename -> metadata from buildFile.xml CardSlots & SetupStacks."""
    root = ET.fromstring(build_xml)
    parent_map = {child: parent for parent in root.iter() for child in parent}
    by_svg: dict[str, dict] = {}

    def find_container(el):
        cur = parent_map.get(el)
        while cur is not None:
            tag = cur.tag.split(".")[-1]
            if tag == "DrawPile":
                return cur.attrib.get("name", "")
            if tag == "PlayerHand":
                return f"{cur.attrib.get('mapName', '')} Hand"
            cur = parent_map.get(cur)
        return ""

    for el in root.iter():
        tag = el.tag.split(".")[-1]
        if tag not in ("CardSlot", "PieceSlot"):
            continue
        txt = el.text or ""
        svg_matches = re.findall(r"(HIS-\d+(?:-2P)?\.svg)", txt)
        if not svg_matches:
            continue
        title = el.attrib.get("entryName", "")
        deck = find_container(el)

        # Detect prototype category
        category = "Event"
        if "HomeCard" in txt:
            category = "Home"
        elif "DiplomacyCard" in txt:
            category = "Diplomacy"
        elif "MandatoryRecurring" in txt or "MandatoryCard" in txt or "PlayMandatory" in txt:
            category = "Mandatory"
        elif "CombatCard" in txt:
            category = "Combat"
        elif "ResponseCard" in txt:
            category = "Response"

        remove_after_play = ("RemoveFromGame" in txt) or ("MandatoryCard" in txt) or ("delete;;" in txt)

        # Extract CP value from serialized piece state (marker CP value follows piece definition)
        cp = None
        if "mark;CP" in txt:
            # In VASSAL state string after '/', first state value for outer mark;CP is the CP number
            slash_idx = txt.find("/")
            if slash_idx != -1:
                after = txt[slash_idx + 1 :]
                # Find the token right after '/' before first tab
                first_tok = after.split("\t", 1)[0].strip()
                if first_tok.isdigit():
                    cp = int(first_tok)

        for svg_name in svg_matches:
            if svg_name not in by_svg:
                by_svg[svg_name] = {
                    "title": title,
                    "deck": deck,
                    "category": category,
                    "cp": cp,
                    "removeAfterPlay": remove_after_play,
                }
    return by_svg


def parse_card(svg_path: str, svg_bytes: bytes, bf_meta: dict | None) -> dict:
    fname = os.path.basename(svg_path)
    m = re.match(r"HIS-(\d+)(-2P)?\.svg$", fname)
    num = int(m.group(1)) if m else 0
    variant_2p = bool(m and m.group(2))
    blocks = extract_svg_blocks(svg_bytes)

    cp = bf_meta["cp"] if bf_meta else None
    category = bf_meta["category"] if bf_meta else None
    title = bf_meta["title"] if (bf_meta and bf_meta["title"]) else ""
    deck = bf_meta["deck"] if bf_meta else ""
    remove_after_play = bf_meta["removeAfterPlay"] if bf_meta else False

    # Refine from SVG blocks
    tags = []
    body_blocks = []
    num_str = str(num)
    for b in blocks:
        if b == num_str:
            continue
        if b in ("COMBAT", "RESPONSE", "MANDATORY"):
            if not category or category == "Event":
                category = b.title()
            tags.append(b)
            continue
        if b == "D" and num >= 200:
            category = "Diplomacy"
            continue
        if cp is None and b.isdigit() and int(b) <= 6 and not variant_2p:
            cp = int(b)
            continue
        if cp is None and b.isdigit() and int(b) <= 6:
            cp = int(b)
            continue
        if b.endswith("Home Card"):
            category = "Home"
            tags.append(b)
            continue
        if re.match(r"^(Turn \d+|\(1517\)|Variable.*|Remove from deck.*|This card remains.*|Add to deck.*)$", b):
            tags.append(b)
            if "Remove from deck" in b:
                remove_after_play = True
            continue
        base_title_cmp = re.sub(r"\s*\(D\)$", "", title).strip().lower()
        if title and (b.lower() == title.lower() or b.lower() == base_title_cmp):
            continue
        body_blocks.append(b)

    # Re-order Home cards that put "- OR -" at the end of SVG DOM order
    if "- OR -" in body_blocks:
        body_blocks = [x for x in body_blocks if x != "- OR -"]
        # Sometimes title ended up in body_blocks if not in buildFile
        if not title and body_blocks:
            title = body_blocks.pop(0)
        text = " — OR — ".join(body_blocks)
    else:
        if not title and body_blocks:
            # Pick shortest non-sentence block as title if missing
            title = body_blocks.pop(0)
        text = " ".join(body_blocks)

    # Infer category if not found in buildFile (e.g. 2P variant SVGs)
    if not category:
        if num <= 7:
            category = "Home"
        elif num >= 200:
            category = "Diplomacy"
        elif num <= 23:
            category = "Mandatory"
        else:
            category = "Event"

    # Infer title for 2P variants from base card if missing
    return {
        "number": num,
        "id": fname[:-4],
        "variant2P": variant_2p,
        "title": title,
        "cp": cp if category != "Diplomacy" else None,
        "category": category,
        "deck": deck,
        "removeAfterPlay": remove_after_play,
        "tags": tags,
        "image": fname,
        "text": text,
    }


def main():
    vmod_path = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser(
        "~/Downloads/Here_I_Stand_500th_3.5.0.vmod"
    )
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    rules_dir = os.path.join(repo_root, "rules")
    json_out = os.path.join(rules_dir, "cards.json")
    md_out = os.path.join(rules_dir, "cards.md")

    with zipfile.ZipFile(vmod_path) as z:
        bf_meta = parse_buildfile_cards(z.read("buildFile.xml"))
        svgs = sorted(
            n for n in z.namelist() if re.match(r"images/HIS-\d+(?:-2P)?\.svg$", n)
        )
        cards = [parse_card(s, z.read(s), bf_meta.get(os.path.basename(s))) for s in svgs]

    # Fill missing titles on 2P variants from base card number
    base_titles = {c["number"]: c["title"] for c in cards if not c["variant2P"] and c["title"]}
    for c in cards:
        if not c["title"] and c["number"] in base_titles:
            c["title"] = base_titles[c["number"]]

    cards.sort(key=lambda c: (c["number"], 1 if c["variant2P"] else 0))

    with open(json_out, "w", encoding="utf-8") as f:
        json.dump(cards, f, indent=2, ensure_ascii=False)

    # Generate Markdown reference grouped cleanly
    sections = [
        ("Home Cards (1–7)", [c for c in cards if c["category"] == "Home" and not c["variant2P"]]),
        ("Mandatory Events (8–23)", [c for c in cards if c["category"] == "Mandatory" and not c["variant2P"]]),
        ("Combat Cards", [c for c in cards if c["category"] == "Combat" and not c["variant2P"]]),
        ("Response Cards", [c for c in cards if c["category"] == "Response" and not c["variant2P"]]),
        ("Event Cards", [c for c in cards if c["category"] == "Event" and not c["variant2P"]]),
        ("2-Player Diplomacy Deck (201–219)", [c for c in cards if c["category"] == "Diplomacy"]),
        ("2-Player Variant Cards", [c for c in cards if c["variant2P"]]),
    ]

    lines = [
        "# Here I Stand — Card Reference (500th Anniversary Edition)",
        "",
        f"Extracted from `{os.path.basename(vmod_path)}` ({len(cards)} card entries including 2-player variants & diplomacy deck).",
        "",
    ]
    for sec_title, items in sections:
        if not items:
            continue
        lines.append(f"## {sec_title}")
        lines.append("")
        for c in items:
            cp_str = f"{c['cp']} CP" if c["cp"] is not None else ("Diplomacy" if c["category"] == "Diplomacy" else "0 CP")
            suffix = " *(2P Variant)*" if c["variant2P"] else ""
            meta_bits = [cp_str]
            if c["deck"]:
                meta_bits.append(f"Deck: {c['deck']}")
            for tg in c["tags"]:
                if tg not in meta_bits:
                    meta_bits.append(tg)
            lines.append(f"### #{c['number']} — {c['title']}{suffix}")
            lines.append(f"- **Meta:** {' • '.join(meta_bits)}")
            lines.append(f"- **Text:** {c['text']}")
            lines.append("")

    with open(md_out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip() + "\n")

    print(f"Extracted {len(cards)} cards -> {json_out} and {md_out}")


if __name__ == "__main__":
    main()
