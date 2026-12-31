"""Item-room rules from Tet4.exe 1.3.4 (0x4e24e0, 0x4e3c43, 0x5809f0)."""

from .engine import Board, EMPTY, HEIGHT, HIDDEN, WIDTH

WEIGHTS = (
    (30, 10, 5, 0, 2), (20, 15, 5, 0, 3), (5, 10, 5, 0, 2), (5, 10, 5, 0, 0),
    (0, 10, 5, 0, 3), (0, 0, 5, 10, 5), (0, 4, 10, 10, 4), (0, 0, 2, 5, 10),
    (0, 15, 10, 0, 0), (0, 10, 15, 0, 0), (25, 8, 4, 0, 2), (18, 16, 5, 0, 3),
    (0, 0, 3, 10, 3), (0, 5, 10, 0, 3), (0, 5, 10, 0, 3), (0, 0, 5, 10, 3),
    (0, 0, 2, 5, 10), (0, 0, 2, 5, 10), (0, 5, 10, 5, 4), (0, 5, 10, 10, 4),
    (1, 1, 1, 5, 10), (1, 1, 1, 5, 10),
)
SHIELDED = frozenset((0, 1, 2, 3, 4, 5, 6, 8, 9))
TIMERS = {3: 10, 4: 3.6, 8: 4, 12: 3, 18: 10, 19: 3, 21: 5, 22: 3}
POWER = ("0022233222", "0022311322", "0023111132", "0031111113", "0033311322",
         "0022311322", "0022311322", "0022311322", "0022311322", "0022333322")


def roll(combo, rng):
    group = sum(combo > bound for bound in (2, 5, 8, 10))
    if rng.below(100) > (30, 50, 75, 80, 100)[group]:
        return None
    weights = [row[group] for row in WEIGHTS]
    draw = rng.below(sum(weights))
    for item, weight in enumerate(weights):
        if draw < weight:
            return item
        draw -= weight


def compact(rows):
    columns = [tuple(cell for cell in col if cell) for col in zip(*rows[HIDDEN:])]
    aligned = [(0,) * (HEIGHT - len(col)) + col for col in columns]
    return Board((EMPTY,) * HIDDEN + tuple(zip(*aligned))).cleared()[0]


def effect(board, item, amplified=False):
    rows = board.rows
    if item == 5:
        cells = [cell for row in rows for cell in row]
        marked = [i for i, cell in enumerate(cells) if 0x10 <= cell <= 0x2E]
        removed = marked if len(marked) == 1 else marked[1::2]
        for i in removed:
            cells[i] = 0x0B
        result = Board(tuple(tuple(cells[i:i + WIDTH]) for i in range(0, len(cells), WIDTH)))
        return effect(result, item) if amplified else result
    if item == 6:
        return Board(tuple(row[-1:] + row[:-1] if (i - HIDDEN) % 2 else row[1:] + row[:1]
                           for i, row in enumerate(rows)))
    if item in (10, 11):
        count = (item - 9) * (2 if amplified else 1)
        return Board((EMPTY,) * count + rows[:-count])
    if item == 13:
        top = next((max(i, HIDDEN) for i, row in enumerate(rows) if any(row)), len(rows))
        end = min(top + 4, len(rows))
        return Board((EMPTY,) * (end - top) + rows[:top] + rows[end:])
    if item == 15:
        return compact(rows)
    if item == 16:
        return Board((EMPTY,) * (HIDDEN + HEIGHT - len(POWER)) +
                     tuple(tuple(map(int, row)) for row in POWER))
    if item == 17:
        return Board()
    return board


def crush(board, left, top):
    rows = (EMPTY,) * HIDDEN
    for y, row in enumerate(board.rows[HIDDEN:]):
        before = tuple(cell for cell in row[:left] if cell)
        after = tuple(cell for cell in row[left + 4:] if cell)
        middle = (0,) * 4 if y >= top else row[left:left + 4]
        row = (before + (0,) * (left - len(before)) + middle
               + (0,) * (WIDTH - left - 4 - len(after)) + after)
        rows += (row,)
    return compact(rows)


def bombs(board):
    rows = [[0xFF if cell == 0x27 else cell - 1 if 0x28 <= cell <= 0x2E else cell
             for cell in row] for row in board.rows]
    for y, row in enumerate(rows):
        for x, cell in enumerate(row):
            if cell != 0xFF:
                continue
            nearby = [(a, b) for b in range(max(y - 3, 0), min(y + 4, len(rows)))
                      for a in range(max(x - 3, 0), min(x + 4, WIDTH))
                      if 0 < abs(x - a) + abs(y - b) <= 3 and 0x27 <= rows[b][a] <= 0x2E]
            radius = 3 + len(nearby)
            cx = (x + sum(a for a, _ in nearby)) // (len(nearby) + 1)
            cy = int((y - HIDDEN + sum(b - HIDDEN for _, b in nearby)) / (len(nearby) + 1)) + HIDDEN
            for b, affected in enumerate(rows):
                for a, value in enumerate(affected):
                    d = abs(cx - a) + abs(cy - b)
                    if d <= radius:
                        erased = d == radius or ((radius - d) % 2 and d not in (radius - 1, radius - 2))
                        color = d + cx + cy - HIDDEN
                        remainder = color - int(color / 7) * 7
                        affected[a] = 0 if erased else (remainder + 1) & 0xFF
            if rows[y][x] == 0xFF:
                rows[y][x] = 0
    return Board(tuple(map(tuple, rows)))
