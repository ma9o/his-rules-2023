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
- **Trust-but-verify pacing:** Trust each player (human and Power AIs) to execute legal actions on their own during impulses, diplomacy, and deployment — do not micromanage step-by-step or stall the game to pre-approve routine moves. Instead, verify the resulting board state/log at the end of an impulse, diplomacy sequence, or phase; keep the game moving, and only intervene (via `POST /api/undo` or a `.vsav` checkpoint if necessary) when a real rules error needs correcting.
- **Checkpoints:** Save a `.vsav` checkpoint into the gitignored `saves/` folder (`POST /api/game/save`, e.g. `saves/t2-diplomacy.vsav`, `saves/t2-action.vsav`) at phase boundaries, since `POST /api/undo` caps at 20 commands.
- **Negotiation cap:** Timebox or cap the Diplomacy Negotiation Segment (e.g., 2–3 exchanges or a short timer) and run `msg.py diplomacy close` before public declarations so AIs don't negotiate in tmux indefinitely.
- **Visibility:** Always queries the bridge with `viewer=gm` (public board state, global properties, chat log, and hand *counts* only — never private hands).
- **Orchestration & Human interface:** Talks directly with Power AIs via [`vassal-bridge/msg.py`](vassal-bridge/msg.py) (off-board, never cluttering VASSAL chat) and directly with the human player in the **GM's own tmux pane** (turn cues, reactions, and rules).

### Power AIs (×5)
- **Owns one major power:** Plans strategy, conducts diplomacy, chooses card plays, and executes legal moves/actions for its assigned power.
- **Visibility & attribution:**
  - Always reads with `viewer=<OwnPower>` (canonical VASSAL sides: `Ottoman`, `Hapsburgs`, `England`, `France`, `Papacy`, `Protestant`).
  - Always passes `"actor": "<OwnPower>"` on `POST` actions so VASSAL attributes card plays, dice rolls, and movements cleanly.
- **Impulse hand-back:** When finished with an impulse, Spring Deployment, or diplomacy step, notify the GM via `msg.py --from <OwnPower> --to GM "[DONE] <1-line summary>"`.
- **Contested pause points:** Execute routine CP/movement/reformation actions directly, **but** pause and ping the GM before rolling dice whenever another power has a reaction window (Interception, Avoid Battle, Withdraw into Fortification, Response/Combat cards, Theological Debates, or simultaneous Diet of Worms). For simultaneous hidden plays (Diet of Worms, Combat Cards), participating AI(s) commit their choice to the GM via `msg.py` first, then the human declares/plays theirs, then both reveal.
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
   - Only reveal cards from your own hand voluntarily (e.g., during Negotiation Segment per Rule 9.1), and avoid unnecessarily printing your full hand in visible responses when the human chats in your pane.
3. **Wait for your cue & leave GM tools to the GM:** Do not mutate board state out of turn order; act on your impulse or when prompted by the GM for an interruption/response/reaction. Power AIs never call `/api/undo`, `/api/turn`, `/api/game/*`, or `/api/decks/*` (if you make a mistake, stop and ask the GM to undo) and do not edit repository files during play.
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
3. **Label panes & launch the chosen harness:** List the 5 pane IDs (`tmux list-panes -t <win> -F '#{session_name}:#{window_index}.#{pane_index}'`), assign the 5 non-human powers in Impulse Order (`Ottoman`, `Hapsburgs`, `England`, `France`, `Papacy`, `Protestant` minus the human), set pane titles (`tmux select-pane -t <pane> -T <Power>`), and start the requested harness command in each shell pane.
4. **Record the session manifest (`.his-session.json`):** Get the GM's own pane (`tmux display-message -p '#{session_name}:#{window_index}.#{pane_index}'`) and run `msg.py init` (omitting the human power — auto-detected from `/api/health`; also creates `saves/`):
   ```bash
   python3 vassal-bridge/msg.py init \
     --pane GM=his:1.1 \
     --pane Ottoman=his:2.1 \
     --pane Hapsburgs=his:2.2 \
     --pane England=his:2.3 \
     --pane France=his:2.4 \
     --pane Protestant=his:2.5
   ```
5. **Start the chat watcher** (step 2 below), then once the 5 harnesses are ready, **brief each Power AI via `msg.py`** with its assigned power, who the human plays, and instructions to read its strategy guide (`player-aids/strategy/`), the Rule Book (`README.md` / `rules/`), `rules/map.md`, and `vassal-bridge/README.md`, inspect its hand/board (`/api/hand?side=<Power>&viewer=<Power>`, `/api/state?viewer=<Power>`), and wait for its cue.

### 2. Start Real-Time VASSAL Chat Delivery (GM, once per session)
Do **not** have Power AIs run polling loops against `/api/log/wait`. Launch one shared watcher — it auto-reads `.his-session.json` and hot-reloads on edit:
```bash
python3 vassal-bridge/chat_watcher.py
```
- Pushes VASSAL chat lines straight to target panes as `[VASSAL CHAT #<seq>] <Sender> - <message>`.
- **Routing:**
  - `@France` / `@Hapsburgs` wakes **only** the mentioned AI pane(s); unmentioned chat or `@all` broadcasts to all non-sender Power AIs. (Use `@Power` when replying to one opponent; check `/api/log` on your impulse for full table-talk context.)
  - The GM pane is only woken on explicit `@GM` (avoiding input collisions with the human in the GM pane; pass `--gm-all-chat` to override).
  - `<GM>` chat lines are ignored for Power AIs unless `@mentioned`; `* ...` engine reports are ignored for Power AIs (pass `--gm-reports` for debounced GM logs).

### 3. Messaging & Diplomacy Gate (`msg.py`)
```bash
# Inspect pane map & diplomacy state (e.g., after context compaction)
python3 vassal-bridge/msg.py status

# GM opens / closes secret tmux diplomacy (Rule 9.1 Negotiation Segment)
python3 vassal-bridge/msg.py diplomacy open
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
