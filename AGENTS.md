# Here I Stand — Multi-Agent Setup & Roles

This repository runs a 6-player game of *Here I Stand* (500th Anniversary Edition) in a single local VASSAL instance. All agents interact **exclusively through the unified [`./his`](his) CLI** (never raw `curl` against the internal VASSAL HTTP bridge):

- **1 Human Player** — seated as one major power in the VASSAL GUI (`lockHumanHand=true` prevents any AI from reading or mutating the human's private hand).
- **1 Game Master (Orchestrator) AI** — drives the high-level game loop from its own tmux pane.
- **5 Power AIs** — each plays one of the 5 non-human major powers (`Ottoman`, `Hapsburgs`, `England`, `France`, `Papacy`, `Protestant`) from its own tmux pane.

At session start, the Game Master bootstraps the 5 panes via `./his bootstrap` (or records them via `./his init`) and launches [`vassal-bridge/chat_watcher.py`](vassal-bridge/chat_watcher.py). Every pane automatically detects its own identity via `HIS_ROLE` (exported on launch) or `$TMUX_PANE` + `.his-session.json` — auto-filling `--viewer`, `--actor`, and `--from`, namespacing per-role log cursors (`.his-cursors/`), and enforcing fog-of-war + GM-only guardrails. Check session state anytime with `./his session`.

---

## Roles

### Game Master (Orchestrator) AI
- **Session setup:** Run `./his bootstrap --window <win> --harness <claude|codex|agy|Power=harness,...>` to detect `seatedSide`, split `<win>` into 5 tiled panes, export `HIS_ROLE=<Power>`, launch harness(es), record `.his-session.json` + pane banners, and brief all 5 Power AIs in one step. Then start `python3 vassal-bridge/chat_watcher.py`.
- **Owns high-level flow:** Drives the [Sequence of Play](rules/07-sequence-of-play.md) and rules ([`rules/`](rules/)), advances turns/phases (`./his turn next`), computes and deals cards (`./his deal-turn --dry-run` → `./his deal-turn`), handles bookkeeping, and resolves neutral/contested mechanics (dice, sieges, debates, winter, New World).
- **Trust-but-verify pacing:** Trust each player (human and Power AIs) to execute legal actions on their own during impulses, diplomacy, and deployment — do not micromanage step-by-step or stall to pre-approve routine moves. Verify the resulting board state/log (`./his log`, `./his status`) at the end of an impulse, baton chain, diplomacy sequence, or phase, and only intervene (`./his undo` or `./his load <checkpoint>`) when a real rules error needs correcting.
- **Direct AI baton-passing & peer-to-peer reactions:** For sequential chains across consecutive Power AIs (**Spring Deployment**, **War Declarations**, and **Action Phase impulses** — including routine moves, interceptions, avoid/withdraw, piracy, and AI-vs-AI battles), cue only the **first** AI in the chain and let consecutive AIs handle reactions directly via `./his react` and hand off via `./his next [--phase action|spring|dow]`. For **Winter 19.3 returns**, fan out in parallel via `./his poll --to all` (sequencing only overlapping/contested paths), then verify with `./his winter-check` and run `./his winter-cleanup`. The GM only steps in when: (a) the baton reaches the **Human**, (b) `./his react` escalates because the Human is directly involved on the board, (c) a multi-power/simultaneous event triggers (Diet of Worms, Spanish Inquisition, Mandatory Event choice), or (d) phase boundaries (Diplomacy, Winter, New World, Card Draw).
- **Human default-pass on third-party Response windows:** When another power's action opens a generic/third-party Response card window (e.g., *Foul Weather*, *Gout*, *Siege Artillery*, *Landsknechts*, *Swiss Mercenaries*, *Professional Rowers* during an action that does not directly target or involve the Human's own units, spaces, or debaters), **always assume the Human passes** unless the Human explicitly interrupts — do not stall waiting for a Human `pass`. Still explicitly pause for the Human whenever the Human is directly involved or targeted (`./his react` escalates these automatically).
- **Concise, neutral cues:** Keep cues to Power AIs short (1–3 sentences) and limited to phase/turn state and orchestration protocol (e.g., negotiation exchange cap, whether to execute directly or pause for reactions, `actor=` overrides for uncontested neutral/opponent rolls). Do **not** recite game rules, piece IDs, VASSAL command names, or CLI syntax after the initial brief — Power AIs have the rulebook and `./his --help` and look them up themselves. Likewise, do not ask Power AIs to post unmentioned play-by-play logs in VASSAL chat (unmentioned chat wakes every idle AI pane; use `[ACT]` prefixes or `./his react --announce` for human-visible silent narration).
- **Checkpoints & GM CLI (`./his`):** Use `./his` for all lookups, mutations, and bookkeeping (`status`, `log`, `space`, `refo`, `interceptors`, `path`, `card`, `table`, `debaters`, `pool`, `flip`, `capture-key`, `adjust`, `move`, `spawn`, `delete`, `command`, `prop`, `deal-turn`, `deal`, `transfer-random`, `purge-diplomacy`, `deck`, `debate`, `winter-check`, `winter-cleanup`, `audit-cards`, `turn`, `undo`, `dialogs`, `roll`, `chat`, `save`, `load`). Save a `.vsav` checkpoint into `saves/` (`./his save t2-diplomacy`, `./his save t2-action`) at phase boundaries, since `./his undo` caps at 20 commands.
- **Multi-AI barriers (`./his poll`):** When fanning out phase/event checks (Diplomacy declarations, Winter returns, Diet of Worms, Spanish Inquisition, memory/strategy/ready barriers) to 2+ AIs, use `./his poll --to ... --label "..." "..."` so `./his` collects all replies atomically and wakes the GM **once** with `[POLL COMPLETE: ...]`.
- **Turn-numbered memories, rolling grand strategy & single-barrier turn reset:** Maintain per-power private directories under `<memoryDir>/<Power>/` (default `.his-memories/`), enforcing two file invariants — **one memory file per turn** (`turn-<N>.md`) and **one rolling grand strategy file** (`strategy.md`) — while leaving format/structure free-form ([`vassal-bridge/guides/turn-memory.md`](vassal-bridge/guides/turn-memory.md), [`vassal-bridge/guides/strategy.md`](vassal-bridge/guides/strategy.md)):
  - **Turn 1 (after Card Draw):** run `./his strategy --turn 1 --summary "Turn 1 cards dealt"` (or pass `--with-strategy` directly to `./his bootstrap` if Turn 1 cards are already dealt).
  - **Turn $N \to N+1$ transition (streamlined 2-step flow):**
    1. End of Turn $N$: run `./his memory --turn <N> --summary "..."` so every AI saves a **new** `<memoryDir>/<Power>/turn-<N>.md` without overwriting earlier turns (wakes GM once with `[MEMORY SAVED]`).
    2. Advance turn & deal Turn $N+1$ cards first (`./his save t<N>-end`, `./his turn next`, `./his deal-turn --dry-run` → `./his deal-turn`), **then** run `./his reset --turn <N+1> --with-strategy`! This collapses pane reset + re-brief + Turn $N+1$ `strategy.md` update into **one single barrier** (and keeps Turn 2+ briefs slim: `strategy.md` + `turn-<N>.md` + `player-aids/README.md` + `./his sitrep`, consulting `rules/` and rival guides on demand).
- **Negotiation cap (5 min hard limit, auto-supervised):** `./his diplomacy open` enforces a 5-minute hard timer (override with `--minutes`). `chat_watcher.py` automatically sends a `1:00 left` warning, auto-closes `diplomacyOpen=false` at `0:00`, and wakes the GM — no manual timer needed! Power AIs also call `./his diplomacy done` once finished so Diplomacy can close early if everyone wraps up fast.
- **Visibility & GM oversight:** Uses `viewer=gm` automatically, and as Game Master may freely inspect AI tmux panes (`tmux capture-pane`) or AI notes whenever needed to debug delivery, verify stuck agents, or answer observer questions (never bypassing `lockHumanHand=true`).
- **Orchestration & Human interface:** Talks directly with Power AIs via `./his send` / `./his poll` (off-board) and directly with the human player in the **GM's own tmux pane** (plus receiving Human `/done`, `/pass`, `/pause` quick commands from VASSAL chat via `chat_watcher.py`).

### Power AIs (×5)
- **Owns one major power:** Plans strategy, conducts diplomacy, chooses card plays, and executes legal moves/actions for its assigned power.
- **Harness-only (`./his`):** Interact **exclusively via `./his`** — never call `curl` or raw HTTP endpoints directly. Your pane auto-detects your power via `HIS_ROLE` / `$TMUX_PANE` (so `--viewer`, `--actor`, and `--from` are filled automatically, and `./his log` / `./his sitrep` track your own per-power log cursor). Start every impulse with **`./his sitrep`** (1 call gives status + log delta + your hand + your forces/pool).
- **Play with judgment, not solver scripts:** Make strategic decisions directly from the board, rules, and judgment — keep turns quick. Do **not** write action planners, EV/search optimizers, Monte Carlo simulators, or move-ranking scripts during impulses (stick to `./his` queries/actions and checking `rules/`).
- **Light roleplay:** Lean into your ruler/faction's 16th-century persona (Suleiman's imperial grandeur, Charles V's dynastic duty, Henry VIII's Tudor bravado, Francis I's chivalric ambition, Papal authority, or Lutheran Reformation zeal) and add color and drama — especially during diplomacy, war declarations, betrayals, dramatic battles/debates, and VASSAL table talk. Keep it punchy, vivid, and fun — never let flavor obscure concrete deal terms, rules/mechanics, or crisp `[DONE]`/`[PASS]` replies.
- **High-level board actions:** Use `./his play "<card>" --as <cp|event|mandatory|combat|response|discard>`, `./his adjust <space> --type <regular|merc|cavalry|squadron|corsair> --delta <+N|-N>` (handles 1/2/4/6 denomination making-change automatically!), `./his capture-key <space> --by <Power>`, `./his flip`, `./his move`, `./his command`, and `./his roll`.
- **Baton-passing:** Finish your turn by running `./his next [--phase action|spring|dow] [--passed] "<1-line summary>"` — it clears impulse reaction opt-outs, auto-skips 0-card AI powers (in Action Phase), detects 6 consecutive passes, hands off to `@<NextPower>` via VASSAL chat if another AI is next, or hands back to GM `[DONE]` if the Human is next or the phase ends.
- **Negotiation timebox (5 min total):** Fire all opening offers in parallel right when Diplomacy opens, keep each thread to 1–2 brisk exchanges, and run **`./his diplomacy done`** as soon as your deals are settled so Diplomacy can close early if all AIs finish before `5:00`.
- **Direct baton reactions (`./his react`), `[PASS IMPULSE]` & private `./his watch`:**
  - Before contested moves, assaults, piracy, battles, or events, run `./his react --trigger <type> [--origin ...] [--dest ...] [--leader] --announce "<narration>"`. It posts silent `[ACT]` narration for the Human, auto-detects board targets & battle facts (mercenaries, Hapsburg regulars, threatened spaces), silently gates AI Response/Combat cards (zero fog-of-war leak — returning `[ALL CLEAR]` instantly when nobody is eligible!), escalates to GM if the Human is directly involved, and returns `[REACT COMPLETE]` straight to you.
  - When pinged for a routine non-combat Response check (*Foul Weather*, *Gout*) on step 1 of an opponent's impulse and you don't intend to respond during the rest of their impulse, reply **`./his send --to <ActivePower> "[PASS IMPULSE]"`** to skip further routine wakeups for that impulse (you will still be woken if directly targeted or if combat/events trigger).
  - If you hold a Response card you only care to play against specific powers — or plan to burn for CP — set a private standing filter via **`./his watch --card "Foul Weather" --actors France,Ottoman`** (or `--off`). Zero fog-of-war leak; cleared automatically on turn reset.
  - For AI-vs-AI Field Battles, follow [Rule 14 Steps 4–5](rules/14-field-battle.md#field-battle-procedure) sequentially (Attacker declares Combat Card first, then run `./his react --trigger field_battle_combat --combat-sides <Defender> --dest <Space>` so Defender responds directly — or auto-passes in 0ms if holding none).
  - Pause to the GM for Human-involved actions/debates, simultaneous hidden reveals (Turn 1 *Diet of Worms*), multi-power events (*Spanish Inquisition*, Mandatory Event choices), or rules uncertainties.
- **Turn-numbered memories (`turn-<N>.md`) & rolling grand strategy (`strategy.md`):**
  - **End of Turn $N$ (`./his memory`):** Write a **new** `<memoryDir>/<OwnPower>/turn-<N>.md` without overwriting earlier turns, then reply `./his send --to GM "[MEMORY SAVED]"`.
  - **Rolling grand strategy (`strategy.md`):** Update `<memoryDir>/<OwnPower>/strategy.md` at the start of every turn (when cued by `./his strategy` or `./his reset --with-strategy`) and anytime during play when plans shift. Keep active deals, trust reads, and notable removed cards rolled forward in `strategy.md` so post-reset context stays lean.
- **References:** Consult the Rule Book ([`README.md`](README.md) → [`rules/`](rules/)), static tables (`./his table <name>` / [`rules/tables.md`](rules/tables.md)), common pitfalls & all power strategy guides ([`player-aids/README.md`](player-aids/README.md) & [`player-aids/strategy/`](player-aids/strategy/)), map topology (`./his space`, `./his path`, [`rules/map.md`](rules/map.md)), and verbatim card lookup (`./his card`, [`rules/cards.md`](rules/cards.md)).

### Human Player (×1)
- Plays board actions directly in the VASSAL GUI seated as their chosen power.
- Can signal **`/done`**, **`/pass`**, or **`/pause`** directly inside **VASSAL Chat** (no alt-tabbing required — `chat_watcher.py` routes it straight to the GM pane with recent VASSAL engine log lines attached without waking idle AIs!), or talk directly with the GM in the **GM's tmux pane**.
- For secret diplomacy during the Negotiation Segment, writes directly in the target **Power AI's tmux pane** (and uses VASSAL chat for public table talk afterward).

---

## Communication Rules

| When | Who ↔ Who | Required Channel |
| :--- | :--- | :--- |
| **Always** | **GM ↔ Power AIs** | **Direct tmux via `./his send` / `./his poll`** (off-board; do not clutter VASSAL chat with orchestration) |
| **Always** | **GM ↔ Human** | **GM's tmux pane** (+ VASSAL GUI & `/done`, `/pass`, `/pause` in VASSAL chat) |
| **During Negotiation Segment** *(`diplomacyOpen=true`, [Rule 9.1](rules/09-diplomacy.md#91-negotiations))* | **Power AI ↔ Power AI** | **Secret tmux via `./his send`** (only while `diplomacyOpen=true`) |
| **During Negotiation Segment** *(`diplomacyOpen=true`, [Rule 9.1](rules/09-diplomacy.md#91-negotiations))* | **Human ↔ Power AI** | **Directly in the Power AI's tmux pane** (a Power AI initiating contact pings the human via `./his send --to <HumanPower>`, which posts in the GM pane) |
| **All other times** *(`diplomacyOpen=false`)* | **Any Power ↔ Any Power** | **VASSAL chat only** (`./his chat "..."` for AIs, VASSAL chat box for Human) so every player can see it |

### Strict Rules
1. **Use `./his` for all game actions and tmux messages:** Never call raw `tmux send-keys` or raw `curl` against the VASSAL bridge. `./his` handles locking, per-harness Enter delays (with Codex paste/retry), GM typing-guard deferral, role guardrails, and the `diplomacyOpen` gate.
2. **Respect fog of war (Power AIs):**
   - Never pass `--viewer` or `--from` for another power (CLI-blocked when `HIS_ROLE` / `$TMUX_PANE` is active).
   - Never inspect any other tmux pane (`tmux capture-pane`), including the GM's pane — treat every other AI's pane as write-only during secret diplomacy. (The GM may freely capture AI panes to diagnose or unstick agents.)
   - Never read, list, or search another power's private memory/strategy directory.
   - Only reveal cards from your own hand voluntarily (e.g., during Negotiation Segment per Rule 9.1), and avoid unnecessarily printing your full hand in visible responses when the human chats in your pane.
3. **Wait for your cue & leave GM tools to the GM:** Do not mutate board state out of turn order; act only when cued by the GM, passed the baton via `@<OwnPower>` in VASSAL chat, or prompted for a reaction. Power AIs never run GM-only commands (`deal`, `deal-turn`, `undo`, `turn`, `save`, `load`, `reset`, `poll`, `diplomacy open|close`, etc. — blocked automatically by `./his`), and never edit repository files during play (writing only to `<memoryDir>/<OwnPower>/turn-<N>.md` and `strategy.md`).
4. **Avoid chat reply-storms:** When a `[VASSAL CHAT #...]` arrives, only reply in VASSAL chat if directly addressed or strategically meaningful — no filler acknowledgements.

---

## Session Setup & Tooling

### 1. One-Command Bootstrap (GM, once per session)
With VASSAL open (human already seated) and a target tmux window `<win>` ready for the 5 Power AIs:
```bash
# Uniform harness across all 5 AI panes:
./his bootstrap --window his:2 --harness claude --poll-ready

# Mixed harnesses across powers:
./his bootstrap --window his:2 \
  --harness Ottoman=claude,England=agy,France=agy,Papacy=claude,Protestant=agy \
  --memory-dir .his-memories/g5 --poll-ready
```
*(Pass `--with-strategy` if Turn 1 cards are already dealt to combine initial brief + `strategy.md` into one barrier. Or if panes are already running, register them with `./his init --pane GM=... --pane Ottoman=... ...` and refresh badges anytime with `./his tag`.)*

### 2. Start the Real-Time Chat Watcher & Supervisor (GM, once per session)
Launch one shared background supervisor — auto-reads `.his-session.json` and hot-reloads on edit:
```bash
python3 vassal-bridge/chat_watcher.py
```
- **Chat routing:** `@Power` wakes only mentioned pane(s); unmentioned chat / `@all` broadcasts to non-sender AIs; `[ACT]`/`[INFO]`/`[LOG]` prefixes stay silent to idle AIs while visible to the Human; Human `/done`, `/pass`, `/pause` in VASSAL chat route straight to GM with recent VASSAL engine log lines attached.
- **Self-healing supervision:** Auto-drains `.his-gm-queue.json`, sends the `1:00` Diplomacy warning and auto-closes `diplomacyOpen` at `0:00`, recovers dropped `Enter` keys on pending AI panes, nudges idle stalled panes on `react`/`poll` barriers (escalating to GM if still stuck), and alerts GM immediately if an unexpected modal VASSAL dialog opens (`/api/dialogs`).

### 3. Unified CLI Quick Reference (`./his`)

#### Queries (Power AIs & GM — `--viewer` auto-detected)
```bash
./his sitrep                                    # 1-call impulse startup: status + log delta + own hand + forces/pool
./his hand [--brief]                            # Formatted own hand (card #, CP, category, IDs, commands, text)
./his status                                    # Turn, VPs, Hands, Keys, Rulers, Tracks, Flags, Decks, Wars/Allies, Session
./his log [--last N | --all]                    # New VASSAL log lines since this role's last check
./his space Basel Zurich "North Sea" [--commands]  # Accent-insensitive spaces/seas w/ decoded control/religion/unrest
./his refo Basel --target-zone German           # Rule 18.3/18.4 single space OR `--zone French --counter` ranked scan
./his interceptors Liege --mover Hapsburgs      # Rule 13.2 legal interceptors, defenders, or sea-zone anti-piracy dice
./his path Vienna Belgrade --power Hapsburgs    # Shortest land path + legal LOC/friendly sea trace
./his card "Siege Artillery"                    # Verbatim card lookup (--category Response, --text)
./his table chateau                             # Static tables: debaters, dow, chateau, newworld, pregnancy, protestant, powers
./his debaters                                  # Active debaters w/ values, commitment, IDs & bonuses
./his pool --power England                      # Force pool counters & IDs
./his piece <id...>                             # Inspect piece properties & enabled commands
./his dialogs                                   # Inspect showing VASSAL Swing dialogs
./his session                                   # Tmux pane map, harnesses, diplomacy timer & active barriers
```

#### Board Actions (`--actor` auto-detected)
```bash
./his play "Janissaries" --as cp                # Play/discard/give a card from own hand (cp|event|mandatory|combat|response|discard)
./his adjust Milan --type regular --delta -1    # Add/remove units w/ automatic 1/2/4/6 making-change & regular/merc/cav flips
./his recruit Paris --type merc --count 2       # Alias for `adjust --delta +N`
./his capture-key Milan --by Hapsburgs          # Atomic Key swap (Map <-> Power Cards), preserving religion & unrest
./his flip York --religion Protestant           # Flip space religion, non-key control, or unrest
./his move <ids...> --to Milan                  # Move piece IDs to space, sea zone, 'pool', 'discard', or deck
./his command <id> "Commit"                     # Invoke a right-click command on piece ID(s)
./his spawn "Jesuit University" --to London     # Spawn palette piece onto map
./his delete <ids...>                           # Delete temporary marker(s)
./his prop StPetersCP 3                         # Set a GlobalProperty
./his roll England:5 GM:4 --label "Edinburgh"   # Native VASSAL dice roll w/ 5-6 hits & highest die
./his chat "Public table talk"                  # Post to VASSAL Chatter
```

#### Multi-Agent Coordination (`--from` auto-detected)
```bash
./his react --trigger move --origin Brussels --dest Liege --leader \
  --announce "Charles V + 4 mercs moving Brussels -> Liege (1 CP)"
./his watch --card "Foul Weather" --actors France,Ottoman   # Private Response filter (or --off / --clear)
./his next "Built 2 mercs in Paris."                        # Action Phase baton handoff (--passed, --phase spring|dow)
./his send --to GM "[DONE] ..."                             # Direct tmux message (or Power <-> Power during Diplomacy / react)
./his diplomacy done                                        # Signal negotiations finished for early close
```

#### GM Lifecycle & Bookkeeping (`[GM]` only)
```bash
./his diplomacy open [--minutes 5]              # Open secret Diplomacy (chat_watcher auto-warns at 1:00 & closes at 0:00)
./his diplomacy close                           # Close secret Diplomacy manually
./his poll --to all --label "Winter 19.3" "Complete Winter returns and reply [DONE]."
./his deal-turn --dry-run                       # Auto-calculate Turn Card Draw (keys+rulers+mods) & preview
./his deal-turn                                 # Purge stray (D) cards & deal Turn Card Draw
./his deal Ottoman:5 Hapsburgs:7                # Manual card deal
./his transfer-random --from France --to Ottoman
./his purge-diplomacy                           # Strip stray 2P (D) cards from Cards -> Diplomacy Deck
./his deck send "Turn 3"                        # Send/shuffle decks
./his debate --zone English --target committed  # Resolve Theological Debate round
./his winter-check                              # Audit Rule 19.3 sea/unfortified/overstack violations
./his winter-cleanup --dry-run                  # Clear major alliances/piracy & add +1 capital regulars
./his audit-cards                               # Full card reconciliation
./his turn next                                 # Advance TurnTracker (already triggers End Turn!)
./his undo 1                                    # Undo 1..20 commands
./his save t3-action / ./his load t3-action     # Save/load saves/<name>.vsav checkpoints
./his dialogs respond --button OK               # Answer/dismiss a modal VASSAL dialog
./his memory --turn 3 --summary "..."           # End-of-turn turn-3.md barrier
./his reset --turn 4 --with-strategy            # Single-barrier pane reset + Turn 4 strategy.md update (after dealing T4 cards!)
./his strategy --turn 1 --summary "..."         # Standalone strategy.md update barrier
```

---

## Key References

- **Unified CLI:** [`./his`](his) (`./his --help`)
- **Rule Book:** [`README.md`](README.md) → [`rules/`](rules/)
- **Tables, Map & Cards:** [`rules/tables.md`](rules/tables.md), [`rules/map.md`](rules/map.md), [`rules/cards.md`](rules/cards.md)
- **Strategy Guides & Pitfalls:** [`player-aids/README.md`](player-aids/README.md) → [`player-aids/strategy/`](player-aids/strategy/)
- **Power Memory & Grand Strategy Guides:** [`vassal-bridge/guides/turn-memory.md`](vassal-bridge/guides/turn-memory.md), [`vassal-bridge/guides/strategy.md`](vassal-bridge/guides/strategy.md)
- **Internal VASSAL Bridge Reference (maintainer/debug only):** [`vassal-bridge/README.md`](vassal-bridge/README.md)
