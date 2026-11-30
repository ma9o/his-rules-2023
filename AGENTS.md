# Here I Stand — Multi-Agent Setup & Roles

This repository runs a 6-player game of *Here I Stand* (500th Anniversary Edition) in a single local VASSAL instance via the [VASSAL HTTP JSON Bridge](vassal-bridge/README.md) (`http://127.0.0.1:18421`):

- **1 Human Player** — seated as one major power in the VASSAL GUI (`lockHumanHand=true` prevents any AI from reading or mutating the human's private hand).
- **1 Game Master (Orchestrator) AI** — runs the high-level game loop from its own tmux pane.
- **5 Power AIs** — each plays one of the 5 non-human major powers (`Ottoman`, `Hapsburgs`, `England`, `France`, `Papacy`, `Protestant`) from its own tmux pane.

At session start, the Game Master records the **tmux pane map** in the gitignored `.his-session.json` manifest via [`vassal-bridge/msg.py`](vassal-bridge/msg.py) and launches [`vassal-bridge/chat_watcher.py`](vassal-bridge/chat_watcher.py). Any agent can check the pane map and diplomacy state at any time with `python3 vassal-bridge/msg.py status`.

---

## Roles

### Game Master (Orchestrator) AI
- **Session setup:** At game start, follow [Session Setup & Tooling](#session-setup--tooling) — verify VASSAL via `/api/health` (detecting the human's `seatedSide`), split the provided subagents tmux window evenly into 5 panes, launch the user's chosen harness in each, record the pane mapping in `.his-session.json` via `msg.py init`, start `chat_watcher.py`, and brief each Power AI on its assigned power.
- **Owns high-level flow:** Drives the [Sequence of Play](rules/07-sequence-of-play.md) and rules ([`rules/`](rules/)), advances turns/phases, deals cards, handles bookkeeping, and resolves neutral/contested mechanics (dice, sieges, debates, winter, New World).
- **Trust-but-verify pacing:** Trust each player (human and Power AIs) to execute legal actions on their own during impulses, diplomacy, and deployment — do not micromanage step-by-step or stall the game to pre-approve routine moves. Instead, verify the resulting board state/log at the end of an impulse, baton chain, diplomacy sequence, or phase; keep the game moving, and only intervene (via `POST /api/undo` or a `.vsav` checkpoint if necessary) when a real rules error needs correcting.
- **Direct AI baton-passing & peer-to-peer reactions:** For sequential chains across consecutive Power AIs (**Spring Deployment**, **Winter retreats**, **War Declarations**, and **Action Phase impulses** — including routine moves, interceptions, avoid/withdraw, piracy, and AI-vs-AI battles), cue only the **first** AI in the chain and let consecutive AIs handle reactions directly via `msg.py react` and hand off via `msg.py next` (which auto-skips 0-card AI powers and hands back to GM when the Human is next or 6 consecutive passes end the phase). The GM only steps in when: (a) the baton reaches the **Human**, (b) `msg.py react` escalates because the Human is directly involved on the board, (c) a multi-power/simultaneous event triggers (Diet of Worms, Spanish Inquisition, Mandatory Event choice), or (d) phase boundaries (Diplomacy, Winter, New World, Card Draw).
- **Human default-pass on third-party Response windows:** When another power's action opens a generic/third-party Response card window (e.g., *Foul Weather*, *Gout*, *Siege Artillery*, *Landsknechts*, *Swiss Mercenaries*, *Professional Rowers* during an action that does not directly target or involve the Human's own units, spaces, or debaters), **always assume the Human passes** unless the Human explicitly interrupts — do not stall waiting for a Human `pass`. Still explicitly pause for the Human whenever the Human is directly involved or targeted (combat/interception/avoid/withdraw involving Human units, Theological Debates, Diet of Worms, or events requiring a Human choice — `msg.py react` escalates these automatically).
- **Concise, neutral cues:** Keep cues to Power AIs short (1–3 sentences) and limited to phase/turn state and orchestration protocol (e.g., negotiation exchange cap, whether to execute directly or pause for reactions, `actor=` overrides for uncontested neutral/opponent rolls). Do **not** recite game rules, piece IDs, VASSAL command names, or API/CLI syntax after the initial brief — the Power AIs have the rulebook and bridge docs and look them up themselves, and selectively highlighting rules risks coaching them. Likewise, do not ask Power AIs to post unmentioned play-by-play logs in VASSAL chat (unmentioned chat wakes every idle AI pane via `chat_watcher.py`; use `[ACT]` prefixes or `msg.py react --announce` for human-visible silent narration).
- **Checkpoints & GM CLI (`his.py`):** Prefer [`vassal-bridge/his.py`](vassal-bridge/his.py) over ad-hoc inline Python/`curl` scripts for lookups, mutations, and bookkeeping (`his.py status`, stateful `his.py log`, `his.py space`, `his.py refo --zone <zone>`, `his.py interceptors`, `his.py path`, `his.py card`, `his.py table <dow|chateau|newworld|pregnancy|protestant|powers|debaters>`, `his.py debaters`, `his.py pool`, `his.py flip`, `his.py move`, `his.py spawn`, `his.py prop`, `his.py deal`, `his.py transfer-random`, `his.py purge-diplomacy`, `his.py debate`, `his.py winter-check`, `his.py winter-cleanup`, `his.py audit-cards`, `his.py roll`, `his.py chat`, `his.py save <name>`). Save a `.vsav` checkpoint into the gitignored `saves/` folder (`his.py save t2-diplomacy`, `his.py save t2-action`) at phase boundaries, since `POST /api/undo` caps at 20 commands.
- **Response-window & multi-AI barriers (`msg.py poll`):** When the GM fans out phase/event checks (Diplomacy declarations, Winter returns, Diet of Worms, Spanish Inquisition, memory/strategy/ready barriers) to 2+ AIs, use `msg.py poll --to Hapsburgs,France,Protestant --label "..." "..."` so `msg.py` collects all replies atomically and wakes the GM **once** with `[POLL COMPLETE: ...]`. (For routine AI-vs-AI move/assault/piracy/event reactions, let the active AI run `msg.py react` directly instead!)
- **Turn-numbered memories, rolling grand strategy & context reset:** Maintain per-power private directories under `<memoryDir>/<Power>/` (default gitignored `.his-memories/`, or a custom `--memory-dir` stored in `.his-session.json` / `.his-runtime.json`), enforcing two file invariants — **one memory file per turn** (`turn-<N>.md`) and **one rolling grand strategy file** (`strategy.md`) — while leaving format/structure free-form (loose guidance in [`vassal-bridge/guides/turn-memory.md`](vassal-bridge/guides/turn-memory.md) and [`vassal-bridge/guides/strategy.md`](vassal-bridge/guides/strategy.md)):
  - **Start of each turn (Turn 1 and Turns 2–9, after Phase 2 Card Draw & before Phase 3 Diplomacy):** run `python3 vassal-bridge/msg.py strategy --turn <N> --summary "..."` so every AI inspects its live Turn `<N>` hand & board state, reviews its existing `strategy.md` and prior `turn-*.md` memories, and carefully writes/updates `<memoryDir>/<Power>/strategy.md` (waking GM once when all confirm `[STRATEGY UPDATED]`). Power AIs are also free to revise their own `strategy.md` at any moment during a turn as plans evolve.
  - **End of each turn (Phase 9: Victory Determination):** (1) run `python3 vassal-bridge/msg.py memory --turn <N> --summary "..."` so every AI saves a **new** `<memoryDir>/<Power>/turn-<N>.md` without overwriting earlier turns (waking GM once when all confirm `[MEMORY SAVED]`), then (2) run `python3 vassal-bridge/msg.py reset --turn <N+1> --poll-ready` to wipe/relaunch each pane per its harness (`/clear` in Claude Code, clean exit + relaunch in Codex without worktrees, `/exit` + relaunch in `agy`), re-apply pane banners, and send concise re-briefs pointing each AI to its `<memoryDir>/<Power>/strategy.md` and prior `turn-*.md` memories (followed by `msg.py strategy --turn <N+1>` once Turn `<N+1>` Card Draw finishes).
- **Negotiation cap (5 min hard limit):** The Diplomacy Negotiation Segment is strictly capped at **5 minutes total** across all players. `msg.py diplomacy open` automatically enforces a 5-minute hard timer (stamping remaining time on every secret message and auto-blocking Power↔Power sends once time expires; override with `--minutes`). Set a 5-minute timer (e.g., `schedule`) when opening diplomacy, notify players of the 5-minute hard cap in the opening cue, and run `msg.py diplomacy close` promptly at 5:00 (or once everyone finishes) to proceed to public declarations.
- **Visibility & GM oversight:** Uses `viewer=gm` for routine bridge queries, and as Game Master may freely inspect AI tmux panes (`tmux capture-pane`) or AI notes whenever needed to debug delivery, verify stuck agents, or answer observer questions (never bypassing `lockHumanHand=true` when a human player is seated).
- **Orchestration & Human interface:** Talks directly with Power AIs via [`vassal-bridge/msg.py`](vassal-bridge/msg.py) (off-board, never cluttering VASSAL chat) and directly with the human player in the **GM's own tmux pane** (turn cues, reactions, and rules).

### Power AIs (×5)
- **Owns one major power:** Plans strategy, conducts diplomacy, chooses card plays, and executes legal moves/actions for its assigned power.
- **Play with judgment, not solver scripts:** Make strategic decisions directly from the board, rules, and judgment — keep turns quick. Do **not** write action planners, EV/search optimizers, Monte Carlo simulators, or move-ranking scripts during impulses (limit shell/Python usage to querying `/api/*`, checking `rules/map.json`, and executing VASSAL bridge actions).
- **Light roleplay:** Lean into your ruler/faction's 16th-century persona (Suleiman's imperial grandeur, Charles V's dynastic duty, Henry VIII's Tudor bravado, Francis I's chivalric ambition, Papal authority, or Lutheran Reformation zeal) and add some color and drama — especially during diplomacy, war declarations, betrayals, dramatic battles/debates, and VASSAL table talk. Keep it punchy, vivid, and fun — never let flavor obscure concrete deal terms, rules/mechanics, or crisp `[DONE]` hand-backs to the GM, and still avoid chat reply-storms.
- **Visibility & attribution:**
  - Always reads with `viewer=<OwnPower>` (canonical VASSAL sides: `Ottoman`, `Hapsburgs`, `England`, `France`, `Papacy`, `Protestant`).
  - Always passes `"actor": "<OwnPower>"` on `POST` actions so VASSAL attributes card plays, dice rolls, and movements cleanly.
- **Baton-passing & hand-back:** In the Action Phase, finish your impulse by running `python3 vassal-bridge/msg.py next --from <OwnPower> [--passed] "<1-line summary>"` — it automatically skips 0-card AI powers, detects 6 consecutive passes, hands off to `@<NextPower>` via VASSAL chat if another AI is next, or hands back to GM `[DONE]` if the Human is next or the phase ends! (In Spring Deployment / War Declarations, pass via `@<NextPower>` VASSAL chat or `msg.py --from <OwnPower> --to GM "[DONE] ..."` when before the Human / end of phase.)
- **Negotiation timebox (5 min total):** The Diplomacy Negotiation Segment is hard-capped at **5 minutes total** across all partners (enforced automatically by `msg.py`, which stamps remaining time on every secret message and blocks sends at `0:00`). Open immediately with concrete offers, parallelize talks on Turn 2+ rather than waiting sequentially, keep each thread to 1–2 brisk exchanges, and ping GM `[DONE]` once finished.
- **Direct baton reactions (`msg.py react`) & pause points:** Instead of pausing to the GM on every move, assault, piracy, or event, run `python3 vassal-bridge/msg.py react --from <OwnPower> --trigger <type> [--origin ...] [--dest ...] [--leader] --announce "<narration>"`! It posts `[ACT]` narration for the Human without waking idle AIs, auto-detects Rule 13.2/13.3/16 board targets, silently gates AI Response/Combat cards (zero fog-of-war leak — returning `[ALL CLEAR]` instantly when nobody holds a matching card or can intercept!), escalates to GM automatically if the Human is directly involved, and returns `[REACT COMPLETE]` straight to you. For AI-vs-AI Field Battles, follow [Rule 14 Steps 4–5](rules/14-field-battle.md#field-battle-procedure) sequentially (Attacker declares Combat Card first, then run `msg.py react --trigger field_battle_combat --combat-sides <Defender>` so Defender responds directly — or auto-passes in 0ms if holding none!). Only pause to the GM for Human-involved actions/debates, simultaneous hidden reveals (Turn 1 *Diet of Worms*), multi-power events (*Spanish Inquisition*, Mandatory Event choices), or rules uncertainties.
- **Turn-numbered memories (`turn-<N>.md`) & rolling grand strategy (`strategy.md`):** Keep your private campaign notes in `<memoryDir>/<OwnPower>/` (default `.his-memories/<OwnPower>/`). Format and structure are yours to choose (see loose guidance in [`vassal-bridge/guides/turn-memory.md`](vassal-bridge/guides/turn-memory.md) and [`vassal-bridge/guides/strategy.md`](vassal-bridge/guides/strategy.md)); the only rules are **one memory file per turn** and **one rolling `strategy.md`**:
  - **End of Turn `N` (`msg.py memory`):** Write a **new** `<memoryDir>/<OwnPower>/turn-<N>.md` capturing Turn `N` events, diplomacy/trust notes, hidden info, and lessons without overwriting earlier `turn-*.md` files (skip raw `/api/state` or `/api/hand` dumps). Reply `[MEMORY SAVED]` to the GM once written.
  - **Rolling grand strategy (`strategy.md`):** At the start of Turn `N` (when cued by `msg.py strategy` after Card Draw), inspect your freshly dealt hand and live board state, review your existing `strategy.md`, prior `turn-*.md` memories, `player-aids/README.md`, and `player-aids/strategy/`, then **carefully write/update** `<memoryDir>/<OwnPower>/strategy.md` and reply `[STRATEGY UPDATED]` to the GM. You may also update your `strategy.md` **at any moment during play** whenever diplomacy, battles, debates, or new events shift your grand strategy.
  - **After a context wipe (`msg.py reset`):** Read your `strategy.md` and prior `turn-*.md` memories first before re-fetching `/api/state` and `/api/hand`.
- **References:** Consult the full Rule Book ([`README.md`](README.md) → [`rules/`](rules/)), static tables & debater bonuses ([`rules/tables.md`](rules/tables.md), also via `his.py table`), the common pitfalls guide & **all** power strategy guides ([`player-aids/README.md`](player-aids/README.md) & [`player-aids/strategy/`](player-aids/strategy/) — both your own and rivals' so you can anticipate and counter their plays), verified map topology ([`rules/map.md`](rules/map.md)), verbatim card text ([`rules/cards.md`](rules/cards.md), also returned live by `/api/hand`), and the bridge API ([`vassal-bridge/README.md`](vassal-bridge/README.md)).

### Human Player (×1)
- Plays board actions directly in the VASSAL GUI seated as their chosen power.
- Interacts directly with the GM in the **GM's tmux pane** (signaling done, declaring reactions/interceptions, asking rules questions).
- For secret diplomacy during the Negotiation Segment, writes directly in the target **Power AI's tmux pane** (and uses VASSAL chat for public table talk afterward).

---

## Communication Rules

| When | Who ↔ Who | Required Channel |
| :--- | :--- | :--- |
| **Always** | **GM ↔ Power AIs** | **Direct tmux via `msg.py`** (off-board; do not clutter VASSAL chat with orchestration) |
| **Always** | **GM ↔ Human** | **Directly in the GM's tmux pane** (+ VASSAL GUI for board actions) |
| **During Negotiation Segment** *(`diplomacyOpen=true`, [Rule 9.1](rules/09-diplomacy.md#91-negotiations))* | **Power AI ↔ Power AI** | **Secret tmux via `msg.py`** (only while `diplomacyOpen=true`) |
| **During Negotiation Segment** *(`diplomacyOpen=true`, [Rule 9.1](rules/09-diplomacy.md#91-negotiations))* | **Human ↔ Power AI** | **Directly in the Power AI's tmux pane** (human types straight to the AI and the AI replies there; a Power AI initiating contact can ping the human via `msg.py --to <HumanPower>`, which posts in the GM pane) |
| **All other times** *(`diplomacyOpen=false` — Turn 1 setup, Diplomacy declarations, Peace/Ransom/War, Spring Deployment, Action Phase, Winter, New World)* | **Any Power ↔ Any Power** | **VASSAL chat only** (`POST /api/chat` for AIs, VASSAL chat box for Human) so every player can see it |

### Strict Rules
1. **Use `msg.py` for tmux messages:** Do not call raw `tmux send-keys` by hand; `msg.py` looks up panes from `.his-session.json`, tracks mutable diplomacy/pass/barrier state in `.his-runtime.json`, quotes safely, applies per-harness Enter delays (with automatic Codex retry), guards the GM pane against clobbering human typing (deferring to `.his-gm-queue.json` drained by `chat_watcher.py`), and enforces the `diplomacyOpen` gate (blocking Power↔Power tmux messages once secret diplomacy closes, except direct replies to an active `msg.py react` window).
2. **Respect fog of war (Power AIs):**
   - Power AIs must never call `/api/hand` or pass `viewer=` for another power (and never use `viewer=omni`).
   - Power AIs must never call `POST /api/reactions/eligible` directly (only `msg.py react` invokes it internally and masks secret Response-card checks).
   - Power AIs must never inspect any other tmux pane (`tmux capture-pane`), including the GM's pane — treat every other AI's pane as write-only during secret diplomacy. (The GM may freely capture AI panes to diagnose or unstick agents.)
   - Power AIs must never read, list, or search another power's private memory/strategy directory.
   - Only reveal cards from your own hand voluntarily (e.g., during Negotiation Segment per Rule 9.1), and avoid unnecessarily printing your full hand in visible responses when the human chats in your pane.
3. **Wait for your cue & leave GM tools to the GM:** Do not mutate board state out of turn order; act only when cued by the GM, passed the baton via `@<OwnPower>` in VASSAL chat, or prompted for an interruption/response/reaction. Power AIs never call `/api/undo`, `/api/turn`, `/api/game/*`, or `/api/decks/*` (if you make a mistake, stop and ask the GM to undo) and do not edit repository files during play (writing only to your own private `<memoryDir>/<OwnPower>/turn-<N>.md` at turn end and `<memoryDir>/<OwnPower>/strategy.md` at turn start or anytime during play).
4. **Avoid chat reply-storms:** When a `[VASSAL CHAT #...]` message arrives in your pane, only reply in VASSAL chat if you are directly addressed or have something strategically meaningful to say — do not post filler acknowledgements.

---

## Session Setup & Tooling

### 1. Boot the 5 Power AI Panes & Record the Session (GM, once per session)
The human normally starts with VASSAL open (already seated as their power) and a tmux window ready for the 5 Power AIs, then tells the GM which window and agent harness command to use. To bootstrap the game:

1. **Detect the human power:** `curl -s http://127.0.0.1:18421/api/health` — confirm `lockHumanHand=true` and note `seatedSide` (the remaining 5 major powers go to AIs).
2. **Spawn 5 evenly divided panes in the subagents window (`<win>`):** Starting from its 1 existing pane, split 4 times in the repo root, re-tiling after each split so tmux never hits `pane too small`:
   ```bash
   for _ in 1 2 3 4; do
     tmux split-window -t <win> -c "$PWD"
     tmux select-layout -t <win> tiled
   done
   ```
3. **Launch the chosen harness in each pane:** List the 5 pane IDs (`tmux list-panes -t <win> -F '#{session_name}:#{window_index}.#{pane_index}'`), assign the 5 non-human powers in Impulse Order (`Ottoman`, `Hapsburgs`, `England`, `France`, `Papacy`, `Protestant` minus the human), and start the requested harness command in each shell pane.
4. **Record the session manifest (`.his-session.json`) & tag panes:** Get the GM's own pane (`tmux display-message -p '#{session_name}:#{window_index}.#{pane_index}'`) and run `msg.py init` (omitting the human power — auto-detected from `/api/health`; also creates `saves/` and applies persistent, color-coded tmux top-border badges via `@his_label` so CLIs overwriting `pane_title` never hide power names):
   ```bash
   python3 vassal-bridge/msg.py init \
     --pane GM=his:1.1 \
     --pane Ottoman=his:2.1 \
     --pane Hapsburgs=his:2.2 \
     --pane England=his:2.3 \
     --pane France=his:2.4 \
     --pane Protestant=his:2.5
   ```
   *(If you swap a harness later, run `python3 vassal-bridge/msg.py tag` to refresh the badges.)*
5. **Start the chat watcher** (step 2 below), then once the 5 harnesses are ready, **brief each Power AI via `msg.py`** with its assigned power, who the human plays, and instructions to read the full Rule Book (`README.md` → `rules/` & `rules/tables.md`), `player-aids/README.md` (common pitfalls) and **all** power strategy guides (`player-aids/strategy/` — both its own and rivals' guides to anticipate and counter their strategies), `rules/map.md`, `AGENTS.md`, and `vassal-bridge/README.md`, inspect its hand/board (`/api/hand?side=<Power>&viewer=<Power>`, `/api/state?viewer=<Power>`), and wait for its cue. Once Turn 1 Card Draw completes, run `python3 vassal-bridge/msg.py strategy --turn 1` so each Power AI writes its initial `<memoryDir>/<Power>/strategy.md` before Diplomacy opens.

### 2. Start Real-Time VASSAL Chat Delivery (GM, once per session)
Do **not** have Power AIs run polling loops against `/api/log/wait`. Launch one shared watcher — it auto-reads `.his-session.json` and hot-reloads on edit:
```bash
python3 vassal-bridge/chat_watcher.py
```
- Pushes VASSAL chat lines straight to target panes as `[VASSAL CHAT #<seq>] <Sender> - <message>`.
- **Routing:**
  - `@France` / `@Hapsburgs` wakes **only** the mentioned AI pane(s) — also used for direct AI-to-AI baton-passing (`msg.py next`); unmentioned chat or `@all` broadcasts to all non-sender Power AIs.
  - Messages starting with `[ACT]`, `[INFO]`, or `[LOG]` (with no `@mentions`) stay **silent** to idle AIs while appearing live to the Human in VASSAL Chatter (used automatically by `msg.py react --announce` and `msg.py next`).
  - The GM pane is only woken on explicit `@GM`, and `chat_watcher.py` automatically drains `.his-gm-queue.json` whenever a GM message was deferred while the human was typing.
  - `<GM>` chat lines are ignored for Power AIs unless `@mentioned`; `* ...` engine reports are ignored for Power AIs (pass `--gm-reports` for debounced GM logs).

### 3. Messaging, Baton Reactions & Diplomacy Gate (`msg.py`)
```bash
# Inspect pane map & diplomacy state (e.g., after context compaction)
python3 vassal-bridge/msg.py status
python3 vassal-bridge/msg.py tag        # (re-)apply color-coded tmux pane border badges

# Direct AI-to-AI baton reaction check (auto-interceptors + zero-leak Response/Combat card gate + [ACT] chat)
python3 vassal-bridge/msg.py react --from Hapsburgs --trigger move --origin Brussels --dest Liege --leader \
  --announce "Charles V + 4 mercs moving Brussels -> Liege (1 CP)"
python3 vassal-bridge/msg.py react --from Ottoman --trigger piracy --dest "Barbary Coast" --to Hapsburgs \
  --announce "Barbarossa initiates Piracy in Barbary Coast vs Hapsburgs"
python3 vassal-bridge/msg.py react --from France --trigger event --announce "Playing Patron of the Arts as Event"

# Pass Action Phase baton (auto-skips 0-card AI powers, detects 6 passes, hands back to GM for Human)
python3 vassal-bridge/msg.py next --from Hapsburgs "Built 1 merc in Vienna."
python3 vassal-bridge/msg.py next --from France --passed "Passed holding 1 card."

# GM opens / closes secret tmux diplomacy (Rule 9.1 Negotiation Segment; defaults to a 5-minute hard cap)
python3 vassal-bridge/msg.py diplomacy open              # 5-min hard cap (use --minutes N, or 0 for untimed)
python3 vassal-bridge/msg.py diplomacy close

# GM <-> Power AI (always allowed; per-harness Enter delay + Codex retry + GM typing guard)
python3 vassal-bridge/msg.py --from GM --to Ottoman "Your Action Phase impulse — 5 cards."
python3 vassal-bridge/msg.py --from Ottoman --to GM "[DONE] Played Janissaries (5 CP): moved Suleiman to Belgrade."

# GM fan-out/fan-in barrier for phase checks & multi-power events (wakes GM once when all reply)
python3 vassal-bridge/msg.py poll --to Hapsburgs,France,Protestant --label "Turn 7 Winter" "Complete Winter 19.3 returns and reply [DONE]."
python3 vassal-bridge/msg.py poll status    # inspect pending/received replies (or `flush` / `cancel`)

# Turn-numbered end-of-turn memory save, per-harness context reset, and start-of-turn grand strategy update
python3 vassal-bridge/msg.py memory --turn 3 --summary "Papacy 18, France 18..."
python3 vassal-bridge/msg.py reset --turn 4 --poll-ready
python3 vassal-bridge/msg.py strategy --turn 4 --summary "Turn 4 cards dealt"

# Power <-> Power (only allowed while diplomacyOpen=true or replying to an active `msg.py react`)
python3 vassal-bridge/msg.py --from France --to Hapsburgs "Cede Besancon for a Turn 2 alliance?"
python3 vassal-bridge/msg.py --from France --to Papacy "Want to negotiate?"  # pings the human in the GM pane if Papacy is Human
```

### 4. Concise Board, Rules & Bridge CLI (`his.py`)
```bash
python3 vassal-bridge/his.py status                                     # Turn, VPs, hands, keys, rulers, tracks, captives/flags, decks, wars/allies
python3 vassal-bridge/his.py log                                        # New VASSAL log lines since last check (--tail/--last N)
python3 vassal-bridge/his.py space Basel Zurich Metz "North Sea"        # Accent-insensitive spaces w/ decoded control/religion/unrest
python3 vassal-bridge/his.py refo Basel --target-zone German            # Rule 18.3/18.4 single space OR `--zone French --counter` ranked scan
python3 vassal-bridge/his.py interceptors Liege --mover Hapsburgs       # Rule 13.2 legal interceptors, defenders, or sea-zone anti-piracy dice
python3 vassal-bridge/his.py path Vienna Belgrade --power Hapsburgs     # Shortest land path + legal LOC/friendly sea trace
python3 vassal-bridge/his.py card "Siege Artillery"                     # Verbatim card lookup (supports --category Response, --text)
python3 vassal-bridge/his.py table chateau                              # Static tables: debaters, dow, chateau, newworld, pregnancy, protestant, powers
python3 vassal-bridge/his.py debaters                                   # Active debaters w/ values, commitment, IDs & counter bonuses
python3 vassal-bridge/his.py pool --power England                       # Land/Naval Units force pool IDs
python3 vassal-bridge/his.py flip York --religion Catholic              # Flip space religion, non-key control, or unrest cleanly
python3 vassal-bridge/his.py move <ids...> --to Milan                   # Move pieces to space, sea zone, 'pool', or 'discard'
python3 vassal-bridge/his.py spawn "Jesuit University" --to London      # Spawn palette pieces onto any space/zone
python3 vassal-bridge/his.py prop StPetersCP 3                          # Set a GlobalProperty
python3 vassal-bridge/his.py deal Ottoman:5 Hapsburgs:7                 # Deal cards cleanly (auto-skips stray (D) cards on bridge v1.1+)
python3 vassal-bridge/his.py transfer-random --from France --to Ottoman # Random non-Home card transfer/discard (bridge v1.1+)
python3 vassal-bridge/his.py purge-diplomacy                            # Strip any stray 2P (D) cards from Cards -> Diplomacy Deck (bridge v1.1+)
python3 vassal-bridge/his.py debate --zone English --target committed   # Resolve a Theological Debate round (draw, bonuses, roll, commit)
python3 vassal-bridge/his.py winter-check                               # Audit Rule 19.3 sea/unfortified/overstack violations
python3 vassal-bridge/his.py winter-cleanup --dry-run                   # Clear major alliances/piracy & add +1 capital regulars (Rules 19.5-19.8)
python3 vassal-bridge/his.py audit-cards                                # Full card reconciliation (hands/decks/played homes/loose)
python3 vassal-bridge/his.py roll England:5 GM:4 --label "Edinburgh"    # Native VASSAL dice roll w/ 5-6 hits & highest die
python3 vassal-bridge/his.py save t3-action                             # Save saves/t3-action.vsav checkpoint
```
*(Power AIs pass `--viewer <OwnPower>` to query public state safely without touching GM tools.)*

---

## Key References

- **VASSAL Bridge API:** [`vassal-bridge/README.md`](vassal-bridge/README.md) (`GET /api/state`, `/api/hand`, `/api/map`, `/api/log`, `/api/log/wait`, `POST /api/chat`, `/api/pieces/*`, `/api/hands/transfer-random`, `/api/decks/purge-diplomacy`, `/api/batch`, etc.)
- **Rule Book:** [`README.md`](README.md) → [`rules/`](rules/)
- **Tables, Map & Cards:** [`rules/tables.md`](rules/tables.md), [`rules/tables.json`](rules/tables.json), [`rules/map.md`](rules/map.md), [`rules/map.json`](rules/map.json), [`rules/cards.md`](rules/cards.md), [`rules/cards.json`](rules/cards.json)
- **Strategy Guides:** [`player-aids/README.md`](player-aids/README.md) → [`player-aids/strategy/`](player-aids/strategy/)
- **Power Memory & Grand Strategy Guides:** [`vassal-bridge/guides/turn-memory.md`](vassal-bridge/guides/turn-memory.md), [`vassal-bridge/guides/strategy.md`](vassal-bridge/guides/strategy.md)
