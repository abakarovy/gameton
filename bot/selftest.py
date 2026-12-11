"""Offline checks for pathing, combat geometry, and a full coin-evac sim."""

from __future__ import annotations

from bot.model import Arena, Ball, Enemy, Memory, Mouse, penalty
from bot.strategy import plan, search, try_dash, validate


def _arena(**kwargs) -> Arena:
    base = dict(
        round_id="sim",
        turn_no=1,
        next_turn_in=1.5,
        mice=[],
        enemies=[],
        cells=[],
        walls=[],
        coins=[],
        cheese=[],
        bags=[],
        boots=[],
        belts=[],
        armors=[],
        caps=[],
        traps=[],
        trap_events=[],
        moves=[],
        extra={},
        raw_keys=[],
    )
    base.update(kwargs)
    return Arena(**base)


def _mouse(mid: str, pos: tuple[int, int], **kwargs) -> Mouse:
    return Mouse(id=mid, position=pos, facing=kwargs.pop("facing", "up"), **kwargs)


def test_penalty() -> None:
    assert penalty(105, 3) == 2
    assert penalty(0, 10) == 0
    assert penalty(400, 3) == 6


def test_center_and_detour() -> None:
    memory = Memory(round_id="sim")
    for x in range(-20, 21):
        for y in range(-20, 21):
            if 15**2 <= x * x + y * y <= 17**2:
                memory.walls.add((x, y))
    memory._estimate_center()
    assert memory.center is not None
    assert abs(memory.center[0]) < 1.5 and abs(memory.center[1]) < 1.5

    floors = {(x, 2) for x in range(0, 5) if x != 2}
    floors |= {(1, 3), (2, 3), (3, 3), (0, 2), (4, 2)}
    blocked = {(2, 2)}
    path = search((0, 2), (4, 2), floors, blocked, allow_unknown=False, exact=(4, 2))
    assert path[0] == (1, 2) or path[0] == (1, 3) or path[0] == (0, 2) or path
    assert (2, 2) not in path
    assert path[-1] == (4, 2)


def test_dash_and_threat() -> None:
    memory = Memory(round_id="sim", y_confirmed=True, y_up=-1)
    floors = {(x, y) for x in range(-2, 6) for y in range(-2, 6)}
    mouse = _mouse("m", (0, 0), facing="right", speed=5, hp=100, coins=0)
    enemy = Enemy(
        id="e",
        position=(3, 0),
        facing="left",
        hp=20,
        seen_by=["m"],
        dash_cooldown=0,
    )
    cmd = try_dash(mouse, enemy, memory, floors, set())
    assert cmd is not None
    assert cmd["path"] == [[1, 0], [2, 0], [3, 0]]
    assert cmd["target"] == "e"
    assert validate(cmd, mouse) is None

    threatened = _mouse("m", (5, 5), facing="up", hp=40, coins=0, cheese=0)
    foe = Enemy(id="e", position=(5, 6), facing="up", hp=100, dash_cooldown=0)
    arena = _arena(
        mice=[threatened],
        enemies=[foe],
        cells=list(floors),
        turn_no=20,
    )
    memory.floors = set(floors)
    decision = plan(arena, memory)
    facings = [c for c in decision["mice"] if c.get("facing")]
    assert facings and facings[0]["facing"] == "down", decision


def test_ball_and_unique_ends() -> None:
    cells = [(x, y) for x in range(0, 9) for y in range(0, 2)]
    mouse = _mouse("m", (0, 0), facing="right", speed=5, coins=0)
    arena = _arena(
        mice=[mouse],
        cells=cells,
        coins=[(8, 0, 5)],
        traps=[Ball(position=(2, 0), facing="right", active=True)],
        turn_no=5,
    )
    memory = Memory(round_id="sim", y_up=-1, y_confirmed=True)
    memory.update(arena)
    decision = plan(arena, memory)
    paths = [c["path"] for c in decision["mice"] if "path" in c]
    assert paths, decision
    flat = {tuple(step) for step in paths[0]}
    assert flat.isdisjoint({(3, 0), (4, 0), (5, 0), (6, 0)}), paths

    pair = _arena(
        mice=[_mouse("a", (0, 0), facing="right"), _mouse("b", (0, 0), facing="right")],
        cells=[(x, y) for x in range(0, 12) for y in range(0, 6)],
        coins=[(8, 0, 5), (0, 4, 4)],
        turn_no=3,
    )
    memory = Memory(round_id="sim")
    memory.update(pair)
    decision = plan(pair, memory)
    ends = [tuple(c["path"][-1]) for c in decision["mice"] if "path" in c and "target" not in c]
    assert len(ends) == len(set(ends)), decision["notes"]


def test_simulation() -> None:
    cx, cy, radius = 30, 30, 16
    floors = []
    walls = []
    for x in range(cx - radius - 3, cx + radius + 4):
        for y in range(cy - radius - 3, cy + radius + 4):
            dist2 = (x - cx) ** 2 + (y - cy) ** 2
            if dist2 <= radius**2:
                floors.append((x, y))
            elif dist2 <= (radius + 2) ** 2:
                walls.append((x, y))
    exit_cell = (cx, cy)
    coins = {(20, 30): 5, (30, 22): 3}
    mice = {
        f"m{i}": {"pos": (15, 30), "facing": "up", "coins": 0, "hp": 100, "speed": 5}
        for i in range(10)
    }
    score = 0
    memory = Memory()
    for turn in range(1, 28):
        arena = _arena(
            round_id="sim",
            turn_no=turn,
            mice=[
                _mouse(mid, data["pos"], facing=data["facing"], coins=data["coins"], hp=data["hp"], speed=data["speed"])
                for mid, data in mice.items()
            ],
            cells=list(floors),
            walls=list(walls),
            coins=[(x, y, amount) for (x, y), amount in coins.items() if amount > 0],
        )
        memory.update(arena)
        decision = plan(arena, memory)
        memory.last_paths = dict(memory.planned_paths)
        ends = [tuple(cmd["path"][-1]) for cmd in decision["mice"] if "path" in cmd and "target" not in cmd]
        assert len(ends) == len(set(ends)), (turn, decision["notes"])
        for cmd in decision["mice"]:
            data = mice.get(cmd["id"])
            if data is None or "path" not in cmd or "target" in cmd:
                if data is not None and "facing" in cmd:
                    data["facing"] = cmd["facing"]
                continue
            pos = data["pos"]
            facing = data["facing"]
            for step in cmd["path"]:
                step_t = (step[0], step[1])
                if step_t in walls or step_t not in set(floors):
                    break
                pos = step_t
                facing = "right" if step_t[0] > data["pos"][0] else facing
                dx, dy = step_t[0] - data["pos"][0], step_t[1] - data["pos"][1]
                # facing is updated from the actual step below
                data["pos"] = pos
                if dx == 1:
                    facing = "right"
                elif dx == -1:
                    facing = "left"
                elif dy == -1:
                    facing = "up"
                elif dy == 1:
                    facing = "down"
                data["facing"] = facing
                if pos == exit_cell:
                    score += 1 + 15 * data["coins"]
                    del mice[cmd["id"]]
                    break
            if cmd["id"] not in mice:
                continue
            pile = coins.get(pos, 0)
            if pile and data["coins"] < 5:
                take = min(pile, 5 - data["coins"])
                data["coins"] += take
                coins[pos] = pile - take
                if coins[pos] == 0:
                    del coins[pos]
        if not mice:
            break
    # One more snapshot so the last evacuation is visible to memory.
    memory.update(
        _arena(
            round_id="sim",
            turn_no=99,
            mice=[
                _mouse(mid, data["pos"], facing=data["facing"], coins=data["coins"], hp=data["hp"], speed=data["speed"])
                for mid, data in mice.items()
            ],
            cells=list(floors),
            walls=list(walls),
        )
    )
    assert score == 122, (score, {k: v["coins"] for k, v in mice.items()}, coins, memory.exit_cell)
    assert len(mice) == 8, {k: v["pos"] for k, v in mice.items()}
    assert memory.exit_cell == (30, 30), (memory.exit_cell, memory.notes)
    print(f"sim score={score} mice_left={len(mice)} exit={memory.exit_cell} center={memory.center}")


def run_selftest() -> int:
    test_penalty()
    test_center_and_detour()
    test_dash_and_threat()
    test_ball_and_unique_ends()
    test_simulation()
    print("selftest ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_selftest())
