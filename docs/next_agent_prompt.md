# Prompt: maximize DatsEscape rating

You are continuing work on a Python bot for DatsEscape on the test server
(`http://games-test.datsteam.dev`). The code is in `bot/`. Goal: raise our place on
the leaderboard. We are 15th with 57 points, and the score has not moved for a long time.

## Rules that matter
- Score: +15 per coin carried out through the single teleport at the map center, and
  +1 per evacuated mouse. Ranking is by that score, then kills, then fewer deaths,
  then shorter path.
- If an expedition is wiped out, the penalty is ceil(S × 0.005 × L).
- The spawn is safe for the first 10 turns. From turn 11 on, a mouse in the spawn loses
  10% of max HP per turn.
- Turns take about 1.2–1.5 s and a round is about 900 turns. Each turn is one
  `POST /api/move` with the `roundId`/`turnNo` from a fresh `GET /api/arena`.
- Path length is at most `speed`: 5, or 7 with boots.
- Map: a circle with spawns on the rim and two ring corridors. Vision is 180°. The
  server sends only the current view, and the bot builds its own map in `Memory`
  (`bot/model.py`).
- Pickup happens only on the last cell of a path. Pocket holds 5 coins (+2 with a belt).
- Full rules summary: `bot/README.md`. API spec: `bot/openapi.yml` (coins are
  `coins: [[x, y, amount]]`; the key is missing when no coins are visible).

## Hard constraints
- Do not rewrite the client (`bot/client.py`). No retries. Rate limit is 3 req/s.
  Pacing is 0.7 s between requests (`client.py:61`).
- No new dependencies. Do not commit or push. Not a git repo: back up files before editing.
- Propose a short plan and get approval before multi-file changes.
- Verify with `python3 -m bot.selftest` (offline; currently `score=122`, `selftest ok`).
  Live run: `PYTHONUNBUFFERED=1 python3 -m bot --turns 0 --base-url http://games-test.datsteam.dev`.

## Already done (`bot/strategy.py`; pre-change backup at `/tmp/gameton_bak/strategy.py`)
- `search()` is now A* (Manhattan × 1.2, ties broken by straight-line distance).
  Unknown cells are walkable when `allow_unknown`, and known walls and traps are avoided.
- The exit target is a known floor only if it is within 8 cells of `memory.center`;
  otherwise it is the center itself. Before, it picked a floor 2–3 cells from the squad.
- `_should_evac`: any carrier banks right away, unless a pile is within 3 cells.
- `_avoid_exit()`: empty mice stop before the exit cell or within 3 cells of the center.

## Diagnosis from the last live log (not fixed yet)
1. **Wrong center.** Round 18513: the spawn-circle fit gave (454, 451), r=439, from 7 spawns.
   Round 18514 had only 2 spawns, so `_center_from_spawns` returned None and
   `_center_from_walls` (`model.py:672`) took the bounding box of the few local walls.
   The estimate jumped from (983, 288) to (651, 941), and mice walked in the wrong
   directions. Both 18514 spawns lie about 442 from (454, 454), so the map is probably
   the same in every round. Fix: carry a trusted center and radius across rounds as a
   prior, and use the wall bbox only if the walls seen span ≥600 cells. Check this
   against more rounds before hardcoding anything.
2. **Lost turns.** The log is mostly `rate limit, pause` and
   `command is for turn N, the current turn is N+1`. At 0.7 s pacing we send about
   1.4 req/s, so another consumer probably shares the token or IP. Ask the user.
   On a 429, `__main__.py:52-60` sends the GET again after 0.35 s, which keeps the
   limit saturated. Sleep until the next turn instead.
3. **Effect.** Mice move about 1 cell per turn, are still in the spawn after turn 10,
   lose HP (100→70→50), and die. `coins` stayed 0 for the whole log, so nothing was
   ever picked up or banked.

## Suggested priorities (by expected rating gain)
1. Confirm that no other process uses the token. Stop the 429 storm and miss fewer turns.
2. Fix the center estimate. Log the estimate every turn and confirm mice move inward.
3. Get out of the spawn by turn 10 at full speed.
4. Make sure coins are seen, chosen as targets, and picked up (the path must *end* on
   the pile). Then make sure the carrier gets to the center. Log
   `coins seen / picked / banked` per round.
5. After the first real banking, `memory.exit_cell` is learned. Reuse it in later
   rounds if the map repeats.
6. Then optimize: when to bank vs. fill the pocket (15 per coin vs. risk of dying),
   boots and belts, avoiding fights, fewer deaths (a tiebreaker), and whether
   recalling is worth it.

Work in small steps: change one thing, run the selftest, then watch a live
round of about 50 turns and report numbers (turns accepted vs. missed, coins
picked, coins banked, deaths). Stop and report if live behavior contradicts the
diagnosis above.
