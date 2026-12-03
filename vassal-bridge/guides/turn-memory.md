# End-of-Turn Memory Guide (`turn-<N>.md`)

## Hard Rules
- Write **one file per turn** at `<memoryDir>/<Power>/turn-<N>.md` (e.g., `turn-1.md`, `turn-2.md`, ...).
- **Never overwrite earlier `turn-*.md` files** — each turn stays as its own historical record.

## Suggested Things to Capture (Free-Form)
Structure, tone, and length are completely up to you. Focus on context that cannot simply be re-read from `./his sitrep` after a context reset:
- What actually happened this turn (key VP swings, battles, sieges, debates, reformations, New World results, and what worked or didn't).
- Diplomacy & trust notes (secret/public promises made, honored, or broken; reads on rivals and the Human player; commitments carrying forward).
- Hidden info & cards (notable Mandatory, Response, Combat, or big events removed/played/seen, or inferred from opponents' behavior).
- Unfinished business or lessons you want your future self to notice next turn.

Avoid dumping raw board state, piece IDs, or full unit/hand listings — you will fetch live state directly via `./his sitrep`.
