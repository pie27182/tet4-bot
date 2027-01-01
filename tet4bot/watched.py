"""The bot's field for those who watch its game: what the desktop client writes into
observer-own.runtime.bin (0x0066E527), as the launchers pass it on."""

import struct

from .engine import HIDDEN, Placement

LAYOUT = struct.Struct("<4s3I200s16sii96s16s12sBxxxI")
NOTHING = bytes(16)


def box(kind, marks=None):
    return NOTHING if kind is None else bytes(Placement(kind).wire(marks)["_2"])


def field(seat, board, falling, marks, upcoming, preview, held, inventory):
    cells = bytes(cell for row in board.rows[HIDDEN:] for cell in row)
    following = (box(upcoming, marks) + b"".join(map(box, preview)))[:96]
    return LAYOUT.pack(b"HOC2", 0, 1, seat, cells, bytes(falling.wire()["_2"]) if falling else NOTHING,
                       falling.x if falling else 0, falling.y if falling else 0,
                       following, box(held), bytes(inventory), len(inventory), 1)
