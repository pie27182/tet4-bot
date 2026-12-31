"""Normal clears and combos, from the desktop client's 0x4e2110 and 0x4e22e0 tables."""

from struct import pack, unpack

CLEARS = ((0, 1, 2, 4, 5), (0, 1, 2, 3, 4), (0, 0, 1, 2, 3))
COMBOS = (
    (0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4),
    (0, 0, 0, 1, 1, 1, 1, 1, 2, 2, 3),
    (0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 2),
    (0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1),
)
FACTORS = tuple(unpack("<f", pack("<f", value))[0]
                for value in (1, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6))


def lines_sent(table, index, players, seconds):
    if not 2 <= players <= 6:
        return 0
    band = 0 if seconds < 60 else min(6, 1 + int((seconds - 60) / 15))
    row = table[min(players - 2, len(table) - 1)]
    return int(row[min(index, len(row) - 1)] * FACTORS[band])
