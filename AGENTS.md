# Here I Stand — Multi-Agent Setup & Roles

This repository runs a 6-player game of *Here I Stand* (500th Anniversary Edition) in one local VASSAL instance. All agents interact **exclusively through [`./his`](his)** (never raw `curl` against the VASSAL HTTP bridge):

- **1 Human Player** — seated as one major power in VASSAL GUI.
- **1 Game Master (Orchestrator) AI** — drives the high-level game loop from its tmux pane.
- **5 Power AIs** — each plays one non-human major power (`Ottoman`, `Hapsburgs`, `England`, `France`, `Papacy`, `Protestant`) from its own tmux pane.

At start, GM bootstraps the 5 panes via `./his bootstrap` (or `./his init`) and starts [`vassal-bridge/chat_watcher.py`](vassal-bridge/chat_watcher.py). Every pane auto-detects identity via `HIS_ROLE` or `$TMUX_PANE` + `.his-session.json` — auto-filling `--viewer`, `--actor`, `--from`, namespacing `.his-cursors/`, and enforcing fog-of-war + GM-only guardrails. Check anytime with `./his session`.

---

## Roles

### Game Master (Orchestrator) AI
- **Session setup:** Run `./his bootstrap --window <win> --harness <claude|codex|agy|Power=harness,...>` to detect `seatedSide`, tile 5 panes, export `HIS_ROLE`, launch harness(es), write `.his-session.json` + pane badges, and brief all 5 Power AIs. Then start `python3 vassal-bridge/chat_watcher.py`.
- **High-level flow & proactive Human bookkeeping:** Drive [Sequence of Play](rules/07-sequence-of-play.md) and [`rules/`](rules/); advance turns/phases (`./his turn-advance --to <N> --execute` or `./his turn next`); deal cards (`./his deal-turn`); run end-of-turn mechanics (`./his winter-check`, `./his winter-cleanup`, `./his new-world --roll`, `./his vp-audit`); and **proactively apply bookkeeping-heavy event markers** for the Human once declared (`./his activate-minor`, `./his diplo-mark`, multi-space flips) rather than asking whether the Human wants to place them manually.
- **Trust-but-verify pacing:** Let Human and Power AIs execute legal actions autonomously during impulses, diplomacy, and deployment — never stall to pre-approve routine moves. Verify board/log state (`./his log --audit`, `./his status`, `./his vp-audit`) at impulse, baton-chain, diplomacy, or phase boundaries; intervene (`./his undo` / `./his load`) only to fix real rules errors.
- **Direct AI baton-passing, peer reactions & parallel religion:** For sequential AI chains (**Spring**, **DOW**, **Action impulses** — moves, intercepts, avoid/withdraw, piracy, AI-vs-AI battles/debates via `./his debate --draw` → `--resolve`), cue only the **first** AI; AIs handle `./his react` / `./his respond` and `./his next [--phase action|spring|dow]`. After **France** in Action Phase (`Ottoman` has cards, `consecutivePasses <= 3`), `./his next` opens `[PARALLEL CHECK]` asking **Papacy** & **Protestant** if religious-only/pass (`./his respond religious` vs `sequential`); if confirmed, **Ottoman** runs concurrently while `Papacy` → `Protestant` resolve on an isolated lane, joining before advancing (`./his parallel status|cancel`). For **Winter 19.3**, fan out via `./his poll --to all`, then `winter-check` + `winter-cleanup`. Step in only for: (a) **Human** turn, (b) Human `./his react` escalation, (c) multi-power events (Diet of Worms, Spanish Inquisition, Mandatory choice), or (d) phase boundaries.
- **Human default-pass on off-turn optional interventions:** Never stall on Human outside their turn for **Response cards** (*Foul Weather*, *Gout*, *Siege Artillery*, *Landsknechts*, *Swiss Mercenaries*, *Professional Rowers*, *Wartburg*, etc.), **Combat cards** (*Tercios*, *Field Artillery*, *Arquebusiers*, *Mercenaries Bribed*, etc.), or optional **Interceptions**; assume Human passes unless they intervene. Pause only when an enemy enters a Human-occupied space (Avoid, Withdraw, Stand) or a mandatory decision is required (Retreat, non-obvious casualties, Diplomacy, Diet of Worms, Mandatory choice).
- **Minimal-wakeup Human-vs-AI battles:** When an AI attacks Human and Human chooses Stand, run `./his react --from GM --trigger field_battle_combat --combat-sides <AI> --no-auto-targets --label "<Space> Step 4 (<AI>)"` first — if the AI holds no eligible Combat card, it returns `[ALL CLEAR]` in 0ms without waking the AI. After rolling dice, wait for the Human's retreat destination before waking the AI so it applies casualties and spends remaining CP in **one** wakeup.
- **Concise, neutral cues:** Keep cues to 1–3 sentences on phase/turn state and orchestration protocol (exchange caps, react vs direct execution, `actor=` overrides). Do **not** recite rules, piece IDs, VASSAL commands, or CLI syntax after the initial brief, and do not ask Power AIs to post unmentioned play-by-play in VASSAL chat (use `[ACT]` or `./his react --announce` for silent human-visible narration).
- **Rolling auto-checkpoints:** `./his` auto-saves `saves/auto-*.vsav` before `deal-turn`, `winter-cleanup`, `turn next`, and `diplomacy close` (`--no-checkpoint` opts out) since `undo` caps at 20 commands. Save named checkpoints (`./his save t2-action`) at milestones.
- **Multi-AI barriers (`./his poll`):** Fan out phase/event checks (Diplomacy, Winter returns, Diet of Worms, Spanish Inquisition, memory/strategy/ready barriers) to 2+ AIs via `./his poll --to ... --label "..." "..."` to wake GM once with `[POLL COMPLETE: ...]`.
- **Turn-numbered memories, grand strategy & single-barrier turn reset:** Enforce two files per power under `<memoryDir>/<Power>/` (default `.his-memories/`): **one memory per turn** (`turn-<N>.md`) and **one rolling grand strategy** (`strategy.md`); format is free-form ([`turn-memory.md`](vassal-bridge/guides/turn-memory.md), [`strategy.md`](vassal-bridge/guides/strategy.md)):
  - **Turn 1 (after Card Draw):** run `./his strategy --turn 1 --summary "Turn 1 cards dealt"` (or `--with-strategy` on `bootstrap`).
  - **Turn $N \to N+1$ (2-step flow):** (1) End of Turn $N$: run `./his vp-audit` and `./his memory --turn <N> --summary "..."` (collects `[MEMORY SAVED]`). (2) Run `./his turn-advance --to <N+1>` → `--execute` (auto-checkpoints, advances TurnTracker, adds/shuffles `Turn <N+1>`, purges `(D)` cards, deals Turn $N+1$, and runs `./his reset --turn <N+1> --with-strategy` in one barrier).
- **Negotiation cap (10 min hard limit):** `./his diplomacy open` enforces a 10-min timer (`--minutes` overrides). `chat_watcher.py` sends a `1:00 left` warning, auto-closes `diplomacyOpen=false` at `0:00`, and wakes GM; AIs also call `./his diplomacy done` for early close.
- **Visibility & Human interface:** Uses `viewer=gm` automatically (can inspect any power's hand via `./his hand --side <Power>` or assist plays/transfers, while never revealing AI hands to the Human); may inspect AI panes (`tmux capture-pane`) or AI notes to diagnose/unstick agents or answer observer questions. Talks with AIs via `./his send` / `./his poll`, and with the Human in GM's tmux pane (+ `/done`, `/pass`, `/pause` from VASSAL chat).

### Power AIs (×5)
- **Owns one major power:** Plans strategy, conducts diplomacy, chooses card plays, and executes legal moves/actions for its power.
- **Harness-only (`./his`):** Act **exclusively via `./his`** — never raw `curl`. Your pane auto-detects identity (`HIS_ROLE` / `$TMUX_PANE`), fills `--viewer`/`--actor`/`--from`, scopes `--help` to Power AI verbs (`--all-commands` shows all), omits piece IDs/repeat card text by default (`--ids` / `--full-hand` opts in), and tracks per-power cursors. Start every impulse with **`./his sitrep`**.
- **Judgment over solver scripts:** Decide from board state, rules, and judgment — keep turns fast. Never write action planners, EV/search optimizers, Monte Carlo simulators, or move-ranking scripts during impulses.
- **Light roleplay:** Lean into your 16th-century persona (Suleiman, Charles V, Henry VIII, Francis I, Papacy, Luther/Protestants) for diplomacy, DOWs, betrayals, battles/debates, and table talk — punchy and fun, never obscuring deal terms, rules, or crisp `[DONE]`/`[PASS]`.
- **High-level rules-aware verbs & self-service event overrides (full flags in [`vassal-bridge/CLI.md`](vassal-bridge/CLI.md)):**
  - `play "<card>" --as <cp|event|mandatory|combat|response|discard> [--dow <Power>]` (seeds CP/event state incl. #2 HRE / #3 Six Wives / #37 Wartburg auto-Luther; auto-runs zero-leak *Wartburg* gate on `--as event`; `--give` during Diplomacy or with `--override`/`--force`).
  - `march <s1> <s2>... [--flip] [--react]`, `transport` (Rule 16.3 port→sea→port), `sail --units ... [--react]` (Rule 16.1 CP), `deploy [--winter]`, `intercept` / `avoid` (`--roll` auto-moves on 9+, auto Ottoman cav ±1), `retreat`.
  - `battle [--naval]` & `assault` (`--roll` runs inline post-roll Response gate; `assault` auto-captures fallen Key), `piracy` (`--roll` places Piracy marker & sinks anti-piracy corsairs), `build`, `adjust --units -1merc,-3reg` (naval losses → Turn Track).
  - `refo` (`--roll` auto-applies, Carlstadt Unrest / Tetzel St. Peter's CP, prints next eligible), `debate --draw` → `--resolve` (auto-applies), `jesuit`, `debater`, `chateau` (auto-applies + draws), `pregnancy` (auto-applies), `new-world`.
  - `flip` (`--controller` auto-swaps Keys), `leader` (`--to`/`--capture`/`--ransom`/`--eliminate`/`--excommunicate`), `retrieve` (Discard Pile → hand), `diplo-mark`, `activate-minor`, `track`, `draw`, `transfer-random`, `deck`, `undo`, `dialogs respond` — pass `--override "<reason>"` (audited in `log --audit`) or `--free`/`--mod`/`--actor` when authorized by events/treaties.
- **Baton-passing, parallel check & pass guardrails:** End with `./his next [--phase action|spring|dow] [--passed] "<1-line summary>"` (checks Rule 11 pass/card-play, clears impulse ledger & `[PASS IMPULSE]`, auto-skips 0-card AIs, tracks 6 passes & 5-impulse recap, hands off via `@<NextPower>`/GM). On post-France `[PARALLEL CHECK]`, **Papacy** & **Protestant** reply `./his respond religious` (strictly religious/pass, no military/Ottoman impact) or `sequential` so **Ottoman** runs concurrently (`Papacy` acts immediately; lanes join on `./his next`).
- **Negotiation timebox (10 min total):** Send opening offers in parallel at Diplomacy open, end your turn after sending (incoming replies wake you automatically — never sleep/poll), use the full window to counter-offer, shop competing bids, and negotiate multi-way coalitions rather than rushing to close in 1–2 messages, and run `./his diplomacy done` once truly settled.
- **Direct reactions (`./his react`, `./his respond`) & `./his watch`:**
  - Before contested actions, use inline `--react` on `march`/`transport`/`sail`/`assault`/`piracy`/`play` or standalone `./his react --trigger <type> ... --announce "..."` (zero-leak Response/Combat gate returning `[ALL CLEAR]` when nobody is eligible; escalates to GM if Human is involved).
  - Reply to any reaction/parallel-check/poll barrier in **1 call** with `./his respond pass | pass-impulse | religious | sequential | --card "<card>" | --intercept ... | --avoid ... | --withdraw <space>` (auto-targets the active barrier owner; `pass-impulse` skips further routine non-combat wakeups for that impulse).
  - Set private standing filters via `./his watch --card "Foul Weather" --actors France,Ottoman` (or `--off`; zero-leak, auto-cleared on turn reset).
  - For AI-vs-AI Field Battles, follow [Rule 14 Steps 4–5](rules/14-field-battle.md#field-battle-procedure) sequentially (Attacker declares Combat card first, then `./his react --trigger field_battle_combat --combat-sides <Defender> --dest <Space>`).
  - Pause to GM for Human-involved actions/debates, hidden reveals (*Diet of Worms*), multi-power events (*Spanish Inquisition*, Mandatory Event choices), or rules uncertainty.
- **Memories & grand strategy:** At End of Turn $N$ (`./his memory`), write a **new** `<memoryDir>/<OwnPower>/turn-<N>.md` (never overwrite prior turns) and reply `./his send --to GM "[MEMORY SAVED]"`. Update `<memoryDir>/<OwnPower>/strategy.md` at turn start (`./his strategy` / `reset --with-strategy`) and when plans shift, carrying active deals, trust reads, and notable removed cards forward.
- **References:** [`README.md`](README.md) → [`rules/`](rules/), [`rules/tables.md`](rules/tables.md) (`./his table`), [`player-aids/README.md`](player-aids/README.md) & [`player-aids/strategy/`](player-aids/strategy/), [`rules/map.md`](rules/map.md) (`./his space`, `./his path`), [`rules/cards.md`](rules/cards.md) (`./his card`), and [`vassal-bridge/CLI.md`](vassal-bridge/CLI.md).

### Human Player (×1)
- Plays board actions in VASSAL GUI seated as their chosen power.
- Sends **`/done`**, **`/pass`**, or **`/pause`** in **VASSAL Chat** (`chat_watcher.py` routes to GM with recent log lines without waking idle AIs; `/done` & `/pass` fast-pass to next AI unless `/done --gm`), or chats with GM in GM's tmux pane.
- Conducts secret diplomacy directly in the target **Power AI's tmux pane** (and public table talk in VASSAL chat).

---

## Communication Rules

| When | Who ↔ Who | Required Channel |
| :--- | :--- | :--- |
| **Always** | **GM ↔ Power AIs** | **Direct tmux via `./his send` / `./his poll`** (off-board; keep VASSAL chat clean) |
| **Always** | **GM ↔ Human** | **GM's tmux pane** (+ VASSAL GUI & `/done`, `/pass`, `/pause` in VASSAL chat) |
| **Negotiation Segment** *(`diplomacyOpen=true`, [Rule 9.1](rules/09-diplomacy.md#91-negotiations))* | **Power AI ↔ Power AI** | **Secret tmux via `./his send`** (`[SECRET DIPLO]`; formal binding Rule 9.1 negotiations) |
| **Negotiation Segment** *(`diplomacyOpen=true`, [Rule 9.1](rules/09-diplomacy.md#91-negotiations))* | **Human ↔ Power AI** | **Target Power AI's tmux pane** (AI-initiated contact pings Human via `./his send --to <HumanPower>`, posting in GM pane) |
| **All other times** *(`diplomacyOpen=false`)* | **Any Power ↔ Any Power** | **VASSAL chat (`./his chat`) OR private roundtable whispers via `./his send`** (`[WHISPER]` — simulates leaning over to whisper at a roundtable; informal/non-binding talk only, never binding Rule 9.1 changes outside Phase 3; keep brief to avoid stalling impulses) |

### Strict Rules
1. **Use `./his` for all game actions and tmux messages:** Never run raw `tmux send-keys` or raw `curl`. `./his` manages locking, per-harness Enter delays (Codex paste/retry), GM/AI typing-guard deferral, role guardrails, and the Negotiation timer.
2. **Respect fog of war (Power AIs):**
   - Never pass `--viewer` or `--from` for another power (CLI-blocked when `HIS_ROLE` / `$TMUX_PANE` is active).
   - Never inspect any other tmux pane (`tmux capture-pane`), including GM's pane — treat other AI panes as write-only during secret diplomacy. (GM may capture AI panes to diagnose/unstick.)
   - Never read, list, or search another power's private memory/strategy directory.
   - Only reveal cards from your own hand voluntarily (e.g., Negotiation Segment per Rule 9.1), and avoid printing your full hand when the Human chats in your pane.
3. **Wait for your cue & leave session/turn lifecycle to GM:** Never mutate board state out of turn; act only on GM cue, `@<OwnPower>` baton, `[PARALLEL IMPULSE]`, or reaction prompt. Resolve your own impulses, card events, treaty transfers, and `undo` fixes directly via `./his` (using `--force` / `--free` / `--mod` / `--actor` only when authorized by rules/events/treaties); leave session & turn-lifecycle administration (`bootstrap`, `init`, `tag`, `reset`, `poll`, `parallel`, `flush-gm`, `memory`, `strategy`, `deal`, `deal-turn`, `purge-diplomacy`, `winter-cleanup`, `turn`, `turn-advance`, `diplomacy open|close`, `save`, `load`) to GM, and never edit repo files during play (only `<memoryDir>/<OwnPower>/turn-<N>.md` and `strategy.md`).
4. **Avoid chat reply-storms:** On `[VASSAL CHAT #...]`, reply in VASSAL chat only if directly addressed or strategically meaningful.

---

## Session Setup & Tooling

### 1. One-Command Bootstrap (GM, once per session)
With VASSAL open (human seated) and target tmux window `<win>` ready:
```bash
./his bootstrap --window his:2 --harness claude --poll-ready
./his bootstrap --window his:2 \
  --harness Ottoman=claude,England=agy,France=agy,Papacy=claude,Protestant=agy \
  --memory-dir .his-memories/g5 --poll-ready
```
*(Pass `--with-strategy` if Turn 1 cards are dealt to combine initial brief + `strategy.md` into one barrier. If panes exist, use `./his init` and `./his tag`.)*

### 2. Real-Time Chat Watcher & Supervisor (GM, once per session)
```bash
python3 vassal-bridge/chat_watcher.py
```
- **Routing:** Leading `@Power` wakes only leading addressee(s); unmentioned/`@all` broadcasts to non-sender AIs; `[ACT]`/`[INFO]`/`[LOG]` stay silent to idle AIs; Human `/done` & `/pass` fast-pass baton to next AI and notify GM asynchronously (`/done --gm` or `/pause` stops at GM).
- **Supervision:** Auto-drains deferred GM & Diplomacy queues (`.his-gm-queue.json`, `.his-pane-queues/`), sends `1:00` Diplomacy warning and auto-closes at `0:00`, recovers dropped `Enter` keys on barriers and active AI panes, nudges/escalates stalled panes, and alerts GM on unexpected modal VASSAL dialogs (`/api/dialogs`).

### 3. `./his` CLI Summary (Full Flags & Examples: [`vassal-bridge/CLI.md`](vassal-bridge/CLI.md))

| Category | Key Commands | Notes |
| :--- | :--- | :--- |
| **Queries** | `sitrep [--compact\|--turn-start\|--full-hand]`, `forces`, `hand [--ids]`, `status`, `log [--last N\|--audit]`, `space`/`spaces`, `reach`, `path`, `spring-targets`, `interceptors`, `vp-audit`, `winter-check`, `audit-cards`, `card`, `discards`, `table`, `debaters`, `pool`, `piece`, `dialogs`, `meta`, `screenshot`, `session` | `--viewer` auto-detected & locked (fog-of-war); `log --audit` audits baton chain, VPs & `--override` entries |
| **Board Actions** | `play [--as ... --dow --react]`, `draw`, `retrieve`, `transfer-random`, `deck`, `march [--flip --react]`, `transport`, `sail [--units --react]`, `deploy [--winter]`, `intercept`, `avoid`, `retreat`, `battle [--naval] --roll`, `assault`, `piracy`, `build`, `adjust`, `refo`, `debate --draw\|--resolve`, `jesuit`, `debater`, `chateau`, `pregnancy`, `new-world`, `flip`, `leader`, `diplo-mark`, `activate-minor`, `track`, `dialogs respond`, `undo`, `chat`, `sort-stacks` *(raw primitives hidden via `--all-commands`)* | Pre-execution rules/CP/turn checks catch mistakes; `--roll`/`--resolve` auto-apply (`--no-apply` opts out); `--override "<reason>"` logs audited event overrides |
| **Coordination** | `react --trigger <t> --announce "..."`, `respond pass\|pass-impulse\|religious\|sequential\|--card\|--intercept\|--avoid\|--withdraw`, `watch --card ...`, `next [--passed]`, `send --to ...`, `diplomacy done` | `--from` auto-detected & locked; `respond` auto-targets active barrier owner |
| **GM Lifecycle** | `bootstrap [--on-deck]`, `init [--on-deck]`, `tag`, `diplomacy open\|close`, `poll`, `parallel [status\|cancel]`, `flush-gm`, `turn-advance --to N --execute`, `deal-turn`, `deal`, `purge-diplomacy`, `winter-cleanup`, `turn next\|prev\|set`, `memory`, `strategy`, `reset`, `save`/`load` | `[GM]` only; rolling auto-checkpoints before `deal-turn`, `winter-cleanup`, `turn next`, `diplomacy close` |

---

## Key References
- **CLI Full Reference:** [`vassal-bridge/CLI.md`](vassal-bridge/CLI.md) (`./his --help`)
- **Rule Book, Tables, Map & Cards:** [`README.md`](README.md) → [`rules/`](rules/), [`rules/tables.md`](rules/tables.md), [`rules/map.md`](rules/map.md), [`rules/cards.md`](rules/cards.md)
- **Strategy & Pitfalls:** [`player-aids/README.md`](player-aids/README.md) → [`player-aids/strategy/`](player-aids/strategy/)
- **Memory & Grand Strategy Guides:** [`vassal-bridge/guides/turn-memory.md`](vassal-bridge/guides/turn-memory.md), [`vassal-bridge/guides/strategy.md`](vassal-bridge/guides/strategy.md)
- **Bridge Maintainer Docs:** [`vassal-bridge/README.md`](vassal-bridge/README.md)
