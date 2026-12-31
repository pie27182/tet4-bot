"""A deterministic placement search on a ten-column board."""

from collections import deque
from dataclasses import dataclass

WIDTH, HEIGHT, HIDDEN = 10, 20, 20
EMPTY = (0,) * WIDTH
TON = 7
LOOKAHEAD = 10                        # ten queued pieces at CTetMatrix +0x54..+0x78
# Tet4 piece IDs, colors and four-by-four wire boxes.
SHAPES = ("0100/1110", "0110/0110", "0000/1111", "0010/1110",
          "1000/1110", "1100/0110", "0110/1100", "1111/1111")
COLORS = (7, 3, 5, 2, 6, 1, 4, 49)
SIDES = (3, 0, 4, 3, 3, 3, 3, 0)


def rotations(kind):
    box = tuple((x, y) for y, row in enumerate(SHAPES[kind].split("/"))
                for x, cell in enumerate(row) if cell == "1")
    shapes = [box]
    for _ in range(3 if SIDES[kind] else 0):
        box = tuple((SIDES[kind] - 1 - y, x) for x, y in box)
        shapes.append(box)
    return tuple(shapes)


PIECES = tuple(map(rotations, range(len(SHAPES))))
# Rotation centers: subtract the next center from the current one for each kick.
COMMON = (
    ((1, 1),) * 5, ((1, 1), (2, 1), (2, 2), (1, -1), (2, -1)),
    ((1, 1),) * 5, ((1, 1), (0, 1), (0, 2), (1, -1), (0, -1)),
)
LONG = (
    ((1, 1), (0, 1), (3, 1), (0, 1), (3, 1)),
    ((1, 1), (2, 1), (2, 1), (2, 0), (2, 3)),
    ((1, 1), (3, 1), (0, 1), (3, 2), (0, 2)),
    ((1, 1), (1, 1), (1, 1), (1, 3), (1, 0)),
)


@dataclass(frozen=True)
class Placement:
    kind: int
    rotation: int = 0
    x: int = 3
    y: int = -2

    @property
    def cells(self):
        return PIECES[self.kind][self.rotation]

    def colored(self, marks):
        marked = {}
        for (x, y), value in marks.items():
            for _ in range(self.rotation):
                x, y = SIDES[self.kind] - 1 - y, x
            marked[x, y] = value
        return ((x, y, marked.get((x, y), COLORS[self.kind])) for x, y in self.cells)

    def wire(self, marks=None):
        result = [0] * 16
        for x, y, cell in self.colored(marks or {}):
            result[y * 4 + x] = cell
        return dict(_1=self.kind, _2=result, _3=self.x & 0xFFFFFFFF, _4=self.y & 0xFFFFFFFF)


class Board:
    def __init__(self, rows=None):
        self.rows = tuple(rows) if rows is not None else (EMPTY,) * (HEIGHT + HIDDEN)

    def free(self, x, y):
        return 0 <= x < WIDTH and -HIDDEN <= y < HEIGHT and not self.rows[y + HIDDEN][x]

    def fits(self, piece):
        return all(self.free(piece.x + x, piece.y + y) for x, y in piece.cells)

    def lock(self, piece):
        return self.with_piece(piece, {}).cleared()

    def with_piece(self, piece, marks):
        field = [list(row) for row in self.rows]
        for x, y, cell in piece.colored(marks):
            field[piece.y + y + HIDDEN][piece.x + x] = cell
        return Board(tuple(map(tuple, field)))

    def cleared(self):
        filled = sum(all(row) for row in self.rows)
        rows = (EMPTY,) * filled + tuple(row for row in self.rows if not all(row))
        return Board(rows), filled

    def rise(self, columns):
        rows = self.rows
        for hole in columns:
            rows = rows[1:] + (tuple(0 if col == hole else 15 for col in range(WIDTH)),)
        return Board(rows)

    def control(self, piece, action):
        kind, rotation, x, y = piece.kind, piece.rotation, piece.x, piece.y
        if action in ("left", "right", "down"):
            dx, dy = {"left": (-1, 0), "right": (1, 0), "down": (0, 1)}[action]
            moved = Placement(kind, rotation, x + dx, y + dy)
            return moved if self.fits(moved) else None
        return self.rotate(piece, action)[0]

    def rotate(self, piece, action):
        kind, rotation, x, y = piece.kind, piece.rotation, piece.x, piece.y
        if not SIDES[kind]:
            return None, 0
        turn = (rotation + (1 if action == "cw" else -1)) % 4
        centers = LONG if kind == 2 else COMMON
        for kick, ((u, v), (nu, nv)) in enumerate(zip(centers[rotation], centers[turn]), 1):
            moved = Placement(kind, turn, x + u - nu, y + v - nv)
            if self.fits(moved):
                return moved, kick
        return None, 0

    def spin(self, piece, kick):
        if piece.kind != 0 or not kick:
            return 0
        corners = sum(not self.free(piece.x + x, piece.y + y)
                      for x, y in ((0, 0), (2, 0), (0, 2), (2, 2)))
        return (1 if kick in (2, 3) and piece.rotation != 2 else 2) if corners >= 3 else 0

    def landing(self, piece):
        while below := self.control(piece, "down"):
            piece = below
        return piece

    def plans(self, start):
        for piece, keys, _ in self.scored_paths(start):
            yield piece, keys

    def scored_paths(self, start, spins=False, last_turn=0):
        if not self.fits(start):
            return
        spins = spins and start.kind == 0
        queue, seen, stops = deque([(start, ())]), {start}, {}
        drops = {}
        while queue:
            piece, keys = queue.popleft()
            path, landing = [], piece
            while landing not in drops:
                path.append(landing)
                below = self.control(landing, "down")
                if below is None:
                    break
                landing = below
            landing = drops.get(landing, landing)
            drops.update(dict.fromkeys(path, landing))
            stops.setdefault((landing, 0), keys + ("drop",))
            if spins and piece == start and landing == start and (spin := self.spin(start, last_turn)):
                stops.setdefault((start, spin), keys + ("drop",))
            for action in ("left", "right", "cw", "ccw", "down"):
                kick = 0
                if spins and action in ("cw", "ccw"):
                    moved, kick = self.rotate(piece, action)
                else:
                    moved = self.control(piece, action)
                if kick and (spin := self.spin(moved, kick)) and self.control(moved, "down") is None:
                    stops.setdefault((moved, spin), keys + (action, "drop"))
                if moved is not None and moved not in seen:
                    seen.add(moved)
                    queue.append((moved, keys + (action,)))
        for (piece, spin), keys in stops.items():
            yield piece, keys, spin

    def shape_stats(self):
        heights, holes = [], 0
        for col in zip(*self.rows):
            start = next((i for i, cell in enumerate(col) if cell), len(col))
            heights.append(len(col) - start)
            holes += col[start:].count(0)
        roughness = sum(abs(a - b) for a, b in zip(heights, heights[1:]))
        return holes, roughness, sum(heights), max(heights)

    def value(self, lines, easy=False):
        holes, roughness, total, peak = self.shape_stats()
        return 42 * lines - (9 if easy else 27) * holes - 3 * total - 5 * peak - roughness


def ranked(board, start, easy=False):
    candidates = []
    for piece, keys in board.plans(start):
        after, lines = board.lock(piece)
        candidates.append((after.value(lines, easy), piece, keys, after))
    candidates.sort(key=lambda item: (-item[0], len(item[2]), -item[1].y, item[1].x, item[1].rotation))
    return candidates


def plan(board, start, upcoming, level):
    options = ranked(board, start, easy=level == "easy")
    if not options:
        return None
    if level != "hard":
        return options[0][1:3]

    # Look one piece farther on only the strongest eight current choices.
    def future(candidate):
        value, _, _, after = candidate
        next_options = ranked(after, Placement(upcoming))
        return value + (next_options[0][0] if next_options else -10000)
    return max(options[:8], key=future)[1:3]



class Falling:
    """One piece driven by timed inputs and the desktop's fall and lock clocks."""

    def __init__(self, kind):
        self.piece = Placement(kind)
        self.age = self.fall = self.lock = self.resets = 0
        self.lowest = 0
        self.grounded = self.active = False
        self.turn = 0

    def step(self, board, seconds, level, action=None):
        piece = self.piece
        self.age += seconds
        if action == "drop":
            self.piece = board.landing(piece)
            if piece != self.piece:
                self.turn = 0
            return True
        if action and action != "down":
            if action in ("cw", "ccw"):
                moved, kick = board.rotate(piece, action)
            else:
                moved, kick = board.control(piece, action), 0
            if moved:
                piece = self.piece = moved
                self.turn = kick
                if self.grounded and self.resets < 15:
                    self.resets += 1
                    self.lock = 0
            elif action == "ccw":
                self.turn = 5
        if not self.active:
            if action == "down":
                self.active = True
            else:
                self.active = self.age >= .2
                return False
        down = board.control(piece, "down")
        if down is None:
            # The O's vertical matrix offset depends on its rotation; this bot keeps O unrotated.
            row = piece.y + 1
            if not self.grounded and row > self.lowest:
                self.lowest, self.lock, self.resets = row, 0, 0
            else:
                self.lock += seconds
            self.grounded = True
            return self.lock >= .5 or self.resets >= 15
        self.grounded = False
        self.fall += seconds
        interval = int((.8 - .007 * level) ** level * 1000) / 1000
        if self.fall >= interval or action == "down":
            self.piece, self.fall = down, 0
            self.turn = 0
        return False

    def lift(self, board):
        while not board.fits(self.piece):
            piece = self.piece
            if piece.y <= -HIDDEN:
                return False
            self.piece = Placement(piece.kind, piece.rotation, piece.x, piece.y - 1)
        return True


class GameRandom:
    """Microsoft C runtime rand, used by the desktop's local game (0x4e7840)."""

    def __init__(self, seed):
        self.state = seed & 0xFFFFFFFF

    def next(self):
        self.state = (214013 * self.state + 2531011) & 0xFFFFFFFF
        return (self.state >> 16) & 0x7FFF

    def below(self, limit):
        return self.next() % limit


class Bag:
    def __init__(self, seed):
        self.random = GameRandom(seed)
        self.available = []

    def reset(self):
        """Discard the previous matrix's bag without reseeding the CRT."""
        self.available.clear()

    def next(self):
        if not self.available:
            self.available = list(range(TON))
        return self.available.pop(self.random.below(len(self.available)))
