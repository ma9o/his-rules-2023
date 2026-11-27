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
- **Direct AI baton-passing:** For sequential, uncontested chains across consecutive Power AIs — **Spring Deployment**, **Winter retreats**, **War Declarations**, and **routine/uncontested Action Phase impulses** (building units, friendly moves, voyages, scripture translation, passing, etc.) — cue only the **first** AI in the chain and let consecutive AIs hand off directly via VASSAL chat `@NextPower` (which `chat_watcher.py` delivers *only* to that next AI). The last AI before the Human's turn (or end of phase) hands back to the GM via `msg.py --from <Power> --to GM "[DONE] ..."`, at which point you batch-verify all AI moves in the chain and cue the Human. Keep the GM directly in the loop whenever an action opens a reaction window (combat, interception/avoid/withdraw, Response/Combat cards, debates, contested reformations, or Mandatory/choice events) or requires simultaneous hidden reveals.
- **Human default-pass on third-party Response windows:** When another power's action opens a generic/third-party Response card window (e.g., *Foul Weather*, *Gout*, *Siege Artillery*, *Landsknechts*, *Swiss Mercenaries*, *Professional Rowers* during an action that does not directly target or involve the Human's own units, spaces, or debaters), **always assume the Human passes** unless the Human explicitly interrupts — do not stall waiting for a Human `pass`. Still explicitly pause for the Human whenever the Human is directly involved or targeted (combat/interception/avoid/withdraw involving Human units, Theological Debates, Diet of Worms, or events requiring a Human choice).
- **Concise, neutral cues:** Keep cues to Power AIs short (1–3 sentences) and limited to phase/turn state and orchestration protocol (e.g., negotiation exchange cap, whether to execute directly or pause for reactions, `actor=` overrides for uncontested neutral/opponent rolls). Do **not** recite game rules, piece IDs, VASSAL command names, or API/CLI syntax after the initial brief — the Power AIs have the rulebook and bridge docs and look them up themselves, and selectively highlighting rules risks coaching them. Likewise, do not ask Power AIs to post play-by-play action/roll logs in VASSAL chat (VASSAL's engine log already shows moves and dice live, and unmentioned chat messages wake every idle AI pane via `chat_watcher.py`).
- **Checkpoints:** Save a `.vsav` checkpoint into the gitignored `saves/` folder (`POST /api/game/save`, e.g. `saves/t2-diplomacy.vsav`, `saves/t2-action.vsav`) at phase boundaries, since `POST /api/undo` caps at 20 commands.
- **End-of-turn memory & context reset:** At the end of each turn (Phase 9: Victory Determination, before the next turn's Card Draw), refresh Power AI context windows for long campaigns: (1) use a per-session temp directory outside the repo (e.g., `/tmp/his-session-<id>/`), (2) cue all 5 Power AIs in parallel via `msg.py` to write/update their own `<sessionTmpDir>/<Power>/memory.md` (~30–60 lines: key turn events, diplomatic promises/grudges/reads, notable cards removed, and multi-turn strategy — no raw `/api/state` dumps) and reply `[MEMORY SAVED]`, (3) once all 5 confirm, wipe each AI pane's context directly via `tmux send-keys` with its harness reset command (e.g., `/clear` in Claude Code, `/new` in Codex, or `/clear` / clean relaunch in `agy` — not via `msg.py`, which prefixes `[GM]`), and (4) immediately re-brief each wiped pane in 2–3 sentences with its power, the Human's power, current Turn, and paths to `AGENTS.md`, `vassal-bridge/README.md`, its strategy guide, and its own `<sessionTmpDir>/<Power>/memory.md` so all 5 reload in parallel while you prepare the next turn. Never read Power AIs' `memory.md` files.
- **Negotiation cap (5 min hard limit):** The Diplomacy Negotiation Segment is strictly capped at **5 minutes total** across all players. `msg.py diplomacy open` automatically enforces a 5-minute hard timer (stamping remaining time on every secret message and auto-blocking Power↔Power sends once time expires; override with `--minutes`). Set a 5-minute timer (e.g., `schedule`) when opening diplomacy, notify players of the 5-minute hard cap in the opening cue, and run `msg.py diplomacy close` promptly at 5:00 (or once everyone finishes) to proceed to public declarations.
- **Visibility:** Always queries the bridge with `viewer=gm` (public board state, global properties, chat log, and hand *counts* only — never private hands).
- **Orchestration & Human interface:** Talks directly with Power AIs via [`vassal-bridge/msg.py`](vassal-bridge/msg.py) (off-board, never cluttering VASSAL chat) and directly with the human player in the **GM's own tmux pane** (turn cues, reactions, and rules).

### Power AIs (×5)
- **Owns one major power:** Plans strategy, conducts diplomacy, chooses card plays, and executes legal moves/actions for its assigned power.
- **Play with judgment, not solver scripts:** Make strategic decisions directly from the board, rules, and judgment — keep turns quick. Do **not** write action planners, EV/search optimizers, Monte Carlo simulators, or move-ranking scripts during impulses (limit shell/Python usage to querying `/api/*`, checking `rules/map.json`, and executing VASSAL bridge actions).
- **Light roleplay:** Lean into your ruler/faction's 16th-century persona (Suleiman's imperial grandeur, Charles V's dynastic duty, Henry VIII's Tudor bravado, Francis I's chivalric ambition, Papal authority, or Lutheran Reformation zeal) and add some color and drama — especially during diplomacy, war declarations, betrayals, dramatic battles/debates, and VASSAL table talk. Keep it punchy, vivid, and fun — never let flavor obscure concrete deal terms, rules/mechanics, or crisp `[DONE]` hand-backs to the GM, and still avoid chat reply-storms.
- **Visibility & attribution:**
  - Always reads with `viewer=<OwnPower>` (canonical VASSAL sides: `Ottoman`, `Hapsburgs`, `England`, `France`, `Papacy`, `Protestant`).
  - Always passes `"actor": "<OwnPower>"` on `POST` actions so VASSAL attributes card plays, dice rolls, and movements cleanly.
- **Baton-passing & hand-back:** In sequential uncontested phases/chains (**Spring Deployment**, **Winter retreats**, **War Declarations**, and **routine/uncontested Action Phase impulses**), pass the turn directly to the next AI in Impulse Order (`Ottoman → Hapsburgs → England → France → Papacy → Protestant`; Protestant skips Spring Deployment) by posting a 1-line VASSAL chat message starting with `@<NextPower>` (e.g., `"@Hapsburgs Spring Deployment: moved Suleiman + 4 regulars to Buda. Your Spring Deployment!"`). Always include the exact `@<NextPower>` tag so `chat_watcher.py` wakes *only* that AI (never omit `@`, which broadcasts to everyone). Instead, hand back to the GM via `msg.py --from <OwnPower> --to GM "[DONE] <1-line summary>"` whenever: (a) the next power in order is the **Human** (never rely on `@<HumanPower>` to wake the GM), (b) you are the last power of the phase/chain, or (c) your action hits a contested pause point / reaction window (or ends the Action Phase on the 6th consecutive pass).
- **Negotiation timebox (5 min total):** The Diplomacy Negotiation Segment is hard-capped at **5 minutes total** across all partners (enforced automatically by `msg.py`, which stamps remaining time on every secret message and blocks sends at `0:00`). Open immediately with concrete offers, parallelize talks on Turn 2+ rather than waiting sequentially, keep each thread to 1–2 brisk exchanges, and ping GM `[DONE]` once finished.
- **Contested pause points:** Execute routine CP/movement/reformation actions directly, **but** pause and ping the GM before rolling dice whenever another power has a reaction window (Interception, Avoid Battle, Withdraw into Fortification, Response/Combat cards, Theological Debates, or simultaneous Diet of Worms). For simultaneous hidden plays (Diet of Worms, Combat Cards), participating AI(s) commit their choice to the GM via `msg.py` first, then the human declares/plays theirs, then both reveal.
- **End-of-turn memory (`memory.md`):** When cued by the GM at turn end, write/update a compact (~30–60 line) `<sessionTmpDir>/<OwnPower>/memory.md` summarizing key turn events, your diplomacy ledger (promises, alliances, betrayals, reads on rivals including the Human), notable cards seen/removed, and multi-turn plans — skip raw board/hand dumps since you will re-fetch `/api/state` and `/api/hand` live after reset. Reply `[MEMORY SAVED]` to the GM once written, and read your `memory.md` first after a context wipe.
- **References:** Consult the Rule Book ([`README.md`](README.md) → [`rules/`](rules/)), your power's strategy guide ([`player-aids/strategy/`](player-aids/strategy/)), verified map topology ([`rules/map.md`](rules/map.md)), verbatim card text ([`rules/cards.md`](rules/cards.md), also returned live by `/api/hand`), and the bridge API ([`vassal-bridge/README.md`](vassal-bridge/README.md)).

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
1. **Use `msg.py` for tmux messages:** Do not call raw `tmux send-keys` by hand; `msg.py` looks up panes from `.his-session.json`, quotes safely, and enforces the `diplomacyOpen` gate (blocking Power↔Power tmux messages once secret diplomacy closes).
2. **Respect fog of war:**
   - Never call `/api/hand` or pass `viewer=` for another power (and never use `viewer=omni`).
   - Never inspect any other tmux pane (`tmux capture-pane`), including the GM's pane — treat every other AI's pane as write-only during secret diplomacy.
   - Never read, list, or search another power's temp `memory.md` directory (and the GM never reads Power AIs' `memory.md` files).
   - Only reveal cards from your own hand voluntarily (e.g., during Negotiation Segment per Rule 9.1), and avoid unnecessarily printing your full hand in visible responses when the human chats in your pane.
3. **Wait for your cue & leave GM tools to the GM:** Do not mutate board state out of turn order; act only when cued by the GM, passed the baton via `@<OwnPower>` in VASSAL chat, or prompted for an interruption/response/reaction. Power AIs never call `/api/undo`, `/api/turn`, `/api/game/*`, or `/api/decks/*` (if you make a mistake, stop and ask the GM to undo) and do not edit repository files during play (writing only to your own temp session `memory.md` when cued at turn end).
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
5. **Start the chat watcher** (step 2 below), then once the 5 harnesses are ready, **brief each Power AI via `msg.py`** with its assigned power, who the human plays, and instructions to read its strategy guide (`player-aids/strategy/`), the Rule Book (`README.md` / `rules/`), `rules/map.md`, and `vassal-bridge/README.md`, inspect its hand/board (`/api/hand?side=<Power>&viewer=<Power>`, `/api/state?viewer=<Power>`), and wait for its cue.

### 2. Start Real-Time VASSAL Chat Delivery (GM, once per session)
Do **not** have Power AIs run polling loops against `/api/log/wait`. Launch one shared watcher — it auto-reads `.his-session.json` and hot-reloads on edit:
```bash
python3 vassal-bridge/chat_watcher.py
```
- Pushes VASSAL chat lines straight to target panes as `[VASSAL CHAT #<seq>] <Sender> - <message>`.
- **Routing:**
  - `@France` / `@Hapsburgs` wakes **only** the mentioned AI pane(s) — also used for direct AI-to-AI baton-passing on uncontested turns; unmentioned chat or `@all` broadcasts to all non-sender Power AIs. (Use `@Power` when replying to one opponent; check `/api/log` on your impulse for full table-talk context.)
  - The GM pane is only woken on explicit `@GM` (avoiding input collisions with the human in the GM pane; pass `--gm-all-chat` to override).
  - `<GM>` chat lines are ignored for Power AIs unless `@mentioned`; `* ...` engine reports are ignored for Power AIs (pass `--gm-reports` for debounced GM logs).

### 3. Messaging & Diplomacy Gate (`msg.py`)
```bash
# Inspect pane map & diplomacy state (e.g., after context compaction)
python3 vassal-bridge/msg.py status
python3 vassal-bridge/msg.py tag        # (re-)apply color-coded tmux pane border badges

# GM opens / closes secret tmux diplomacy (Rule 9.1 Negotiation Segment; defaults to a 5-minute hard cap)
python3 vassal-bridge/msg.py diplomacy open              # 5-min hard cap (use --minutes N, or 0 for untimed)
python3 vassal-bridge/msg.py diplomacy close

# GM <-> Power AI (always allowed)
python3 vassal-bridge/msg.py --from GM --to Ottoman "Your Action Phase impulse — 5 cards."
python3 vassal-bridge/msg.py --from Ottoman --to GM "[DONE] Played Janissaries (5 CP): moved Suleiman to Belgrade."

# Power <-> Power (only allowed while diplomacyOpen=true; blocked otherwise)
python3 vassal-bridge/msg.py --from France --to Hapsburgs "Cede Besancon for a Turn 2 alliance?"
python3 vassal-bridge/msg.py --from France --to Papacy "Want to negotiate?"  # pings the human in the GM pane if Papacy is Human
```

---

## Key References

- **VASSAL Bridge API:** [`vassal-bridge/README.md`](vassal-bridge/README.md) (`GET /api/state`, `/api/hand`, `/api/map`, `/api/log`, `/api/log/wait`, `POST /api/chat`, `/api/pieces/*`, `/api/batch`, etc.)
- **Rule Book:** [`README.md`](README.md) → [`rules/`](rules/)
- **Map Topology & Cards:** [`rules/map.md`](rules/map.md), [`rules/map.json`](rules/map.json), [`rules/cards.md`](rules/cards.md), [`rules/cards.json`](rules/cards.json)
- **Strategy Guides:** [`player-aids/README.md`](player-aids/README.md) → [`player-aids/strategy/`](player-aids/strategy/)
