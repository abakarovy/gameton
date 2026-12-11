"""Run the DatsEscape bot.

Examples:
  python3 -m bot.selftest
  DATS_TOKEN=... python3 -m bot --turns 20
  DATS_BASE_URL=http://games-test.datsteam.dev DATS_TOKEN=... python3 -m bot
"""

from __future__ import annotations

import argparse
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from bot.client import GameClient, error_message, load_token, move_accepted
from bot.model import Memory, parse_arena
from bot.strategy import plan

ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = ROOT / "bot" / "logs" / "session.jsonl"


def main() -> int:
    parser = argparse.ArgumentParser(description="DatsEscape competitive bot")
    parser.add_argument("--base-url", default=os.environ.get("DATS_BASE_URL", "https://games-test.datsteam.dev"))
    parser.add_argument("--turns", type=int, default=0, help="stop after this many accepted moves (0 = until interrupted)")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        from bot.selftest import run_selftest

        return run_selftest()

    token = load_token()
    client = GameClient(args.base_url, token, LOG_PATH)
    if not token:
        status, data, text = client.get_rounds()
        print("Токен не найден. Задайте DATS_TOKEN (или положите его в .env / DATS_TOKEN_FILE).")
        print("Проба сервера без токена:", error_message(status, data, text))
        client.close()
        return 2

    memory = Memory()
    accepted = 0
    idle_rounds = 0
    print(f"base={args.base_url} token=***({len(token)} chars)")
    try:
        while True:
            status, data, text = client.get_arena()
            if status != 200 or not isinstance(data, dict) or data.get("error"):
                if status == 429 or (isinstance(data, dict) and data.get("errCode") == 24):
                    print("rate limit, pause", flush=True)
                    # Sleep a full turn: re-sending the GET right away keeps the 3/s cap saturated.
                    time.sleep(1.5)
                    continue
                else:
                    print("arena:", error_message(status, data, text), flush=True)
                    time.sleep(1.5)
                if isinstance(data, dict) and data.get("errCode") in (1, 15):
                    return 2
                idle_rounds += 1
                if args.turns and idle_rounds > 8:
                    return 1
                continue
            if "roundId" not in data and "mice" not in data:
                print("arena: unexpected body", error_message(status, data, text))
                time.sleep(1.5)
                continue
            arena = parse_arena(data)
            # The turn rolls over next_turn_in from now. Sleeping that long after the POST
            # (which itself took the 0.7s request gap) put every POST at the end of its turn
            # and the server answered "the current turn is N+1". Wake the GET on the boundary.
            deadline = time.monotonic() + max(0.0, arena.next_turn_in)
            if memory.round_id != arena.round_id:
                print(f"round {arena.round_id} keys={arena.raw_keys} extra={list(arena.extra)}", flush=True)
            if not memory.traced and arena.round_id:
                memory.round_id = arena.round_id
                memory.learn_prior_center(str(LOG_PATH))
                memory.absorb_trace(str(LOG_PATH), arena.round_id)
                if memory.center:
                    print(
                        f"center {memory.center[0]:.0f},{memory.center[1]:.0f} "
                        f"r={memory.radius:.0f} sure={memory.center_sure} spawns={len(memory.spawn_points)}",
                        flush=True,
                    )
            memory.update(arena)
            if accepted and accepted % 40 == 0:
                _refresh_rounds(client, memory)
            if memory.last_sent == (arena.round_id, arena.turn_no):
                _sleep_to(deadline)
                continue
            if not arena.mice:
                print(
                    f"turn {arena.turn_no} no mice (respawn wait) score~{memory.score} next={arena.next_turn_in:.2f}s",
                    flush=True,
                )
                memory.last_sent = (arena.round_id, arena.turn_no)
                _sleep_to(deadline)
                continue
            decision = plan(arena, memory)
            if not decision["mice"] and not decision["recall"]:
                memory.last_sent = (arena.round_id, arena.turn_no)
                _sleep_to(deadline)
                continue
            # A POST sent after the turn rolls over is rejected as stale, but skipping a turn
            # is just as costly, and the bot drifts past the halfway mark of every turn while
            # the arena answers. With 0.75s left it skipped every turn and one live round
            # carried a coin for 90 turns without ever banking; try while any time is left.
            if arena.next_turn_in < 0.15:
                _sleep_to(deadline)
                continue
            payload = {
                "roundId": arena.round_id,
                "turnNo": arena.turn_no,
                "mice": decision["mice"],
            }
            if decision["recall"]:
                payload["recall"] = True
            move_status, move_data, move_text = client.post_move(payload)
            kind = _move_kind(move_status, move_data)
            if kind in ("ok", "dup"):
                memory.last_sent = (arena.round_id, arena.turn_no)
                memory.last_paths = dict(getattr(memory, "planned_paths", {}) or {})
                accepted += 1
                idle_rounds = 0
                positions = " ".join(f"{m.position[0]},{m.position[1]}" for m in arena.mice)
                where = ""
                if memory.center:
                    where = f" center={memory.center[0]:.0f},{memory.center[1]:.0f}"
                print(
                    f"turn {arena.turn_no} {kind} mice={len(arena.mice)} cmds={len(decision['mice'])} "
                    f"hp={[m.hp for m in arena.mice]} coins={[m.coins for m in arena.mice]} "
                    f"pos={positions}{where} next={arena.next_turn_in:.2f}s",
                    flush=True,
                )
                if decision["notes"]:
                    print("  " + "; ".join(decision["notes"][:8]), flush=True)
                if args.turns and accepted >= args.turns:
                    print(f"stopped after {accepted} accepted moves", flush=True)
                    return 0
                # Wait for the next turn before fetching again. Going straight back into the
                # loop fetched this same turn once more (three requests for one move at 0.7s
                # pacing), which pushed every later turn past its deadline.
                _sleep_to(deadline)
                continue
            elif kind == "rate":
                print("rate limit, pause", flush=True)
                time.sleep(1.2)
                continue
            elif kind == "stale":
                print("move:", error_message(move_status, move_data, move_text), flush=True)
                continue
            else:
                print("move:", error_message(move_status, move_data, move_text), flush=True)
                if kind == "invalid":
                    log_status, log_data, _log_text = client.get_logs()
                    if log_status == 200 and isinstance(log_data, list) and log_data:
                        print("logs:", log_data[-2:], flush=True)
            if kind not in ("ok", "dup"):
                _sleep_to(deadline)
    except KeyboardInterrupt:
        print(f"stopped. accepted={accepted} score~{memory.score}")
        return 0
    finally:
        client.close()


def _sleep_to(deadline: float) -> None:
    """Sleep until the turn rolls over, so the next GET lands at the start of a turn."""
    delay = deadline - time.monotonic() + 0.02
    if delay > 0:
        time.sleep(min(delay, 2.0))


def _move_kind(status: int, data) -> str:
    if status == 429:
        return "rate"
    if not isinstance(data, dict):
        return "bad"
    if data.get("errCode") == 24 or "too many" in str(data.get("error") or ""):
        return "rate"
    if data.get("error"):
        return "bad"
    errors = " ".join(str(item) for item in (data.get("errors") or []))
    if status == 200 and not errors:
        return "ok"
    lowered = errors.lower()
    if "already submitted" in lowered:
        return "dup"
    if "current turn" in lowered:
        return "stale"
    if "invalid" in lowered:
        return "invalid"
    return "bad"


def _refresh_rounds(client: GameClient, memory: Memory) -> None:
    status, data, _text = client.get_rounds()
    if status != 200 or not isinstance(data, dict):
        return
    now = _parse_time(data.get("now"))
    for item in data.get("rounds") or []:
        if not isinstance(item, dict) or item.get("status") != "active":
            continue
        end = _parse_time(item.get("endAt"))
        if now and end and end > now:
            memory.turns_left = max(1, int((end - now).total_seconds() / 1.5))
            print(f"active round {item.get('name')} ends {item.get('endAt')} turns_left~{memory.turns_left}")
        return


def _parse_time(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


if __name__ == "__main__":
    raise SystemExit(main())
