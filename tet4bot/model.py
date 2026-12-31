"""Inference for nuno-faria's four-feature Tetris DQN."""

import struct
from functools import cache
from pathlib import Path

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


def plan(board, start):
    scores = {}

    def rank(candidate):
        piece, keys = candidate
        after, lines = board.lock(piece)
        holes, roughness, total, _ = after.shape_stats()
        features = lines, holes, roughness, total
        if features not in scores:
            scores[features] = score(features)
        return scores[features], -len(keys), piece.y, -piece.x, -piece.rotation

    return max(board.plans(start), key=rank, default=None)


def matching_pace(samples, started, now, limit):
    """Match observed placements per minute, with time to collect a first sample."""
    if len(samples) < 2 or now - started < 10:
        return limit
    window = min(15, now - started)
    pieces = sum(now - window <= at <= now for at in samples)
    return min(limit, max(10, round(60 * pieces / window)))
