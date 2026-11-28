# Here I Stand — Player Aids

## Comprehensive Strategy Guide

Power-by-power strategy sheets converted from `strategy.pdf` (*Here I Stand — Comprehensive Strategy Guide*, 500th Anniversary Edition), listed in Action Phase impulse order:

| Impulse | Power | Home Card(s) | Unit Counters (`1s / 2s / 4s / 6s / Naval`) | Victory Point Sources |
| :---: | :--- | :--- | :---: | :--- |
| **1** | **[Ottoman](strategy/ottoman.md)** | *Janissaries* | `11 / 7 / 4 / 1 / 9` | Keys, Wars, Piracy (max 10 VP) |
| **2** | **[Hapsburg](strategy/hapsburg.md)** | *Holy Roman Emperor* | `12 / 7 / 4 / 1 / 6` | Keys (1 VP each), Electorates (after *Schmalkaldic League*), New World, Wars |
| **3** | **[England](strategy/england.md)** | *Six Wives of Henry VIII* | `9 / 5 / 2 / 1 / 5` | Keys, Heir (2–5 VP), New World, Protestant Home Spaces (1 VP per 2), Wars |
| **4** | **[France](strategy/france.md)** | *Patron of the Arts* | `10 / 5 / 3 / 1 / 5` | Keys, Chateaux, New World, Wars |
| **5** | **[Papacy](strategy/papacy.md)** | *Leipzig Debate*, *Papal Bull* | `7 / 4 / 2 / 0 / 2` | Catholic Spaces, Keys, St. Peter’s Cathedral, Burnt Debaters, (Wars) |
| **6** | **[Protestant](strategy/protestant.md)** | *Here I Stand* | `8 / 5 / 2 / 0 / 0` | Protestant Spaces, Religious & Political Control of Electorates, Translated Bibles, Disgraced Debaters, Wars |

## Notes

- Counter details embedded as graphics in the source PDF (leader battle/command/piracy ratings, theological debater values, entry turns, and Protestant debater language zones) have been transcribed into Markdown tables.
- Color-coded card types from the source PDF (**Mandatory** in red, **Response** in blue) are labeled explicitly in each power’s *Important Cards* table.
- A small number of copy-paste card-number and entry-turn errata in the source PDF (`#23` *Elizabeth I*, `#12` *Master of Italy*, `#21` *Mary I*, `#55` *Jesuit Education*, `#49` *Huguenot Raiders*, `#63` *Dissolution of the Monasteries*, `#41` *Marburg Colloquy*, `#47` *Copernicus* Turn 5, `#113` *Imperial Coronation* Turn 3, and `#114` *La Forêt’s Embassy in Istanbul* Mandatory type) were corrected against the 500th Anniversary card list.

## Common Rules & Tactical Pitfalls

High-frequency gotchas that break multi-impulse plans if discovered too late:

### Sieges, Assaults, LOC & Blockades
- **Two-impulse siege rule ([15.1](../rules/15-siege.md#151-assault)):** Even an **empty** fortified space must be put under siege in one impulse and assaulted in a later impulse (only *Roxelana* and *Scots Raid* allow same-impulse assaults).
- **LOC required for Assault & Control Unfortified Space ([12.1](../rules/12-control-and-unrest.md#121-line-of-communication)):** Must trace from a friendly **fortified home space** (yours or an ally’s) through unrest-free friendly spaces with **no enemy units (including ships/leaders)** — and **never through an Electorate before *Schmalkaldic League***. Sea LOC requires a friendly naval unit in **each** sea zone via a friendly port (verify with `his.py path`).
- **Port assaults require naval blockade ([15.1](../rules/15-siege.md#151-assault)):** Blocked if the defender has **any** naval squadron in an adjacent sea zone, or naval squadron(s) inside the port unless you have **strictly more** squadrons in adjacent sea zone(s). **Corsairs don’t count** for or against blockades.
- **Siege math & breaking/bouncing ([13.4](../rules/13-movement.md#134-withdrawing-into-fortifications), [15.1](../rules/15-siege.md#151-assault), [15.3](../rules/15-siege.md#153-breaking-a-siege)):** Against ≥1 defender (even 1 cavalry), attacker rolls **half dice rounded up**, **cavalry roll 0 assault dice** (still count for outnumbering/losses), and defender gets +1 die. Entering a fort without outnumbering its ≤4 garrison lets them withdraw inside and bounces you out; dropping to **≤ garrison** breaks the siege immediately and forces a retreat (**no legal friendly/allied adjacent retreat = stack eliminated & leaders captured**).

### Movement, Interception & Battle
- **Interception & Avoid Battle ([13.2](../rules/13-movement.md#132-interception), [13.3](../rules/13-movement.md#133-avoid-battle)):** Never across a pass, and never into an unbesieged friendly fort. If an interception succeeds, **nobody** can Avoid Battle or Withdraw into Fortifications, and the interceptor fights as **defender** (+1 die, wins ties). Conversely, a stack whose units *all* already lost a field battle this impulse **avoids battle automatically** (no roll).
- **Asymmetric formation caps & retreats ([14](../rules/14-field-battle.md), [14.1](../rules/14-field-battle.md#141-retreat), [15.2](../rules/15-siege.md#152-relief-forces)):** **Defense ignores Command Rating** (all defending units + sallying besieged garrison fight); attackers cap at formation size (4 without a leader — Papacy always!), and a losing attacker **must** retreat back to the exact space it entered from.
- **Solo leaders & lockouts ([13.1](../rules/13-movement.md#131-land-movement-procedure)):** An unaccompanied army leader in an unfortified space cannot avoid battle and is **auto-captured** if an enemy enters. Units/leaders that lost a field battle or started a siege cannot move again that impulse.

### Naval & Amphibious
- **1 CP moves ALL your ships ([16.1](../rules/16-naval-affairs.md#161-naval-movement)),** but **Ionian ↔ Tyrrhenian, Barbary Coast ↔ Atlantic, and Black Sea ↔ Aegean are not directly adjacent** (must step through a connecting port).
- **Naval transport ([16.3](../rules/16-naval-affairs.md#163-naval-transport)):** Max **5 land units** (+ leaders), requires friendly ships in each sea zone and enough CP to disembark in the **same impulse** (can’t end at sea; immune to interception at sea, vulnerable on land disembark).
- **Sunk ships & port battles ([16.2](../rules/16-naval-affairs.md#162-naval-combat), [17.2](../rules/17-unit-construction.md#172-naval-units)):** Lost fleets go to next turn’s Turn Track (can’t rebuild this turn); fleets attacking into an enemy **port** always retreat back to sea even if they win.

### Spring Deployment, Winter & Construction
- **Spring Deployment sea blocker ([10](../rules/10-spring-deployment.md)):** Capital only (Hapsburgs pick one; Protestant none), never over a pass, and crossing 1 sea zone (max 5 units) is **blocked if ANY other major power — even an ally! — has ships in a bordering port** (unless loaned or *Spring Preparations*).
- **Winter stacking & attrition ([19.3](../rules/19-winter.md#193-returning-home)):** Non-capital forts cap at **4 land units**; excess and unfortified/enemy-space stacks must return home, losing **half (rounded up)** if crossing any non-friendly or unrest space (units forced to an enemy-controlled capital are **eliminated**). *(Unlike LOC, Winter paths ignore enemy units, cross sea zones without ships, and still use alliances before [19.4](../rules/19-winter.md#194-major-power-alliance-markers) clears them.)*
- **Home-space builds & pools ([17](../rules/17-unit-construction.md)):** Normal builds require unrest-free **home** spaces (most of the HRE is **not** Hapsburg home; Ottoman builds only **corsairs** in Algiers/Pirate Havens). Check finite pools (`his.py pool`).

### Reformation, Debates & Unrest
- **Political ≠ religious control ([2.2–2.3](../rules/02-game-map.md#22-political-control)); Unrest disables everything ([12.4](../rules/12-control-and-unrest.md#124-unrest)):** Unrest voids key VP/card draw, Protestant/Electorate VP, LOC, Spring Deployment, retreats, builds, anti-piracy fort dice, and adjacent Reformation/Counter-Reformation dice *(but removing unrest costs 1 CP and needs **no LOC**)*.
- **Debater & attempt limits ([18.2–18.5](../rules/18-reformation.md)):** Max **one** debater bonus per impulse for one action (Event-required commits like *Katherina Bora* don’t use this slot); max **one** Reformation/Counter-Reformation attempt per space per impulse. Committed debaters defend at **value + 1** vs attacker’s **value + 3** — don’t leave a 1-value debater alone in the committed pool.
- **Early Papal tie-loss ([18.4](../rules/18-reformation.md#counter-reformation-procedure)):** Protestant wins Counter-Reformation ties until **Paul III / Julius III** take office.

### Cards, Diplomacy & Victory Timing
- **Passing & snap-end ([11](../rules/11-action-phase.md)):** Cannot pass while holding your Home Card, a Mandatory Event, or > Admin Rating cards — and 6 consecutive passes end the phase immediately. *Here I Stand* / *Papal Inquisition* can never retrieve Mandatory Events, and no card can be played as an Event twice in one turn.
- **Combat vs. Response cards ([6.1](../rules/06-cards.md#61-card-types)):** Combat cards only work in your own battles; third parties can drop Response cards (*Foul Weather*, *Gout*, *Siege Artillery*, *Professional Rowers*, *Landsknechts*, *Swiss Mercenaries*) into others’ actions.
- **Home Card ruler checks:** *Patron of the Arts* (Francis I) and *Six Wives* Marital Status advance (Henry VIII) fail if the ruler is captured or under siege; *Holy Roman Emperor* only moves Charles V to a controlled Hapsburg **home** space.
- **Diplomacy traps ([9.1](../rules/09-diplomacy.md#91-negotiations), [9.3](../rules/09-diplomacy.md#93-suing-for-peace), [9.6](../rules/09-diplomacy.md#96-declarations-of-war)):** DOWs burn non-Mandatory cards from your current hand; DOWing Scotland/Venice risks a 2 CP French/Papal intervention + **Phony War –1 VP** if no land combat/assault happens before peace; suing for peace requires a lost home space or captured leader (Hapsburg/Papacy ↔ Protestant can never sue); you can cede *another* power’s capital, never your own.
- **Victory timing ([23](../rules/23-victory.md)):** **Domination** (≥5 VP lead) only checks on **Turn 4+** during Victory Determination; **Military** (Auto Win key box) and **Religious** (50 unrest-free Protestant spaces) wins trigger **immediately** in the Action Phase; 25+ VP ties break by **previous turn’s VP**.

<!-- nav-footer -->
---

[Table of Contents](../README.md) | [Ottoman](strategy/ottoman.md) →
