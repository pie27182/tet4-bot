"""Optional Tetris Bot Protocol engine. Tet4 still owns the controls and field."""

import asyncio
import json
import logging
import os
import shutil
import time
from pathlib import Path

from .engine import Placement

NAMES = "TOILJZS"
NORTH = (
    ((-1, 0), (0, 0), (1, 0), (0, 1)), ((0, 0), (1, 0), (0, 1), (1, 1)),
    ((-1, 0), (0, 0), (1, 0), (2, 0)), ((-1, 0), (0, 0), (1, 0), (1, 1)),
    ((-1, 0), (0, 0), (1, 0), (-1, 1)), ((-1, 1), (0, 1), (0, 0), (1, 0)),
    ((-1, 0), (0, 0), (0, 1), (1, 1)),
)
ORIENTATIONS = ("north", "east", "south", "west")
SPINS = ("none", "mini", "full")
log = logging.getLogger("tet4bot")


def reachable(board, start, turn, moves):
    """Translate TBP's bottom-up center coordinates, then require a Tet4 path."""
    paths = None
    for move in moves:
        location = move["location"]
        if location["type"] != NAMES[start.kind]:
            continue
        cells = NORTH[start.kind]
        for _ in range(ORIENTATIONS.index(location["orientation"])):
            cells = [(y, -x) for x, y in cells]
        target = {(location["x"] + x, 19 - (location["y"] + y)) for x, y in cells}
        spin = SPINS.index(move["spin"])
        if paths is None:
            paths = tuple(board.scored_paths(start, spins=True, last_turn=turn))
        for piece, keys, actual_spin in paths:
            if actual_spin == spin and {(piece.x + x, piece.y + y) for x, y in piece.cells} == target:
                return piece, keys
    return None


def find_engine(path=None):
    """The explicit engine, TET4_BOT_ENGINE, cc-tbp on PATH, or a sibling checkout."""
    candidates = [path] if path else [
        os.environ.get("TET4_BOT_ENGINE"),
        shutil.which("cc-tbp"),
        Path(__file__).resolve().parents[2] / "cold-clear/target/release/cc-tbp",
        Path.cwd().parent / "cold-clear/target/release/cc-tbp",
        Path.cwd() / "cold-clear/target/release/cc-tbp",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


class Engine:
    def __init__(self, path):
        self.path = path
        self.process = None
        self.retry_after = 0

    async def close(self):
        process, self.process = self.process, None
        if process is not None:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()

    async def send(self, **message):
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        await self.process.stdin.drain()

    async def receive(self, expected):
        reply = json.loads(await self.process.stdout.readline())
        if reply.get("type") != expected:
            raise ValueError(f"expected TBP {expected}")
        return reply

    async def request(self, board, queue, held, combo, chain):
        if time.monotonic() < self.retry_after:
            return []
        try:
            if self.process is None:
                async with asyncio.timeout(1):
                    self.process = await asyncio.create_subprocess_exec(
                        self.path, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL)
                    await self.receive("info")
                    await self.send(type="rules", randomizer="seven_bag")
                    await self.receive("ready")
            async with asyncio.timeout(.35):
                await self.send(type="start", hold=NAMES[held] if held is not None else None,
                                queue=[NAMES[kind] for kind in queue],
                                combo=combo, back_to_back=chain,
                                board=[[("G" if cell else None) for cell in row]
                                       for row in reversed(board.rows)])
                await self.send(type="suggest")
                reply = await self.receive("suggestion")
                await self.send(type="stop")
            return reply["moves"][:4]
        except asyncio.CancelledError:
            await self.close()
            raise
        except (ValueError, KeyError, TypeError, AttributeError, OSError, TimeoutError) as error:
            log.warning("TBP engine unavailable (%s); using the built-in policy.", error)
            self.retry_after = time.monotonic() + 10
            await self.close()
            return []

    async def suggest(self, board, start, upcoming, turn, combo, chain):
        queue = [start.kind] + ([] if upcoming is None else [upcoming])
        moves = await self.request(board, queue, None, combo, chain)
        if not moves:
            return None
        return await asyncio.to_thread(reachable, board, start, turn, moves)

    async def advise(self, board, current, upcoming, held, turn, combo, chain):
        """Plan the current piece, using Tet4 Hold when the engine's move is the next/hold piece."""
        moves = await self.request(board, [current, *upcoming], held, combo, chain)
        if not moves:
            return None
        answer = await asyncio.to_thread(reachable, board, Placement(current), turn, moves)
        if answer:
            return False, answer[0], answer[1]
        replacement = held if held is not None else (upcoming[0] if upcoming else None)
        if replacement is None:
            return None
        answer = await asyncio.to_thread(reachable, board, Placement(replacement), 0, moves)
        return (True, answer[0], answer[1]) if answer else None
