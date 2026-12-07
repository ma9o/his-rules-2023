# `./his` Unified CLI Reference

Complete command, flag, and workflow reference for [*Here I Stand*](../README.md) multi-agent play (see also [`vassal-bridge/README.md`](README.md) for HTTP bridge internals). Never call `curl` or raw HTTP endpoints against `127.0.0.1:18421` — use `./his` exclusively.

## Role Detection & Global Options

Every tmux pane auto-detects its role via `HIS_ROLE` or `$TMUX_PANE` + `.his-session.json`:
- `--viewer`, `--actor`, and `--from` are filled automatically.
- Per-role log cursors live under `.his-cursors/` (so `sitrep` and `log` only return unseen VASSAL events).
- Fog-of-war and GM-only guardrails are enforced by role.

| Global Flag | Description |
| :--- | :--- |
| `--url URL` | Override VASSAL bridge URL (default: `.his-session.json` or `http://127.0.0.1:18421`) |
| `--viewer ROLE` | Visibility viewer (auto-detected; Power AIs cannot view other powers) |
| `--config PATH` | Path to `.his-session.json` |
| `--json` | Emit machine-readable JSON (includes `"validation"` on mutating commands) |
| `--all-commands` | For Power AIs, include GM-only & raw VASSAL primitive commands in `--help` (hidden by default) |

### Pre-Execution Guardrails, Audited Overrides & Impulse CP Tracking

All mutating board verbs check physical/map legality (unknown spaces, insufficient units, illegal roads/passes, Rule 11 illegal pass, etc.) **before mutating VASSAL** (exit code `2` on structural/physical block, `3` on fog-of-war/GM-only block; `--dry-run` previews). Stateful CDG rule checks (cross-power mutations, phase/turn-order, CP overspend, repeat actions) emit advisory `WARN:` lines to stderr without hard-blocking card/event exceptions.
- **Audited self-service overrides (`--override "<reason>"`):** Player AIs and GM can pass `--override "<reason>"` (implies `--force`; add `--free` too when an event makes the action 0 CP) or `--mod` / `--actor` when authorized by a card event, peace treaty, or edge case. Every `--override` posts a silent `[ACT] [OVERRIDE <Caller> <cmd>] <reason>` entry to VASSAL chat, records it in runtime, and is surfaced in GM's `./his log --audit` (`--- Overrides (N) ---`). Legacy `--force` stays accepted.
- **Fog-of-war & communication remain strictly enforced:** `--viewer` is enforced across all read/write endpoints including `/api/pieces/spawn` and `/api/batch` (no peeking at or spawning into rival hands or face-down decks; `move`/`command`/`delete` reject hidden pieces), and `--from` sender identity, `chat` attribution, and `diplomacyOpen` secret-chat gating remain enforced at all times.
- Playing a card `--as cp`, `--as mandatory`, or CP-granting Home Event (`#2 Holy Roman Emperor`, `#3 Six Wives --dow`) seeds the impulse CP ledger (off-turn plays like *Here I Stand* never overwrite the active power's impulse); CP-spending verbs (`march`, `transport`, `sail`, `build`, `assault`, `piracy`, `refo` bundles, `debate`, `jesuit`, `track`, `flip --unrest clear`, `flip --controller` adjacent, `new-world --launch`) automatically debit CP (skip with `--free`).
- **Auto-apply defaults:** `--roll` and `--resolve` apply their board outcome automatically on `refo`, `debate`, `chateau`, `pregnancy`, `intercept`, `avoid`, `assault` (auto-captures fallen Key; `--no-capture` opts out), and `piracy` (places Piracy marker & sinks anti-piracy corsairs). Pass `--no-apply` to roll without mutating VASSAL (`--apply` remains accepted as a no-op alias).

---

## 1. Queries (Power AIs & GM)

| Command | Purpose & Flags |
| :--- | :--- |
| `./his sitrep` | **1-call impulse startup:** status + Alerts + **Win-Clock & Strike Radar** + log delta + own hand + **Card & Deck Intel** (Rule 6.2 reshuffle + live rival-held probability) + own/rival forces & per-power screenshot (`saves/board-<power>.png`).<br>`[--power P] [--log-limit 200] [--brief-hand] [--full-hand] [--ids] [--delta] [--no-screenshot] [--compact] [--turn-start] [--no-advance]`<br>`--delta`: fast baton-arrival diff against your last saved sitrep snapshot (prints only changed VPs/Keys/Hands/Map spaces/Seas + log delta, skips redundant forces & PNG — ideal after `[ON-DECK]` pre-thinking!).<br>`--compact`: reaction-wakeup mode (brief hand, `<=12` log lines, no cursor advance, omits forces & PNG).<br>`--turn-start`: appends `vp-audit`, debaters, discards/removed cards, and New World summary. |
| `./his forces` | Compact map overview of all armies, leaders (`[B/C]`), sieges, and port/sea fleets.<br>`[--power\|--side P \| --all]` |
| `./his hand` | Formatted private hand (card `#`, CP, category, verbatim text; piece IDs & commands hidden by default for Power AIs unless `--ids`).<br>`[--side P] [--brief] [--ids]` |
| `./his status` | Turn, VPs, hand counts, Keys, Rulers, Tracks, Flags, Decks, Wars/Allies, Session state. |
| `./his log` | Tail new VASSAL log entries using the role's `.his-cursors/` cursor.<br>`[--since N \| --last N \| --all] [--limit 200] [--no-advance] [--cursor-file PATH] [--audit]`<br>**`--audit`** *(GM)*: 1-call baton-chain audit — groups entries chronologically by actor/power, highlights `[VALIDATION VIOLATION]`/anomalies and `--- Overrides (N) ---` (`--override` entries), and appends hand counts, Turn, and `vp-audit` health (`[OK]`/`[DRIFT]`). |
| `./his space` / `spaces` | Inspect 1+ named spaces/seas (accent-insensitive) or filter the entire map (omits piece IDs/markers by default for Power AIs unless `--ids`/`--verbose`).<br>`[<names...>] [--home P] [--controller P] [--religion Catholic\|Protestant\|None] [--all-protestant] [--language Z] [--units P] [--unrest] [--forts] [--keys] [--electorates] [--ports] [--ids] [--commands] [--verbose]` |
| `./his reach` | Multi-step land reachability from `<space>` with minimum CP cost.<br>`<space> [--steps 3] [--no-passes]` |
| `./his path` | Shortest land path and optional friendly/LOC trace (including sea zones).<br>`<origin> <dest> [--power P] [--no-passes]` |
| `./his spring-targets` | Rule 10 legal Spring Deployment destinations & blocked seas.<br>`[--power P]` |
| `./his interceptors` | Rule 13.2 legal interceptors, defenders, or sea-zone anti-piracy dice.<br>`<dest> [--mover P] [--origin S] [--target P]` |
| `./his vp-audit` | Exact board VP breakdown vs VASSAL `GlobalProperties` + automatic victory triggers. |
| `./his card` | Search `rules/cards.json` by 1+ card `#`, ID, or title substring.<br>`[<query...>] [--category Home\|Mandatory\|Response\|Combat\|Event] [--deck D] [--text]` |
| `./his discards` / `played` | Public Discard Pile, Removed From Game, and Played Home Cards (fog-of-war safe).<br>`[--category C] [--text]` |
| `./his table` | Print static HIS tables: `debaters`, `dow`, `chateau`, `newworld`, `pregnancy`, `protestant`, `powers`, `leaders`.<br>`[<topic>]` |
| `./his debaters` | Active debaters with values, commitment state, IDs, and bonuses.<br>`[--all]` *(include offboard debaters)* |
| `./his pool` | Force pool counters and piece IDs.<br>`[--power\|--side P] [--search S]` |
| `./his piece` | Inspect 1+ piece IDs with properties, `cardText`, and enabled commands.<br>`<id...>` |
| `./his dialogs` | List or respond to showing Swing dialogs (`dialogs respond --button OK`).<br>`[list \| respond] [--title S] [--button OK] [--select S] [--text S] [--dismiss]` |
| `./his winter-check` | Audit board for Rule 19.3 sea/unfortified/overstack violations. |
| `./his audit-cards` | Reconcile all hands, decks, played Home Cards, and loose Map cards (fog-of-war safe). |
| `./his meta` | Inspect VASSAL module catalog.<br>`[--buttons] [--slots] [--search S] [--regions]` |
| `./his screenshot` | Render a VASSAL map PNG screenshot.<br>`[--map Map] [--region R] [--zone Z] [--max-size 1600] [--save-to PATH]` |
| `./his session` | Show tmux pane map, harnesses, `activePower`, impulse ledger, diplomacy timer, and barriers. |

```bash
./his sitrep --turn-start
./his log --audit --last 30
./his space Basel Zurich "Aegean Sea" --commands
./his spaces --home Venice --keys
```

---

## 2. Board Actions (`--actor` auto-detected)

### Cards & Events

- **Play / Discard / Give a Card:**
  ```bash
  ./his play "<card>" --as <cp|event|mandatory|combat|response|discard> [--dow <Power>] [--give <Power>] [--react] [--announce "<text>"] [--to <Power>] [--label "<label>"] [--include-halleys] [--actor <Power>] [--override "<reason>"] [--force] [--dry-run]
  ```
  - `--as cp` / `--as mandatory` initializes the impulse CP ledger; `--as discard` routes Home Cards to `Power Cards/<Ruler>` (Rule 6.1, never `Discard Pile`); `--as event` automatically runs the zero-leak *Wartburg* gate *before* VASSAL execution and unlocks declarative event capabilities (`EVENT_CARD_SPECS`: multi-attempt Reformation/CR bundles, CP seeding, `--dow` war markers, free event builds, free debates, Foreign War auto-staging, and Wartburg Luther auto-commit). `--as mandatory` / `--as response` automatically fall back to `Play as Event` on cards like `#8` / `#7`; off-turn plays never clobber the active power's impulse.
  - `--give` warns if used outside an open Diplomacy Negotiation Segment or on a Home card.
- **Draw / Retrieve / Random-Transfer / Deck Ops:**
  ```bash
  ./his draw [count] [--to <Power>] [--deck Cards] [--override "<reason>"] [--force]
  ./his retrieve "<card>" [--to <Power>] [--override "<reason>"] [--force] [--dry-run]
  ./his transfer-random --from <Power> --to <Power|Discard Pile|Removed From Game> [--count 1] [--allow-home] [--exclude-mandatory]
  ./his deck shuffle <Deck> | ./his deck send "<Deck>" [--to <Deck>] [--force]
  ```
  - `draw` pulls cards from `Cards` (rival hands stay redacted); `retrieve` pulls a named card from `Discard Pile` directly into hand; `transfer-random` performs blind random steals/discards without leaking hand contents.

### Land & Naval Movement, Interception, Avoid & Retreat

- **Land March (1-step or multi-step route):**
  ```bash
  ./his march <origin> <space2> [<space3> ...] [--units 4reg,2merc,1cav] [--leaders "Suleiman,Ibrahim"] [--all] [--flip] [--react] [--announce "..."] [--power P] [--actor P] [--free] [--override "<reason>"] [--force] [--dry-run]
  ```
  - Supports multi-step routes in 1 call; opt-in `--flip` auto-takes control of unfortified enemy spaces along the route (charging exact **+1 CP/space** per Rule 12.2 with simulated LOC); `--react` runs the zero-leak AI gate inline with exact `hasLeader` detection and **executes immediately** wrt Human optional reactions (auto-assuming Rule 13.4 withdrawal for outnumbered ≤4 Human fort garrisons; GM backtracks if Human intervenes). Auto-splits `1/2/4/6` counters, checks non-at-war entry, fortified/enemy intermediate blockers, command-cap violations, solo-leader auto-capture, and pre-SL Electorates.
- **Naval Transport (Rule 16.3, port → friendly sea chain → port):**
  ```bash
  ./his transport <origin_port> <dest_port> [--units 4reg,1merc] [--leaders Name] [--all] [--flip] [--react] [--announce "..."] [--power P] [--actor P] [--free] [--override "<reason>"] [--force] [--dry-run]
  ```
  - Enforces Rule 16.3 (`<=5` land units, neither port under siege, no enemy ships in dest port, friendly-ship sea path with `cpCost = seaZones + 1`, plus optional `--flip` +1 CP per Rule 12.2).
- **Naval Move (1-step Port ↔ Sea or Sea ↔ Sea, or multi-hop Winter return):**
  ```bash
  ./his sail <origin> <dest> [--units 2sqdn,1cor] [--count N] [--type squadron|corsair] [--leaders Barbarossa] [--all] [--winter] [--react] [--announce "..."] [--power P] [--actor P] [--free] [--override "<reason>"] [--force] [--dry-run]
  ```
  - Supports `--units 2sqdn,1cor` mixed selection and inline `--react`; enforces Rule 11.1/16.1 (no Protestant sailing, no Genoa/Venice/Doria in Atlantic, allows sailing into enemy ports containing enemy naval units), supports multi-hop Rule 19.3 Winter naval return to nearest friendly port (`--winter` or auto-detected in `winter` phase), tracks Rule 16.1 1-CP Naval Move sets, and places fleets at open-water sea coordinates.
- **Spring Deployment & Winter Returns (multi-hop friendly path):**
  ```bash
  ./his deploy <origin> <dest> [--units 2reg,3cav] [--leaders Name] [--all] [--winter] [--spring-prep] [--power P] [--actor P] [--override "<reason>"] [--force] [--dry-run]
  ```
  - Enforces `spring` vs `winter` phase and checks legal paths/caps (`--spring-prep` checks *Spring Preparations* unless `--override` / `--force`).
- **Interception (Land Rule 13.2 & Naval Rule 16.2):**
  ```bash
  ./his intercept <origin> <dest> [--units ...] [--leaders ...] [--all] [--power P] [--mod N] [--override "<reason>"] [--force] [--roll] [--no-apply]
  ```
  - Auto-computes leader battle rating AND Rule 13.2/13.3 Ottoman cavalry `±1` modifier, `9+` roll, *Professional Rowers* hints; `--roll` auto-moves on 9+ by default (`--no-apply` opts out).
- **Avoid Battle (Land Rule 13.3 & Naval Rule 16.2):**
  ```bash
  ./his avoid <origin> <dest> [--units ...] [--leaders ...] [--all] [--attacker-origin <space_or_sea>] [--power P] [--mod N] [--override "<reason>"] [--force] [--roll] [--no-apply]
  ```
  - Enforces Rule 13.3 (no Unrest destination, no solo leader without land units, allows exceeding command cap per Rule 13.3 Step 3) and automatic Ottoman cavalry `±1`; `--roll` auto-moves on 9+ by default (`--no-apply` opts out).
- **Post-Battle Retreat (Land Rule 14.1 & Naval Rule 16.2):**
  ```bash
  ./his retreat <origin> <dest> [--units ...] [--leaders ...] [--all] [--attacker-origin <space_or_sea>] [--power P] [--override "<reason>"] [--force] [--dry-run]
  ```
  - Enforces full-force retreat (allowing `<=4` left behind only in a friendly-controlled fortified space per Rule 14.1; all surviving ships must retreat together per Rule 16.2), legal destinations, and auto-splits counters.

### Combat, Assault & Piracy

- **Land Field Battle (Rule 14) & Naval Combat (Rule 16.2):**
  ```bash
  ./his battle <space_or_sea_zone> [--naval] [--attacker P] [--defender P] [--origin <space_or_sea>] [--att-mod N] [--def-mod N] [--override "<reason>"] [--force] [--roll]
  ```
  - Auto-detects sea zones (or pass `--naval`). `--roll` runs the zero-leak post-roll Response gate (`field_battle_post` / `naval_combat_post`) inline in 0ms when no rival holds an eligible Response card.
  - **Naval Combat:** squadrons roll `2d6`, corsairs roll `1d6`, adds naval leader battle rating, defender `+1d6`, reports hits (`1 hit = 1 squadron or 2 corsairs`), legal retreats, and *Professional Rowers*/*Janissaries* hints.
- **Siege Assault (Rule 15.1):**
  ```bash
  ./his assault <space> [--attacker P] [--att-mod N] [--def-mod N] [--react] [--announce "..."] [--roll] [--no-capture] [--free] [--override "<reason>"] [--force]
  ```
  - Checks 2-impulse siege rule, LOC, port blockade, cavalry=0d, and 1 CP budget (`--override` for *Roxelana* / *Scots Raid*). `--roll` runs the inline `assault_post` (*Siege Artillery*) gate and auto-captures a fallen Key/fort when `[ALL CLEAR]` (`--no-capture` opts out).
- **Ottoman Piracy (Rule 16.4):**
  ```bash
  ./his piracy <sea_zone> --target <Power> [--react] [--announce "..."] [--free] [--override "<reason>"] [--force] [--roll] [--no-apply]
  ```
  - Checks `BarbaryPirates`, 4-marker cap, same-zone duplicate, corsair presence, and 2 CP budget before rolling. `--roll` places an offboard `Piracy` marker into `<sea_zone>` and sends sunk corsairs (`min(antiHits, corsairs)`) to the Turn Track automatically (`--no-apply` opts out).
- **Foreign War Cards (`#92 Egypt`, `#93 Ireland`, `#110 Persia` — Rule 21.7):**
  ```bash
  ./his foreign-war [status|start|divert|build|fight|losses|resolve] [persia|egypt|ireland] [--from Space:units ...] [--leader Name] [--units spec] [--roll] [--return-to Space] [--boost-from Space] [--boost-power France|Hapsburgs] [--from-pool units] [--free] [--override "<reason>"] [--force] [--dry-run]
  ```
  *(Alias: `./his fw`)*
  - Playing `#92`/`#93`/`#110` `--as event` auto-stages the Foreign War card on `Map` with starting Independent enemy units, `-1 Card` on Power Cards, and a `War Winner 1VP` reminder on `Map`.
  - `divert` physically moves land units (blocking besieged spaces) + optional army leader onto the card; `build` (or `./his build persia --units ...`) recruits onto the card (while `build <map-space>` enforces Rule 21.7 mandatory rebuilds when below strength); `fight --roll` spends 1 CP, rolls native VASSAL dice (no formation cap, no +1 defender die, no retreat), auto-applies unambiguous losses, and runs victory cleanup (`resolve`) automatically when all enemy units fall.

### Recruitment & Unit Adjustments

- **CP-Aware Recruitment:**
  ```bash
  ./his build <space> --units <2reg,1merc|2cav|1sqdn|2cor> [--power P] [--free] [--override "<reason>"] [--force] [--dry-run]
  ```
  - Enforces Rule 11.1/12 (no Protestant ships, Ottoman corsairs require `BarbaryPirates`, home/friendly spaces, CP budget).
- **Casualty Removal (`-N`) & Event Unit Placement (`+N`):**
  ```bash
  ./his adjust <space_or_sea> --units <-1merc,-3reg|+2merc|-2sqdn,-1cor> [--to-pool] [--power P] [--actor P] [--override "<reason>"] [--force] [--dry-run]
  ./his adjust <space_or_sea> --type <regular|merc|cavalry|squadron|corsair> --delta <-N|+N> [--count N] [--to-pool] [--eliminated] ...
  ```
  - Multi-type signed `--units` (explicit `+`/`-` required) applies mixed casualties/reinforcements in a single atomic batch; negative naval adjustments default to the Turn Track (`Eliminated`; pass `--to-pool` for non-combat returns).

### Reformation, Theological Debates, Jesuits & Power Actions

- **Reformation / Counter-Reformation Attempts (Rules 18.3–18.4):**
  ```bash
  ./his refo [<space>] [--zone German|French|English|All] [--counter] [--side Protestant|England] [--target-zone Z] [--limit 20] [--roll] [--no-apply] [--debater-bonus Name] [--extra-dice N] [--cp N] [--free] [--override "<reason>"] [--force]
  ```
  - `--roll` auto-applies conversions by default (`--no-apply` opts out), auto-places Carlstadt Unrest on failed attempts, auto-advances Tetzel `+1 StPetersCP` (with `5 -> +1 StPetersVP` rollover), and prints `Next eligible (<zone>): ...` when bundle attempts remain.
  - Auto-charges Publish Treatise (`2 CP` Protestant / `3 CP` England) or Burn Books (`2 CP` Papacy) per bundle, consumes free Event/Scripture attempts, validates `--debater-bonus`, and auto-deploys waiting `Electorate Display` regulars.
- **Theological Debates (Rule 18.5):**
  ```bash
  ./his debate --zone <German|French|English> [--target uncommitted|committed] [--draw | --resolve] [--no-apply] [--round2] [--side P] [--attacker Name] [--defender Name] [--exclude Name] [--papal-mod N] [--prot-mod N] [--free] [--override "<reason>"] [--force] [--dry-run]
  ```
  - Stateful random draw: `--draw` persists `pendingDebate` in runtime and `--resolve` consumes and auto-applies it (`--no-apply` opts out). Auto-applies *Augsburg Confession*, *Mary I*, and Campeggio's escape die, records `debateFlipsRemaining`, and pauses if Human is Papacy/Protestant.
- **Found Jesuit University (Rule 18.7):**
  ```bash
  ./his jesuit <space> [--debater-bonus Loyola] [--free] [--override "<reason>"] [--force] [--dry-run]
  ```
  - Spawns `Jesuit University` in a Catholic Christian space without one (`3 CP`, `2 CP` committing uncommitted Loyola, or `0 CP` with `--free` e.g. *Society of Jesus*).
- **Debater Management:**
  ```bash
  ./his debater [<name>] (--commit | --uncommit | --burn | --disgrace | --return-pool) [--actor P] [--override "<reason>"] [--force] [--dry-run]   # [GM]: --turn-setup N
  ```
- **France Patron of the Arts & England Pregnancy Chart:**
  ```bash
  ./his chateau [--roll] [--no-apply] [--tournament] [--mod N] [--override "<reason>"] [--force]
  ./his pregnancy [--roll] [--no-apply] [--wife Name] [--mod N] [--override "<reason>"] [--force]
  ```
  - `--roll` auto-applies track updates (`--no-apply` opts out); `chateau --roll` also auto-draws the earned card(s) and prints the discard reminder.
- **The New World (Rule 20):**
  ```bash
  ./his new-world [--launch explore|colonize|conquer] [--power P] [--cabot] [--smallpox] [--mercator] [--charted] [--uncharted] [--free] [--override "<reason>"] [--force] [--dry-run]
  ./his new-world [--marker galleons|plantations|potosi|governor|uprising|raider] [--power P] [--remove] [--dry-run]
  ./his new-world [--settle] [--draw] [--roll] [--riches --apply] [--circumnavigate Power=Name] [--explorer P=Name] [--conquistador P=Name] [--mercator] [--mod N] [--dry-run]
  ```

### Political Control, Leaders, Diplomacy & Tracks

- **Flip Religion, Control (including Key spaces!), Unrest, or Space Markers:**
  ```bash
  ./his flip <space> [--religion Catholic|Protestant] [--controller P] [--unrest clear|on] [--marker <Slot>] [--remove-marker <Slot>] [--free] [--override "<reason>"] [--force] [--actor P] [--dry-run]
  ```
  - Automatically delegates Key-space `--controller` changes to atomic Map ↔ Power Cards Key swaps (preserving religion/unrest), auto-deploys Electorate regulars on Protestant conversion, and spawns/removes palette space markers (`Fortress`, `Pirate Haven`, etc.) validated against `/api/meta`. *(Standalone `capture-key <space> --by <Power>` remains available via `--all-commands`.)*
- **Leader & Reformer Relocation, Capture, Ransom, Elimination & Excommunication:**
  ```bash
  ./his leader <name> (--to <space> [--with <leader2,...>] | --capture <Power> | --ransom <space> | --eliminate | --excommunicate) [--actor P] [--override "<reason>"] [--force] [--dry-run]
  ```
  - Piece-ID-free leader and reformer handling for events (*Charles V*, *Roxelana*, *Henry II*, *Andrea Doria*, *Luther*/*Zwingli*/*Calvin*/*Cranmer* `--excommunicate`, etc.).
- **Diplomacy Grid Markers:**
  ```bash
  ./his diplo-mark <power_a> <power_b> (--war | --ally | --clear) [--actor P] [--override "<reason>"] [--force] [--dry-run]
  ```
- **Activate / Switch / Deactivate Minor Power:**
  ```bash
  ./his activate-minor <Venice|Scotland|Hungary|Genoa> --by <Power> [--from <PrevPower>] [--deactivate] [--actor P] [--override "<reason>"] [--force] [--quiet] [--dry-run]
  ```
- **Power Card Tracks:**
  ```bash
  ./his track <name> <+N|-N|=N> [--debater-bonus Name] [--free] [--override "<reason>"] [--force] [--actor P] [--dry-run]
  ```
  - Supports CP tracks (`stpeters-cp` w/ `5 CP -> +1 StPetersVP` rollover; `*-nt` / `*-bible` w/ `--debater-bonus` & 6-attempt completion) and VP tracks (`chateaux`, `piracy`, `stpeters-vp`).

### Public Table Talk, Stack Tidying, Undo & Raw VASSAL Primitives

| Command | Usage |
| :--- | :--- |
| `./his chat` | `./his chat "<Public table talk>"` *(sender locked to own power)* |
| `./his sort-stacks` | `./his sort-stacks [spaces...] [--map Map] [--no-snap] [--no-consolidate] [--dry-run]` *(aliases: `tidy`, `sort`)* |
| `./his undo` | `./his undo [1..20]` *(rollback recent VASSAL mistakes)* |
| `./his move` | `./his move <piece_ids...> --to <space\|sea\|pool\|discard\|deck> [--map Map] [--zone] [--deck] [--actor P]` *(fog-of-war enforced)* |
| `./his command` | `./his command <piece_ids...> "<Command>"` (or `--cmd "<Command>"`) `[--actor P]` *(fog-of-war enforced)* |
| `./his spawn` | `./his spawn "<slot>" --to <dest> [--map Map] [--zone] [--actor P]` |
| `./his delete` | `./his delete <piece_ids...> [--actor P]` *(fog-of-war enforced)* |
| `./his prop` | `./his prop <name> <value> [--actor P]` |
| `./his roll` | `./his roll <Actor:Count...> [--actor P] [--label "..."] [--siege-artillery]` |
| `./his button` | `./his button "<Button Name>" [--map M] [--actor P]` |

---

## 3. Multi-Agent Coordination (`--from` auto-detected)

### Peer-to-Peer Reaction Gates (`./his react`)

```bash
./his react --trigger <trigger> [--origin S] [--dest S] [--route S1,S2,...] [--to P] [--combat-sides P] [--leader] [--mandatory] [--non-papal-home] [--include-attacker] [--include-halleys] [--include-human] [--no-auto-targets] [--board-only] [--label "..."] [--announce "..."] [--interrupt-on-action] [--wait | --no-wait] [--wait-timeout 90] [--timeout 600] [--enter-delay S] [--dry-run] [note | status | cancel | flush]
```
- **Triggers:** `move`, `charles_transfer`, `piracy`, `naval_move`, `naval_transport`, `naval_intercept`, `naval_avoid`, `naval_combat`, `naval_combat_post`, `assault`, `assault_post`, `field_battle_step1`, `field_battle_combat`, `field_battle_post`, `event`, `papal_bull_cranmer`, `debate_german`, `halleys_comet`.
- **Best-effort moves vs Human (`move`, `charles_transfer`, `naval_move`, `naval_transport`, `assault`, `piracy`):** Never blocks/escalates to GM for Human optional reactions (optional interceptions, Response/Combat cards, empty forts, or outnumbered ≤4 Human fort withdrawals). Still runs the full peer-to-peer AI gate (`owner=<ActiveAI>`) normally, logs a `[ACT]` best-effort note with `/pause` hint, and executes immediately — GM backtracks via `./his undo` / checkpoint if Human intervenes. Combat triggers (`field_battle_step1`, `field_battle_combat`, `naval_combat`), explicit `--to <Human>` on non-move triggers, and `--include-human` still escalate to GM.
- **Synchronous blocking mode (`--wait`):** Blocks in-turn until rival AIs respond via `./his respond` (also available on inline `--react` verbs `march`/`transport`/`sail`/`assault`/`piracy`/`play`, or enabled session-wide via `./his on-deck sync-react on`). Auto-executes inline verbs on `[ALL CLEAR]`, returns `[INTERRUPTED]` in the same chain of thought on rival action, and falls back cleanly to async tmux wakeup after `--wait-timeout` (default `90s`) or on explicit GM escalation.
- **Auto-leader detection:** On `move` and `assault`, automatically sets `hasLeader=true` for *Gout* if the moving/assaulting power has an army leader in the origin/assault space.
- **Impulse opt-out:** For routine non-combat triggers (`move`, `charles_transfer`, `piracy`, `naval_move`, `naval_transport`), an AI passing for the rest of the active power's impulse may reply `./his send --to <ActivePower> "[PASS IMPULSE]"`.
- **`--announce "..."`:** Posts silent `[ACT]` narration to VASSAL chat for the Human without waking idle AIs.

### Unified 1-Call Barrier Reply (`./his respond`)

```bash
./his respond pass [note]
./his respond pass-impulse [note]
./his respond religious [note]        # or --religious (post-France parallel religious check)
./his respond sequential [note]       # or --sequential (decline parallelization)
./his respond --card "<card>" [--as response|combat] [note]
./his respond --intercept <origin> <dest> [--units ... --leaders ... --all --mod N]
./his respond --avoid <origin> <dest> [--units ... --leaders ... --all --attacker-origin S --mod N]
./his respond --withdraw <space> [note]
./his respond "<free text>" [--to <Owner>]
```
- Auto-targets the owner of the pending `./his react`, `parallel_check`, or `./his poll` barrier waiting on your power (`--to` overrides). Plays cards or executes intercept/avoid rolls + replies in a single call. `religious` / `sequential` answer the post-France religious-only parallel check so Ottoman can launch concurrently.

### Standing Private Response Filter (`./his watch`)

```bash
./his watch --card "Foul Weather" --actors France,Ottoman
./his watch --card "Gout" --off
./his watch --off-all
./his watch --clear [--card "Foul Weather"]
```

### Baton Passing, Off-Turn Prep, Verified Card Reveals & Direct Messaging

```bash
./his next [--phase action|spring|dow] [--passed] [--override "<reason>"] [--force] [--enter-delay S] [--dry-run] "<1-line summary>"
./his reveal "<card>" --to <Power[,Power]> [optional private note]
./his send --to <Role[,Role]|all> [--stdin] [--enter-delay S] [--dry-run] "<message>"
./his diplomacy done
```
- **`./his reveal`:** Rule 9.1 bridge-verified private card reveal — confirms you hold `<card>` in VASSAL and sends `[VERIFIED CARD REVEAL]` to `--to <Power>` (also auto-reopens recipient's `diplomacyDone` during Diplomacy, just like incoming `[SECRET DIPLO]` counter-offers).
- **Pipelined off-turn `[ON-DECK]` reasoning (default ON, `depth=2`):** `./his next`, GM phase cues, Human `/done`, and parallel-religion launches wake the next 1–2 upcoming AI powers read-only (`onDeckPrepped` prevents duplicate pings!) so they run `./his sitrep`, inspect `saves/board-<power>.png`, and prepare Plan A + Contingency B while waiting. When their baton arrives, they run `./his sitrep --delta` and commit immediately.
- **Persistent Chronicle (`<memoryDir>/chronicle.jsonl`):** Automatically logs secret diplomacy, card reveals, baton handoffs, on-deck dispatches, reaction outcomes, and `--override` audits for GM/Observer analysis (strictly off-limits to Power AIs).
- `./his next` defaults `--phase` to the active runtime phase, enforces Rule 11 illegal-pass & card-play rules (`--override` / `--force`), clears the impulse ledger and `[PASS IMPULSE]` opt-outs, auto-skips 0-card AI powers, detects 6 consecutive passes, updates `activePower`, and passes `@<NextPower>` (and sends a read-only `[ON-DECK]` prep ping to the following AI if session `--on-deck` is enabled).
- **Post-France parallel religious track (`Papacy` → `Protestant` || `Ottoman`):** Enabled by default (`--no-parallel-religion` on `init`/`bootstrap` opts out). In Action Phase, once France finishes (and `Ottoman` has cards with `consecutivePasses <= 3`, with AI Papacy/Protestant), `./his next` (and Human-France `/done`) simultaneously cues Papacy (`[PARALLEL CHECK + YOUR IMPULSE]`, executing right away) and pings Protestant (`[PARALLEL CHECK]`). Once active religious power(s) confirm `./his respond religious` (strictly religious actions or Pass, no military/naval moves or events affecting Ottoman), **Ottoman** wakes immediately via `[PARALLEL IMPULSE]` with its own isolated impulse ledger, `impulsePassers`, and watchdog lane. Whichever lane finishes first waits cleanly at the join barrier until both complete, then `batonHistory` and `consecutivePasses` reconcile in exact canonical Impulse Order (`Papacy` → `Protestant` → `Ottoman`) before advancing to the next power. If either replies `./his respond sequential` (or Papacy finishes without confirming), the check fails closed to normal sequential play.
- **Rolling 5-impulse baton recap:** Every `./his next`, Human `/done` / `/pass` (auto-summarizing VASSAL log lines when bare `/done` is used), and GM turn-cue handoff appends to `runtime["batonHistory"]` (kept across `dow` → `spring` → `action` within a turn, cleared at turn boundaries / Diplomacy / Winter / checkpoint `load`). Each waking power automatically receives the chronological summary of up to the **5 preceding impulses** since its last awake turn (delivered cleanly via `chat_watcher.py`, GM handoffs, and `./his sitrep` / `./his session`, without duplicating summaries in VASSAL Chatter).

---

## 4. GM Session & Turn Lifecycle (`[GM]` only)

| Command | Usage & Behavior |
| :--- | :--- |
| `./his bootstrap` | `./his bootstrap --window <win> --harness <claude\|codex\|agy\|Power=harness,...> [--gm-pane P] [--human P] [--human-name N] [--saves-dir saves] [--memory-dir .his-memories] [--agy-cmd ...] [--codex-cmd ...] [--claude-cmd ...] [--boot-wait 25] [--no-on-deck] [--on-deck-depth 2] [--sync-react] [--no-parallel-religion] [--with-strategy] [--poll-ready] [--no-brief] [--note "..."] [--enter-delay S] [--dry-run]` |
| `./his init` | `./his init --pane ROLE=TARGET ... [--human P] [--human-name N] [--saves-dir saves] [--memory-dir ...] [--no-on-deck] [--on-deck-depth 2] [--sync-react] [--no-parallel-religion] [--no-verify] [--no-tag]` |
| `./his on-deck` | `./his on-deck [status\|on\|off\|depth <1..3>\|sync-react on\|off\|clear]` *(live session toggle for pipelined off-turn pre-thinking & sync reactions)* |
| `./his tag` | Re-apply color-coded tmux pane badges and refresh `paneIds`/harnesses. |
| `./his diplomacy` | `./his diplomacy open [--minutes 10 \| --seconds N]` / `./his diplomacy close [--no-checkpoint]` |
| `./his poll` | `./his poll --to <Powers\|all> [--label "..."] [--interrupt-on-action] [--timeout 600] [--stdin] [--enter-delay S] [--dry-run] ("..." \| status \| cancel \| flush)` |
| `./his parallel` | `./his parallel [status\|cancel] [--dry-run]` *(inspect or abort an active religious-only parallel check / dual-lane window)* |
| `./his flush-gm` | Deliver deferred GM or Diplomacy AI messages queued while typing (alias: `flush-queues`). `[--enter-delay S] [--dry-run]` |
| `./his turn-advance` | `./his turn-advance --to <N> [--execute] [--no-debaters] [--no-reset] [--no-checkpoint] [--summary "..."]`<br>Guided Turn `N -> N+1`: checkpoint, `turn next`, debaters, turn deck, purge `(D)`, `deal-turn`, `reset --with-strategy`. |
| `./his deal-turn` | `./his deal-turn [--deck Cards] [--override Power:Count] [--force] [--no-checkpoint] [--dry-run]` *(auto-checkpoints)* |
| `./his deal` | `./his deal <Power:Count...> [--deck Cards]` |
| `./his purge-diplomacy` | `./his purge-diplomacy [--deck Cards]` |
| `./his winter-cleanup` | `./his winter-cleanup [--no-checkpoint] [--dry-run]` *(removes Loaned markers, clears major alliances, returns Piracy markers to `Power Cards`, +1 capital regulars, auto-checkpoints)* |
| `./his turn` | `./his turn <next\|prev\|set> [--value N] [--no-checkpoint]` *(`next` auto-checkpoints & fires End Turn)* |
| `./his memory` | `./his memory --turn <N> [--memory-dir D] [--summary "..."] [--powers P] [--timeout 600] [--dry-run]` |
| `./his strategy` | `./his strategy --turn <N> [--memory-dir D] [--summary "..."] [--powers P] [--timeout 600] [--dry-run]` |
| `./his reset` | `./his reset [--turn N] [--memory-dir D] [--powers P] [--harness H] [--wait 5] [--boot-wait 25] [--note "..."] [--no-brief] [--with-strategy] [--poll-ready] [--dry-run]` |
| `./his save` / `load` | `./his save <name>` / `./his load <name> [--side P] [--phase P]` *(under `savesDir`, resets runtime impulse/barriers/history)* |
