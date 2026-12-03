# VASSAL HTTP JSON Bridge (`.vmdx`)

A lightweight, zero-dependency VASSAL extension that runs a local loopback HTTP JSON API (`http://127.0.0.1:18421`) inside VASSAL so external AI agents (a **Game Master AI** + **Power AIs**) can inspect board state with per-power fog-of-war and execute native VASSAL commands alongside a human player.

Tested against **VASSAL 3.8.2** and **Here I Stand (500th Anniversary Edition) 3.5.0**.

---

## Build, Install & Hot Reload

Requires OpenJDK 17+ (`javac`) and VASSAL installed at `/Applications/VASSAL.app` (override with `VENGINE_JAR=...`).

```bash
# Build dist/vassal-http-bridge.vmdx
./build.sh

# Build AND install directly into a module's _ext/ folder
./build.sh --install ~/Downloads/Here_I_Stand_500th_3.5.0.vmod

# Build AND hot-reload a running VASSAL instance live (no VASSAL restart, keeps port & logSeq)
./build.sh --reload

# Build, install to _ext/, AND hot-reload live
./build.sh --install ~/Downloads/Here_I_Stand_500th_3.5.0.vmod --reload
```

**Hot-reload architecture (v1.2+):**
- Only `vassalbridge.HttpBridgeExtension` lives at the root of the `.vmdx` (a permanent 1-file shell holding the loopback `ServerSocket`, thread pool, and JDK-typed `sharedState`).
- All implementation classes (`MiniHttpServer`, `Json`, `ChatLogMonitor`, `BridgeService`, `PieceSerializer`, `HisCardRules`, `HisQuirkPatcher`, `BridgeBootstrap`) are packaged under `impl/` inside the same `.vmdx` and loaded via an in-memory child `ClassLoader`.
- `POST /api/bridge/reload` (or overwriting the watched `.vmdx` on disk, which auto-reloads on the next accepted socket as an unbrickable failsafe) atomically swaps in the new implementation while keeping port `18421` bound, preserving `logSeq`/chatter history, and cleanly detaching/reattaching Swing & VASSAL listeners. Only edits to `HttpBridgeExtension.java` itself require restarting VASSAL.

To enable it on an already-open game:
1. Save your current game in VASSAL (`File → Save Game…` as a `.vsav`).
2. Run `./build.sh --install /path/to/Here_I_Stand_500th_3.5.0.vmod` (or in VASSAL Module Manager, right-click the module → **Add Extension…** and pick `dist/vassal-http-bridge.vmdx`).
3. Reopen the module and load your `.vsav` seated as your power.
4. You'll see `* HTTP Bridge v1.2.0 listening on http://127.0.0.1:18421 (hotReloadable=true)` in VASSAL's chat log.

### Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `VASSAL_BRIDGE_PORT` | `18421` | Loopback port (`127.0.0.1` only). |
| `VASSAL_BRIDGE_VMDX` | *(auto-discovered)* | Optional path to a `.vmdx` archive or compiled `impl/` classes directory to load/watch instead of the installed `_ext/` `.vmdx`. |

---

## Visibility / Fog-of-War Model

Designed for **1 human + 1 Game Master AI + 5 Power AIs** in a single local VASSAL window:

- The human sits as their power in VASSAL's GUI (so VASSAL hides the 5 AI hands from the human).
- Every read endpoint takes `?viewer=<role>` (default `public`):
  - `viewer=public` or `viewer=observer`: all public maps, global properties, turn, chat log, hand **counts**, and public discard/removed piles. **Never reveals any private hand or face-down deck.**
  - `viewer=gm`: all public state plus all private `PlayerHand` maps (for GM bookkeeping, card play, and inspection; face-down draw decks remain opaque).
  - `viewer=<Power>` (`Ottoman`, `Hapsburgs`, `England`, `France`, `Papacy`, `Protestant`): public state + **only** that power's `PlayerHand`.
  - `viewer=omni`: full omniscient state including face-down decks (blocked by `./his` CLI guardrails).
- Every action (`POST`) accepts `"actor": "<Power>"` (or `"GM"`). When `"actor"` is a VASSAL side, VASSAL's own chat/dice/card-play reports attribute the action to that power (e.g., `* France plays Cloth Prices Fluctuate for 3 CP.`, `** Ottoman rolls 2 d6: 5,3`) without changing the human's seated side in the UI.

---

## HTTP JSON API Reference

All responses are JSON with `"ok": true` (or `"ok": false, "error": "..."`).  
Action endpoints automatically return `newLogLines` (chat/dice/report lines produced by that action) and the updated `logSeq`.

### Read Endpoints (`GET`)

#### `GET /api/health`
Bridge status, `bridgeVersion`, `hotReloadable`, `reloadCount`, `vmdxPath`, VASSAL/module versions, `gameStarted`, `seatedSide`, `sides`, `turn`, `logSeq`, and public fog-of-war-safe `handCounts` (`{side -> count}`).

#### `GET /api/meta?includeRegions=false`
Module catalog: all maps (with zones, decks, and optionally all named regions), dice buttons, `GlobalKeyCommand` / `MultiActionButton` names, and spawnable `PieceWindow` palette slots.

#### `GET /api/state?viewer=gm&maps=Map,Religion&includeCommands=false&allProps=false&groupByLocation=false`
Full filtered game snapshot: `turn`, `globalProperties` (VPs, Protestant spaces, St. Peter's, Bibles, excommunications, discoveries, etc.), `hands` (counts for all powers; card details only for `viewer`'s own hand), `decks`, and `maps` (each with flat `pieces` as the primary list; pass `groupByLocation=true` to also include `byLocation`).

#### `GET /api/map?name=Map&viewer=gm&locations=Basel,Zurich,Metz&zone=&search=&includeCommands=false&groupByLocation=false`
Inspect a single map (`Map`, `Power Cards`, `Religion`, `Land/Naval Units`, `Cards`, `VP`, `Removed Pieces`) with optional filters (`location` or comma-separated `locations`, `zone`, and `search` are case- and accent-insensitive). Returns flat `pieces` by default (`groupByLocation=true` adds `byLocation`). Squadrons/corsairs include readable `displayName` (from `ShipType`); HIS space control/religion/unrest decoding is owned by [`his_cli/domain/`](his_cli/domain/) (re-exported via [`board.py`](board.py)) + [`../rules/map.json`](../rules/map.json).

#### `GET /api/hand?side=France&viewer=France`
Inspect a power's private hand, including each card's properties (`CP`, `Home`, `Card`), auto-extracted verbatim `cardText` (from the card's `.svg` inside the `.vmod`), and enabled right-click commands (`Play for CP`, `Play as Event`, `Play as Combat Card`, `Play as Response`, `Play Mandatory Event`, `Give to ...`).

#### `GET /api/piece?id=<pieceId>&viewer=gm`
Full inspection of a single piece, including all properties, `cardText` (for cards), and currently enabled right-click `commands`.

#### `GET /api/locations?map=Map&search=cordoba`
List named regions and zones on a map with `(x, y)` coordinates. Accent/case insensitive (`cordoba` matches `Córdoba`).

#### `GET /api/screenshot?map=Map&region=Vienna&width=1200&height=900&maxSize=1600&viewer=gm`
Render a crisp PNG directly from VASSAL's map renderer (enforces per-viewer fog-of-war — returns `403` on unauthorized private hands).
- Omit `region`/`zone`/`x`+`y` to capture the full map scaled to fit `maxSize`.
- Pass `saveTo=/tmp/vienna.png` to write the PNG to disk and receive JSON metadata (`{ ok, path, width, height, bytes, mapCrop }`) instead of raw PNG bytes.

#### `GET /api/log?since=0&limit=200`
Read chronological chat, dice, card-play, and game-report lines captured from VASSAL's Chatter.

#### `GET /api/log/wait?since=<seq>&timeoutMs=25000&limit=200`
Long-poll until at least one new log entry arrives after `since` (ideal for the GM waiting on the human player's move in VASSAL).

> **Agent Interface — Unified `./his` CLI & Supervisor:**
> Power AIs and the Game Master interact **exclusively via [`../his`](../his)** (never raw `curl` against this HTTP API directly; this HTTP JSON API is the internal driver for `./his` and `chat_watcher.py`):
> - [`../his`](../his) (`./his --help`, backed by [`his.py`](his.py) + [`his_cli/`](his_cli/) [`commands/`, `domain/`, `infra/`] + [`board.py`](board.py) / [`bridge_common.py`](bridge_common.py) facades): single unified CLI (role-scoped `--help`, token-diet output) covering all queries (`sitrep [--compact | --turn-start | --full-hand]`, `forces`, `hand [--ids]`, `status`, per-role `log [--audit]`, `space`, `spaces`, `reach`, `spring-targets`, `refo [--roll]`, `interceptors`, `path`, `vp-audit`, `winter-check`, `audit-cards`, `new-world`, `card`, `discards`, `table [leaders]`, `debaters`, `pool`, `piece`, `dialogs`, `meta`, `screenshot`), rules-aware board actions with audited `--override "<reason>"` / `--free` / `--mod` / `--actor` overrides (`play [--dow --react --announce]`, `deploy [--winter]`, `march [--flip --react]`, `transport`, `sail [--units --react]`, `build`, `intercept`, `avoid`, `retreat`, `battle`, `assault`, `piracy`, `debate [--draw|--resolve]`, `jesuit`, `debater`, `chateau`, `pregnancy`, `diplo-mark`, `activate-minor`, `track`, `draw`, `retrieve`, `transfer-random`, `deck`, `adjust`, `flip`, `leader`, `dialogs respond`, `undo`, `chat`, `sort-stacks`/`tidy`, plus raw VASSAL primitives via `--all-commands`), GM session/turn lifecycle (`deal`, `deal-turn`, `turn-advance`, `purge-diplomacy`, `winter-cleanup`, `turn`, `save`, `load`, rolling auto-checkpoints), and multi-agent tmux orchestration (`session`, `init [--on-deck]`, `tag`, `bootstrap [--on-deck]`, `send`, `diplomacy`, `poll`, `react [--route]`, `respond`, `watch`, `next [--passed]`, `flush-gm`, `memory`, `strategy`, `reset`). Auto-detects caller identity via `HIS_ROLE` / `$TMUX_PANE`, enforces fog-of-war (including `spawn` & `batch`) + sender identity, and reserves session/turn-lifecycle administration for GM.
> - [`./chat_watcher.py`](chat_watcher.py) (`python3 vassal-bridge/chat_watcher.py --help`): real-time VASSAL Chatter router (leading-`@Power` baton routing) + self-healing session supervisor (Diplomacy countdown & auto-close, GM & Diplomacy AI typing-guard queue draining, active-turn & stuck-barrier dropped-Enter watchdog, `/api/dialogs` modal popup alerts, and fast-path Human `/done` `/pass` baton handoffs). See [`../AGENTS.md`](../AGENTS.md).

---

### Action Endpoints (`POST`, JSON body)

#### `POST /api/pieces/move`
Move one or more pieces to a named `region`/`location`, `zone`, `deck`, `PlayerHand`, or `(x, y)` coordinate.
```bash
curl -s -X POST http://127.0.0.1:18421/api/pieces/move \
  -H 'Content-Type: application/json' \
  -d '{"pieceId":"1743618673639","map":"Map","region":"Buda","actor":"Hapsburgs"}'
```
Supports `"pieceIds": ["...", "..."]`, `"deck": "Discard Pile"`, `"snap": true`, `"report": true`.

#### `POST /api/pieces/command`
Invoke a right-click menu action (or named keystroke) on one or more pieces. Discover available command names via `/api/piece`, `/api/hand`, or `?includeCommands=true`.
```bash
curl -s -X POST http://127.0.0.1:18421/api/pieces/command \
  -H 'Content-Type: application/json' \
  -d '{"pieceId":"1743618673190","command":"Play for CP","actor":"France"}'
```

#### `POST /api/pieces/spawn`
Clone a piece from a `PieceWindow` palette (`Pieces` or `HCMs/Leaders`, e.g. `Fortress`, `At War`, `Allied`, `Jesuit University`, `Pirate Haven`, `Dragut`, `Henry II`) onto a map location. Enforces `"viewer"` fog-of-war (rejects spawning into rival private `PlayerHand` maps with HTTP `403`).
```bash
curl -s -X POST http://127.0.0.1:18421/api/pieces/spawn \
  -H 'Content-Type: application/json' \
  -d '{"slot":"Fortress","map":"Map","region":"Paris","actor":"France"}'
```

#### `POST /api/pieces/delete`
Delete one or more pieces (`pieceId` or `pieceIds`).

#### `POST /api/decks/draw`
Draw `count` cards from a `DrawPile` (respects `shuffleOption="Always"` randomness and `drawFaceUp` unmasking). Card identities are automatically redacted if the caller cannot view the destination hand.
```bash
curl -s -X POST http://127.0.0.1:18421/api/decks/draw \
  -H 'Content-Type: application/json' \
  -d '{"deck":"Cards","count":4,"toSide":"Ottoman","actor":"GM"}'
```

#### `POST /api/decks/shuffle`
Shuffle a deck: `{"deck":"Cards","actor":"GM"}`.

#### `POST /api/decks/send`
Bulk-send all cards from a deck to its configured reshuffle target (e.g. `Turn 3` → `Cards`, `Discard Pile` → `Cards`, `Diplomacy Discard Pile` → `Diplomacy Deck`) or an explicit `"toDeck"`. Refuses sending 2-player Diplomacy decks (`Add Turn After SL`, `Diplomacy Deck`, `Diplomacy Discard Pile`) into `Cards` unless `"force": true` is explicitly passed:
```bash
curl -s -X POST http://127.0.0.1:18421/api/decks/send \
  -H 'Content-Type: application/json' \
  -d '{"deck":"Turn 3","actor":"GM"}'
```

#### `POST /api/decks/purge-diplomacy` *(v1.1+)*
Fog-of-war-safe server-side cleanup: scans `Cards` (default) for any stray 2-player `(D)` Diplomacy cards (`#201`–`#219`), returns them to `Diplomacy Deck`, and reshuffles `Cards` without revealing card identities. (`POST /api/decks/draw` from `Cards` into a `PlayerHand` also auto-purges any stray `(D)` cards before drawing.)

#### `POST /api/hands/transfer-random` *(v1.1+)*
Uniformly picks `count` (default `1`) random card(s) from a `PlayerHand` (`fromSide`, excluding Home Cards by default and optionally Mandatory Events via `"excludeMandatory": true`) and moves them cleanly to `toSide` (redacted response) or `toDeck` (e.g. `"Discard Pile"`, returning revealed discarded card name & CP).

#### `POST /api/reactions/eligible` *(v1.1+, internal to `./his react`)*
Fog-of-war-safe server-side Response/Combat card gate used internally by `./his react`. Checks `PlayerHand` maps internally for cards matching `trigger` (`move`, `assault`, `assault_post`, `piracy`, `naval_move`, `naval_combat`, `field_battle_step1`, `field_battle_combat`, `event`, `papal_bull_cranmer`, etc.) — respecting live board facts (`hasMercs`, `hasHapsburgRegulars3`, `threatenedSides`, `defenderSides`, `checkMercResponses`, Luther-alive check) and private per-side muted cards (`excludeCardsBySide` from `./his watch`). Returns only `eligibleSides` — never card names, IDs, or counts. LLMs must not call this endpoint directly; use `./his react`.

#### `GET /api/dialogs` & `POST /api/dialogs/respond` *(v1.2+)*
Inspect showing Swing `JDialog` popups (`title`, `modal`, `texts`, `buttons`, `combos`, `inputCount`) and click a button (`{"button":"OK"}`), select a combo item (`{"select":"..."}`), type input (`{"text":"..."}`), or dismiss (`{"dismiss":true}`). Exposed to the GM via `./his dialogs` and monitored automatically by `chat_watcher.py`.

#### `POST /api/undo`
Undo the last `count` (`1..20`, default `1`) logged VASSAL commands cleanly:
```bash
curl -s -X POST http://127.0.0.1:18421/api/undo \
  -H 'Content-Type: application/json' \
  -d '{"count":1}'
```

#### `POST /api/dice/roll`
Roll native VASSAL dice. Pass `"button": "3d6"` or `"count": N` (`1..50`, automatically split across `7d6`..`1d6` without triggering modal dialogs), plus optional `"label"`.
```bash
curl -s -X POST http://127.0.0.1:18421/api/dice/roll \
  -H 'Content-Type: application/json' \
  -d '{"count":9,"label":"Field Battle at Pavia","actor":"France"}'
```

#### `POST /api/buttons/trigger`
Trigger any module or map `GlobalKeyCommand` or `MultiActionButton` (list all via `GET /api/meta`).
```bash
# Deal 4 cards to France
curl -s -X POST http://127.0.0.1:18421/api/buttons/trigger \
  -H 'Content-Type: application/json' \
  -d '{"name":"Deal F 4","actor":"GM"}'

# Pick random uncommitted Papal debater on Religion map
curl -s -X POST http://127.0.0.1:18421/api/buttons/trigger \
  -H 'Content-Type: application/json' \
  -d '{"name":"Papal Unc","map":"Religion","actor":"GM"}'

# Discard 1 random card from France's hand
curl -s -X POST http://127.0.0.1:18421/api/buttons/trigger \
  -H 'Content-Type: application/json' \
  -d '{"name":"Discard Random Card","map":"France","actor":"France"}'
```

#### `POST /api/turn`
Advance, retreat, or set the `TurnTracker`: `{"action":"next","actor":"GM"}` (in *Here I Stand*, advancing the turn automatically triggers Turn setup events like Zwingli / new debaters / reshuffling).

#### `POST /api/properties/set`
Set a `GlobalProperty` (e.g. `StPetersCP`, `OttomanVP`): `{"name":"StPetersCP","value":"3","actor":"Papacy"}`.

#### `POST /api/chat`
Post a chat message into VASSAL's Chatter window (visible to the human player and recorded in `/api/log`):
```bash
curl -s -X POST http://127.0.0.1:18421/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"actor":"GM","message":"Action Phase — France impulse."}'
```

#### `POST /api/game/save` & `POST /api/game/load`
Save or load `.vsav` checkpoints non-interactively (suppresses modal comment/wizard prompts):
```bash
curl -s -X POST http://127.0.0.1:18421/api/game/save \
  -H 'Content-Type: application/json' \
  -d '{"path":"/tmp/turn2-start.vsav"}'

curl -s -X POST http://127.0.0.1:18421/api/game/load \
  -H 'Content-Type: application/json' \
  -d '{"path":"/tmp/turn2-start.vsav","side":"Papacy"}'
```

#### `POST /api/bridge/reload` *(v1.2+)*
Hot-reload all `impl/` classes (`MiniHttpServer`, `Json`, `ChatLogMonitor`, `BridgeService`, `PieceSerializer`, `HisCardRules`, `HisQuirkPatcher`) live from a `.vmdx` archive (or directory) without dropping port `18421` or resetting `logSeq`:
```bash
curl -s -X POST http://127.0.0.1:18421/api/bridge/reload \
  -H 'Content-Type: application/json' \
  -d '{"path":"/abs/path/to/vassal-http-bridge.vmdx"}'
```
Omit `"path"` (or pass `{}`) to reload from the currently watched `.vmdx`.

#### `POST /api/batch`
Run a list of actions sequentially in a single EDT transaction (`op`: `move`, `command`, `spawn`, `delete`, `draw`, `shuffle`, `sendDeck`, `undo`, `roll`/`dice`, `button`, `turn`, `property`, `chat`). Accepts top-level `"viewer"` and propagates it to every step, blocking non-GM callers from widening `"viewer"` inside individual actions (HTTP `403`).
```bash
curl -s -X POST http://127.0.0.1:18421/api/batch \
  -H 'Content-Type: application/json' \
  -d '{
    "actor": "Ottoman",
    "actions": [
      {"op": "chat", "message": "Ottoman activates Suleiman in Constantinople."},
      {"op": "move", "pieceId": "...", "map": "Map", "region": "Edirne"},
      {"op": "roll", "count": 2}
    ]
  }'
```

---

## *Here I Stand* Module Notes for AIs

- **Recruiting units:** Force pool counters live as pieces on the `Land/Naval Units` map—move them from `Land/Naval Units` to a space on `Map`.
- **Space Control & Religion markers on `Map`:**
  - **Key markers** (`basicName` like `"Hapsburg Key"`, `"French Key"`): `properties.Religion` is `"1"` (Catholic) or `"2"` (Protestant); `properties.Unrest` is `"0"` or `"1"`.
  - **Regular space hex markers**: `properties.Status` encodes both controller and religion:
    - `1`–`7` = Catholic (`1` Ottoman, `2` Hapsburg, `3` England, `4` France, `5` Papacy, `6` Protestant, `7` Independent)
    - `11`–`17` = Protestant (`11` Ottoman, `12` Hapsburg, `13` England, `14` France, `15` Papacy, `16` Protestant, `17` Independent)
  - Right-click commands (`POST /api/pieces/command`) flip control/religion/unrest and automatically update global counters (`ProtestantSpaces`, `ProtEngSpaces`, VPs).
- **Cards in `PlayerHand`:** `properties.Home == "1"` marks a power's Home Card; `properties.Card == "1"` marks drawn deck cards; `properties.CP` is the CP value; `cardText` contains the verbatim rules text extracted live from the card's `.svg`. A full offline reference of all 142 cards is also generated in [`../rules/cards.json`](../rules/cards.json) and [`../rules/cards.md`](../rules/cards.md) via `./extract_cards.py`. (The bridge filters out the unnamed immobile placeholder piece present in every HIS `PlayerHand`, so `hands.<Power>.count` equals the exact number of real cards in hand.)
- **Card Lifecycle & Reconciliation Quirks (HIS 3.5.0):**
  - **8 Ruler-replacement Mandatory Events self-delete when played** (*Clement VII*, *Paul III*, *Julius III*, *Calvin*, *Edward VI*, *Henry II*, *Mary I*, *Elizabeth I*): playing them flips the ruler piece on `Power Cards` and executes `delete;;` — they do **not** enter `Discard Pile` or `Removed From Game`.
  - **Other removed cards** (one-shot Mandatory Events and `RemoveFromGame` cards played *as Event*) go to the `Removed From Game` deck on the **`Cards` map** (not `Map`).
  - **Unplayed turn-deadline Mandatory Events** (*Clement VII*, *Barbary Pirates*, *Paul III*, *Schmalkaldic League*, *Society of Jesus*) are pulled by `End Turn` onto **`Map` at `(1165, 765)`** (below the discard pile), outside any deck.
  - **Played Home Cards** move to each power's ruler box on the **`Power Cards` map** (layer `Cards`), not `Discard Pile`. Note that if the human toggles *"Hide played home cards"* on `Power Cards`, VASSAL's built-in `End Turn` hotkey skips that layer — the bridge still sees them via `map.getAllPieces()` so the GM can return any unreturned Home Cards to hands if needed.
  - **Advancing the turn (`POST /api/turn` `next`) already triggers `End Turn`:** Do **not** manually trigger the `End Turn` button before calling `/api/turn next`, or Turn-end hooks (reshuffling, debaters, reformers) will fire twice.
- **Built-in HIS buttons (`POST /api/buttons/trigger`):** `Deal O 1`..`6`, `Deal H 1`..`8`, `Deal E 1`..`6`, `Deal F 1`..`6`, `Deal Pa 1`..`5`, `Deal Pa1 Dip`, `Deal Pr 1`..`6`, `Deal Pr 1 Dip`, `End Turn`, `Papal Unc`/`Papal Com`, `Luth Unc`/`Luth Com`, `Calv Unc`/`Calv Com`, `Ang Unc`/`Ang Com`, and per-hand `Give Card to <Power>` / `Discard Random Card`.
- **Automatic 3.5.0 bug & quirk patches:** On load, the bridge automatically patches known issues in `Here_I_Stand_500th_3.5.0.vmod` at runtime (non-destructively, compatible with existing `.vsav` saves):
  1. Adds the missing `Cagliari` `Region` and `Baltic Sea` / `Black Sea` `Zone` polygons to `Map` (and disables land snapping when moving fleets to sea zones).
  2. Fixes the documented **VP cap = 27 bug** by raising all 56 piece-level `*VP` `SetGlobalProperty` caps from `27` → `29`.
  3. Fixes the documented **Pregnancy Chart / Sickly Edward / Mary I bug**: when Sickly Edward is born (`Pregnancy5=true`, `Pregnancy6=false`) and Henry VIII is still alive on Turn 6, holds `Mary I` in `Variable` and moves her into `Cards` on the first turn after `Edward VI` is played (`HenryDead=true`).
  4. Rebinds all `DrawPile` references (and deck listeners) to live `Deck` instances after `POST /api/game/load` so decks (`Cards`, `Discard Pile`, `Removed From Game`, etc.) never freeze on stale pre-load instances, and reads maps via `getAllPieces()` so GUI layer toggles never blind the API.
