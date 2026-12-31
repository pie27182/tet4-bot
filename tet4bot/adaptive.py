"""Estimate opponents from public room events, with bounded session memory."""

from collections import OrderedDict, deque
from dataclasses import dataclass, field

WINDOW = 15
DEFAULT_PACE = 80
DEFAULT_ATTACK = 20


def bounded(value, low=0.0, high=1.0):
    return min(high, max(low, value))


@dataclass
class Sample:
    name: str
    placed: deque = field(default_factory=lambda: deque(maxlen=64))
    garbage: deque = field(default_factory=lambda: deque(maxlen=128))
    stopped: float | None = None

    def rates(self, start, now, cap=None):
        end = self.stopped if self.stopped is not None else now
        seconds = end - start
        since = max(start, end - cap) if cap else start
        if seconds < 5 or sum(start <= at <= end for at in self.placed) < 2:
            return None
        pieces = sum(since <= at <= end for at in self.placed)
        scale = 60 / (end - since)
        sent = sum(lines for at, lines in self.garbage if since <= at <= end)
        return pieces * scale, sent * scale


@dataclass
class Opponent:
    pace: float = DEFAULT_PACE
    attack: float = DEFAULT_ATTACK
    correction: float = 0
    rounds: int = 0

    def estimate(self, rates):
        if rates is None:
            pace, attack = self.pace, self.attack
        elif self.rounds:
            pace = .25 * self.pace + .75 * rates[0]
            attack = .25 * self.attack + .75 * rates[1]
        else:
            pace, attack = rates
        power = .45 * bounded((pace - 10) / 110) + .55 * bounded(attack / 40)
        return (bounded(pace + 45 * self.correction, 10, 120),
                bounded(power + self.correction))


class Adaptation:
    def __init__(self):
        self.memory = OrderedDict()
        self.samples = {}
        self.start = 0.0

    def begin(self, players, start):
        self.samples = {seat: Sample(name) for seat, name in players.items()}
        self.start = start

    def target(self, seats, now, limit):
        estimates = []
        for seat in seats:
            sample = self.samples[seat]
            profile = self.memory.get(sample.name, Opponent())
            estimates.append(profile.estimate(sample.rates(self.start, now, WINDOW)))
        pace, power = max(estimates, key=lambda pair: (pair[1], pair[0]),
                          default=(DEFAULT_PACE, .45 * bounded((DEFAULT_PACE - 10) / 110)
                                   + .55 * bounded(DEFAULT_ATTACK / 40)))
        return min(limit, max(10.0, pace)), power

    def finish(self, reports, own_name, now):
        """Only completed matches affect later rounds."""
        ranked = {report.member: report.rank for report in reports
                  if report.rank and not report.left and not report.void}
        if own_name not in ranked:
            return
        own_rank = ranked[own_name]
        for sample in self.samples.values():
            rate = sample.rates(self.start, now, WINDOW)
            if sample.name not in ranked or not any(at >= self.start for at in sample.placed):
                continue
            profile = self.memory.pop(sample.name, Opponent())
            if rate is not None:
                weight = .5 if profile.rounds else 1.0
                profile.pace += weight * (rate[0] - profile.pace)
                profile.attack += weight * (rate[1] - profile.attack)
            rank = ranked[sample.name]
            change = .18 * ((own_rank > rank) - (own_rank < rank))
            profile.correction = bounded(profile.correction * .85 + change, -.5, .5)
            profile.rounds += 1
            self.memory[sample.name] = profile
            if len(self.memory) > 128:
                self.memory.popitem(last=False)
