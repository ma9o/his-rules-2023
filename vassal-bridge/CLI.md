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

### Post-Hoc Validation & Impulse CP Tracking

All mutating board verbs (`march`, `sail`, `deploy`, `build`, `adjust`, `move`, `battle`, `assault`, `piracy`, `intercept`, `avoid`, `retreat`, `refo`, `debate`, `play`, `flip`, `capture-key`, `diplo-mark`, `activate-minor`, `track`, `draw`) emit unified validation output:
- `Validation: OK` when board/rules/CP invariants pass, or `[VALIDATION VIOLATION]` / warnings when a rules issue is detected.
- Playing a card `--as cp` or `--as mandatory` seeds the impulse CP ledger; CP-spending verbs (`march`, `build`, `assault`, `refo`, `debate`, `track`, `flip --unrest clear`, `new-world --launch`) automatically debit CP (pass `--free` to bypass for event-granted free actions).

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
  - `--as cp` / `--as mandatory` initializes the impulse CP ledger.
  - `--react --announce "..."` runs the zero-leak *Wartburg*/Response gate *before* executing `--as event` in VASSAL (auto-setting `--mandatory` / `--non-papal-home`).
  - Emits post-hoc `Validation:` lines (`--json` includes `"validation"`).
- **Draw Cards for Events:**
  ```bash
  ./his draw [1|2] [--to <Power>] [--deck Cards]
  ```
  - Power AIs may only draw 1–2 cards into their own hand (`[GM]` may pass any `--to`). Includes post-hoc validation.

### Land & Naval Movement, Interception, Avoid & Retreat

- **Land March (1-step):**
  ```bash
  ./his march <origin> <dest> [--units 4reg,2merc,1cav] [--leaders "Suleiman,Ibrahim"] [--all] [--power P] [--free] [--force] [--dry-run]
  ```
  - Auto-splits `1/2/4/6` counters, enforces command caps/fort bounce/siege breaks/pre-SL Electorates, and tracks CP & siege starts.
- **Naval Move (1-step Port ↔ Sea or Sea ↔ Sea):**
  ```bash
  ./his sail <origin> <dest> [--count N] [--type squadron|corsair] [--leaders Barbarossa] [--all] [--power P] [--dry-run]
  ```
  - Checks naval adjacency/Atlantic rules and places fleets at open-water sea zone coordinates (never colliding with port centers).
- **Spring Deployment & Winter Returns (multi-hop friendly path):**
  ```bash
  ./his deploy <origin> <dest> [--units 2reg,3cav] [--leaders Name] [--all] [--winter] [--spring-prep] [--power P] [--dry-run]
  ```
- **Interception (Land Rule 13.2 & Naval Rule 16.2):**
  ```bash
  ./his intercept <origin> <dest> [--units ...] [--leaders ...] [--all] [--power P] [--mod N] [--roll] [--apply]
  ```
  - Seamlessly handles both land stacks (road connection) and naval stacks (port ↔ sea / sea ↔ sea), auto-computing leader battle rating, `9+` roll, *Professional Rowers* hints, and `--apply` auto-move.
- **Avoid Battle (Land Rule 13.3 & Naval Rule 16.2):**
  ```bash
  ./his avoid <origin> <dest> [--units ...] [--leaders ...] [--all] [--attacker-origin <space_or_sea>] [--power P] [--mod N] [--roll] [--apply]
  ```
- **Post-Battle Retreat (Land Rule 14.1 & Naval Rule 16.2):**
  ```bash
  ./his retreat <origin> <dest> [--units ...] [--leaders ...] [--all] [--attacker-origin <space_or_sea>] [--power P] [--dry-run]
  ```
  - Validates legal land/naval retreat destinations (not attacker origin, not enemy-occupied, not pre-SL Electorate; adjacent friendly port or friendly/unoccupied sea for naval), auto-splits counters, warns on leader capture, and emits `Validation:`.

### Combat, Assault & Piracy

- **Land Field Battle (Rule 14) & Naval Combat (Rule 16.2):**
  ```bash
  ./his battle <space_or_sea_zone> [--naval] [--attacker P] [--origin <space_or_sea>] [--att-mod N] [--def-mod N] [--roll]
  ```
  - Auto-detects sea zones (or pass `--naval` explicitly).
  - **Naval Combat:** squadrons roll `2d6`, corsairs roll `1d6`, adds naval leader battle rating, defender `+1d6`, reports hits (`1 hit = 1 squadron or 2 corsairs`), legal retreat ports/seas, and *Professional Rowers*/*Janissaries* hints.
  - **Land & Naval:** computes dice, caps, leader ratings, legal retreats, and emits unified `Validation:`.
- **Siege Assault (Rule 15.1):**
  ```bash
  ./his assault <space> [--attacker P] [--att-mod N] [--def-mod N] [--roll] [--capture] [--force]
  ```
  - Validates 2-impulse siege rule, LOC, port blockade, cavalry=0d, impulse CP, and emits `Validation:`.
- **Ottoman Piracy (Rule 16.4):**
  ```bash
  ./his piracy <sea_zone> --target <Power> [--roll]
  ```
  - Computes anti-piracy + piracy dice, VP cap, impulse CP, and emits `Validation:`.

### Recruitment & Unit Adjustments

- **CP-Aware Recruitment:**
  ```bash
  ./his build <space> --units <2reg,1merc|2cav|1sqdn|2cor> [--power P] [--free] [--dry-run]
  ```
- **Low-Level Unit Add/Remove (making-change):**
  ```bash
  ./his adjust <space_or_sea> --type <regular|merc|cavalry|squadron|corsair> (--delta <+N|-N> | --count <N>) [--power P] [--eliminated] [--actor P] [--dry-run]
  ```
  *(Alias: `recruit`)*

### Reformation, Theological Debates & Power Actions

- **Reformation / Counter-Reformation Attempts (Rules 18.3–18.4):**
  ```bash
  ./his refo [<space>] [--zone German|French|English|All] [--counter] [--target-zone Z] [--limit 20] [--roll] [--apply] [--no-electorate-troops] [--debater-bonus Name] [--extra-dice N] [--cp N] [--free] [--force]
  ```
  - Enforces 1 attempt/space & 1 debater bonus/impulse, auto-deploys waiting `Electorate Display` regulars on Protestant Electorate conversions, tracks impulse CP (`--cp N` unless `--free`), and emits `Validation:`.
- **Theological Debates (Rule 18.5):**
  ```bash
  ./his debate --zone <German|French|English> [--target uncommitted|committed] [--side Papacy|Protestant] [--attacker Name] [--defender Name] [--exclude Name] [--papal-mod N] [--prot-mod N] [--draw | --resolve] [--apply] [--free] [--round2] [--dry-run]
  ```
  - AI-vs-AI Papacy/Protestant debates run directly without pausing GM (pauses automatically if Human is Papacy/Protestant).
  - Charges 3 CP on `--draw`/`--resolve` unless `--free` or `--round2`; reminds when Campeggio is active (`5-6` ignores loss); emits `Validation:`.
- **Debater Management:**
  ```bash
  ./his debater [<name>] (--commit | --uncommit | --burn | --disgrace | --return-pool | --turn-setup N) [--dry-run]
  ```
- **France Patron of the Arts & England Pregnancy Chart:**
  ```bash
  ./his chateau [--roll] [--apply] [--tournament] [--mod N]
  ./his pregnancy [--roll] [--apply] [--wife Name] [--mod N]
  ```
- **The New World (Rule 20):**
  ```bash
  ./his new-world [--launch explore|colonize|conquer] [--power P] [--cabot] [--smallpox] [--charted|--uncharted] [--free] [--dry-run]
  ./his new-world [--draw] [--roll] [--riches --apply] [--circumnavigate Power=Name] [--explorer P=Name] [--conquistador P=Name] [--mercator] [--mod N]
  ```

### Political Control, Diplomacy & Tracks

- **Capture Key Space:**
  ```bash
  ./his capture-key <space> --by <Power> [--actor P] [--dry-run]
  ```
  - Atomically swaps Map ↔ Power Cards Keys preserving religion/unrest, with post-hoc validation.
- **Flip Religion, Non-Key Control, or Unrest:**
  ```bash
  ./his flip <space> [--religion Catholic|Protestant] [--controller P] [--unrest on|off|clear] [--no-electorate-troops] [--free] [--actor P]
  ```
  - Auto-deploys Electorate regulars on Protestant conversion.
  - `--unrest clear` (or `off`) charges 2 CP to the impulse ledger (unless `--free`) and runs Rule 13.5 post-hoc validation.
- **Diplomacy Grid Markers:**
  ```bash
  ./his diplo-mark <power_a> <power_b> (--war | --ally | --clear) [--actor P] [--force] [--dry-run]
  ```
- **Activate / Switch / Deactivate Minor Power:**
  ```bash
  ./his activate-minor <Venice|Scotland|Hungary|Genoa> --by <Power> [--from <PrevPower>] [--deactivate] [--actor P] [--quiet] [--dry-run]
  ```
  - Automatically detects and clears any previous major-power `Allied` marker (e.g., switching Genoa or Venice between France and Hapsburgs) and transfers all minor spaces in 1 atomic batch + post-hoc validation.
- **Power Card Tracks:**
  ```bash
  ./his track <name> <+N|-N|=N> [--actor P] [--free] [--dry-run]
  ```
  - Valid `<name>`: `chateaux`, `piracy`, `stpeters-cp`, `stpeters-vp`, `german-nt`, `english-nt`, `french-nt`, `german-bible`, `english-bible`, `french-bible`.
  - Zone-safe `Power Cards` region lookup (`New Testament` vs `Bibles` collision-safe).
  - `stpeters-cp` automatically rolls over `5 CP -> +1 StPetersVP` (up to 5 VP).
  - Positive deltas on CP-consuming tracks (`stpeters-cp`, `*-nt`, `*-bible`) debit impulse CP unless `--free` and emit `Validation:`.

### Low-Level Primitives & Table Talk

| Command | Usage |
| :--- | :--- |
| `./his move` | `./his move <piece_ids...> --to <space\|sea\|pool\|discard\|deck> [--map Map] [--zone] [--deck] [--actor P]` |
| `./his command` | `./his command <piece_ids...> "<Command>"` (or `--cmd "<Command>"`) `[--actor P]` |
| `./his spawn` | `./his spawn "<slot>" --to <dest> [--map Map] [--zone] [--actor P]` |
| `./his delete` | `./his delete <piece_ids...> [--actor P]` |
| `./his prop` | `./his prop <name> <value> [--actor P]` |
| `./his roll` | `./his roll <Actor:Count...> [--actor P] [--label "..."] [--siege-artillery]` |
| `./his chat` | `./his chat "<Public table talk>" [--actor P]` |
| `./his button` | `./his button "<Button Name>" [--map M] [--actor P]` |
| `./his sort-stacks` | `./his sort-stacks [spaces...] [--map Map] [--no-snap] [--no-consolidate] [--dry-run] [--actor P]` *(aliases: `tidy`, `sort`)* |

---

## 3. Multi-Agent Coordination (`--from` auto-detected)

### Peer-to-Peer Reaction Gates (`./his react`)

```bash
./his react --trigger <trigger> [--origin S] [--dest S] [--route S1,S2,...] [--to P] [--combat-sides P] [--leader] [--mandatory] [--non-papal-home] [--include-attacker] [--include-halleys] [--include-human] [--no-auto-targets] [--board-only] [--label "..."] [--announce "..."] [--interrupt-on-action] [--timeout 600] [--enter-delay S] [--dry-run] [note | status|cancel|flush]
```
- **Triggers:** `move`, `charles_transfer`, `piracy`, `naval_move`, `naval_transport`, `naval_intercept`, `naval_avoid`, `naval_combat`, `naval_combat_post`, `assault`, `assault_post`, `field_battle_step1`, `field_battle_combat`, `field_battle_post`, `event`, `papal_bull_cranmer`, `debate_german`, `halleys_comet`.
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
./his next [--phase action|spring|dow] [--passed] [--force] [--no-skip-empty] [--enter-delay S] [--dry-run] "<1-line summary>"
./his send --to <Role[,Role]|all> [--stdin] [--enter-delay S] [--bypass-poll] [--dry-run] "<message>"
./his diplomacy done
```
- `./his next` enforces Rule 11 illegal-pass guardrails (`--force` overrides), clears the impulse ledger and `[PASS IMPULSE]` opt-outs, auto-skips 0-card AI powers, detects 6 consecutive passes, updates `activePower`, and passes `@<NextPower>`.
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
