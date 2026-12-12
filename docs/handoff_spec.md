# DatsEscape bot: handoff spec

Read this first. It describes the state of the project when work was halted, what is
proven, what is not, and how to continue. Written for a new agent with no prior context.

## 1. Goal and rules that decide the score

- Goal: raise our place on the DatsEscape leaderboard. The test server is
  `http://games-test.datsteam.dev`; the production server is `https://games.datsteam.dev`.
- Per round, game points come from:
  - +15 per coin carried out through the teleport at the map center
  - +1 per evacuated mouse
  - +1 kill, only for the team with the single highest damage on the victim
- Ranking within a round: game points, then kills, then fewer of our mice lost, then shorter total path.
- **Zero game points means zero tournament points, whatever the place** (rules page 6). This is why a round with no banked coins scores nothing.
- Wipe penalty: `ceil(S × 0.005 × L)`, where S is the round score and L is mice dead or recalled on that expedition.
- The spawn is safe for 10 turns. From turn 11 a mouse still in the spawn loses 10% max HP per turn.
- Turns are about 1.5 s; a round is about 900 turns. Each turn is one `GET /api/arena` followed by one `POST /api/move`.
- Rate limit: 3 requests per second per token. Movement is 5 cells per turn (7 with boots).
- Full rules: `DatsEscape.pdf` (Russian; pages 4–6 are the scoring and movement rules), `bot/README.md`, `bot/openapi.yml`.

### Leaderboard facts (verified in the browser, 2026-12-12)

- The "Итого" (total) tab is the running sum over **test** rounds. The top team shows 1834 points. That number is not the final result.
- The final ("Финал") tab says "Данные статистики пока не опубликованы" (not published yet).
- Per the rules, test rounds are not counted in the final. The final sums tournament points over the final rounds, and each final round is scored on its own.
- So the total the user sees is not a threat to the final. The real problem is that our per-round game points are zero.

## 2. Repository layout

```
bot/
  __main__.py   main loop: arena -> plan -> move, pacing, stale/duplicate handling
  client.py     HTTP client (do not rewrite; 0.7 s pacing; no retries on POST)
  model.py      parse_arena and Memory (map, center, spawns, loot memory, collisions)
  strategy.py   plan(): movement, loot, evacuation, kill hunts, route and slide logic
  selftest.py   offline checks; must print `score=122` and `selftest ok`
  openapi.yml   server spec
  README.md     rules summary (Russian)
  logs/session.jsonl   every request and response (redacted token). Source of truth.
docs/
  next_agent_prompt.md   earlier brief
  handoff_spec.md        this file
.env            DATS_TOKEN (never print or commit)
```

Not a git repository. Back up before editing. Backups already exist in `/tmp/gameton_bak/`:
`strategy.py.bench0`, `model.py.bench0`, `__main__.py.bench0` are the state the benchmark
baseline was measured on. Older `*.stepN` copies are there too.

Do not commit or push. Do not create a git repo unless asked.

## 3. Offline benchmark (built; use it)

File: `<scratchpad>/bench.py`, where `<scratchpad>` is
`/Users/quad/Library/Application Support/FreeMilk/PCChats/A5AD7169-D134-4A7B-AD03-ACF5BC754C57/scratchpad`.

What it does:
- Replays 14 recorded rounds from `bot/logs/session.jsonl`, using each round's own
  recorded map and size. Several squads per round (episodes start where a new squad appears).
- Runs the real `Memory` and `plan()`. Simulates only our mice. Walls are the recorded
  walls; cells never recorded are blocked. The planner sees cells within 25 of a mouse,
  plus everything recorded before the squad spawned.
- Applies the server's wall-stop and collision-loser rules. Ignores enemies, traps, coins
  and deaths.

Run:
```
cd "<scratchpad>" && python3 bench.py <label> <cap_turns> <episodes_per_round>
# baseline used so far:  python3 bench.py base100 100 3   (about 75 s)
```
Writes `bench_<label>.json` with a summary and per-episode stats.

Baseline (`bench0` code, cap 100, 3 episodes per round, 32 episodes):

| metric | value |
|---|---|
| radial_gain_mean | 38.52 |
| radial_gain_min | 0.25 |
| moved_per_mouse_turn | 3.58 |
| reversal_rate | 0.143 |
| stuck_rate | 0.034 |
| idle_rate | 0.072 |
| collisions_per_mouse_turn | 0.078 |
| wall_stops_per_mouse_turn | 0.176 |

Validity checks done:
- Live game (same rounds): 3.73 cells per mouse-turn, wall stops 0.14 per mouse-turn. The replay is close on movement.
- Not modeled, so do not trust it for: banking, the teleport, fights, traps, the inner maze.

**Limit that matters most:** the recorded maps cover only 0.3–2.9% of each round's disk.
Every known cell is between radius ~290 and ~450. The inside of the maze was never observed.
So the benchmark can measure movement, reversals and collisions. It cannot measure banking.
Any change that claims to improve score must be checked live, or on a map that has been observed.

## 4. Experiments and their results

| change | where | result | status |
|---|---|---|---|
| sector target held 6 turns | strategy `plan` (`memory.sector`) | gain 38.52 → 38.44, reversal 0.143 → 0.145 | reverted (no effect) |
| target-kind hysteresis + frontier explore (`_frontier_step`, `memory.frontier`) | strategy `plan` | gain 38.52, reversal 0.143 (identical to baseline) | present in code, no measured effect; unproven |

The hysteresis change is in `bot/strategy.py` (search for `Hysteresis:` and `_frontier_step`) but
was written after the last backup, with no log of its own. Treat it as untested. Either measure
it against `bench0` on a harder setting or revert it with `cp /tmp/gameton_bak/strategy.py.bench0 bot/strategy.py`.

Earlier, measured and kept (on the live game, not the bench):
- Stale-turn fix: wait for the turn deadline computed at the GET; skip a POST that would land in the last 0.75 s. Live: 0 stale in the last runs.
- 429 handling: sleep 1.5 s on a rate-limit response, no immediate re-GET.
- Coins: `_triples` accepts `[x, y]` with no amount (the server sends it that way). Before this fix no coin was ever a target.
- Collisions: squad-wide occupancy per step and a resolver. Closed-loop replays: 0 collisions on three maps.
- Dead ends: `_route_bfs` looks up to 200 steps for a strictly closer cell; committed per mouse.
- Kill hunts (`hunts_of`): an empty mouse may dash at a visible enemy it can finish. Live round 18521: 5 dashes, about 9 kills counted in the log.

## 5. What is known to be wrong or missing

1. **No score is banked.** Game points stayed at 0 in every round. The benchmark cannot tell us why offline.
2. **The center is never reached.** Closest approach observed: 294 cells from the center (round 18521). Every recorded round shows known floor only in the ring between 290 and 450.
3. **Deaths are high** (37 in round 18521) and the cause is not counted. Add a death-cause counter from `moves[].reason` and `trapEvents` before tuning.
4. **Reversals** (0.14 per mouse-turn) concentrate in a few episodes. Hypothesis, unverified: the planner switches between "explore" and "center" targets as visibility of the center changes. Needs a test.
5. **Idle turns** of about 20–30 per round when the squad is dead and respawning. Low value.
6. **Mice may repeat a path into the same dead end** when the frontier step has no closer cell. The route to a frontier needs a check that it leaves the pocket.
7. **Other writer on the token.** Earlier, another process (pid 2920 or a system process) shared the token and caused "already submitted" responses. It was not confirmed to be stopped. Check `bot/logs/session.jsonl` for duplicate turns before trusting a live run.

## 6. Live-run rules

- Live runs use the real token and the test server. Do not start a longer live run without the user's approval. The user asked to halt live work.
- A short live check (30–50 turns) is acceptable for pacing or crash checks. Report: accepted, stale, duplicate, rate-limited, coins picked/banked, deaths.
- Logs: a live run appends to `bot/logs/session.jsonl`. Redirect console output to a scratchpad file.
- `timeout` is not installed on this Mac. Use the bot's own `--turns N`.

## 7. Diagnostic and analysis scripts (scratchpad)

- `diagnose.py`: per-round table of mouse-turns, coins seen, picks, pocket drops, deaths, idle turns, closest approach.
- `coverage.py`: known-map coverage per round (shows the 0.3–2.9% figure).
- `bench.py`: the offline benchmark (above).
- `replay.py`, `trace.py`, `mapview.py`, `deadend.py`, `closed_loop.py`: per-round replay, planner trace, ASCII map.

Note: many `dbg*.py` files in the scratchpad are one-off debugging scripts. Ignore them.

## 8. Recommended next steps (in order)

1. Decide whether to keep the hysteresis change. Measure it on the bench, or revert it. Record the number.
2. Add the death-cause counter to `bench.py` and to the live log summary. Without it, deaths cannot be reduced on purpose.
3. Test the reversal hypothesis: with explore/center hysteresis, does reversal drop below 0.10 and gain stay ≥ 38?
4. Only after the movement benchmark is stable: work on the inner maze. This needs observation. A round whose inside has been mapped is the only way to measure banking offline.
5. Ask the user before any live run longer than 50 turns.

## 9. Constraints

- No new dependencies. Standard library only.
- Keep `python3 -m bot.selftest` at `score=122` and `selftest ok`.
- Propose a plan and get approval before multi-file changes (the user asked for this).
- The user wants fast results. Keep changes small, measure them, and revert anything that does not improve the benchmark.
- Never print the token. Never commit.
- Do not claim a score, kill, or banking result that the logs do not show.
