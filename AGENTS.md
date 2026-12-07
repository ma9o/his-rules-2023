# Here I Stand — Multi-Agent Setup & Roles

This repository runs a 6-player game of *Here I Stand* (500th Anniversary Edition) in one local VASSAL instance. All agents interact **exclusively through [`./his`](his)** (never raw `curl` against the VASSAL HTTP bridge):

- **1 Human Player** — seated as one major power in VASSAL GUI.
- **1 Game Master (Orchestrator) AI** — drives the high-level game loop from its tmux pane.
- **5 Power AIs** — each plays one non-human major power (`Ottoman`, `Hapsburgs`, `England`, `France`, `Papacy`, `Protestant`) from its own tmux pane.

At start, GM bootstraps the 5 panes via `./his bootstrap` (or `./his init`) and starts [`vassal-bridge/chat_watcher.py`](vassal-bridge/chat_watcher.py). Every pane auto-detects identity via `HIS_ROLE` or `$TMUX_PANE` + `.his-session.json` — auto-filling `--viewer`, `--actor`, `--from`, namespacing `.his-cursors/`, and enforcing fog-of-war + GM-only guardrails. Check anytime with `./his session`.

---

## Roles

### Game Master (Orchestrator) AI
- **Session setup:** Run `./his bootstrap --window <win> --harness <claude|codex|agy|Power=harness,...>` (auto-detects `seatedSide`, tiles panes, exports `HIS_ROLE`, writes `.his-session.json` + badges, briefs AIs), then start `python3 vassal-bridge/chat_watcher.py`.
- **High-level flow & proactive Human bookkeeping:** Drive [Sequence of Play](rules/07-sequence-of-play.md); advance turns (`./his turn-advance --to <N> --execute`); deal cards (`./his deal-turn`); run end-of-turn steps (`winter-check`, `winter-cleanup`, `new-world --roll`, `vp-audit`); and **proactively apply bookkeeping markers** for Human once declared (`activate-minor`, `diplo-mark`, multi-space flips).
- **Trust-but-verify pacing (no CP auditing):** Let Human and Power AIs act autonomously; verify state (`log --audit`, `status`, `vp-audit`) at baton/phase boundaries and intervene (`undo`/`load`) only on real rules errors. **Do not audit or recount CP spending** — trust players and `./his` CP tracking.
- **Direct baton-passing, on-deck prep & parallel religion:** For sequential AI chains (**Spring**, **DOW**, **Action**), cue only the first AI; AIs handle `react`/`respond`/`next`. `[ON-DECK]` (default ON, depth=2; `./his on-deck on|off|depth N|sync-react on|off`) pre-warms upcoming AIs read-only. Post-France (`Ottoman` has cards, `consecutivePasses <= 3`), `next` opens `[PARALLEL CHECK]` for **Papacy** & **Protestant** (`religious` vs `sequential`) so **Ottoman** runs concurrently (`./his parallel status|cancel`). For **Winter 19.3**, fan out via `poll --to all`, then `winter-check` + `winter-cleanup`. Step in only for Human turns, post-move Human battles/mandatory choices, `/pause`, multi-power events, or phase boundaries.
- **Best-effort moves, Human default-pass & backtrack:** AI `march`/`sail`/`transport`/`assault`/`piracy` with `--react` execute **immediately** once AI targets clear (never blocking to GM for Human optional intercepts, Response/Combat cards, empty forts, or outnumbered ≤4 fort withdrawals), logging a `[ACT]` best-effort note; if Human intervenes (`/pause` or GM chat), GM backtracks via `undo`/checkpoint. Outside Human turns, assume pass on Response/Combat cards & optional Interceptions, and apply obvious-benefit defaults (besieged troops sally in relief battles Rule 15.2; ≤4 units in a friendly fort withdraw when clearly better Rules 13.4/14.1). Pause only for genuinely non-obvious or mandatory choices.
- **Minimal-wakeup Human-vs-AI battles:** On AI attack vs Human Stand, run `./his react --from GM --trigger field_battle_combat --combat-sides <AI> --no-auto-targets --label "<Space> Step 4 (<AI>)"` first (returns `[ALL CLEAR]` in 0ms if AI holds no Combat card). After dice, wait for Human's retreat destination before waking the AI once for casualties + remaining CP.
- **Concise, neutral cues:** Keep cues to 1–3 sentences on phase/turn state and protocol. Never recite rules, piece IDs, VASSAL commands, or CLI syntax after the initial brief, and don't ask AIs for VASSAL play-by-play (use `[ACT]`/`--announce`).
- **Rolling auto-checkpoints:** `./his` auto-saves `saves/auto-*.vsav` before `deal-turn`, `winter-cleanup`, `turn next`, and `diplomacy close` (`--no-checkpoint` opts out) since `undo` caps at 20 commands. Save named milestones (`./his save t2-action`).
- **Multi-AI barriers (`./his poll`):** Fan out phase/event checks (Diplomacy, Winter returns, Diet of Worms, Spanish Inquisition, memory/strategy/ready barriers) to 2+ AIs via `./his poll --to ... --label "..." "..."` to wake GM once with `[POLL COMPLETE: ...]`.
- **Turn-numbered memories, grand strategy & single-barrier turn reset:** Enforce two files per power under `<memoryDir>/<Power>/` (default `.his-memories/`): **one memory per turn** (`turn-<N>.md`) and **one rolling grand strategy** (`strategy.md`); format is free-form ([`turn-memory.md`](vassal-bridge/guides/turn-memory.md), [`strategy.md`](vassal-bridge/guides/strategy.md)):
  - **Turn 1 (after Card Draw):** run `./his strategy --turn 1 --summary "Turn 1 cards dealt"` (or `--with-strategy` on `bootstrap`).
  - **Turn $N \to N+1$ (2-step flow):** (1) End of Turn $N$: run `./his vp-audit` and `./his memory --turn <N> --summary "..."` (collects `[MEMORY SAVED]`). (2) Run `./his turn-advance --to <N+1>` → `--execute` (auto-checkpoints, advances TurnTracker, adds/shuffles `Turn <N+1>`, purges `(D)` cards, deals Turn $N+1$, and runs `./his reset --turn <N+1> --with-strategy` in one barrier).
- **Negotiation cap (10 min hard limit):** `./his diplomacy open` enforces a 10-min timer (`--minutes` overrides). `chat_watcher.py` sends a `1:00 left` warning, auto-closes `diplomacyOpen=false` at `0:00`, and wakes GM; AIs also call `./his diplomacy done` for early close.
- **Visibility & Human interface:** Uses `viewer=gm` automatically (can inspect any power's hand via `./his hand --side <Power>` or assist plays/transfers, while never revealing AI hands to the Human); may inspect AI panes (`tmux capture-pane`) or AI notes to diagnose/unstick agents or answer observer questions. Talks with AIs via `./his send` / `./his poll`, and with the Human in GM's tmux pane (+ `/done`, `/pass`, `/pause` from VASSAL chat).

### Power AIs (×5)
- **Owns one major power:** Plans strategy, conducts diplomacy, chooses card plays, and executes legal moves/actions for its power.
- **Harness-only (`./his`), off-turn prep & board screenshot:** Act **exclusively via `./his`** — never raw `curl`. Identity (`HIS_ROLE`/`$TMUX_PANE`), `--viewer`/`--actor`/`--from`, and cursors auto-detect. Start impulses with **`./his sitrep`** (prints Win-Clock/Strike Radar + Card/Deck Intel and saves `saves/board-<power>.png` — **inspect that image before choosing actions**). When woken early by **`[ON-DECK]`**, run full `./his sitrep` + read-only lookups off-turn to prepare Plan A + Contingency B (NEVER mutate board state until your baton arrives!); when your baton arrives, run **`./his sitrep --delta`** to verify only what changed and execute immediately!
- **Judgment over solver scripts:** Decide from board state, rules, and judgment — keep turns fast. Never write action planners, EV/search optimizers, Monte Carlo simulators, or move-ranking scripts during impulses.
- **Light roleplay:** Lean into your 16th-century persona (Suleiman, Charles V, Henry VIII, Francis I, Papacy, Luther/Protestants) for diplomacy, DOWs, betrayals, battles/debates, and table talk — punchy and fun, never obscuring deal terms, rules, or crisp `[DONE]`/`[PASS]`.
- **High-level rules-aware verbs & self-service event overrides (full flags in [`vassal-bridge/CLI.md`](vassal-bridge/CLI.md)):**
  - `play "<card>" --as <cp|event|mandatory|combat|response|discard> [--dow <Power>]` (seeds CP/event state incl. #2 HRE / #3 Six Wives / #37 Wartburg auto-Luther; auto-runs zero-leak *Wartburg* gate on `--as event`; `--give` during Diplomacy or with `--override`/`--force`).
  - `march <s1> <s2>... [--flip] [--react]`, `transport` (Rule 16.3 port→sea→port), `sail --units ... [--react]` (Rule 16.1 CP), `deploy [--winter]`, `intercept` / `avoid` (`--roll` auto-moves on 9+, auto Ottoman cav ±1), `retreat`.
  - `battle [--naval]` & `assault` (`--roll` runs inline post-roll Response gate; `assault` auto-captures fallen Key), `piracy` (`--roll` places Piracy marker & sinks anti-piracy corsairs), `build`, `adjust --units -1merc,-3reg` (naval losses → Turn Track).
  - `refo` (`--roll` auto-applies, Carlstadt Unrest / Tetzel St. Peter's CP, prints next eligible), `debate --draw` → `--resolve` (auto-applies), `jesuit`, `debater`, `chateau` (auto-applies + draws), `pregnancy` (auto-applies), `new-world`.
  - `flip` (`--controller` auto-swaps Keys), `leader` (`--to`/`--capture`/`--ransom`/`--eliminate`/`--excommunicate`), `retrieve` (Discard Pile → hand), `diplo-mark`, `activate-minor`, `track`, `draw`, `transfer-random`, `deck`, `undo`, `dialogs respond` — pass `--override "<reason>"` (audited in `log --audit`) or `--free`/`--mod`/`--actor` when authorized by events/treaties.
- **Baton-passing, parallel check & pass guardrails:** End with `./his next [--phase action|spring|dow] [--passed] "<1-line summary>"` (checks Rule 11 pass/card-play, clears impulse ledger & `[PASS IMPULSE]`, auto-skips 0-card AIs, tracks 6 passes & 5-impulse recap, hands off via `@<NextPower>`/GM). On post-France `[PARALLEL CHECK]`, **Papacy** & **Protestant** reply `./his respond religious` (strictly religious/pass, no military/Ottoman impact) or `sequential` so **Ottoman** runs concurrently (`Papacy` acts immediately; lanes join on `./his next`).
- **Negotiation timebox (10 min total) & verified reveals:** Send opening offers in parallel at Diplomacy open, end your turn after sending (incoming replies wake you automatically and reopen `diplomacy done` — never sleep/poll), use **`./his reveal "<card>" --to <Power>`** for bridge-verified Rule 9.1 card proofs, counter-offer actively, and call `./his diplomacy done` once settled.
- **Direct reactions (`./his react`, `./his respond`) & `./his watch`:**
  - Before contested actions, use inline `--react` (with `--wait` / session `syncReact`) on `march`/`transport`/`sail`/`assault`/`piracy`/`play` or standalone `react --trigger <t>` (zero-leak AI card gate). **Best-effort vs Human:** `march`/`transport`/`sail`/`assault`/`piracy` with `--react` **execute immediately** once AI targets clear (never blocking to GM for Human optional intercepts, Response/Combat cards, empty forts, or outnumbered ≤4 fort withdrawals — GM backtracks if Human intervenes).
  - Reply to barriers in **1 call**: `./his respond pass | pass-impulse | religious | sequential | --card "<card>" | --intercept ... | --avoid ... | --withdraw <space>` (auto-targets barrier owner; `pass-impulse` skips further routine wakeups this impulse).
  - Set private standing filters via `./his watch --card "Foul Weather" --actors France,Ottoman` (or `--off`; zero-leak, cleared on turn reset).
  - For AI-vs-AI Field Battles, follow [Rule 14 Steps 4–5](rules/14-field-battle.md#field-battle-procedure) (Attacker declares Combat card first, then `./his react --trigger field_battle_combat --combat-sides <Defender> --dest <Space>`).
  - **Pause to GM only after moving** when a non-obvious/mandatory Human choice remains (Field Battle/Naval Combat vs Human after moving & declaring Step 4/3 Combat card, non-obvious contested fort, ≥1 Piracy hit vs Human, mixed surviving Human assault casualties, Human debates, hidden reveals, multi-power events, or rules uncertainty).
- **Memories & grand strategy:** At End of Turn $N$ (`./his memory`), write a **new** `<memoryDir>/<OwnPower>/turn-<N>.md` (never overwrite prior turns) and reply `./his send --to GM "[MEMORY SAVED]"`. Update `strategy.md` at turn start (`./his strategy`/`reset --with-strategy`) purely as cross-turn continuity (active deals, trust reads, removed cards), re-evaluating freely every impulse.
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
| **All other times** *(`diplomacyOpen=false`)* | **Any Power ↔ Any Power** | **VASSAL chat only** (`./his chat "..."` for AIs, VASSAL chat for Human; power-to-power `./his send` and `./his reveal` are blocked outside Phase 3 Diplomacy, except replies to an active `./his react` barrier) |

### Strict Rules
1. **Use `./his` for all game actions and tmux messages:** Never run raw `tmux send-keys` or raw `curl`. `./his` manages locking, per-harness Enter delays (Codex paste/retry), GM/AI typing-guard deferral, role guardrails, and the `diplomacyOpen` gate & Negotiation timer.
2. **Respect fog of war (Power AIs):**
   - Never pass `--viewer` or `--from` for another power (CLI-blocked when `HIS_ROLE` / `$TMUX_PANE` is active).
   - Never inspect any other tmux pane (`tmux capture-pane`), including GM's pane — treat other AI panes as write-only during secret diplomacy. (GM may capture AI panes to diagnose/unstick.)
   - Never read, list, or search another power's private memory/strategy directory or `<memoryDir>/chronicle.jsonl`.
   - Only reveal cards from your own hand voluntarily (e.g., `./his reveal` in Negotiation Segment per Rule 9.1), and avoid printing your full hand when the Human chats in your pane.
3. **Wait for your cue & leave session/turn lifecycle to GM:** Never mutate board state out of turn (including during read-only `[ON-DECK]` prep); act only on GM cue, `@<OwnPower>` baton, `[PARALLEL IMPULSE]`, or reaction prompt. Resolve your own impulses, events, treaty transfers, and `undo` fixes directly via `./his`; leave GM lifecycle commands (`bootstrap`, `init`, `tag`, `reset`, `poll`, `parallel`, `on-deck`, `flush-gm`, `memory`, `strategy`, `deal`, `deal-turn`, `purge-diplomacy`, `winter-cleanup`, `turn`, `turn-advance`, `diplomacy open|close`, `save`, `load`) to GM, and never edit repo files during play (only `<memoryDir>/<OwnPower>/turn-<N>.md` and `strategy.md`).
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
| **Queries** | `sitrep [--delta\|--compact\|--turn-start\|--full-hand\|--no-screenshot]`, `forces`, `hand [--ids]`, `status`, `log [--last N\|--audit]`, `space`/`spaces`, `reach`, `path`, `spring-targets`, `interceptors`, `vp-audit`, `winter-check`, `audit-cards`, `card`, `discards`, `table`, `debaters`, `pool`, `piece`, `dialogs`, `meta`, `screenshot`, `session` | `--viewer` auto-detected & locked; `sitrep` includes Win-Clock/Strike Radar, Card/Deck Intel & `saves/board-<power>.png` |
| **Board Actions** | `play [--as ... --dow --react --wait]`, `draw`, `retrieve`, `transfer-random`, `deck`, `march [--flip --react --wait]`, `transport`, `sail [--units --react --wait]`, `deploy [--winter]`, `intercept`, `avoid`, `retreat`, `battle [--naval] --roll`, `assault`, `piracy`, `build`, `adjust`, `refo`, `debate --draw\|--resolve`, `jesuit`, `debater`, `chateau`, `pregnancy`, `new-world`, `flip`, `leader`, `diplo-mark`, `activate-minor`, `track`, `dialogs respond`, `undo`, `chat`, `sort-stacks` *(raw primitives hidden via `--all-commands`)* | Pre-execution rules/CP/turn checks; `--roll`/`--resolve` auto-apply (`--no-apply` opts out); `--override "<reason>"` audited |
| **Coordination** | `react --trigger <t> [--wait] --announce "..."`, `respond pass\|pass-impulse\|religious\|sequential\|--card\|--intercept\|--avoid\|--withdraw`, `watch --card ...`, `reveal "<card>" --to <Power>`, `next [--passed]`, `send --to ...`, `diplomacy done` | `--from` auto-detected & locked; `respond` auto-targets active barrier owner |
| **GM Lifecycle** | `bootstrap [--no-on-deck --on-deck-depth N]`, `init`, `tag`, `on-deck [on\|off\|depth N\|sync-react]`, `diplomacy open\|close`, `poll`, `parallel [status\|cancel]`, `flush-gm`, `turn-advance --to N --execute`, `deal-turn`, `deal`, `purge-diplomacy`, `winter-cleanup`, `turn next\|prev\|set`, `memory`, `strategy`, `reset`, `save`/`load` | `[GM]` only; auto-checkpoints before `deal-turn`, `winter-cleanup`, `turn next`, `diplomacy close` |

---

## Key References
- **CLI Full Reference:** [`vassal-bridge/CLI.md`](vassal-bridge/CLI.md) (`./his --help`)
- **Rule Book, Tables, Map & Cards:** [`README.md`](README.md) → [`rules/`](rules/), [`rules/tables.md`](rules/tables.md), [`rules/map.md`](rules/map.md), [`rules/cards.md`](rules/cards.md)
- **Strategy & Pitfalls:** [`player-aids/README.md`](player-aids/README.md) → [`player-aids/strategy/`](player-aids/strategy/)
- **Memory & Grand Strategy Guides:** [`vassal-bridge/guides/turn-memory.md`](vassal-bridge/guides/turn-memory.md), [`vassal-bridge/guides/strategy.md`](vassal-bridge/guides/strategy.md)
- **Bridge Maintainer Docs:** [`vassal-bridge/README.md`](vassal-bridge/README.md)
