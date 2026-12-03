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

### Pre-Execution Guardrails, Fail-Closed Validation & Impulse CP Tracking

All mutating board verbs (`march`, `sail`, `deploy`, `build`, `adjust`, `battle`, `assault`, `piracy`, `intercept`, `avoid`, `retreat`, `refo`, `debate`, `jesuit`, `debater`, `play`, `flip`, `capture-key`, `diplo-mark`, `activate-minor`, `track`, `draw`, `chateau`, `pregnancy`, `new-world --launch`) enforce rules, ownership (own power + allied minors), phase, `activePower` turn order, and CP budgets **fail-closed before mutating VASSAL** for Power AIs (exit code `2` on rules/state block, `3` on GM-only/ownership block; `--dry-run` still previews). GM retains override authority (`--force`, `--free`, `--mod`, raw primitives) and receives unified `Validation: OK` / `[VALIDATION VIOLATION]` output.
- Playing a card `--as cp` or `--as mandatory` seeds the impulse CP ledger and scoped event state; CP-spending verbs (`march`, `sail`, `build`, `assault`, `piracy`, `refo` bundles, `debate`, `jesuit`, `track`, `flip --unrest clear`, `flip --controller` adjacent, `new-world --launch`) automatically debit CP.
- Raw VASSAL primitives (`move`, `command`, `spawn`, `delete`, `prop`, `roll`, `button`) and VP/override flags are `[GM]`-only.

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
| `./his dialogs` | List showing Swing dialogs (GM: `dialogs respond ...`).<br>`[list]` |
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
  ./his play "<card>" --as <cp|event|mandatory|combat|response|discard> [--give <Power>] [--react] [--announce "<text>"] [--to <Power>] [--label "<label>"] [--include-halleys] [--actor <Power>] [--dry-run]
  ```
  - `--as cp` / `--as mandatory` initializes the impulse CP ledger (max 1 impulse card/impulse); `--as event` automatically runs the zero-leak *Wartburg* gate *before* VASSAL execution (unless already cleared), and records scoped event unlocks (*Patron of the Arts*, *Leipzig Debate*, *Here I Stand*, *Spring Preparations*, *Augsburg Confession*, Reformation/CR attempts, deck draws).
  - `--give` is restricted to `diplomacyOpen=true` and non-Home cards for Power AIs.
- **Draw Cards for Events:**
  ```bash
  ./his draw [1|2] [--to <Power>] [--deck Cards]
  ```
  - Power AIs may only self-draw 1–2 cards from `Cards` when an Event, Chateau roll, or Response card grants a draw (`[GM]` may pass any `--to`).

### Land & Naval Movement, Interception, Avoid & Retreat

- **Land March (1-step):**
  ```bash
  ./his march <origin> <dest> [--units 4reg,2merc,1cav] [--leaders "Suleiman,Ibrahim"] [--all] [--power P] [--dry-run]   # [GM]: --free --force
  ```
  - Auto-splits `1/2/4/6` counters, blocks non-at-war entry, command-cap violations, solo-leader auto-capture, and pre-SL Electorates fail-closed, and tracks CP & siege starts (allied minors bill their controlling Major Power).
- **Naval Move (1-step Port ↔ Sea or Sea ↔ Sea):**
  ```bash
  ./his sail <origin> <dest> [--count N] [--type squadron|corsair] [--leaders Barbarossa] [--all] [--power P] [--dry-run]
  ```
  - Enforces Rule 11.1/16.1 (no Protestant sailing, no Genoa/Venice/Doria in Atlantic, friendly ports only), tracks Rule 16.1 1-CP Naval Move sets (`navalMovedIds`), and places fleets at open-water sea coordinates.
- **Spring Deployment & Winter Returns (multi-hop friendly path):**
  ```bash
  ./his deploy <origin> <dest> [--units 2reg,3cav] [--leaders Name] [--all] [--winter] [--spring-prep] [--power P] [--dry-run]
  ```
  - Enforces `spring` vs `winter` phase and fails closed on illegal paths/caps (`--spring-prep` requires playing *Spring Preparations* for Power AIs).
- **Interception (Land Rule 13.2 & Naval Rule 16.2):**
  ```bash
  ./his intercept <origin> <dest> [--units ...] [--leaders ...] [--all] [--power P] [--roll] [--apply]   # [GM] / Pro Rowers: --mod N
  ```
  - Auto-computes leader battle rating AND Rule 13.2/13.3 Ottoman cavalry `±1` modifier, `9+` roll, *Professional Rowers* hints, and `--apply` auto-move.
- **Avoid Battle (Land Rule 13.3 & Naval Rule 16.2):**
  ```bash
  ./his avoid <origin> <dest> [--units ...] [--leaders ...] [--all] [--attacker-origin <space_or_sea>] [--power P] [--roll] [--apply]   # [GM] / Pro Rowers: --mod N
  ```
  - Enforces Rule 13.3 (no Unrest destination, no solo leader without land units, allows exceeding command cap per Rule 13.3 Step 3) and automatic Ottoman cavalry `±1`.
- **Post-Battle Retreat (Land Rule 14.1 & Naval Rule 16.2):**
  ```bash
  ./his retreat <origin> <dest> [--units ...] [--leaders ...] [--all] [--attacker-origin <space_or_sea>] [--power P] [--dry-run]
  ```
  - Enforces full-force retreat (allowing `<=4` left behind only in a friendly-controlled fortified space per Rule 14.1; all surviving ships must retreat together per Rule 16.2), legal destinations, and auto-splits counters.

### Combat, Assault & Piracy

- **Land Field Battle (Rule 14) & Naval Combat (Rule 16.2):**
  ```bash
  ./his battle <space_or_sea_zone> [--naval] [--attacker P] [--origin <space_or_sea>] [--att-mod N] [--def-mod N] [--roll]
  ```
  - Auto-detects sea zones (or pass `--naval`). Non-zero `--att-mod`/`--def-mod` on `--roll` requires a played Combat/Response/Event card this impulse for Power AIs (`[-6, +6]`).
  - **Naval Combat:** squadrons roll `2d6`, corsairs roll `1d6`, adds naval leader battle rating, defender `+1d6`, reports hits (`1 hit = 1 squadron or 2 corsairs`), legal retreats, and *Professional Rowers*/*Janissaries* hints.
- **Siege Assault (Rule 15.1):**
  ```bash
  ./his assault <space> [--attacker P] [--att-mod N] [--def-mod N] [--roll] [--capture]   # [GM]: --force
  ```
  - Fails closed on 2-impulse siege rule, LOC, port blockade, cavalry=0d, and 1 CP budget.
- **Ottoman Piracy (Rule 16.4):**
  ```bash
  ./his piracy <sea_zone> --target <Power> [--roll]
  ```
  - Ottoman/GM only; fails closed on `BarbaryPirates`, 4-marker cap, same-zone duplicate, corsair presence, and 2 CP budget before rolling.

### Recruitment & Unit Adjustments

- **CP-Aware Recruitment:**
  ```bash
  ./his build <space> --units <2reg,1merc|2cav|1sqdn|2cor> [--power P] [--dry-run]   # [GM]: --free
  ```
  - Enforces Rule 11.1/12 (no Protestant ships, Ottoman corsairs require `BarbaryPirates`, home/friendly spaces, CP budget) fail-closed.
- **Casualty Removal (`-N`) / `[GM]` Unit Adjustment (`+N`):**
  ```bash
  ./his adjust <space_or_sea> --type <regular|merc|cavalry|squadron|corsair> --delta <-N> [--power P] [--eliminated] [--dry-run]   # [GM]: --delta +N / --count N
  ```
  *(Alias: `recruit`; Power AIs may only remove casualties with negative `--delta` — use `./his build` to recruit.)*

### Reformation, Theological Debates, Jesuits & Power Actions

- **Reformation / Counter-Reformation Attempts (Rules 18.3–18.4):**
  ```bash
  ./his refo [<space>] [--zone German|French|English|All] [--counter] [--target-zone Z] [--limit 20] [--roll] [--apply] [--debater-bonus Name]   # [GM]: --extra-dice N --cp N --free --force
  ```
  - Power AIs: Papacy (`--counter`) and Protestant/England (England requires Cranmer on Map & targets English zone). Auto-charges Publish Treatise (`2 CP` Protestant / `3 CP` England) or Burn Books (`2 CP` Papacy) per bundle and consumes free attempts from Events or Scripture completions.
  - Validates `--debater-bonus` camp, active/uncommitted status, spatial range/zone/home/Electorate rules (`Faber` `+2d6`, `Carlstadt`/`Calvin`/`Cajetan`/`Caraffa` `+1` extra attempt), and auto-deploys waiting `Electorate Display` regulars.
- **Theological Debates (Rule 18.5):**
  ```bash
  ./his debate --zone <German|French|English> [--target uncommitted|committed] [--draw | --resolve] [--apply] [--round2] [--dry-run]   # Scoped/GM: --side --attacker --defender --exclude | [GM]: --papal-mod --prot-mod --free
  ```
  - Stateful random draw: `--draw` persists `pendingDebate` in runtime (blocking re-draws) and `--resolve` consumes it automatically. Explicit `--attacker`/`--defender`/`--exclude` for Power AIs are unlocked only by *Leipzig Debate*, *Here I Stand* (German Luther), or Round 2 *Bullinger*.
  - Auto-applies *Augsburg Confession* (`-1d6` Papal attack) and *Mary I* (doubles Papal value in English zone), auto-rolls Campeggio (`1d6`, `5-6` ignores loss before applying `Disgraced!`), records `debateFlipsRemaining` for the winner, and pauses automatically if Human is Papacy/Protestant.
- **Found Jesuit University (Rule 18.7, Papacy):**
  ```bash
  ./his jesuit <space> [--debater-bonus Loyola] [--dry-run]
  ```
  - Papacy/GM only; spawns `Jesuit University` in a Catholic Christian space without one (`3 CP`, or `2 CP` committing uncommitted Loyola).
- **Debater Management:**
  ```bash
  ./his debater [<name>] --commit [--dry-run]   # [GM]: --uncommit | --burn | --disgrace | --return-pool | --turn-setup N
  ```
  - Power AIs (Papacy/Protestant only) may only `--commit` their own active uncommitted debaters.
- **France Patron of the Arts & England Pregnancy Chart:**
  ```bash
  ./his chateau [--roll] [--apply]       # France/GM only; [GM]: --tournament --mod N
  ./his pregnancy [--roll] [--apply]     # England/GM only; [GM]: --wife Name --mod N
  ```
- **The New World (Rule 20):**
  ```bash
  ./his new-world [--launch explore|colonize|conquer] [--power P] [--cabot] [--smallpox] [--mercator] [--dry-run]   # [GM]: --charted --uncharted --free
  ./his new-world [--draw] [--roll] [--riches --apply] [--circumnavigate Power=Name] [--explorer P=Name] [--conquistador P=Name] [--mercator] [--mod N]   # [GM] resolution
  ```
  - Bare `./his new-world` is read-only for all; `--launch` is Hapsburgs/England/France/GM; Phase 2/8 resolution (`--draw`, `--roll`, `--riches`, `--circumnavigate`) is `[GM]`-only (`--draw` persists drawn leaders for `--roll`).

### Political Control, Diplomacy & Tracks

- **Capture Key Space:**
  ```bash
  ./his capture-key <space> --by <Power> [--dry-run]
  ```
  - Atomically swaps Map ↔ Power Cards Keys preserving religion/unrest; fails closed for Power AIs if enemy land units remain or no friendly land units occupy the space.
- **Flip Religion, Non-Key Control, or Unrest:**
  ```bash
  ./his flip <space> [--religion Catholic|Protestant] [--controller P] [--unrest clear]   # [GM]: --unrest on --free
  ```
  - Auto-deploys Electorate regulars on Protestant conversion.
  - Power AIs: `--unrest clear` enforces Rule 12.4 occupancy/adjacency + 2 CP; `--controller` enforces unfortified space + occupancy (0 CP) or adjacency (1 CP); `--religion` requires won `debateFlipsRemaining` or an active religious Event card (use `./his refo --roll --apply` for Reformation/CR rolls).
- **Diplomacy Grid Markers:**
  ```bash
  ./his diplo-mark <power_a> <power_b> (--war | --ally | --clear) [--dry-run]   # [GM]: --force
  ```
  - Power AIs may only modify pairs involving their own power, in the appropriate phase (`dow` for `--war`, `diplomacy` for `--ally`/`--clear`, or during an Action Phase Event), and fail closed on Rule 9 violations.
- **Activate / Switch / `[GM]` Deactivate Minor Power:**
  ```bash
  ./his activate-minor <Venice|Scotland|Hungary|Genoa> --by <Power> [--from <PrevPower>] [--quiet] [--dry-run]   # [GM]: --deactivate
  ```
- **Power Card Tracks:**
  ```bash
  ./his track <name> <+N> [--debater-bonus Name] [--dry-run]   # [GM]: -N | =N | --free | VP tracks (chateaux, piracy, stpeters-vp)
  ```
  - Power AIs may only advance their own CP tracks with `+N`: `Papacy` → `stpeters-cp` (auto-rolls over `5 CP -> +1 StPetersVP`); `Protestant` → `*-nt` / `*-bible` (Full Bible requires `NT == 6`; `--debater-bonus` commits Luther/Melanchthon/Tyndale/Coverdale/Olivetan for `+1` free space; completing NT/Bible unlocks 6 free zone Reformation attempts).

### Public Table Talk, Stack Tidying & `[GM]` Raw Primitives

| Command | Usage |
| :--- | :--- |
| `./his chat` | `./his chat "<Public table talk>"` *(Power AIs & GM)* |
| `./his sort-stacks` | `./his sort-stacks [spaces...] [--map Map] [--no-snap] [--no-consolidate] [--dry-run]` *(aliases: `tidy`, `sort`)* |
| `./his move` | `[GM]` `./his move <piece_ids...> --to <space\|sea\|pool\|discard\|deck> [--map Map] [--zone] [--deck] [--actor P]` |
| `./his command` | `[GM]` `./his command <piece_ids...> "<Command>"` (or `--cmd "<Command>"`) `[--actor P]` |
| `./his spawn` | `[GM]` `./his spawn "<slot>" --to <dest> [--map Map] [--zone] [--actor P]` |
| `./his delete` | `[GM]` `./his delete <piece_ids...> [--actor P]` |
| `./his prop` | `[GM]` `./his prop <name> <value> [--actor P]` |
| `./his roll` | `[GM]` `./his roll <Actor:Count...> [--actor P] [--label "..."] [--siege-artillery]` |
| `./his button` | `[GM]` `./his button "<Button Name>" [--map M] [--actor P]` |

---

## 3. Multi-Agent Coordination (`--from` auto-detected)

### Peer-to-Peer Reaction Gates (`./his react`)

```bash
./his react --trigger <trigger> [--origin S] [--dest S] [--route S1,S2,...] [--to P] [--combat-sides P] [--leader] [--mandatory] [--non-papal-home] [--include-halleys] [--label "..."] [--announce "..."] [--interrupt-on-action] [--timeout 600] [--enter-delay S] [--dry-run] [note | status]
# [GM] flags/actions: --include-attacker --include-human --no-auto-targets --board-only | cancel | flush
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
./his next [--phase action|spring|dow] [--passed] [--enter-delay S] [--dry-run] "<1-line summary>"
./his send --to <Role[,Role]|all> [--stdin] [--enter-delay S] [--dry-run] "<message>"
./his diplomacy done
```
- `./his next` defaults `--phase` to the active runtime phase (Power AIs cannot spoof mismatched phases or pass baton out of turn), enforces Rule 11 illegal-pass & card-play rules, clears the impulse ledger and `[PASS IMPULSE]` opt-outs, auto-skips 0-card AI powers, detects 6 consecutive passes, updates `activePower`, and passes `@<NextPower>`.
- **Rolling 5-impulse baton recap:** Every `./his next`, Human `/done` / `/pass` (auto-summarizing VASSAL log lines when bare `/done` is used), and GM turn-cue handoff appends to `runtime["batonHistory"]` (kept across `dow` → `spring` → `action` within a turn, cleared at turn boundaries / Diplomacy / Winter / checkpoint `load`). Each waking power automatically receives the chronological summary of up to the **5 preceding impulses** since its last awake turn (delivered cleanly via `chat_watcher.py`, GM handoffs, and `./his sitrep` / `./his session`, without duplicating summaries in VASSAL Chatter).

---

## 4. GM Lifecycle & Bookkeeping (`[GM]` only)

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
| `./his transfer-random` | `./his transfer-random --from <Power> --to <Power\|Discard Pile> [--count 1] [--allow-home] [--exclude-mandatory]` |
| `./his purge-diplomacy` | `./his purge-diplomacy [--deck Cards]` |
| `./his deck` | `./his deck shuffle <Deck>` / `./his deck send "<Deck>" [--to <Deck>] [--force]` |
| `./his audit-cards` | Reconcile all hands, decks, played Home Cards, and loose Map cards. |
| `./his winter-check` | Audit board for Rule 19.3 sea/unfortified/overstack violations. |
| `./his winter-cleanup` | `./his winter-cleanup [--no-checkpoint] [--dry-run]` *(clears major alliances/piracy, +1 capital regulars, auto-checkpoints)* |
| `./his turn` | `./his turn <next\|prev\|set> [--value N] [--no-checkpoint]` *(`next` auto-checkpoints & fires End Turn)* |
| `./his memory` | `./his memory --turn <N> [--memory-dir D] [--summary "..."] [--powers P] [--timeout 600] [--dry-run]` |
| `./his strategy` | `./his strategy --turn <N> [--memory-dir D] [--summary "..."] [--powers P] [--timeout 600] [--dry-run]` |
| `./his reset` | `./his reset [--turn N] [--memory-dir D] [--powers P] [--harness H] [--wait 5] [--boot-wait 25] [--note "..."] [--no-brief] [--with-strategy] [--poll-ready] [--dry-run]` |
| `./his save` / `load` | `./his save <name>` / `./his load <name> [--side P]` *(under `savesDir`, e.g. `saves/t3-action.vsav`)* |
| `./his undo` | `./his undo [1..20]` |
| `./his dialogs respond` | `./his dialogs respond [--title S] [--button OK] [--select S] [--text S] [--dismiss]` |
