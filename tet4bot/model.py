"""Inference for nuno-faria's four-feature Tetris DQN."""

import struct
from functools import cache
from pathlib import Path

from .attack import CLEARS, clear_kind, lines_sent
from .engine import Placement

DIMENSIONS = (4, 32, 32, 32, 1)


@cache
def layers():
    """Read output-major float32 weights, each neuron followed by its bias."""
    data = Path(__file__).with_name("tetris-dqn.f32").read_bytes()
    sizes = tuple(zip(DIMENSIONS, DIMENSIONS[1:]))
    count = sum((inputs + 1) * outputs for inputs, outputs in sizes)
    weights = struct.unpack(f"<{count}f", data)
    result, offset = [], 0
    for inputs, outputs in sizes:
        width = inputs + 1
        result.append(tuple((weights[i:i + inputs], weights[i + inputs])
                            for i in range(offset, offset + width * outputs, width)))
        offset += width * outputs
    return tuple(result)


def score(features):
    hidden = features
    network = layers()
    for layer in network[:-1]:
        hidden = tuple(max(0.0, sum(w * v for w, v in zip(weights, hidden)) + bias)
                       for weights, bias in layer)
    ((weights, bias),) = network[-1]
    return sum(w * v for w, v in zip(weights, hidden)) + bias


def plan(board, start, *, power=1.0, upcoming=None, players=0, chain=False, turn=0):
    scores = {}

    def value(board, piece, keys, spin, chain):
        after, lines = board.lock(piece)
        holes, roughness, total, peak = after.shape_stats()
        features = lines, holes, roughness, total
        if features not in scores:
            scores[features] = score(features)
        # A beginner favors quick, uncomplicated clears. Strong play values attack
        # and a stable board as well as the pretrained score.
        simple = 8 * bool(lines) - holes - .3 * roughness - .3 * total - .75 * peak
        strong = scores[features] - .8 * peak
        if lines:
            strong += 5 * lines_sent(CLEARS, clear_kind(lines, spin, chain), players, 0)
        rating = (1 - power) * (simple - .7 * len(keys)) + power * strong
        return rating, after, (lines == 4 or bool(spin)) if lines else chain

    def placements(board, start, chain, turn):
        for piece, keys, spin in board.scored_paths(start, spins=players >= 2, last_turn=turn):
            rating, after, again = value(board, piece, keys, spin, chain)
            tie = (-len(keys), piece.y, -piece.x, -piece.rotation)
            yield (rating, *tie), piece, keys, after, again

    candidates = sorted(placements(board, start, chain, turn), key=lambda option: option[0],
                        reverse=True)
    if not candidates:
        return None
    if upcoming is None or power <= .55:
        return candidates[0][1:3]

    def look_ahead(option):
        rank, _, _, after, again = option
        future = max((candidate[0][0] for candidate in placements(after, Placement(upcoming),
                                                                 again, 0)), default=-150)
        return rank[0] + (power - .55) * future

    return max(candidates[:3], key=look_ahead)[1:3]
