"""Coin-first planner.

Scoring (from the rules): evacuating a mouse is +1, each coin it carries is +15,
a kill is +1, and a wiped expedition pays ceil(S × 0.005 × L). Coins dominate,
so the squad fills pockets and walks to the center exit. Fights are only for a
one-shot or to keep a lethal hit from deleting a loaded mouse.
"""

from __future__ import annotations

import heapq
import math

from bot.model import Arena, Enemy, Memory, Mouse, dash_range, penalty

DIRS = ("right", "left", "up", "down")
NEIGHBORS = ((1, 0), (-1, 0), (0, 1), (0, -1))
# How far a committed route may look, in steps of movement. Rim pockets need more than a
# few turns: round 18516 needs 38 steps and round 18518 needs 71 before any cell is closer
# to the center. A whole known map is a few thousand cells, so this costs a millisecond.
ROUTE_STEPS = 200
# How much closer than the start a route out of a dead end must get before it is worth
# taking. One cell of gain sent a mouse back into the pocket it had just left: live round
# 18556 walked (233,313) <-> (229,312) for 200 turns, and the pocket cell was 3.4 closer.
ROUTE_GAIN = 6.0
# Cells one route search may expand before it gives up.
ROUTE_CELLS = 8000
# How far the search for an unexplored edge may look, and how much closer to the center a
# turn's own move must get before the mouse stops exploring and just walks in.
FRONTIER_STEPS = 120
INWARD_GAIN = 3.0


def deltas(y_up: int) -> dict[str, tuple[int, int]]:
    return {
        "right": (1, 0),
        "left": (-1, 0),
        "up": (0, y_up),
        "down": (0, -y_up),
    }


def opposite(facing: str) -> str:
    return {"right": "left", "left": "right", "up": "down", "down": "up"}[facing]


def facing_of(dx: int, dy: int, y_up: int) -> str | None:
    table = deltas(y_up)
    for name, (sx, sy) in table.items():
        if (dx, dy) == (sx, sy):
            return name
    return None


def manhattan(a: tuple[int, int], b: tuple[int, int]) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def search(
    start: tuple[int, int],
    target: tuple[float, float],
    floors: set[tuple[int, int]],
    blocked: set[tuple[int, int]],
    allow_unknown: bool,
    max_expand: int = 6000,
    exact: tuple[int, int] | None = None,
) -> list[tuple[int, int]]:
    """A* step list toward target. Fog is walkable when allow_unknown, known walls are not.

    The old BFS refused to expand unknown cells, so every path stopped one step into
    the fog and carriers on the rim never got closer to the center.
    Empty means stay.
    """
    if exact is not None and exact == start:
        return []
    tx, ty = target

    def h(cell: tuple[int, int]) -> float:
        # Slightly inflated Manhattan keeps the search narrow across open fog.
        return 1.2 * (abs(cell[0] - tx) + abs(cell[1] - ty))

    def euclid2(cell: tuple[int, int]) -> float:
        return (cell[0] - tx) ** 2 + (cell[1] - ty) ** 2

    prev: dict[tuple[int, int], tuple[int, int] | None] = {start: None}
    dist = {start: 0}
    heap: list[tuple[float, float, tuple[int, int]]] = [(h(start), euclid2(start), start)]
    best = start
    best_key = (euclid2(start), 0)
    expanded = 0
    found: tuple[int, int] | None = None
    closed: set[tuple[int, int]] = set()
    while heap:
        _f, _h, cur = heapq.heappop(heap)
        if cur in closed:
            continue
        closed.add(cur)
        expanded += 1
        if expanded > max_expand:
            break
        if exact is not None and cur == exact:
            found = cur
            break
        key = (euclid2(cur), dist[cur])
        if key < best_key:
            best_key = key
            best = cur
        if cur != start and cur not in floors and not allow_unknown:
            continue
        for dx, dy in NEIGHBORS:
            nxt = (cur[0] + dx, cur[1] + dy)
            if nxt in closed or nxt in blocked:
                continue
            if nxt not in floors and not (allow_unknown or nxt == exact):
                continue
            nd = dist[cur] + 1
            if nd >= dist.get(nxt, 1 << 30):
                continue
            prev[nxt] = cur
            dist[nxt] = nd
            # Ties go to the cell nearest in a straight line, so the walk is diagonal.
            heapq.heappush(heap, (nd + h(nxt), euclid2(nxt), nxt))
    goal = found if found is not None else best
    if goal == start:
        return []
    path: list[tuple[int, int]] = []
    cur: tuple[int, int] | None = goal
    while cur is not None and cur != start:
        path.append(cur)
        cur = prev[cur]
    path.reverse()
    return path


# Balls seen on the turn before, with the way they were rolling: a ball leaves the 180° arc
# behind the squad and keeps rolling, and that is how mice were still hit after the visible
# balls were avoided. Cleared when the round changes.
_BALL_SEEN: dict[str, list[tuple[tuple[int, int], str, int]]] = {}


def _roll(
    pos: tuple[int, int],
    facing: str,
    steps: int,
    memory: Memory,
    table: dict[str, tuple[int, int]],
) -> list[tuple[int, int]]:
    """Cells a ball crosses over `steps` cells of travel, bouncing off what we know."""
    cells: list[tuple[int, int]] = []
    for _ in range(steps):
        if facing not in table:
            break
        dx, dy = table[facing]
        nxt = (pos[0] + dx, pos[1] + dy)
        if nxt in memory.walls or nxt in memory.blocked or nxt not in memory.floors:
            facing = opposite(facing)
            dx, dy = table[facing]
            nxt = (pos[0] + dx, pos[1] + dy)
            if nxt in memory.walls or nxt in memory.blocked or nxt not in memory.floors:
                break
        cells.append(nxt)
        pos = nxt
    return cells


def ball_cells(arena: Arena, memory: Memory) -> set[tuple[int, int]]:
    """Cells a rolling ball crosses this turn, the hit of 75% of max HP it carries.

    Six cells, not the four the rules quote, and the ball itself: round 18553 log shows
    a ball 4 cells along its axis on one turn and 6 on the next (the bounce inside the
    turn), and our mice took the hit at step 1 to 5 of their paths all the same.
    """
    table = deltas(memory.y_up)
    danger: set[tuple[int, int]] = set()
    for ball in arena.traps:
        if not ball.active or ball.facing not in table:
            continue
        pos = ball.position
        facing = ball.facing
        danger.add(pos)
        for _ in range(6):
            dx, dy = table[facing]
            nxt = (pos[0] + dx, pos[1] + dy)
            if nxt in memory.walls or nxt in memory.blocked or nxt not in memory.floors:
                facing = opposite(facing)
                dx, dy = table[facing]
                nxt = (pos[0] + dx, pos[1] + dy)
                if nxt in memory.walls or nxt in memory.blocked or nxt not in memory.floors:
                    break
            danger.add(nxt)
            pos = nxt
    seen = _BALL_SEEN.setdefault(arena.round_id, [])
    for pos, facing, turn in seen:
        if turn != arena.turn_no - 1:
            continue
        danger.add(pos)
        for cell in _roll(pos, facing, 6, memory, table):
            danger.add(cell)
    _BALL_SEEN[arena.round_id] = [
        (ball.position, ball.facing, arena.turn_no) for ball in arena.traps if ball.active
    ]
    return danger


def can_hit(enemy: Enemy, mouse: Mouse, memory: Memory) -> bool:
    if mouse.immunity > 0 or enemy.dash_cooldown > 0:
        return False
    table = deltas(memory.y_up)
    if enemy.facing not in table:
        return False
    dx, dy = table[enemy.facing]
    rel = (mouse.position[0] - enemy.position[0], mouse.position[1] - enemy.position[1])
    if rel[0] * dx + rel[1] * dy < 0:
        return False
    stop = (mouse.position[0] - dx, mouse.position[1] - dy)
    if stop in memory.walls or stop in memory.blocked:
        return False
    reach = dash_range(enemy.speed, enemy.boots, enemy.cheese > 0)
    return manhattan(enemy.position, stop) <= reach


def hit_damage(our_facing: str, enemy_facing: str, y_up: int) -> int:
    table = deltas(y_up)
    incoming = (-table[enemy_facing][0], -table[enemy_facing][1])
    front = table[our_facing]
    back = (-front[0], -front[1])
    if incoming == front:
        return 20
    if incoming == back:
        return 50
    return 30


def total_damage(facing: str, attackers: list[Enemy], armor: int, y_up: int) -> int:
    damages = [hit_damage(facing, enemy.facing, y_up) for enemy in attackers]
    if not damages:
        return 0
    if armor > 0:
        damages.remove(max(damages))
    return sum(damages)


def try_dash(
    mouse: Mouse,
    enemy: Enemy,
    memory: Memory,
    floors: set[tuple[int, int]],
    blocked: set[tuple[int, int]],
) -> dict | None:
    """Dash only when the geometry already matches our facing and the hit kills."""
    if mouse.dash_cooldown > 0 or enemy.immunity > 0 or enemy.armor > 0:
        return None
    if mouse.id not in enemy.seen_by:
        return None
    if not memory.y_confirmed and mouse.facing in ("up", "down"):
        return None
    table = deltas(memory.y_up)
    if mouse.facing not in table:
        return None
    damage = _attack_damage(mouse.facing, enemy.facing, memory.y_up)
    if damage < enemy.hp:
        return None
    dx, dy = table[mouse.facing]
    stop = (enemy.position[0] - dx, enemy.position[1] - dy)
    if stop in blocked or stop in memory.walls:
        return None
    normal = dash_range(mouse.speed, mouse.boots, False)
    boosted = dash_range(mouse.speed, mouse.boots, True)
    use_boost = False
    reach = normal
    if manhattan(mouse.position, stop) > normal and mouse.cheese > 0 and manhattan(mouse.position, stop) <= boosted:
        use_boost = True
        reach = boosted
    path = search(
        mouse.position,
        stop,
        floors,
        blocked | {enemy.position},
        allow_unknown=False,
        max_expand=4000,
        exact=stop,
    )
    if mouse.position != stop and (not path or path[-1] != stop):
        return None
    steps = 0 if mouse.position == stop else len(path)
    if steps > reach:
        return None
    full = list(path) + [enemy.position]
    cmd: dict = {"id": mouse.id, "path": [list(p) for p in full], "target": enemy.id}
    if use_boost:
        cmd["boost"] = True
    return cmd


def _attack_damage(attack_facing: str, victim_facing: str, y_up: int) -> int:
    """Damage of a strike whose last step uses attack_facing."""
    table = deltas(y_up)
    incoming = (-table[attack_facing][0], -table[attack_facing][1])
    front = table[victim_facing]
    back = (-front[0], -front[1])
    if incoming == front:
        return 20
    if incoming == back:
        return 50
    return 30


def validate(cmd: dict, mouse: Mouse) -> str | None:
    keys = set(cmd) - {"id"}
    if "heal" in cmd:
        if keys - {"heal"}:
            return "heal mixed with another action"
        if not (1 <= int(cmd["heal"]) <= mouse.cheese):
            return "heal amount"
        return None
    if "facing" in cmd and "path" not in cmd:
        if cmd["facing"] not in DIRS:
            return "bad facing"
        return None
    path = cmd.get("path")
    if not path:
        return "empty path"
    prev = mouse.position
    for step in path:
        if abs(step[0] - prev[0]) + abs(step[1] - prev[1]) != 1:
            return "path not 4-connected"
        prev = (step[0], step[1])
    if "target" in cmd:
        steps = len(path) - 1
        reach = dash_range(mouse.speed, mouse.boots, bool(cmd.get("boost")))
        if steps > reach:
            return "dash too long"
        if cmd.get("boost") and mouse.cheese < 1:
            return "boost without cheese"
    elif len(path) > mouse.speed:
        return "path longer than speed"
    return None


def _loot_targets(arena: Arena, memory: Memory) -> list[tuple[float, tuple[int, int], str]]:
    """Loot from memory, so a pile that left the 180° view is still a target."""
    targets: list[tuple[float, tuple[int, int], str]] = []
    for x, y, kind, amount in memory.visible_loot():
        if kind == "coin":
            targets.append((15.0 * amount, (x, y), "coin"))
        elif kind == "bag":
            targets.append((15.0 * amount, (x, y), "bag"))
        elif kind == "boots":
            targets.append((70.0, (x, y), "boots"))
        elif kind == "belt":
            targets.append((55.0, (x, y), "belt"))
    for pos in arena.armors:
        targets.append((28.0, pos, "armor"))
    for pos in arena.caps:
        # A cap eats one trap damage, and a trap is what kills this squad: rounds 18565 and
        # 18566 lost 16 and 13 mice to trap steps, against 10 to enemies. A cap was priced
        # below a single coin.
        targets.append((45.0, pos, "cap"))
    for x, y, amount in arena.cheese:
        if amount > 0:
            # Cheese is 50 HP: worth walking for, not just stepping on.
            targets.append((30.0, (x, y), "cheese"))
    return targets


def _wants_loot(mouse: Mouse, kind: str) -> bool:
    if kind in ("coin", "bag"):
        return mouse.coins < mouse.coin_cap
    if kind == "boots":
        return mouse.boots <= 0 and mouse.speed < 7
    if kind == "belt":
        return mouse.belt <= 0
    if kind == "armor":
        return mouse.armor <= 0
    if kind == "cap":
        return mouse.cap <= 0
    if kind == "cheese":
        return mouse.cheese < mouse.cheese_cap and (mouse.cheese == 0 or mouse.hp < 80)
    return False


def _should_evac(
    mouse: Mouse,
    dist_exit: float | None,
    dist_loot: float | None,
    turns_left: int | None,
    exit_known: bool,
) -> bool:
    """Bank as soon as we carry a coin. Only a pile almost underfoot is worth the detour."""
    if mouse.coins <= 0 or dist_exit is None:
        return False
    if mouse.coins >= mouse.coin_cap:
        return True
    return not (dist_loot is not None and dist_loot <= 3)


def _sector_target(mouse: Mouse, index: int, memory: Memory) -> tuple[float, float]:
    """Fan the squad out. A shared shortest path to the center collapses all 10 mice into one file."""
    angle = index * (2 * math.pi / 10)
    if memory.center is not None:
        vx = memory.center[0] - mouse.position[0]
        vy = memory.center[1] - mouse.position[1]
        side = (index - 4.5) * 4
        norm = math.hypot(vx, vy) or 1.0
        return (
            mouse.position[0] + vx * 0.8 + (-vy / norm) * side,
            mouse.position[1] + vy * 0.8 + (vx / norm) * side,
        )
    # Keep walking away from the spawn. Targets near the anchor send the squad
    # back into a one-way door and the server cuts every step with reason=spawn.
    anchor = memory.spawn_anchor or (float(mouse.position[0]), float(mouse.position[1]))
    vx = mouse.position[0] - anchor[0]
    vy = mouse.position[1] - anchor[1]
    if abs(vx) < 1 and abs(vy) < 1:
        vx, vy = math.cos(angle), math.sin(angle)
    norm = math.hypot(vx, vy) or 1.0
    side = (index - 4.5) * 7
    return (
        mouse.position[0] + (vx / norm) * 36 + (-vy / norm) * side,
        mouse.position[1] + (vy / norm) * 36 + (vx / norm) * side,
    )


def _spiral(n: int) -> tuple[int, int]:
    """Square spiral around the estimated center. Step 1 is the center itself."""
    if n <= 1:
        return 0, 0
    x = y = 0
    seen = 1
    step = 1
    dirs = ((1, 0), (0, 1), (-1, 0), (0, -1))
    while True:
        for facing in range(4):
            for _ in range(step):
                x += dirs[facing][0]
                y += dirs[facing][1]
                seen += 1
                if seen >= n:
                    return x, y
            if facing % 2 == 1:
                step += 1


def _flee_target(mouse: Mouse, attackers: list[Enemy]) -> tuple[float, float]:
    fx = sum(mouse.position[0] - enemy.position[0] for enemy in attackers)
    fy = sum(mouse.position[1] - enemy.position[1] for enemy in attackers)
    if fx == 0 and fy == 0:
        fx = 1
    scale = 14 / max(1.0, math.hypot(fx, fy))
    return (mouse.position[0] + fx * scale, mouse.position[1] + fy * scale)


def _gain(start: tuple[int, int], end: tuple[int, int], target: tuple[float, float]) -> float:
    return math.hypot(start[0] - target[0], start[1] - target[1]) - math.hypot(end[0] - target[0], end[1] - target[1])


def _greedy_toward(
    start: tuple[int, int],
    target: tuple[float, float],
    blocked: set[tuple[int, int]],
    speed: int,
) -> list[tuple[int, int]]:
    """Walk at full speed toward the center. Fog is not a wall, so one BFS step was a stall."""
    x, y = start
    path: list[tuple[int, int]] = []
    occupied = {start}
    for _ in range(speed):
        options = []
        for dx, dy in NEIGHBORS:
            nxt = (x + dx, y + dy)
            if nxt in blocked or nxt in occupied:
                continue
            options.append(((nxt[0] - target[0]) ** 2 + (nxt[1] - target[1]) ** 2, nxt))
        if not options:
            break
        options.sort()
        nxt = options[0][1]
        here = math.hypot(x - target[0], y - target[1])
        there = math.hypot(nxt[0] - target[0], nxt[1] - target[1])
        # Stop on the center cell. Walking through it records the wrong exit.
        if there > here and here <= 1.5:
            break
        path.append(nxt)
        occupied.add(nxt)
        x, y = nxt
        if there <= 0.6:
            break
    return path


def _extend_line(
    path: list[tuple[int, int]],
    start: tuple[int, int],
    speed: int,
    blocked: set[tuple[int, int]],
) -> list[tuple[int, int]]:
    """Keep walking off the known map. One probe step per turn leaves the squad in spawn."""
    if not path or len(path) >= speed:
        return path[:speed]
    prev = start if len(path) == 1 else path[-2]
    dx, dy = path[-1][0] - prev[0], path[-1][1] - prev[1]
    if abs(dx) + abs(dy) != 1:
        return path
    out = list(path)
    while len(out) < speed:
        nxt = (out[-1][0] + dx, out[-1][1] + dy)
        if nxt in blocked or nxt in out:
            break
        out.append(nxt)
    return out


def _trim(path: list[tuple[int, int]], reserved: set[tuple[int, int]], banned: set[tuple[int, int]]) -> list[tuple[int, int]]:
    out = []
    for step in path:
        if step in banned:
            break
        out.append(step)
    while out and out[-1] in reserved:
        out.pop()
    return out


def _reach_step(
    start: tuple[int, int],
    target: tuple[float, float],
    walls: set[tuple[int, int]],
    speed: int,
) -> list[tuple[int, int]]:
    """Path of at most `speed` steps to the reachable cell nearest the target.

    Only cells this turn can reach are considered, so a dead end cannot send the path
    back the way it came. Known walls are blocked, fog is walkable. Returns [] when no
    reachable cell is strictly closer than the start.
    """
    tx, ty = target
    here = math.hypot(start[0] - tx, start[1] - ty)
    prev: dict[tuple[int, int], tuple[int, int] | None] = {start: None}
    frontier = [start]
    depth = {start: 0}
    best = start
    best_d = here
    for _ in range(speed):
        nxt_frontier = []
        for cur in frontier:
            for dx, dy in NEIGHBORS:
                nxt = (cur[0] + dx, cur[1] + dy)
                if nxt in prev or nxt in walls:
                    continue
                prev[nxt] = cur
                depth[nxt] = depth[cur] + 1
                nxt_frontier.append(nxt)
                d = math.hypot(nxt[0] - tx, nxt[1] - ty)
                if d < best_d - 1e-9:
                    best_d = d
                    best = nxt
        frontier = nxt_frontier
    if best == start:
        return []
    path: list[tuple[int, int]] = []
    cur: tuple[int, int] | None = best
    while cur is not None and cur != start:
        path.append(cur)
        cur = prev[cur]
    path.reverse()
    return path


def _route_bfs(
    start: tuple[int, int],
    target: tuple[float, float],
    walls: set[tuple[int, int]],
    horizon: int,
) -> tuple[dict[tuple[int, int], tuple[int, int] | None], dict[tuple[int, int], int], list[tuple[int, int]]]:
    """Level-by-level walk out to `horizon` steps toward the first cells closer to target.

    Stops at the first depth holding a cell strictly closer than `start`: the shortest
    detour out of a dead end. Fog is walkable, known walls are not.
    """
    tx, ty = target
    here = math.hypot(start[0] - tx, start[1] - ty)
    prev: dict[tuple[int, int], tuple[int, int] | None] = {start: None}
    depth = {start: 0}
    frontier = [start]
    seen = 1
    for step in range(1, horizon + 1):
        nxt_frontier: list[tuple[int, int]] = []
        closer: list[tuple[int, int]] = []
        for cur in frontier:
            for dx, dy in NEIGHBORS:
                nxt = (cur[0] + dx, cur[1] + dy)
                if nxt in prev or nxt in walls:
                    continue
                prev[nxt] = cur
                depth[nxt] = step
                nxt_frontier.append(nxt)
                if math.hypot(nxt[0] - tx, nxt[1] - ty) < here - ROUTE_GAIN:
                    closer.append(nxt)
        seen += len(nxt_frontier)
        if seen > ROUTE_CELLS:
            # A 200-step horizon over open fog is a quarter of a million cells: five mice
            # of that per turn stopped the live bot dead at turn 44 of round 18558.
            break
        if closer:
            return prev, depth, closer
        if not nxt_frontier:
            break
        frontier = nxt_frontier
    return prev, depth, []


def _path_to(
    start: tuple[int, int],
    end: tuple[int, int],
    walls: set[tuple[int, int]],
    limit: int,
) -> list[tuple[int, int]]:
    """Breadth-first path from start to end, at most `limit` steps. Empty when unreachable."""
    if start == end:
        return []
    prev: dict[tuple[int, int], tuple[int, int] | None] = {start: None}
    frontier = [start]
    for _ in range(limit):
        nxt_frontier: list[tuple[int, int]] = []
        for cur in frontier:
            for dx, dy in NEIGHBORS:
                nxt = (cur[0] + dx, cur[1] + dy)
                if nxt in prev or nxt in walls:
                    continue
                prev[nxt] = cur
                if nxt == end:
                    path: list[tuple[int, int]] = []
                    at: tuple[int, int] = nxt
                    while at != start:
                        path.append(at)
                        at = prev[at]  # type: ignore[assignment]
                    path.reverse()
                    return path
                nxt_frontier.append(nxt)
        if not nxt_frontier:
            break
        frontier = nxt_frontier
    return []


def _route_step(
    start: tuple[int, int],
    target: tuple[float, float],
    walls: set[tuple[int, int]],
    speed: int,
    memory: Memory,
    mouse_id: str,
) -> list[tuple[int, int]]:
    """Step along a route to a strictly closer cell, committed per mouse.

    With no commitment, a cell reachable this turn comes first, so open ground never
    detours. When nothing in reach is closer, the search widens to the whole route: up to
    ROUTE_STEPS steps, at the first depth where a strictly closer cell exists. Those first
    steps may lead away from the target, which is the only way out of a dead end, so the
    end is kept per mouse and followed to the letter: a fresh greedy step would walk
    straight back into the pocket. The route is dropped once its end is reached,
    unreachable, no longer closer, or followed far past the turns it should need.
    """
    tx, ty = target
    horizon = ROUTE_STEPS
    here = math.hypot(start[0] - tx, start[1] - ty)
    committed = memory.route.get(mouse_id)
    age = memory.route_turns.get(mouse_id, 0)
    if committed is not None and age <= horizon // max(1, speed) + 4:
        end_d = math.hypot(committed[0] - tx, committed[1] - ty)
        if committed != start and end_d < here - 1e-9:
            path = _path_to(start, committed, walls, horizon)
            if path:
                memory.route_turns[mouse_id] = age + 1
                return path[:speed]
    memory.route.pop(mouse_id, None)
    memory.route_turns.pop(mouse_id, None)
    direct = _reach_step(start, target, walls, speed)
    if direct:
        return direct
    prev, depth, closer = _route_bfs(start, target, walls, horizon)
    if not closer:
        return []
    end = min(closer, key=lambda c: (math.hypot(c[0] - tx, c[1] - ty), depth[c]))
    memory.route[mouse_id] = end
    memory.route_turns[mouse_id] = 0
    path = []
    cur: tuple[int, int] | None = end
    while cur is not None and cur != start:
        path.append(cur)
        cur = prev[cur]
    path.reverse()
    return path[:speed]


def _slide_step(
    start: tuple[int, int],
    target: tuple[float, float],
    walls: set[tuple[int, int]],
    memory: Memory,
    mouse_id: str,
) -> list[tuple[int, int]]:
    """Wall dead end: take one step sideways along the wall and keep that direction.

    The direction is stored per mouse, so the next turn keeps sliding the same way
    instead of walking back to where it came from.
    """
    tx, ty = target
    side = memory.slide.get(mouse_id)
    if side is None:
        vx, vy = tx - start[0], ty - start[1]
        # Perpendicular to the way we want to go; the sign is fixed by the first attempt.
        side = (-1, 0) if abs(vx) < abs(vy) else (0, -1)
        memory.slide[mouse_id] = side
    options = [side, (-side[0], -side[1])]
    for dx, dy in options:
        nxt = (start[0] + dx, start[1] + dy)
        if nxt not in walls:
            memory.slide[mouse_id] = (dx, dy)
            return [nxt]
    return []


def _free_steps(
    path: list[tuple[int, int]],
    start: tuple[int, int],
    occupancy: list[set[tuple[int, int]]],
    speed: int,
) -> list[tuple[int, int]]:
    """Cut the path at the first cell another mouse holds on the same step.

    All mice move together, one step per index, so a cell taken at step k cannot be entered
    at step k. Following into the cell the leader has just left is fine: that cell is free
    at that step. Without this the server answers collision and every mouse in a corridor
    freezes for as long as the pile lasts.
    """
    out: list[tuple[int, int]] = []
    for step in range(1, min(len(path), speed) + 1):
        cell = path[step - 1]
        if cell == start or cell in occupancy[step]:
            break
        out.append(cell)
    return out


def _occupy(
    occupancy: list[set[tuple[int, int]]],
    start: tuple[int, int],
    path: list[tuple[int, int]],
    steps: int,
) -> None:
    """Mark where this mouse stands at every step of the turn, staying put after its last."""
    last = start
    for step in range(1, steps + 1):
        if step <= len(path):
            last = path[step - 1]
        occupancy[step].add(last)


def _resolve_paths(
    entries: list[tuple[str, tuple[int, int], list[tuple[int, int]]]],
    steps: int,
) -> dict[str, list[tuple[int, int]]]:
    """Shrink paths until no two mice stand on one cell on the same step.

    All mice move together, one step per index, and a mouse that has finished its path
    stays on its last cell for the rest of the turn. The server answers collision for a
    shared cell, and then every mouse in the corridor freezes, so the path that moves less
    gives up its last step and the mouse heading further keeps its way through.
    """
    paths = {mid: list(path) for mid, _start, path in entries}
    starts = {mid: start for mid, start, _path in entries}
    for _ in range(sum(len(path) for path in paths.values()) + 1):
        taken: list[dict[tuple[int, int], str]] = [{} for _ in range(steps + 1)]
        clash: tuple[str, str] | None = None
        for mid, path in paths.items():
            at = starts[mid]
            for step in range(1, steps + 1):
                if step <= len(path):
                    at = path[step - 1]
                other = taken[step].get(at)
                if other is not None and other != mid and clash is None:
                    clash = (other, mid)
                taken[step][at] = mid
        if clash is None:
            return paths
        first, second = clash
        # A mouse whose path runs through the other one's start is queueing behind it, so it
        # is the one that stops a step short. Otherwise the shorter path gives way, and a
        # mouse that stands still is never asked to move.
        victim: str | None
        if paths[first] and starts[second] in paths[first]:
            victim = first
        elif paths[second] and starts[first] in paths[second]:
            victim = second
        elif not paths[first]:
            victim = second
        elif not paths[second]:
            victim = first
        else:
            victim = first if len(paths[first]) < len(paths[second]) else second
        if not paths[victim]:
            return paths
        paths[victim].pop()
    return paths


def _frontier_step(
    start: tuple[int, int],
    memory: Memory,
    walls: set[tuple[int, int]],
    speed: int,
    mouse_id: str,
) -> list[tuple[int, int]]:
    """Step toward the nearest unexplored edge that lies inward of the mouse.

    The known map is a ring band around the center: every recorded round has floor cells
    only between radius 280 and 419, and the way in is a gap in the ring the squad has not
    seen. A step that is merely closer to the center walks the ring and flips back, so when
    that is all there is the mouse heads for unknown space instead, and keeps that target
    until it arrives. Without this nothing ever gets near the center.
    """
    if memory.center is None or not memory.frontier:
        return []
    cx, cy = memory.center
    here = math.hypot(start[0] - cx, start[1] - cy)
    committed = memory.route.get(mouse_id)
    if committed is not None and committed in memory.frontier:
        age = memory.route_turns.get(mouse_id, 0)
        if age <= FRONTIER_STEPS // max(1, speed) + 8 and math.hypot(
            committed[0] - cx, committed[1] - cy
        ) < here - 2:
            path = _path_to(start, committed, walls, ROUTE_STEPS)
            if path:
                memory.route_turns[mouse_id] = age + 1
                return path[:speed]
    memory.route.pop(mouse_id, None)
    memory.route_turns.pop(mouse_id, None)
    prev: dict[tuple[int, int], tuple[int, int] | None] = {start: None}
    frontier = [start]
    best: tuple[int, int] | None = None
    for _ in range(FRONTIER_STEPS):
        nxt_frontier: list[tuple[int, int]] = []
        best_d = here - 2
        for cur in frontier:
            for dx, dy in NEIGHBORS:
                cell = (cur[0] + dx, cur[1] + dy)
                if cell in prev or cell in walls:
                    continue
                prev[cell] = cur
                nxt_frontier.append(cell)
                if cell not in memory.frontier:
                    continue
                d = math.hypot(cell[0] - cx, cell[1] - cy)
                if d < best_d:
                    best = cell
                    best_d = d
        if best is not None or not nxt_frontier:
            break
        frontier = nxt_frontier
    if best is None:
        return []
    memory.route[mouse_id] = best
    memory.route_turns[mouse_id] = 0
    path: list[tuple[int, int]] = []
    at: tuple[int, int] | None = best
    while at is not None and at != start:
        path.append(at)
        at = prev[at]
    path.reverse()
    return path[:speed]


def _learn_refused(arena: Arena, memory: Memory) -> None:
    """Remember a step the server cut as a collision, and forget the ones walked through.

    In round 18552 one mouse stood on the same cell for over 100 turns: its route ended on
    a cell the server answered `collision` at step 0, with no second mouse of ours in the
    round, so the cell holds a mouse of another squad that the 180° view misses. The map
    knew nothing of it, the route stayed committed, and every turn the same path was sent.
    A refused step drops the commitment and counts as stuck, so the next turn plans again.
    """
    for result in arena.moves:
        path = memory.last_paths.get(result.mouse_id) or []
        if not path:
            continue
        if result.reason in ("collision", "wall") and result.steps < len(path):
            memory.route.pop(result.mouse_id, None)
            memory.route_turns.pop(result.mouse_id, None)
            memory.stuck[result.mouse_id] = memory.stuck.get(result.mouse_id, 0) + 2
        if result.reason == "dead" and result.steps == 0:
            # A mouse that is already dead when the turn starts stood on a full trap: the
            # server fires traps under standing mice before it applies any command. Round
            # 18573 lost mice at turns 13 and 19 that way with no path to blame.
            memory.blocked.add(result.position)
            memory.traps[result.position] = {"type": "hit", "active_from": 0}
        if result.reason == "trap" and result.steps < len(path):
            # The server never lists a hidden trap: trapEvents is empty in every recorded
            # round, so the only way to learn one is to be hit. Remember the cell, or the
            # squad behind the mouse walks into it too (round 18557: 13 trap deaths).
            cell = path[result.steps]
            memory.blocked.add(cell)
            memory.traps[cell] = {"type": "hit", "active_from": 0}


def _ring_step(
    start: tuple[int, int],
    memory: Memory,
    blocked: set[tuple[int, int]],
    speed: int,
    mouse_id: str,
) -> list[tuple[int, int]]:
    """Walk the ring corridor one way round to find a radial way in, never turning back.

    The rules put two ring corridors in the maze, one at the outer border and one at about
    half the radius, and every recorded round stops short of the second: round 18521 reached
    radius 293, round 18556 radius 204 of a 411 disk. The way on to the centre is a radial
    corridor off the ring, so a mouse that cannot get closer has to cover the ring. Crossing
    it both ways only undoes it, so each mouse keeps one hand for the whole round and never
    steps outward.
    """
    if memory.center is None:
        return []
    cx, cy = memory.center
    hand = memory.sweep.get(mouse_id)
    if hand is None:
        # One hand per mouse for the round, never re-chosen: the sector-sharing variant
        # (pick the way with the nearest uncovered degree) flipped hands and measured worse
        # (gain 39.44 -> 38.81, idle 0.135 -> 0.177, reversals 0.087 -> 0.096).
        hand = 1 if sum(map(ord, mouse_id)) % 2 else -1
        memory.sweep[mouse_id] = hand
    path: list[tuple[int, int]] = []
    pos = start
    for _ in range(speed):
        r = math.hypot(pos[0] - cx, pos[1] - cy)
        best: tuple[float, tuple[int, int]] | None = None
        for dx, dy in NEIGHBORS:
            nxt = (pos[0] + dx, pos[1] + dy)
            if nxt in blocked or nxt in path:
                continue
            nr = math.hypot(nxt[0] - cx, nxt[1] - cy)
            if nr > r + 2.5:
                continue
            # Progress with the hand around the centre, and every cell gained inward.
            tang = ((pos[0] - cx) * -dy + (pos[1] - cy) * dx) * hand
            score = (r - nr) * 4.0 + tang * 0.25
            if best is None or score > best[0]:
                best = (score, nxt)
        if best is None or best[0] <= 0:
            break
        pos = best[1]
        path.append(pos)
    return path


def plan(arena: Arena, memory: Memory) -> dict:
    notes: list[str] = []
    memory.planned_paths = {}
    mice = list(arena.mice)
    if not mice:
        return {"mice": [], "recall": False, "notes": ["no mice"]}

    if 0 < len(mice) <= 3:
        losses_if = memory.expedition_deaths + memory.expedition_recalls + len(mice)
        fine = penalty(memory.score, losses_if)
        poor = all(m.coins == 0 for m in mice) and (not memory.center_sure or all(m.hp <= 30 for m in mice))
        if poor and fine <= 2 and arena.turn_no > 15 and len(mice) <= 2 and not arena.enemies:
            memory.pending_recall = len(mice)
            notes.append(f"recall {len(mice)} mice, penalty<={fine}")
            return {"mice": [], "recall": True, "notes": notes}

    _learn_refused(arena, memory)
    for mouse in mice:
        if memory.stuck.get(mouse.id, 0) >= 5:
            # Standing still for five turns is a stale commitment, not a wall: plan again.
            memory.route.pop(mouse.id, None)
    floors = set(memory.floors)
    for mouse in mice:
        floors.add(mouse.position)
    walls = set(memory.walls) | set(memory.blocked)
    balls = ball_cells(arena, memory)
    active_traps = memory.active_traps(arena.turn_no)
    reserved: set[tuple[int, int]] = set()
    commands: list[dict] = []
    busy: set[str] = set()
    # Where each mouse stands at each step of this turn. A mouse that does not move blocks
    # its cell for the whole turn; one that moves frees it at step 1, so the mouse behind
    # can follow into it.
    steps = max(mouse.speed for mouse in mice)
    occupancy: list[set[tuple[int, int]]] = [set() for _ in range(steps + 1)]

    attackers_of: dict[str, list[Enemy]] = {}
    for mouse in mice:
        attackers_of[mouse.id] = [enemy for enemy in arena.enemies if can_hit(enemy, mouse, memory)]
    # A kill is one point and the first tie-break, and the rules pay it only to the team with
    # the single highest damage on the mouse. With 10 enemy squads on the map there is always
    # a wounded one, so an empty mouse looks for a finish instead of walking past it.
    hunts_of: dict[str, Enemy] = {}
    for mouse in mice:
        if mouse.coins > 0 or mouse.dash_cooldown > 0:
            continue
        best = None
        best_d = 1 << 30
        for enemy in arena.enemies:
            if enemy.armor > 0 or enemy.immunity > 0:
                continue
            if mouse.id not in enemy.seen_by:
                continue
            # Striking along the enemy's own facing lands on its back for 50. Only a mouse
            # this can finish is worth walking to; anything tougher just hits back.
            behind = _attack_damage(enemy.facing, enemy.facing, memory.y_up)
            if enemy.hp > behind:
                continue
            d = manhattan(mouse.position, enemy.position)
            if d < best_d:
                best_d = d
                best = enemy
        if best is not None:
            hunts_of[mouse.id] = best

    for mouse in mice:
        attackers = attackers_of[mouse.id]
        if not attackers:
            continue
        dmg_now = total_damage(mouse.facing, attackers, mouse.armor, memory.y_up)
        best_face = mouse.facing
        best_dmg = dmg_now
        for facing in DIRS:
            dealt = total_damage(facing, attackers, mouse.armor, memory.y_up)
            if dealt < best_dmg:
                best_dmg = dealt
                best_face = facing
        if mouse.armor > 0 and len(attackers) == 1:
            continue
        kill = None
        if mouse.coins == 0:
            for enemy in attackers:
                kill = try_dash(mouse, enemy, memory, floors, walls | active_traps)
                if kill:
                    break
        if kill and (mouse.armor > 0 or mouse.hp > dmg_now):
            commands.append(kill)
            busy.add(mouse.id)
            reserved.add(mouse.position)
            notes.append(f"{mouse.id} dash {kill['target']}")
            continue
        need = min(mouse.cheese, max(1, math.ceil((100 - mouse.hp) / 50))) if mouse.hp < 100 else 0
        healed = min(100, mouse.hp + 50 * need)
        if need and mouse.hp <= dmg_now < healed:
            commands.append({"id": mouse.id, "heal": need})
            busy.add(mouse.id)
            reserved.add(mouse.position)
            notes.append(f"{mouse.id} heal {need}")
            continue
        if best_face != mouse.facing and mouse.hp <= dmg_now and best_dmg < dmg_now:
            commands.append({"id": mouse.id, "facing": best_face})
            busy.add(mouse.id)
            reserved.add(mouse.position)
            notes.append(f"{mouse.id} turn {best_face} to take {best_dmg}")

    # Finish a wounded enemy we are not being hit by: dash needs the head already on it.
    for mouse in mice:
        if mouse.id in busy or mouse.coins > 0:
            continue
        hunt = hunts_of.get(mouse.id)
        if hunt is None:
            continue
        dash = try_dash(mouse, hunt, memory, floors, walls | active_traps)
        if dash:
            commands.append(dash)
            busy.add(mouse.id)
            reserved.add(mouse.position)
            notes.append(f"{mouse.id} kill {hunt.id[:6]} hp{hunt.hp}")

    # Heal before the next hit lands. Waiting for an enemy to be in reach meant a mouse
    # with 50 HP and cheese in its pocket died to a hit from behind, out of the 180° view.
    for mouse in mice:
        if mouse.id in busy or mouse.cheese <= 0 or mouse.hp > 50:
            continue
        commands.append({"id": mouse.id, "heal": 1})
        busy.add(mouse.id)
        reserved.add(mouse.position)
        notes.append(f"{mouse.id} heal 1 at hp {mouse.hp}")

    for mouse in mice:
        if mouse.id in busy:
            _occupy(occupancy, mouse.position, [], steps)

    loot = _loot_targets(arena, memory)
    exit_point: tuple[float, float] | None = None
    exact_exit = memory.exit_cell
    if exact_exit is not None:
        exit_point = (float(exact_exit[0]), float(exact_exit[1]))
    elif memory.center is not None:
        # Only a known floor next to the center can be the teleport. The closest floor
        # in a rim-only view sat 2-3 cells from the squad and carriers parked on it.
        closest = memory.closest_floor(memory.center)
        if (
            closest
            and closest not in memory.not_exit
            and math.hypot(closest[0] - memory.center[0], closest[1] - memory.center[1]) <= 8
        ):
            exact_exit = closest
            exit_point = (float(closest[0]), float(closest[1]))
        else:
            exit_point = memory.center

    free = [mouse for mouse in mice if mouse.id not in busy]
    assignments: dict[str, tuple[tuple[float, float], tuple[int, int] | None, str]] = {}
    taken: set[tuple[int, int]] = set()
    for index, mouse in enumerate(mice):
        if mouse.id in busy:
            continue
        dist_exit = None if exit_point is None else math.hypot(mouse.position[0] - exit_point[0], mouse.position[1] - exit_point[1])
        best = None
        best_score = 5.0
        for value, pos, kind in loot:
            if pos in taken or not _wants_loot(mouse, kind):
                continue
            dist = manhattan(mouse.position, pos)
            score = value - dist * 0.7
            if score > best_score:
                best_score = score
                best = (value, pos, kind, dist)
        dist_loot = None if best is None else float(best[3])
        attackers = attackers_of[mouse.id]
        dmg_now = total_damage(mouse.facing, attackers, mouse.armor, memory.y_up) if attackers else 0
        # Only step off the exit path when the hit would actually drop the carrier.
        # A 30-damage scare on full HP was pinning coin carriers in place.
        if attackers and mouse.coins > 0 and dmg_now >= mouse.hp - 15 and mouse.hp > dmg_now:
            if not (dist_exit is not None and dist_exit <= mouse.speed * 3):
                assignments[mouse.id] = (_flee_target(mouse, attackers), None, "flee")
                notes.append(f"{mouse.id} flee")
                continue
        if _should_evac(mouse, dist_exit, dist_loot, memory.turns_left, memory.exit_cell is not None) and exit_point is not None:
            target = exit_point
            if (
                memory.center is not None
                and dist_exit is not None
                and dist_exit <= 4
                and memory.stuck.get(mouse.id, 0) >= 2
            ):
                memory.probe += 1
                sx, sy = _spiral(memory.probe)
                target = (memory.center[0] + sx, memory.center[1] + sy)
            assignments[mouse.id] = (target, exact_exit, "exit")
            if exact_exit is not None:
                memory.exit_targets[mouse.id] = exact_exit
            continue
        if best is not None:
            _value, pos, kind, _dist = best
            taken.add(pos)
            assignments[mouse.id] = ((float(pos[0]), float(pos[1])), pos, kind)
            continue
        # Walk to the cell behind a wounded enemy, head turned along its facing, so the
        # dash lands on its back for 50 and finishes it.
        hunt = hunts_of.get(mouse.id)
        if hunt is not None and mouse.coins == 0 and manhattan(mouse.position, hunt.position) <= 14:
            table = deltas(memory.y_up)
            if hunt.facing in table:
                dx, dy = table[hunt.facing]
                stop = (hunt.position[0] - dx, hunt.position[1] - dy)
                if stop not in walls:
                    if mouse.position == stop:
                        if mouse.facing != hunt.facing:
                            commands.append({"id": mouse.id, "facing": hunt.facing})
                            busy.add(mouse.id)
                            reserved.add(mouse.position)
                            notes.append(f"{mouse.id} face {hunt.facing} for {hunt.id[:6]}")
                            continue
                    assignments[mouse.id] = ((float(stop[0]), float(stop[1])), None, "hunt")
                    notes.append(f"{mouse.id} hunt {hunt.id[:6]} hp{hunt.hp}")
                    continue
        # Wiggle onto a pile we are already standing on if it did not enter the pocket.
        here = mouse.position
        if _wants_loot(mouse, "coin") and any((x, y) == here for x, y, _a in arena.coins):
            assignments[mouse.id] = _neighbor_target(mouse, walls, reserved)
            notes.append(f"{mouse.id} wiggle for coin")
            continue
        phantom = _sector_target(mouse, index, memory)
        kind = "center" if memory.center is not None else "explore"
        assignments[mouse.id] = (phantom, None, kind)

    # Pass 1: what each mouse wants to do. A squadmate standing in the way is as solid as a
    # wall, so nobody plans a route through a mouse that cannot get out of the way.
    wanted: dict[str, list[tuple[int, int]]] = {}
    others = {mouse.position for mouse in mice}
    free = [mouse for mouse in free if mouse.id not in busy]
    for mouse in free:
        target, exact, kind = assignments[mouse.id]
        if memory.stuck.get(mouse.id, 0) >= 3 and kind in ("explore", "center"):
            k = memory.stuck[mouse.id]
            target = (target[0] + ((k % 4) - 1) * 7, target[1] + (((k // 2) % 4) - 1) * 7)
        banned = set(balls)
        banned.discard(mouse.position)
        # Standing on the same spot for turns: live round 18556 had a mouse with 3 coins
        # walking between (229,312) and (233,313) for 200 turns, 204 cells from the centre.
        # A mouse that has not got closer for 8 turns may not step back onto the cell its
        # last planned path started on.
        if memory.center is not None:
            radius = math.hypot(mouse.position[0] - memory.center[0], mouse.position[1] - memory.center[1])
            best = memory.radius_best.get(mouse.id)
            if best is None or radius < best - 0.5:
                memory.radius_best[mouse.id] = radius
                memory.radius_turn[mouse.id] = arena.turn_no
            elif arena.turn_no - memory.radius_turn.get(mouse.id, arena.turn_no) >= 8:
                spent = memory.last_paths.get(mouse.id) or []
                if spent:
                    banned.add(spent[0])
        trap_block = set(active_traps)
        if mouse.cap > 0:
            trap_block = {pos for pos in trap_block if memory.traps.get(pos, {}).get("type") != "hatch"}
        blocked = walls | trap_block | banned | (others - {mouse.position})
        # Inside our own spawn the pocket is walkable; outside, learned spawn cells are blocked.
        allow_unknown = kind in ("explore", "center", "exit", "flee")
        # Only a mouse that is cashing out may step on the suspected exit.
        # Everyone else would evacuate for +1 and throw away an empty carrier.
        loot_on_exit = kind in ("coin", "bag", "boots", "belt", "armor", "cap", "cheese") and exact == exact_exit
        if exact_exit is not None and kind != "exit" and not loot_on_exit:
            blocked = blocked | {exact_exit}
        path: list[tuple[int, int]] = []
        if exact is not None and kind in ("coin", "bag", "exit", "boots", "belt", "armor", "cap", "cheese", "wiggle"):
            # Loot on a known cell: the route must end on that cell, so it still uses search().
            path = search(mouse.position, target, floors, blocked, allow_unknown, exact=exact)
            if not path and mouse.position in balls:
                path = search(mouse.position, target, floors, walls | trap_block, allow_unknown, exact=None)
        if not path:
            # Movement stays within reach: a dead end cannot send the path back.
            # One turn if a closer cell is in reach, else the committed route out of the dead end.
            path = _route_step(mouse.position, target, blocked, mouse.speed, memory, mouse.id)
            if not path and kind in ("exit", "center", "explore", "flee"):
                path = _slide_step(mouse.position, target, blocked, memory, mouse.id)
            elif path:
                memory.slide.pop(mouse.id, None)
        path = path[: mouse.speed]
        # Walking the ring is not getting in: head for unexplored space that lies inward.
        if (
            kind in ("center", "explore", "exit")
            and memory.center is not None
            and not loot_on_exit
            and exact_exit is None
        ):
            center = memory.center
            start_r = math.hypot(mouse.position[0] - center[0], mouse.position[1] - center[1])
            end_r = start_r if not path else math.hypot(path[-1][0] - center[0], path[-1][1] - center[1])
            if start_r - end_r < INWARD_GAIN:
                explore = _frontier_step(mouse.position, memory, blocked, mouse.speed, mouse.id)
                if not explore:
                    explore = _ring_step(mouse.position, memory, blocked, mouse.speed, mouse.id)
                if explore:
                    path = explore
                    notes.append(f"{mouse.id} explore -> {path[-1]}")
        if kind not in ("exit", "flee"):
            path = _avoid_exit(path, memory, exact_exit, exact if loot_on_exit else None)
        wanted[mouse.id] = _trim(path, reserved, banned if mouse.position not in balls else set())

    # Pass 2: claim cells. The mouse heading furthest claims first, so it keeps its way
    # through and the ones behind follow into the cells it leaves. A mouse with no move
    # blocks its cell for the whole turn.
    for mouse in free:
        if not wanted[mouse.id]:
            _occupy(occupancy, mouse.position, [], steps)
    for mouse in sorted(free, key=lambda m: -len(wanted[m.id])):
        path = _free_steps(wanted[mouse.id], mouse.position, occupancy, mouse.speed)
        # A cut can land on a cell another mouse already ends on, which is a collision too.
        path = _trim(path, reserved, set())
        if not path:
            _occupy(occupancy, mouse.position, [], steps)
            continue
        _occupy(occupancy, mouse.position, path, steps)
        reserved.add(path[-1])
        kind = assignments[mouse.id][2]
        cmd = {"id": mouse.id, "path": [list(step) for step in path]}
        reason = validate(cmd, mouse)
        if reason:
            notes.append(f"drop {mouse.id}: {reason}")
            continue
        commands.append(cmd)
        memory.planned_paths[mouse.id] = [tuple(step) for step in path]
        notes.append(f"{mouse.id} {kind} -> {path[-1]}")

    movers = {cmd["id"]: cmd for cmd in commands if "path" in cmd and "target" not in cmd}
    if movers:
        # Every mouse takes part, including the ones that stand still this turn.
        resolved = _resolve_paths(
            [
                (
                    mouse.id,
                    mouse.position,
                    [tuple(step) for step in movers[mouse.id]["path"]] if mouse.id in movers else [],
                )
                for mouse in mice
            ],
            steps,
        )
        kept: list[dict] = []
        for cmd in commands:
            if "path" in cmd and "target" not in cmd:
                path = resolved[cmd["id"]]
                if not path:
                    notes.append(f"hold {cmd['id']}")
                    continue
                cmd["path"] = [list(step) for step in path]
                memory.planned_paths[cmd["id"]] = path
            kept.append(cmd)
        commands = kept

    for cmd in commands:
        if "path" in cmd and "target" in cmd:
            mouse = next(m for m in mice if m.id == cmd["id"])
            reason = validate(cmd, mouse)
            if reason:
                notes.append(f"drop dash {mouse.id}: {reason}")
            else:
                memory.planned_paths[mouse.id] = [tuple(step) for step in cmd["path"]]
    commands = [cmd for cmd in commands if _keep(cmd, mice)]
    return {"mice": commands, "recall": False, "notes": notes}


def _avoid_exit(
    path: list[tuple[int, int]],
    memory: Memory,
    exact_exit: tuple[int, int] | None,
    allowed: tuple[int, int] | None,
) -> list[tuple[int, int]]:
    """An empty mouse that steps on the exit banks +1 and leaves the squad. Cut before it."""
    exits = {cell for cell in (memory.exit_cell, exact_exit) if cell is not None}
    out = []
    for step in path:
        if step != allowed:
            if step in exits:
                break
            if memory.center is not None and math.hypot(step[0] - memory.center[0], step[1] - memory.center[1]) <= 3:
                break
        out.append(step)
    return out


def _keep(cmd: dict, mice: list[Mouse]) -> bool:
    mouse = next((m for m in mice if m.id == cmd["id"]), None)
    if mouse is None:
        return False
    if "path" in cmd and "target" in cmd:
        return validate(cmd, mouse) is None
    if "path" in cmd or "heal" in cmd or "facing" in cmd:
        return validate(cmd, mouse) is None
    return False


def _neighbor_target(
    mouse: Mouse, walls: set[tuple[int, int]], reserved: set[tuple[int, int]]
) -> tuple[tuple[float, float], tuple[int, int] | None, str]:
    for dx, dy in NEIGHBORS:
        nxt = (mouse.position[0] + dx, mouse.position[1] + dy)
        if nxt not in walls and nxt not in reserved:
            return (float(nxt[0]), float(nxt[1])), nxt, "wiggle"
    return (float(mouse.position[0] + 1), float(mouse.position[1])), None, "wiggle"
