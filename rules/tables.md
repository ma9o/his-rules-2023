# Here I Stand — Reference Tables & Debater Bonuses

Verified verbatim against *Here I Stand (500th Anniversary Edition)* VASSAL 3.5.0 boards, charts, and counter SVGs. Also available in machine-readable form at [`rules/tables.json`](tables.json) and via `python3 vassal-bridge/his.py table <name>`.

---

## 1. Theological Debaters & Special Bonuses

### Catholic (Papal) Debaters (12)

| Debater | Value | Entry | Verbatim Counter Bonus |
| :--- | :---: | :---: | :--- |
| **Loyola** | 4 | T6 | Found Jesuit University for only 2 CP |
| **Canisius** | 3 | T6 | +1 die for Cntr Ref within 2 spaces of Regensburg |
| **Eck** | 3 | T1 | +1 die in debate attacks |
| **Faber** | 3 | T6 | +2 dice for Cntr Ref against an electorate |
| **Gardiner** | 3 | T7 | +1 die in debate in English zone if attacker |
| **Pole** | 3 | T5 | +1 die for Papacy if present at Council of Trent |
| **Aleander** | 2 | T1 | If concludes debate, winner flips an extra space *(mandatory even on loss!)* |
| **Campeggio** | 2 | T1 | Roll die after debate loss; if 5 or 6 result is ignored |
| **Caraffa** | 2 | T5 | Target 3 spaces in any zone with burn books |
| **Contarini** | 2 | T2 | +1 die for Cntr Ref within 2 spaces of Charles V |
| **Cajetan** | 1 | T1 | Target 3 spaces with burn books |
| **Tetzel** | 1 | T1 | +1 CP to St. Peter's with burn books *(per attempt)* |

### Lutheran (German Zone) Debaters (7)

| Debater | Value | Entry | Verbatim Counter Bonus |
| :--- | :---: | :---: | :--- |
| **Luther** | 4 | T1 | Bonus CP for translation in German zone |
| **Melanchthon** | 3 | T1 | Bonus CP for translation in German zone |
| **Zwingli** | 3 | T2 | +1 die for Ref within 2 spaces of Zurich |
| **Bucer** | 2 | T1 | +1 die for Ref within 2 spaces of Strasburg |
| **Bullinger** | 2 | T3 | Insert in 2nd round of debate in any zone |
| **Oekolampadius** | 2 | T2 | +1 die for Ref within 2 spaces of Basel |
| **Carlstadt** | 1 | T1 | Target 3 German spaces w/ treatise; unrest if fails |

### Calvinist (French Zone) Debaters (4)

| Debater | Value | Entry | Verbatim Counter Bonus |
| :--- | :---: | :---: | :--- |
| **Calvin** | 4 | T4 | Target 3 French-speaking spaces with a treatise |
| **Cop** | 2 | T4 | +1 die for Ref within 2 spaces of Paris |
| **Farel** | 2 | T4 | +1 die for Ref within 2 spaces of Geneva |
| **Olivetan** | 1 | T4 | Bonus CP for translation in French zone |

### Anglican (English Zone) Debaters (6)

| Debater | Value | Entry | Verbatim Counter Bonus |
| :--- | :---: | :---: | :--- |
| **Cranmer** | 3 | T4* | +1 die for Ref within 2 spaces of London |
| **Knox** | 3 | T6 | +1 die for Ref in England or Scotland |
| **Coverdale** | 2 | T4* | Bonus CP for translation in English zone |
| **Tyndale** | 2 | T2 | Bonus CP for translation in English zone |
| **Latimer** | 1 | T4* | +1 die for Ref attempts in England |
| **Wishart** | 1 | T6 | +1 die for Ref attempts in Scotland |

*\*Cranmer, Coverdale, and Latimer enter on Turn 4 only after Henry VIII marries Anne Boleyn.*

---

## 2. Declarations of War Cost Matrix (Rule 9.6)

Minimum CP value of the card discarded to declare war (symmetric between major powers; minor-power column notes natural/activatable ally color):

| Power | Hapsburgs | England | France | Papacy | Protestant | Genoa | Hungary | Scotland | Venice |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Ottoman** | 2 | 2 | 2 | 2 | 2 | 1 | N/A | N/A | 1 |
| **Hapsburgs** | — | 3/1* | 3 | 4 | Auto post-SL | 2 *(Haps)* | N/A *(Nat. Ally)* | 1 | 2 *(Haps)* |
| **England** | 3/1* | — | 3 | 3 | 2 | 1 | N/A | 1 *(Eng)* | N/A |
| **France** | 3 | 3 | — | 3 | 2 | 1 *(Fr)* | N/A | 2 *(Nat. Ally)* | 1 *(Fr)* |
| **Papacy** | 4 | 3 | 3 | — | Auto post-SL | 2 *(Pap)* | N/A | N/A | 2 *(Nat. Ally)* |
| **Protestant** | Auto post-SL | 2 | 2 | Auto post-SL | — | 1 | N/A | N/A | 1 |

*\*Hapsburgs–England DOW cost drops from 3 CP to 1 CP after Henry VIII divorces Catherine of Aragon.*

---

## 3. Chateau Table (*Patron of the Arts*, France)

Requires Francis I as French ruler (not captured or under siege). Roll `1d6` + cumulative modifiers:
- `+2` Milan under French control
- `+1` Florence under French control
- `+2` France controls 3 keys in the Italian language zone
- `+1` Tournament Scenario
- `-1` if any French home space is controlled by another power
- `-2` if enemy units currently occupy a French home space

| Modified Roll | Chateaux VP | Cards |
| :---: | :---: | :--- |
| **8+** | +1 | Draw 2, then discard 1 |
| **5–7** | +1 | Draw 1 |
| **3–4** | +1 | Draw 1, then discard 1 |
| **2 or less** | None | Draw 2, then discard 1 |

---

## 4. New World Tables (Rule 20)

### Exploration Table (`2d6` + Explorer Rating + 2 *Mercator*)

| Modified Roll | Result |
| :---: | :--- |
| **10+** | Choose: (1) Pacific Strait & attempt Circumnavigation, (2) Amazon River (2 VP), or (3) Any 1 VP discovery |
| **9** | Mississippi River (1 VP) |
| **8** | Great Lakes (1 VP) |
| **7** | St. Lawrence River (1 VP) |
| **5–6** | No new discovery |
| **4 or less** | Explorer is lost at sea |

### Circumnavigation Table (`2d6` + Explorer Rating + 2 *Mercator*)

| Modified Roll | Result |
| :---: | :--- |
| **12** | Circumnavigates (3 VP) + draw 1 card immediately! |
| **10–11** | Circumnavigates! (3 VP) |
| **9** | Speared by islanders |
| **8** | Captured by Portuguese |
| **7** | Roasted by cannibals |
| **6** | Succumbs to scurvy |
| **5** | Sunk in storm |
| **4** | Killed by mutineers |
| **3 or less** | Shipwrecked in strait |

### Conquests Table (`2d6` + Conquistador Rating + 2 *Smallpox*)

| Modified Roll | Result |
| :---: | :--- |
| **11+** | Inca (2 VP) |
| **10** | Aztec (2 VP) |
| **9** | Maya (1 VP) |
| **7–8** | No conquest (return marker to pool) |
| **6 or less** | Conquistador/marker killed by natives (remove from game) |

### New World Riches Table (Card Draw Phase: `2d6`; `+1` for Colony/Potosi with *Plantations*)

| Roll | Inca | Aztec | Maya | Potosi | Colony |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **2** | Depleted 1 | Depleted 1 | Depleted 1 | Elim | Elim |
| **3** | Depleted 1 | Depleted 1 | Depleted 1 | Elim | Elim |
| **4** | Depleted 1 | Depleted 1 | Depleted 1 | NE | Elim |
| **5** | Depleted 1 | Depleted 1 | Depleted 1 | NE | NE |
| **6** | Card | NE | Depleted 1 | NE | NE |
| **7** | Galleon | Galleon | Galleon | Galleon | NE |
| **8** | Card | Card | Card | Card | Galleon |
| **9–12** | Card | Card | Card | Card | Card |

### Explorer & Conquistador Ratings

- **Hapsburg Explorers:** Magellan (+4), Orellana (+3), DeSoto (+2), Leon (+1), Cabot (+1), Narvaez (-1)
- **English Explorers:** Chancellor (+1), Rut (+1), Cabot (+1), Willoughby (0)
- **French Explorers:** Cartier (+3), Verrazano (+2), Cabot (+1), Roberval (0)
- **Hapsburg Conquistadors:** Cortez (+4), Pizarro (+3), Montejo (+2), Cordova (+1), Coronado (+1)
- **English / French Conquest:** 0

---

## 5. Henry's Wives' Pregnancy Chart (Rule 21.3)

Roll `1d6` (`+1` for Jane Seymour). If that result already has a wife marker, move UP 1 line at a time until an unoccupied result is reached.

| Modified Roll | Result |
| :---: | :--- |
| **6+** | **Healthy Edward VI** (+5 VP). No more rolls this game. Remove *Mary I* and *Elizabeth I*. Add *Edward VI* on Turn 6 (or next turn if T6+). |
| **5** | **Sickly Edward VI** (+5 VP); queen dies. Add *Edward VI* on Turn 6 (or next turn if T6+). *Mary I* added on first turn Edward rules. |
| **4** | **Elizabeth I** (+2 VP if Edward not born). Queen beheaded. *Elizabeth I* added on first turn Mary I rules. |
| **3** | Wife beheaded immediately. When England passes (Henry alive, uncaptured, not besieged), advance Marital Status and reroll. |
| **2** | Unable to conceive a child. |
| **1** | Marriage unconsummated; divorce in 6 months. |

---

## 6. Protestant Spaces Track (Papal VP / Protestant VP)

| Spaces | Papal VP | Prot VP | | Spaces | Papal VP | Prot VP | | Spaces | Papal VP | Prot VP |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **0–3** | 15 | 0 | | **20–23** | 9 | 6 | | **40–43** | 3 | 12 |
| **4–6** | 14 | 1 | | **24–26** | 8 | 7 | | **44–46** | 2 | 13 |
| **7–9** | 13 | 2 | | **27–29** | 7 | 8 | | **47–49** | 1 | 14 |
| **10–13** | 12 | 3 | | **30–33** | 6 | 9 | | **50** | 0 | **Auto Win** |
| **14–16** | 11 | 4 | | **34–36** | 5 | 10 | | | | |
| **17–19** | 10 | 5 | | **37–39** | 4 | 11 | | | | |

---

## 7. Power Card Keys → Cards / VP & Rulers

### Cards & VP Per Key Controlled

| Keys | Ottoman | Hapsburgs | England | France | Papacy |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **1** | 2c / 2 VP | 1c / 2 VP | 1c / 3 VP | 1c / 2 VP | 2c / 2 VP |
| **2** | 2c / 4 VP | 2c / 3 VP | 1c / 5 VP | 1c / 4 VP | 3c / 4 VP |
| **3** | 3c / 6 VP | 2c / 4 VP | 2c / 7 VP | 1c / 6 VP | 3c / 6 VP |
| **4** | 3c / 8 VP | 3c / 5 VP | 2c / 9 VP | 2c / 8 VP | 4c / 8 VP |
| **5** | 4c / 10 VP | 3c / 6 VP | 3c / 11 VP | 2c / 10 VP | 4c / 10 VP |
| **6** | 4c / 12 VP | 4c / 7 VP | 3c / 13 VP | 3c / 12 VP | 4c / 12 VP |
| **7** | 5c / 14 VP | 4c / 8 VP | 4c / 15 VP | 3c / 14 VP | **Auto Win** |
| **8** | 5c / 16 VP | 5c / 9 VP | 4c / 17 VP | 4c / 16 VP | — |
| **9** | 6c / 18 VP | 5c / 10 VP | **Auto Win** | 4c / 18 VP | — |
| **10** | 6c / 20 VP | 6c / 11 VP | — | 5c / 20 VP | — |
| **11** | **Auto Win** | 6c / 12 VP | — | **Auto Win** | — |
| **12** | — | 7c / 13 VP | — | — | — |
| **13** | — | 7c / 14 VP | — | — | — |
| **14** | — | **Auto Win** | — | — | — |

- **Protestant Cards:** `5 cards` if 4+ electorates under Protestant political control (religion irrelevant); `4 cards` otherwise.

### Ruler Attributes

| Power | Ruler | Admin (Save) | Card Bonus | Notes |
| :--- | :--- | :---: | :---: | :--- |
| **Ottoman** | Suleiman | 2 | +0 | Battle 2, Command 12 |
| **Hapsburgs** | Charles V | 2 | +0 | Battle 2, Command 10 |
| **England** | Henry VIII | 1 | +1 | Battle 1, Command 8; English troops unaligned in Ref/CR |
| **England** | Edward VI | 1 | +0 | English troops Protestant; Dudley enters |
| **England** | Mary I | 1 | +0 | English troops Catholic; 50% Papal card hijack in England |
| **England** | Elizabeth I | 2 | +1 | English troops Protestant; ends Mary hijacking |
| **France** | Francis I | 1 | +1 | Battle 1, Command 8 |
| **France** | Henry II | 1 | +0 | Battle 1, Command 8; *Patron of the Arts* Event unusable |
| **Papacy** | Leo X | 0 | +0 | — |
| **Papacy** | Clement VII | 1 | +0 | — |
| **Papacy** | Paul III | 1 | +1 | Papacy wins target-zone ties on Counter-Reformations |
| **Papacy** | Julius III | 0 | +1 | Papacy wins target-zone ties on Counter-Reformations |
| **Protestant** | Luther | 2 | +0 | Also debater (4) & reformer in Wittenberg |
| **Protestant** | Calvin | 1 | +0 | Also debater (4) & reformer in Geneva |
