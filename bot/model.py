"""Arena parsing and persistent map memory."""

from __future__ import annotations

import math
from dataclasses import dataclass, field


NEIGHBOURS_4 = ((1, 0), (-1, 0), (0, 1), (0, -1))


KNOWN_TOP = {
    "armors",
    "bags",
    "belts",
    "boots",
    "caps",
    "cells",
    "cheese",
    "coins",
    "enemy",
    "mice",
    "moves",
    "nextTurnIn",
    "roundId",
    "trapEvents",
    "traps",
    "turnNo",
    "walls",
}


def cell(value) -> tuple[int, int] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    try:
        return int(value[0]), int(value[1])
    except (TypeError, ValueError):
        return None


def as_int(value, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


@dataclass
class Mouse:
    id: str
    position: tuple[int, int]
    facing: str = "up"
    speed: int = 5
    hp: int = 100
    coins: int = 0
    cheese: int = 0
    armor: int = 0
    belt: int = 0
    boots: int = 0
    cap: int = 0
    dash_cooldown: int = 0
    immunity: int = 0

    @property
    def coin_cap(self) -> int:
        return 5 + 2 * self.belt

    @property
    def cheese_cap(self) -> int:
        return 2 + 2 * self.belt


@dataclass
class Enemy:
    id: str
    position: tuple[int, int]
    facing: str = "up"
    speed: int = 5
    hp: int = 100
    coins: int = 0
    cheese: int = 0
    armor: int = 0
    belt: int = 0
    boots: int = 0
    cap: int = 0
    dash_cooldown: int = 0
    immunity: int = 0
    seen_by: list[str] = field(default_factory=list)
    team_id: str = ""


@dataclass
class Ball:
    position: tuple[int, int]
    facing: str = "right"
    active: bool = True


@dataclass
class TrapEvent:
    mouse_id: str
    position: tuple[int, int]
    type: str


@dataclass
class MoveResult:
    mouse_id: str
    action: str = ""
    alive: bool = True
    completed: bool = True
    facing: str = ""
    position: tuple[int, int] | None = None
    reason: str = ""
    requested: int = 0
    steps: int = 0


@dataclass
class Bag:
    position: tuple[int, int]
    coins: int = 0
    cheese: int = 0
    armor: int = 0
    belt: int = 0
    boots: int = 0


@dataclass
class Arena:
    round_id: str
    turn_no: int
    next_turn_in: float
    mice: list[Mouse]
    enemies: list[Enemy]
    cells: list[tuple[int, int]]
    walls: list[tuple[int, int]]
    coins: list[tuple[int, int, int]]
    cheese: list[tuple[int, int, int]]
    bags: list[Bag]
    boots: list[tuple[int, int]]
    belts: list[tuple[int, int]]
    armors: list[tuple[int, int]]
    caps: list[tuple[int, int]]
    traps: list[Ball]
    trap_events: list[TrapEvent]
    moves: list[MoveResult]
    extra: dict
    raw_keys: list[str]


def _equip(obj: dict, key: str) -> int:
    equip = obj.get("equipment") or {}
    if not isinstance(equip, dict):
        return 0
    return as_int(equip.get(key), 0)


def _pocket(obj: dict, key: str) -> int:
    pocket = obj.get("pocket") or {}
    if not isinstance(pocket, dict):
        return 0
    return as_int(pocket.get(key), 0)


def _mouse(obj: dict) -> Mouse | None:
    pos = cell(obj.get("position"))
    if not pos or "id" not in obj:
        return None
    return Mouse(
        id=str(obj["id"]),
        position=pos,
        facing=str(obj.get("facing") or "up"),
        speed=max(1, as_int(obj.get("speed"), 5)),
        hp=as_int(obj.get("hp"), 100),
        coins=_pocket(obj, "coins"),
        cheese=_pocket(obj, "cheese"),
        armor=_equip(obj, "armor"),
        belt=_equip(obj, "belt"),
        boots=_equip(obj, "boots"),
        cap=_equip(obj, "cap"),
        dash_cooldown=as_int(obj.get("dashCooldown"), 0),
        immunity=as_int(obj.get("immunityTurns"), 0),
    )


def _enemy(obj: dict) -> Enemy | None:
    pos = cell(obj.get("position"))
    if not pos or "id" not in obj:
        return None
    seen = obj.get("seenBy") or []
    return Enemy(
        id=str(obj["id"]),
        position=pos,
        facing=str(obj.get("facing") or "up"),
        speed=max(1, as_int(obj.get("speed"), 5)),
        hp=as_int(obj.get("hp"), 100),
        coins=_pocket(obj, "coins"),
        cheese=_pocket(obj, "cheese"),
        armor=_equip(obj, "armor"),
        belt=_equip(obj, "belt"),
        boots=_equip(obj, "boots"),
        cap=_equip(obj, "cap"),
        dash_cooldown=as_int(obj.get("dashCooldown"), 0),
        immunity=as_int(obj.get("immunityTurns"), 0),
        seen_by=[str(x) for x in seen] if isinstance(seen, list) else [],
        team_id=str(obj.get("teamId") or ""),
    )


def _triples(items) -> list[tuple[int, int, int]]:
    """Ground piles, each [x, y, amount].

    The spec says three numbers, but the test server sends [x, y] with no amount for every
    coin and cheese pile in the log. Requiring the third number dropped every pile, so the
    bot never saw a coin and never picked one up. A pile without an amount is one item.
    """
    out = []
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        pos = cell(item)
        if pos:
            out.append((pos[0], pos[1], as_int(item[2], 1) if len(item) > 2 else 1))
    return out


def _points(items) -> list[tuple[int, int]]:
    out = []
    if not isinstance(items, list):
        return out
    for item in items:
        pos = cell(item)
        if pos:
            out.append(pos)
    return out


def parse_arena(data: dict) -> Arena:
    mice = []
    for obj in data.get("mice") or []:
        if isinstance(obj, dict):
            parsed = _mouse(obj)
            if parsed:
                mice.append(parsed)
    enemies = []
    for obj in data.get("enemy") or []:
        if isinstance(obj, dict):
            parsed = _enemy(obj)
            if parsed:
                enemies.append(parsed)
    bags = []
    for obj in data.get("bags") or []:
        if not isinstance(obj, dict):
            continue
        pos = cell(obj.get("position"))
        if not pos:
            continue
        bags.append(
            Bag(
                position=pos,
                coins=as_int(obj.get("coins"), 0),
                cheese=as_int(obj.get("cheese"), 0),
                armor=as_int(obj.get("armor"), 0),
                belt=as_int(obj.get("belt"), 0),
                boots=as_int(obj.get("boots"), 0),
            )
        )
    traps = []
    for obj in data.get("traps") or []:
        if not isinstance(obj, dict):
            continue
        pos = cell(obj.get("position"))
        if not pos:
            continue
        traps.append(
            Ball(
                position=pos,
                facing=str(obj.get("facing") or "right"),
                active=bool(obj.get("active", True)),
            )
        )
    events = []
    for obj in data.get("trapEvents") or []:
        if not isinstance(obj, dict):
            continue
        pos = cell(obj.get("position"))
        if not pos:
            continue
        events.append(
            TrapEvent(
                mouse_id=str(obj.get("mouseId") or ""),
                position=pos,
                type=str(obj.get("type") or ""),
            )
        )
    moves = []
    for obj in data.get("moves") or []:
        if not isinstance(obj, dict):
            continue
        moves.append(
            MoveResult(
                mouse_id=str(obj.get("mouseId") or ""),
                action=str(obj.get("action") or ""),
                alive=bool(obj.get("alive", True)),
                completed=bool(obj.get("completed", True)),
                facing=str(obj.get("facing") or ""),
                position=cell(obj.get("position")),
                reason=str(obj.get("reason") or ""),
                requested=as_int(obj.get("requested"), 0),
                steps=as_int(obj.get("steps"), 0),
            )
        )
    extra = {k: v for k, v in data.items() if k not in KNOWN_TOP}
    return Arena(
        round_id=str(data.get("roundId") or ""),
        turn_no=as_int(data.get("turnNo"), 0),
        next_turn_in=float(data.get("nextTurnIn") or 0),
        mice=mice,
        enemies=enemies,
        cells=_points(data.get("cells")),
        walls=_points(data.get("walls")),
        coins=_triples(data.get("coins")),
        cheese=_triples(data.get("cheese")),
        bags=bags,
        boots=_points(data.get("boots")),
        belts=_points(data.get("belts")),
        armors=_points(data.get("armors")),
        caps=_points(data.get("caps")),
        traps=traps,
        trap_events=events,
        moves=moves,
        extra=extra,
        raw_keys=sorted(data.keys()),
    )


def penalty(score: int, losses: int) -> int:
    """ceil(S × 0.005 × L). S=105, L=3 → 2."""
    if score <= 0 or losses <= 0:
        return 0
    return math.ceil(score * 0.005 * losses)


def _circumcircle(
    p1: tuple[float, float], p2: tuple[float, float], p3: tuple[float, float]
) -> tuple[float, float, float] | None:
    (x1, y1), (x2, y2), (x3, y3) = p1, p2, p3
    det = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(det) < 1.0:
        return None
    cx = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / det
    cy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / det
    return cx, cy, math.hypot(cx - x1, cy - y1)


def dash_range(speed: int, boots: int, boost: bool) -> int:
    """Base dash 8, boosted 11, boots add 2 to either."""
    extra = 2 if boots > 0 or speed >= 7 else 0
    return (11 if boost else 8) + extra


@dataclass
class Memory:
    round_id: str = ""
    floors: set[tuple[int, int]] = field(default_factory=set)
    walls: set[tuple[int, int]] = field(default_factory=set)
    blocked: set[tuple[int, int]] = field(default_factory=set)
    traps: dict[tuple[int, int], dict] = field(default_factory=dict)
    center: tuple[float, float] | None = None
    exit_cell: tuple[int, int] | None = None
    not_exit: set[tuple[int, int]] = field(default_factory=set)
    spawn_anchor: tuple[float, float] | None = None
    spawn_points: list[tuple[float, float]] = field(default_factory=list)
    inward: tuple[float, float] | None = None
    radius: float = 0.0
    known_center: tuple[float, float] | None = None
    known_radius: float = 0.0
    # Map size from the arena (size: [w, h]) gives the center as (w/2, h/2). Trusted over any fit.
    size_center: tuple[float, float] | None = None
    seen_ids: set[str] = field(default_factory=set)
    slide: dict[str, tuple[int, int]] = field(default_factory=dict)
    # Ring sweep: the smallest distance to the center each mouse reached, the turn it last
    # improved, and the side it sweeps along the ring while no way in is found.
    # See strategy._sweep_point.
    # Known floor cells with an unknown neighbour: the edges of the explored map. The way
    # in to the center is a gap in the ring the squad has not seen yet.
    frontier: set[tuple[int, int]] = field(default_factory=set)
    radius_best: dict[str, float] = field(default_factory=dict)
    radius_turn: dict[str, int] = field(default_factory=dict)
    sweep: dict[str, int] = field(default_factory=dict)
    # Committed route end per mouse, and how many turns it has been followed
    # (see strategy._route_step).
    route: dict[str, tuple[int, int]] = field(default_factory=dict)
    route_turns: dict[str, int] = field(default_factory=dict)
    # Loot cell -> (value kind, amount). Kept after it leaves the 180° view; dropped when seen empty.
    loot: dict[tuple[int, int], tuple[str, int]] = field(default_factory=dict)
    center_sure: bool = False
    probe: int = 0
    stuck: dict[str, int] = field(default_factory=dict)
    traced: bool = False
    y_up: int = -1
    y_confirmed: bool = False
    score: int = 0
    evac: int = 0
    deaths: int = 0
    kills_seen: int = 0
    distance: int = 0
    expedition_deaths: int = 0
    expedition_recalls: int = 0
    pending_recall: int = 0
    last_sent: tuple[str, int] | None = None
    last_paths: dict[str, list[tuple[int, int]]] = field(default_factory=dict)
    planned_paths: dict[str, list[tuple[int, int]]] = field(default_factory=dict)
    last_positions: dict[str, tuple[int, int]] = field(default_factory=dict)
    prev_mice: dict[str, Mouse] = field(default_factory=dict)
    exit_targets: dict[str, tuple[int, int]] = field(default_factory=dict)
    turns_left: int | None = None
    server_score: int | None = None
    notes: list[str] = field(default_factory=list)

    def reset_round(self, round_id: str) -> None:
        known, known_radius = self.known_center, self.known_radius
        self.__init__(round_id=round_id)  # type: ignore[misc]
        self.known_center = known
        self.known_radius = known_radius

    def update(self, arena: Arena) -> None:
        self.notes = []
        if arena.round_id and arena.round_id != self.round_id:
            self.reset_round(arena.round_id)
        self._learn_axis(arena)
        self._learn_blockers(arena)
        size = arena.extra.get("size")
        if self.size_center is None and isinstance(size, (list, tuple)) and len(size) >= 2:
            try:
                self.size_center = (float(size[0]) / 2, float(size[1]) / 2)
            except (TypeError, ValueError):
                pass
        for pos in arena.cells:
            self.floors.add(pos)
            self.walls.discard(pos)
        for pos in arena.walls:
            self.walls.add(pos)
            self.floors.discard(pos)
        for mouse in arena.mice:
            self.floors.add(mouse.position)
            self.walls.discard(mouse.position)
        self._update_frontier(set(arena.cells) | set(arena.walls) | {m.position for m in arena.mice})
        triggered = arena.turn_no - 1
        for event in arena.trap_events:
            # Active again at the start of turn N+6.
            self.traps[event.position] = {
                "type": event.type,
                "active_from": triggered + 6,
            }
        self._resolve_missing(arena)
        self._note_spawn(arena)
        self._estimate_center()
        for key in ("score", "points", "totalScore", "playerScore"):
            if key in arena.extra and isinstance(arena.extra[key], (int, float)):
                self.server_score = int(arena.extra[key])
        self.prev_mice = {m.id: m for m in arena.mice}
        self._remember_loot(arena)
        self.last_positions = {m.id: m.position for m in arena.mice}

    def _update_frontier(self, fresh: set[tuple[int, int]]) -> None:
        """Recheck the floor cells around cells that just became known.

        A frontier is a known floor cell that touches unknown space, so it appears and
        disappears as neighbours are seen. Only the four cells around each new one change.
        """
        around = NEIGHBOURS_4
        for pos in fresh:
            self.frontier.discard(pos)
            for dx, dy in around:
                nb = (pos[0] + dx, pos[1] + dy)
                if nb not in self.floors:
                    continue
                unknown = any(
                    (nb[0] + ex, nb[1] + ey) not in self.floors and (nb[0] + ex, nb[1] + ey) not in self.walls
                    for ex, ey in around
                )
                if unknown:
                    self.frontier.add(nb)
                else:
                    self.frontier.discard(nb)

    def _note_spawn(self, arena: Arena) -> None:
        if not arena.mice:
            return
        for mouse in arena.mice:
            prev = self.last_positions.get(mouse.id)
            if prev == mouse.position:
                self.stuck[mouse.id] = self.stuck.get(mouse.id, 0) + 1
            else:
                self.stuck[mouse.id] = 0
        # A squad is a new spawn only when its mouse ids are new. A squad that walks
        # 120+ cells is not a new spawn; counting it as one fed bad points into the circle fit.
        fresh = [m for m in arena.mice if m.id not in self.seen_ids]
        self.seen_ids.update(m.id for m in arena.mice)
        if not fresh:
            return
        xs = [m.position[0] for m in fresh]
        ys = [m.position[1] for m in fresh]
        cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
        if not self.spawn_points or math.hypot(cx - self.spawn_points[-1][0], cy - self.spawn_points[-1][1]) > 120:
            self.spawn_points.append((cx, cy))
            self.inward = None
            self.notes.append(f"spawn anchor {int(cx)},{int(cy)}")
        self.spawn_anchor = self.spawn_points[-1]
        # Vision is the forward 180°, so the open floor points into the maze.
        # The nearest wall is often that interior, not the rim behind the squad.
        if self.inward is None and self.spawn_anchor is not None and len(self.floors) >= 12:
            ax, ay = self.spawn_anchor
            far = [
                pos
                for pos in self.floors
                if 10 < math.hypot(pos[0] - ax, pos[1] - ay) < 50
            ]
            if len(far) >= 8:
                fx = sum(pos[0] for pos in far) / len(far)
                fy = sum(pos[1] for pos in far) / len(far)
                dx, dy = fx - ax, fy - ay
                norm = math.hypot(dx, dy) or 1.0
                self.inward = (dx / norm, dy / norm)

    def _learn_axis(self, arena: Arena) -> None:
        by_id = {m.mouse_id: m for m in arena.moves}
        for mid, path in self.last_paths.items():
            result = by_id.get(mid)
            if not result or result.steps < 1 or not result.facing:
                continue
            start = self.last_positions.get(mid)
            if start is None:
                continue
            executed = path[: result.steps]
            if not executed:
                continue
            prev = start if len(executed) == 1 else executed[-2]
            end = executed[-1]
            dx, dy = end[0] - prev[0], end[1] - prev[1]
            if dx == 0 and dy != 0 and result.facing in ("up", "down"):
                self.y_up = dy if result.facing == "up" else -dy
                self.y_confirmed = True
                self.notes.append(f"y-axis confirmed up={self.y_up}")

    def _learn_blockers(self, arena: Arena) -> None:
        for result in arena.moves:
            self.distance += max(0, result.steps)
            path = self.last_paths.get(result.mouse_id) or []
            if result.reason in ("wall", "spawn", "border") and result.steps < len(path):
                blocked = path[result.steps]
                if result.reason == "wall":
                    self.walls.add(blocked)
                    self.floors.discard(blocked)
                else:
                    # Spawn and border cells stay visible, but a path into them is cut.
                    self.blocked.add(blocked)
                    self.floors.discard(blocked)
                self.notes.append(f"blocked {blocked} ({result.reason})")
            if (
                result.alive
                and result.position
                and self.exit_targets.get(result.mouse_id) == result.position
                and self.exit_cell is None
            ):
                self.not_exit.add(result.position)

    def _remember_loot(self, arena: Arena) -> None:
        """Keep loot seen this round, so it is still a target after leaving the view."""
        shown: dict[tuple[int, int], tuple[str, int]] = {}
        for x, y, amount in arena.coins:
            if amount > 0:
                shown[(x, y)] = ("coin", amount)
        for bag in arena.bags:
            if bag.coins > 0:
                shown[bag.position] = ("bag", bag.coins)
            elif bag.boots > 0:
                shown[bag.position] = ("boots", 1)
            elif bag.belt > 0:
                shown[bag.position] = ("belt", 1)
        for pos in arena.boots:
            shown[pos] = ("boots", 1)
        for pos in arena.belts:
            shown[pos] = ("belt", 1)
        visible = set(arena.cells) | {m.position for m in arena.mice}
        for pos in list(self.loot):
            if pos in visible and pos not in shown:
                del self.loot[pos]
        self.loot.update(shown)

    def visible_loot(self) -> list[tuple[int, int, str, int]]:
        return [(x, y, kind, amount) for (x, y), (kind, amount) in self.loot.items()]

    def _resolve_missing(self, arena: Arena) -> None:
        if not self.prev_mice:
            self.pending_recall = 0
            return
        current = {m.id for m in arena.mice}
        moves = {m.mouse_id: m for m in arena.moves}
        died = 0
        recalled = 0
        for mid, prev in self.prev_mice.items():
            if mid in current:
                continue
            result = moves.get(mid)
            if result and result.reason == "recalled":
                recalled += 1
                continue
            if result and not result.alive:
                died += 1
                self.deaths += 1
                self.expedition_deaths += 1
                continue
            if self.pending_recall:
                recalled += 1
                continue
            path = self.last_paths.get(mid) or []
            if result and result.position:
                dest = result.position
            elif path:
                dest = path[-1]
            else:
                dest = prev.position
            trapped = any(event.mouse_id == mid for event in arena.trap_events)
            near_center = self._near_center(dest)
            if not trapped and near_center:
                self.evac += 1
                gained = 1 + 15 * prev.coins
                self.score += gained
                self.exit_cell = dest
                self.notes.append(f"evac {mid} +{gained} at {dest}")
            else:
                self.deaths += 1
                self.expedition_deaths += 1
                self.notes.append(f"lost {mid} at {dest}")
        if self.pending_recall and not arena.mice:
            recalled = max(recalled, self.pending_recall)
        self.expedition_recalls += recalled
        if self.prev_mice and not arena.mice:
            losses = self.expedition_deaths + self.expedition_recalls
            fine = penalty(self.score, losses)
            if fine:
                self.score = max(0, self.score - fine)
                self.notes.append(f"wipe penalty -{fine} (L={losses})")
            self.expedition_deaths = 0
            self.expedition_recalls = 0
        self.pending_recall = 0
        if self.exit_cell is not None and any(mouse.position == self.exit_cell for mouse in arena.mice):
            self.not_exit.add(self.exit_cell)
            self.notes.append(f"not exit {self.exit_cell}")
            self.exit_cell = None

    def _near_center(self, dest: tuple[int, int]) -> bool:
        if self.exit_cell is not None and dest == self.exit_cell:
            return True
        if self.center is None:
            return False
        return math.hypot(dest[0] - self.center[0], dest[1] - self.center[1]) <= 8

    def absorb_trace(self, path: str, round_id: str) -> None:
        """Rebuild this round's map from the redacted session log after a restart."""
        if self.traced or not round_id:
            return
        self.traced = True
        try:
            handle = open(path, encoding="utf-8")
        except OSError:
            return
        with handle:
            for line in handle:
                if '"/api/arena"' not in line:
                    continue
                try:
                    import json

                    response = json.loads(line).get("response")
                except ValueError:
                    continue
                if not isinstance(response, dict) or response.get("roundId") != round_id:
                    continue
                for raw in response.get("walls") or []:
                    pos = cell(raw)
                    if pos:
                        self.walls.add(pos)
                for raw in response.get("cells") or []:
                    pos = cell(raw)
                    if pos:
                        self.floors.add(pos)
                mice = response.get("mice") or []
                if not mice:
                    continue
                positions = [cell(m.get("position")) for m in mice if isinstance(m, dict)]
                positions = [pos for pos in positions if pos]
                if not positions:
                    continue
                cx = sum(p[0] for p in positions) / len(positions)
                cy = sum(p[1] for p in positions) / len(positions)
                if not self.spawn_points or math.hypot(cx - self.spawn_points[-1][0], cy - self.spawn_points[-1][1]) > 120:
                    self.spawn_points.append((cx, cy))
                    self.inward = None
        if self.spawn_points:
            self.spawn_anchor = self.spawn_points[-1]
        self._estimate_center()

    def learn_prior_center(self, path: str) -> None:
        """Last circle that three spawns agreed on, from any round in the log."""
        if self.known_center is not None:
            return
        try:
            handle = open(path, encoding="utf-8")
        except OSError:
            return
        by_round: dict[str, list[tuple[float, float]]] = {}
        with handle:
            for line in handle:
                if '"/api/arena"' not in line:
                    continue
                try:
                    import json

                    response = json.loads(line).get("response")
                except ValueError:
                    continue
                if isinstance(response, str):
                    try:
                        import json

                        response = json.loads(response)
                    except ValueError:
                        continue
                if not isinstance(response, dict) or not response.get("roundId"):
                    continue
                mice = response.get("mice") or []
                positions = [cell(m.get("position")) for m in mice if isinstance(m, dict)]
                positions = [pos for pos in positions if pos]
                if not positions:
                    continue
                cx = sum(p[0] for p in positions) / len(positions)
                cy = sum(p[1] for p in positions) / len(positions)
                points = by_round.setdefault(response["roundId"], [])
                if not points or math.hypot(cx - points[-1][0], cy - points[-1][1]) > 120:
                    points.append((cx, cy))
        saved_points = self.spawn_points
        for points in by_round.values():
            self.spawn_points = points
            circle = self._center_from_spawns()
            if circle is not None:
                self.known_center = circle
                self.known_radius = self.radius
        self.spawn_points = saved_points
        if self.known_center is not None and self.center is None:
            self.center = self.known_center
            self.radius = self.known_radius
            self.center_sure = True

    def _estimate_center(self) -> None:
        if self.size_center is not None:
            self.center = self.size_center
            self.radius = self.radius or min(self.size_center)
            self.center_sure = True
            return
        circle = self._center_from_spawns()
        if circle is not None:
            self.center = circle
            self.center_sure = True
            self.known_center = circle
            self.known_radius = self.radius
            return
        # A 3-spawn fit from an earlier round is the same circle. A fresh wall
        # box around one spawn is not, and guessing inward*430 walks the wrong way.
        if self.known_center is not None:
            self.center = self.known_center
            self.radius = self.known_radius or self.radius
            self.center_sure = True
            return
        bbox = self._center_from_walls()
        if bbox is not None:
            self.center = bbox
            self.center_sure = True
            return
        if self.spawn_anchor is not None and self.inward is not None:
            radius = self.radius or 430.0
            self.center = (
                self.spawn_anchor[0] + self.inward[0] * radius,
                self.spawn_anchor[1] + self.inward[1] * radius,
            )
            self.center_sure = False

    def _center_from_spawns(self) -> tuple[float, float] | None:
        points = self.spawn_points
        if len(points) < 3:
            return None
        found: list[tuple[float, float, float]] = []
        for i in range(len(points)):
            for j in range(i + 1, len(points)):
                for k in range(j + 1, len(points)):
                    circle = _circumcircle(points[i], points[j], points[k])
                    if circle is None:
                        continue
                    cx, cy, radius = circle
                    sides = (
                        math.hypot(points[i][0] - points[j][0], points[i][1] - points[j][1]),
                        math.hypot(points[i][0] - points[k][0], points[i][1] - points[k][1]),
                        math.hypot(points[j][0] - points[k][0], points[j][1] - points[k][1]),
                    )
                    if min(sides) < 80 or max(sides) < 400:
                        continue
                    if 150.0 < radius < 700.0:
                        found.append((cx, cy, radius))
        if not found:
            return None
        found.sort(key=lambda item: item[2])
        median = found[len(found) // 2][2]
        agreed = [item for item in found if abs(item[2] - median) <= median * 0.08]
        if not agreed:
            return None
        self.radius = sum(item[2] for item in agreed) / len(agreed)
        return (
            sum(item[0] for item in agreed) / len(agreed),
            sum(item[1] for item in agreed) / len(agreed),
        )

    def _center_from_walls(self) -> tuple[float, float] | None:
        if len(self.walls) < 40:
            return None
        xs = [p[0] for p in self.walls]
        ys = [p[1] for p in self.walls]
        minx, maxx = min(xs), max(xs)
        miny, maxy = min(ys), max(ys)
        width, height = maxx - minx, maxy - miny
        span = min(width, height)
        # A patch of walls next to the spawn can look square. Only a near-full
        # circle, or the tiny offline disk, is a center.
        # Real rounds show local walls only. Trust the box only for a full ring (span ≥ 600),
        # or for the small offline disk the selftest builds (span ≤ 80).
        if 80 < span < 600:
            return None
        if span < 25:
            return None
        if abs(width - height) > 0.3 * max(width, height):
            return None
        cx = (minx + maxx) / 2
        cy = (miny + maxy) / 2
        quads = [0, 0, 0, 0]
        for x, y in self.walls:
            quads[(1 if x >= cx else 0) + (2 if y >= cy else 0)] += 1
        if min(quads) < 8:
            return None
        self.radius = min(width, height) / 2
        return (cx, cy)

    def active_traps(self, turn_no: int) -> set[tuple[int, int]]:
        return {
            pos
            for pos, info in self.traps.items()
            if turn_no >= int(info.get("active_from", 0))
        }

    def closest_floor(self, point: tuple[float, float]) -> tuple[int, int] | None:
        best = None
        best_d = 10**18
        px, py = point
        for x, y in self.floors:
            if (x, y) in self.not_exit or (x, y) in self.walls:
                continue
            d = (x - px) ** 2 + (y - py) ** 2
            if d < best_d:
                best_d = d
                best = (x, y)
        return best
