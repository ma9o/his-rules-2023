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

### Pre-Execution Guardrails, Self-Service Overrides & Impulse CP Tracking

All mutating board verbs (`march`, `sail`, `deploy`, `build`, `adjust`, `battle`, `assault`, `piracy`, `intercept`, `avoid`, `retreat`, `refo`, `debate`, `jesuit`, `debater`, `play`, `flip`, `capture-key`, `diplo-mark`, `activate-minor`, `track`, `draw`, `chateau`, `pregnancy`, `new-world --launch`) check rules, ownership (own power + allied minors), phase, `activePower` turn order, and CP budgets **before mutating VASSAL** to catch accidental mistakes (exit code `2` on rules/state block, `3` on ownership/fog-of-war block; `--dry-run` previews).
- **Self-service overrides for Player AIs & GM:** Player AIs can pass `--force`, `--free`, `--mod` (`--att-mod`/`--def-mod`/`--papal-mod`/`--prot-mod`/`--extra-dice`/`--cp`), and `--actor` directly when authorized by a card event, peace treaty, or edge case, and can use `transfer-random`, `draw`, `deck`, `new-world`, `dialogs respond`, `undo`, and raw VASSAL primitives (`move`, `command`, `spawn`, `delete`, `prop`, `roll`, `button`) without waiting on the GM.
- **Fog-of-war & communication remain strictly enforced:** `--viewer` (no peeking at rival hands or face-down decks; `move`/`command`/`delete` reject hidden pieces), `--from` sender identity, `chat` attribution, and `diplomacyOpen` secret-chat gating remain enforced at all times.
- Playing a card `--as cp` or `--as mandatory` seeds the impulse CP ledger and scoped event state; CP-spending verbs (`march`, `sail`, `build`, `assault`, `piracy`, `refo` bundles, `debate`, `jesuit`, `track`, `flip --unrest clear`, `flip --controller` adjacent, `new-world --launch`) automatically debit CP (skip with `--free`).

---

## 1. Queries (Power AIs & GM)

| Command | Purpose & Flags |
| :--- | :--- |
| `./his sitrep` | **1-call impulse startup:** status + Alerts + log delta + own hand + own/rival forces & pool.<br>`[--power P] [--log-limit 200] [--brief-hand] [--compact] [--turn-start] [--no-advance]`<br>`--compact`: reaction-wakeup mode (brief hand, `<=12` log lines, no cursor advance, omits forces).<br>`--turn-start`: appends `vp-audit`, debaters, discards/removed cards, and New World summary. |
| `./his forces` | Compact map overview of all armies, leaders (`[B/C]`), sieges, and port/sea fleets.<br>`[--power P \| --all]` |
| `./his hand` | Formatted private hand (card `#`, CP, category, piece ID, enabled commands, verbatim text).<br>`[--side P] [--brief]` |
| `./his status` | Turn, VPs, hand counts, Keys, Rulers, Tracks, Flags, Decks, Wars/Allies, Session state. |
| `./his log` | Tail new VASSAL log entries using the role's `.his-cursors/` cursor.<br>`[--since N \| --last N \| --all] [--limit 200] [--no-advance] [--cursor-file PATH] [--audit]`<br>**`--audit`** *(GM)*: 1-call baton-chain audit — groups entries chronologically by actor/power, highlights `[VALIDATION VIOLATION]`/anomalies, and appends hand counts, Turn, and `vp-audit` health (`[OK]`/`[DRIFT]`). |
| `./his space` / `spaces` | Inspect 1+ named spaces/seas (accent-insensitive) or filter the entire map.<br>`[<names...>] [--home P] [--controller P] [--religion Catholic\|Protestant\|None] [--all-protestant] [--language Z] [--units P] [--unrest] [--forts] [--keys] [--electorates] [--ports] [--commands] [--verbose]` |
| `./his reach` | Multi-step land reachability from `<space>` with minimum CP cost.<br>`<space> [--steps 3] [--no-passes]` |
| `./his path` | Shortest land path and optional friendly/LOC trace (including sea zones).<br>`<origin> <dest> [--power P] [--no-passes]` |
| `./his spring-targets` | Rule 10 legal Spring Deployment destinations & blocked seas.<br>`[--power P]` |
| `./his interceptors` | Rule 13.2 legal interceptors, defenders, or sea-zone anti-piracy dice.<br>`<dest> [--mover P] [--origin S] [--target P]` |
| `./his vp-audit` | Exact board VP breakdown vs VASSAL `GlobalProperties` + automatic victory triggers. |
| `./his card` | Search `rules/cards.json` by 1+ card `#`, ID, or title substring.<br>`[<query...>] [--category Home\|Mandatory\|Response\|Combat\|Event] [--deck D] [--text]` |
| `./his discards` / `played` | Public Discard Pile, Removed From Game, and Played Home Cards (fog-of-war safe).<br>`[--category C] [--text]` |
| `./his table` | Print static HIS tables: `debaters`, `dow`, `chateau`, `newworld`, `pregnancy`, `protestant`, `powers`, `leaders`.<br>`[<topic>]` |
| `./his debaters` | Active debaters with values, commitment state, IDs, and bonuses.<br>`[--all]` *(include offboard debaters)* |
| `./his pool` | Force pool counters and piece IDs.<br>`[--power P] [--search S]` |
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
  ./his play "<card>" --as <cp|event|mandatory|combat|response|discard> [--give <Power>] [--react] [--announce "<text>"] [--to <Power>] [--label "<label>"] [--include-halleys] [--actor <Power>] [--force] [--dry-run]
  ```
  - `--as cp` / `--as mandatory` initializes the impulse CP ledger (max 1 impulse card/impulse); `--as event` automatically runs the zero-leak *Wartburg* gate *before* VASSAL execution (unless already cleared), and records scoped event unlocks (*Patron of the Arts*, *Leipzig Debate*, *Here I Stand*, *Spring Preparations*, *Augsburg Confession*, Reformation/CR attempts, deck draws).
  - `--give` defaults to `diplomacyOpen=true` and non-Home cards (pass `--force` for event-authorized card transfers).
- **Draw / Random-Transfer / Deck Ops:**
  ```bash
  ./his draw [count] [--to <Power>] [--deck Cards] [--force]
  ./his transfer-random --from <Power> --to <Power|Discard Pile|Removed From Game> [--count 1] [--allow-home] [--exclude-mandatory]
  ./his deck shuffle <Deck> | ./his deck send "<Deck>" [--to <Deck>] [--force]
  ```
  - `draw` defaults to 1–2 self-drawn cards from `Cards` during an active draw effect (pass `--force` for larger or cross-power event draws; rival hands stay redacted). `transfer-random` performs blind random steals/discards without leaking hand contents.

### Land & Naval Movement, Interception, Avoid & Retreat

- **Land March (1-step):**
  ```bash
  ./his march <origin> <dest> [--units 4reg,2merc,1cav] [--leaders "Suleiman,Ibrahim"] [--all] [--power P] [--actor P] [--free] [--force] [--dry-run]
  ```
  - Auto-splits `1/2/4/6` counters, checks non-at-war entry, command-cap violations, solo-leader auto-capture, and pre-SL Electorates, and tracks CP & siege starts (allied minors bill their controlling Major Power).
- **Naval Move (1-step Port ↔ Sea or Sea ↔ Sea):**
  ```bash
  ./his sail <origin> <dest> [--count N] [--type squadron|corsair] [--leaders Barbarossa] [--all] [--power P] [--actor P] [--free] [--force] [--dry-run]
  ```
  - Enforces Rule 11.1/16.1 (no Protestant sailing, no Genoa/Venice/Doria in Atlantic, friendly ports only), tracks Rule 16.1 1-CP Naval Move sets (`navalMovedIds`), and places fleets at open-water sea coordinates.
- **Spring Deployment & Winter Returns (multi-hop friendly path):**
  ```bash
  ./his deploy <origin> <dest> [--units 2reg,3cav] [--leaders Name] [--all] [--winter] [--spring-prep] [--power P] [--actor P] [--force] [--dry-run]
  ```
  - Enforces `spring` vs `winter` phase and checks legal paths/caps (`--spring-prep` checks *Spring Preparations* unless `--force`).
- **Interception (Land Rule 13.2 & Naval Rule 16.2):**
  ```bash
  ./his intercept <origin> <dest> [--units ...] [--leaders ...] [--all] [--power P] [--mod N] [--force] [--roll] [--apply]
  ```
  - Auto-computes leader battle rating AND Rule 13.2/13.3 Ottoman cavalry `±1` modifier, `9+` roll, *Professional Rowers* hints, and `--apply` auto-move.
- **Avoid Battle (Land Rule 13.3 & Naval Rule 16.2):**
  ```bash
  ./his avoid <origin> <dest> [--units ...] [--leaders ...] [--all] [--attacker-origin <space_or_sea>] [--power P] [--mod N] [--force] [--roll] [--apply]
  ```
  - Enforces Rule 13.3 (no Unrest destination, no solo leader without land units, allows exceeding command cap per Rule 13.3 Step 3) and automatic Ottoman cavalry `±1`.
- **Post-Battle Retreat (Land Rule 14.1 & Naval Rule 16.2):**
  ```bash
  ./his retreat <origin> <dest> [--units ...] [--leaders ...] [--all] [--attacker-origin <space_or_sea>] [--power P] [--force] [--dry-run]
  ```
  - Enforces full-force retreat (allowing `<=4` left behind only in a friendly-controlled fortified space per Rule 14.1; all surviving ships must retreat together per Rule 16.2), legal destinations, and auto-splits counters.

### Combat, Assault & Piracy

- **Land Field Battle (Rule 14) & Naval Combat (Rule 16.2):**
  ```bash
  ./his battle <space_or_sea_zone> [--naval] [--attacker P] [--defender P] [--origin <space_or_sea>] [--att-mod N] [--def-mod N] [--force] [--roll]
  ```
  - Auto-detects sea zones (or pass `--naval`). Supports `--att-mod`/`--def-mod` directly for Combat/Response/Event bonuses.
  - **Naval Combat:** squadrons roll `2d6`, corsairs roll `1d6`, adds naval leader battle rating, defender `+1d6`, reports hits (`1 hit = 1 squadron or 2 corsairs`), legal retreats, and *Professional Rowers*/*Janissaries* hints.
- **Siege Assault (Rule 15.1):**
  ```bash
  ./his assault <space> [--attacker P] [--att-mod N] [--def-mod N] [--roll] [--capture] [--free] [--force]
  ```
  - Checks 2-impulse siege rule, LOC, port blockade, cavalry=0d, and 1 CP budget (`--force` overrides for *Roxelana* / *Scots Raid*).
- **Ottoman Piracy (Rule 16.4):**
  ```bash
  ./his piracy <sea_zone> --target <Power> [--free] [--force] [--roll]
  ```
  - Checks `BarbaryPirates`, 4-marker cap, same-zone duplicate, corsair presence, and 2 CP budget before rolling.

### Recruitment & Unit Adjustments

- **CP-Aware Recruitment:**
  ```bash
  ./his build <space> --units <2reg,1merc|2cav|1sqdn|2cor> [--power P] [--free] [--force] [--dry-run]
  ```
  - Enforces Rule 11.1/12 (no Protestant ships, Ottoman corsairs require `BarbaryPirates`, home/friendly spaces, CP budget).
- **Casualty Removal (`-N`) & Event Unit Placement (`+N`):**
  ```bash
  ./his adjust <space_or_sea> --type <regular|merc|cavalry|squadron|corsair> --delta <-N|+N> [--count N] [--power P] [--actor P] [--force] [--eliminated] [--dry-run]
  ```
  *(Alias: `recruit`; use `./his build` for standard CP recruitment, and `./his adjust` for casualties or event unit placement.)*

### Reformation, Theological Debates, Jesuits & Power Actions

- **Reformation / Counter-Reformation Attempts (Rules 18.3–18.4):**
  ```bash
  ./his refo [<space>] [--zone German|French|English|All] [--counter] [--side Protestant|England] [--target-zone Z] [--limit 20] [--roll] [--apply] [--debater-bonus Name] [--extra-dice N] [--cp N] [--free] [--force]
  ```
  - Auto-charges Publish Treatise (`2 CP` Protestant / `3 CP` England) or Burn Books (`2 CP` Papacy) per bundle and consumes free attempts from Events or Scripture completions.
  - Validates `--debater-bonus` camp, active/uncommitted status, spatial range/zone/home/Electorate rules (`Faber` `+2d6`, `Carlstadt`/`Calvin`/`Cajetan`/`Caraffa` `+1` extra attempt), and auto-deploys waiting `Electorate Display` regulars.
- **Theological Debates (Rule 18.5):**
  ```bash
  ./his debate --zone <German|French|English> [--target uncommitted|committed] [--draw | --resolve] [--apply] [--round2] [--side P] [--attacker Name] [--defender Name] [--exclude Name] [--papal-mod N] [--prot-mod N] [--free] [--force] [--dry-run]
  ```
  - Stateful random draw: `--draw` persists `pendingDebate` in runtime and `--resolve` consumes it automatically. Explicit `--attacker`/`--defender`/`--exclude` default to *Leipzig Debate*, *Here I Stand* (German Luther), Round 2 *Bullinger*, or `--force`.
  - Auto-applies *Augsburg Confession* (`-1d6` Papal attack) and *Mary I* (doubles Papal value in English zone), auto-rolls Campeggio (`1d6`, `5-6` ignores loss before applying `Disgraced!`), records `debateFlipsRemaining`, and pauses if Human is Papacy/Protestant (unless `--force`).
- **Found Jesuit University (Rule 18.7):**
  ```bash
  ./his jesuit <space> [--debater-bonus Loyola] [--free] [--force] [--dry-run]
  ```
  - Spawns `Jesuit University` in a Catholic Christian space without one (`3 CP`, `2 CP` committing uncommitted Loyola, or `0 CP` with `--free` e.g. *Society of Jesus*).
- **Debater Management:**
  ```bash
  ./his debater [<name>] (--commit | --uncommit | --burn | --disgrace | --return-pool) [--actor P] [--force] [--dry-run]   # [GM]: --turn-setup N
  ```
- **France Patron of the Arts & England Pregnancy Chart:**
  ```bash
  ./his chateau [--roll] [--apply] [--tournament] [--mod N] [--force]
  ./his pregnancy [--roll] [--apply] [--wife Name] [--mod N] [--force]
  ```
- **The New World (Rule 20):**
  ```bash
  ./his new-world [--launch explore|colonize|conquer] [--power P] [--cabot] [--smallpox] [--mercator] [--charted] [--uncharted] [--free] [--force] [--dry-run]
  ./his new-world [--draw] [--roll] [--riches --apply] [--circumnavigate Power=Name] [--explorer P=Name] [--conquistador P=Name] [--mercator] [--mod N]
  ```

### Political Control, Diplomacy & Tracks

- **Capture Key Space:**
  ```bash
  ./his capture-key <space> --by <Power> [--actor P] [--force] [--dry-run]
  ```
  - Atomically swaps Map ↔ Power Cards Keys preserving religion/unrest (checks unit occupancy unless `--force`).
- **Flip Religion, Non-Key Control, or Unrest:**
  ```bash
  ./his flip <space> [--religion Catholic|Protestant] [--controller P] [--unrest clear|on] [--free] [--force] [--actor P]
  ```
  - Auto-deploys Electorate regulars on Protestant conversion; enforces occupancy/CP/debate-flip checks by default (pass `--force` / `--free` for events or treaties).
- **Diplomacy Grid Markers:**
  ```bash
  ./his diplo-mark <power_a> <power_b> (--war | --ally | --clear) [--actor P] [--force] [--dry-run]
  ```
- **Activate / Switch / Deactivate Minor Power:**
  ```bash
  ./his activate-minor <Venice|Scotland|Hungary|Genoa> --by <Power> [--from <PrevPower>] [--deactivate] [--actor P] [--force] [--quiet] [--dry-run]
  ```
- **Power Card Tracks:**
  ```bash
  ./his track <name> <+N|-N|=N> [--debater-bonus Name] [--free] [--force] [--actor P] [--dry-run]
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
./his react --trigger <trigger> [--origin S] [--dest S] [--route S1,S2,...] [--to P] [--combat-sides P] [--leader] [--mandatory] [--non-papal-home] [--include-attacker] [--include-halleys] [--include-human] [--no-auto-targets] [--board-only] [--label "..."] [--announce "..."] [--interrupt-on-action] [--timeout 600] [--enter-delay S] [--dry-run] [note | status | cancel | flush]
```
- **Triggers:** `move`, `charles_transfer`, `piracy`, `naval_move`, `naval_transport`, `naval_intercept`, `naval_avoid`, `naval_combat`, `naval_combat_post`, `assault`, `assault_post`, `field_battle_step1`, `field_battle_combat`, `field_battle_post`, `event`, `papal_bull_cranmer`, `debate_german`, `halleys_comet`.
- **Auto-leader detection:** On `move` and `assault`, automatically sets `hasLeader=true` for *Gout* if the moving/assaulting power has an army leader in the origin/assault space.
- **Impulse opt-out:** For routine non-combat triggers (`move`, `charles_transfer`, `piracy`, `naval_move`, `naval_transport`), an AI passing for the rest of the active power's impulse may reply `./his send --to <ActivePower> "[PASS IMPULSE]"`.
- **`--announce "..."`:** Posts silent `[ACT]` narration to VASSAL chat for the Human without waking idle AIs.

### Standing Private Response Filter (`./his watch`)

```bash
./his watch --card "Foul Weather" --actors France,Ottoman
./his watch --card "Gout" --off
./his watch --off-all
./his watch --clear [--card "Foul Weather"]
```

### Baton Passing, Direct Messaging & Diplomacy Done

```bash
./his next [--phase action|spring|dow] [--passed] [--force] [--enter-delay S] [--dry-run] "<1-line summary>"
./his send --to <Role[,Role]|all> [--stdin] [--enter-delay S] [--dry-run] "<message>"
./his diplomacy done
```
- `./his next` defaults `--phase` to the active runtime phase, enforces Rule 11 illegal-pass & card-play rules (override via `--force` if needed), clears the impulse ledger and `[PASS IMPULSE]` opt-outs, auto-skips 0-card AI powers, detects 6 consecutive passes, updates `activePower`, and passes `@<NextPower>`.
- **Rolling 5-impulse baton recap:** Every `./his next`, Human `/done` / `/pass` (auto-summarizing VASSAL log lines when bare `/done` is used), and GM turn-cue handoff appends to `runtime["batonHistory"]` (kept across `dow` → `spring` → `action` within a turn, cleared at turn boundaries / Diplomacy / Winter / checkpoint `load`). Each waking power automatically receives the chronological summary of up to the **5 preceding impulses** since its last awake turn (delivered cleanly via `chat_watcher.py`, GM handoffs, and `./his sitrep` / `./his session`, without duplicating summaries in VASSAL Chatter).

---

## 4. GM Session & Turn Lifecycle (`[GM]` only)

| Command | Usage & Behavior |
| :--- | :--- |
| `./his bootstrap` | `./his bootstrap --window <win> --harness <claude\|codex\|agy\|Power=harness,...> [--gm-pane P] [--human P] [--human-name N] [--saves-dir saves] [--memory-dir .his-memories] [--agy-cmd ...] [--codex-cmd ...] [--claude-cmd ...] [--boot-wait 25] [--with-strategy] [--poll-ready] [--no-brief] [--note "..."] [--enter-delay S] [--dry-run]` |
| `./his init` | `./his init --pane ROLE=TARGET ... [--human P] [--human-name N] [--saves-dir saves] [--memory-dir ...] [--no-verify] [--no-tag]` |
| `./his tag` | Re-apply color-coded tmux pane badges and refresh `paneIds`/harnesses. |
| `./his diplomacy` | `./his diplomacy open [--minutes 5 \| --seconds N]` / `./his diplomacy close [--no-checkpoint]` |
| `./his poll` | `./his poll --to <Powers\|all> [--label "..."] [--interrupt-on-action] [--timeout 600] [--stdin] [--enter-delay S] [--dry-run] ("..." \| status \| cancel \| flush)` |
| `./his flush-gm` | Deliver deferred GM or Diplomacy AI messages queued while typing (alias: `flush-queues`). `[--enter-delay S] [--dry-run]` |
| `./his turn-advance` | `./his turn-advance --to <N> [--execute] [--no-debaters] [--no-reset] [--no-checkpoint] [--summary "..."]`<br>Guided Turn `N -> N+1`: checkpoint, `turn next`, debaters, turn deck, purge `(D)`, `deal-turn`, `reset --with-strategy`. |
| `./his deal-turn` | `./his deal-turn [--deck Cards] [--override Power:Count] [--force] [--no-checkpoint] [--dry-run]` *(auto-checkpoints)* |
| `./his deal` | `./his deal <Power:Count...> [--deck Cards]` |
| `./his purge-diplomacy` | `./his purge-diplomacy [--deck Cards]` |
| `./his winter-cleanup` | `./his winter-cleanup [--no-checkpoint] [--dry-run]` *(clears major alliances/piracy, +1 capital regulars, auto-checkpoints)* |
| `./his turn` | `./his turn <next\|prev\|set> [--value N] [--no-checkpoint]` *(`next` auto-checkpoints & fires End Turn)* |
| `./his memory` | `./his memory --turn <N> [--memory-dir D] [--summary "..."] [--powers P] [--timeout 600] [--dry-run]` |
| `./his strategy` | `./his strategy --turn <N> [--memory-dir D] [--summary "..."] [--powers P] [--timeout 600] [--dry-run]` |
| `./his reset` | `./his reset [--turn N] [--memory-dir D] [--powers P] [--harness H] [--wait 5] [--boot-wait 25] [--note "..."] [--no-brief] [--with-strategy] [--poll-ready] [--dry-run]` |
| `./his save` / `load` | `./his save <name>` / `./his load <name> [--side P]` *(under `savesDir`, e.g. `saves/t3-action.vsav`)* |
