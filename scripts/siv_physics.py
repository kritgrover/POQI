"""Frame timing and Bell-diagonal quality model for the SiV sensitivity study."""

from collections import Counter
from dataclasses import dataclass
import math
import random

from .qcast_pilot import keyed_uniform


# One physical lane on each diamond edge. Edges in one group have disjoint ends.
EDGES = ((0, 1), (0, 2), (1, 3), (2, 3))
MATCHINGS = ((0, 3), (1, 2))
DEMAND = ((0, 3), (0, 1), (1, 2))


def visibility(fidelity):
    return (4 * fidelity - 1) / 3


def fidelity(weight):
    return (1 + 3 * weight) / 4


@dataclass(frozen=True)
class Link:
    name: str
    rate: float
    fidelity: float
    window: float
    attempts_per_herald: int | None

    def wait(self, u):
        """A herald on a continuously occupied link; fast clock includes resets."""
        if self.attempts_per_herald is None:
            return -math.log1p(-u) / self.rate, None
        p = 1 / self.attempts_per_herald
        trial = 1 + math.floor(math.log1p(-u) / math.log1p(-p))
        return trial / (self.rate * self.attempts_per_herald), trial

    @property
    def success_probability(self):
        if self.attempts_per_herald is None:
            return -math.expm1(-self.rate * self.window)
        return -math.expm1(self.trial_budget * math.log1p(-1 / self.attempts_per_herald))

    @property
    def trial_budget(self):
        return math.floor(self.window * self.rate * self.attempts_per_herald)


# Approximate coordinates of the middle data point in Knaut et al., Fig. 2c
# (the bottom axis is in mHz). Both parameters come from the same point.
SLOW = Link("siv-rate", 0.215, 0.66, 0.05, None)
FAST = Link("ion-siv-rate", 1032., 0.879, 0.001, 731)


@dataclass(frozen=True)
class Register:
    centers: int
    ports: int
    electron_t2: float
    nuclear_t2: float | None
    threshold: float = 0.55
    transfer_seconds: float = 29.23e-6
    transfer_visibility: float = 0.937 * 0.999

    def __post_init__(self):
        if self.centers < 1 or self.ports not in (1, 2):
            raise ValueError("need positive centers and one or two optical ports")
        times = [self.electron_t2, self.transfer_seconds]
        if self.nuclear_t2 is not None:
            times.append(self.nuclear_t2)
        if any(not math.isfinite(t) or t <= 0 for t in times):
            raise ValueError("physical times must be finite and positive")
        if not .5 < self.threshold <= 1 or not 0 < self.transfer_visibility <= 1:
            raise ValueError("invalid quality")

    @property
    def access(self):
        return self.transfer_seconds if self.nuclear_t2 is not None else 0.

    def rounds(self, index):
        if self.ports == 2:
            return (tuple(range(len(EDGES))),)
        return MATCHINGS if index % 2 == 0 else tuple(reversed(MATCHINGS))

    def duration(self, link):
        return len(self.rounds(0)) * link.window + 5 * self.access


@dataclass
class State:
    """Werner visibility, with storage and local operations on both pair halves."""

    weight: float
    time: float
    nuclear: bool = False

    def predict(self, time, register):
        if time + 1e-10 < self.time:
            raise ValueError("backwards memory clock")
        dt = max(0., time - self.time)
        t2 = register.nuclear_t2 if self.nuclear else register.electron_t2
        return self.weight * math.exp(-2 * dt / t2)

    def readable(self, time, register):
        w = self.predict(time, register)
        if self.nuclear:
            w *= register.transfer_visibility ** 2
        return fidelity(w)

    def advance(self, time, register, costs):
        self.weight = self.predict(time, register)
        key = "nuclear_qubit_s" if self.nuclear else "electron_qubit_s"
        costs[key] += 2 * max(0., time - self.time)
        self.time = time

    def transfer(self, time, nuclear, register, costs):
        self.advance(time, register, costs)
        if self.nuclear == nuclear:
            return
        if register.nuclear_t2 is None:
            raise ValueError("nuclear transfer needs a nuclear register")
        # Both sites perform their local two-gate transfer in parallel. Its
        # phenomenological visibility includes the errors during the gates.
        self.weight *= register.transfer_visibility ** 2
        self.time = time + register.access
        self.nuclear = nuclear
        costs["nuclear_qubit_s"] += 2 * register.access
        costs["electron_qubit_s"] += 2 * register.access
        costs["writes" if nuclear else "reads"] += 2


class Trace:
    """Identical physical-time demand and named random optical trials per policy."""

    def __init__(self, link, register, seed, horizon):
        self.horizon = horizon
        self.frames = int(horizon / register.duration(link))
        self.arrivals = []
        for pair, proportion in zip(DEMAND, (5 / 9, 2.5 / 9, 1.5 / 9)):
            rng = random.Random(keyed_uniform(seed, "diamond", "siv-demand", *pair))
            rate = link.rate * .15 * proportion
            time = rng.expovariate(rate)
            while time < horizon:
                self.arrivals.append((time, pair))
                time += rng.expovariate(rate)
        self.arrivals.sort()
        # Independent lane streams. No state or choice specific to a policy
        # can advance a stream before another policy sees the same opportunity.
        streams = [random.Random(keyed_uniform(seed, "diamond", "siv-lane", *edge))
                   for edge in EDGES]
        orders = random.Random(keyed_uniform(seed, "diamond", "siv-admission"))
        self.slots = []
        for _ in range(self.frames):
            waits = [link.wait(rng.random()) for rng in streams]
            order = list(range(len(EDGES)))
            orders.shuffle(order)
            self.slots.append((waits, order))


def schedule(index, start, selected, potentials, link, register, costs, borrowed=()):
    """Serialize shared ports and stop a selected optical burst at its first herald."""
    if len(set(selected)) != len(selected) or not set(selected) <= set(range(len(EDGES))):
        raise ValueError("invalid optical reservation")
    states = {}
    for group, lanes in enumerate(register.rounds(index)):
        busy = Counter()
        for lane in lanes:
            if lane not in selected:
                continue
            busy.update(EDGES[lane])
            wait, trials = potentials[lane]
            optical = min(wait, link.window)
            costs["optical_bursts"] += 1
            costs["port_seconds"] += 2 * optical
            costs["electron_qubit_s"] += 2 * optical
            costs["port_schedule_wait_s"] += group * link.window
            if trials is not None:
                costs["optical_attempts"] += min(link.trial_budget, trials)
            if wait > link.window:
                continue
            herald = start + group * link.window + wait
            state = State(visibility(link.fidelity), herald)
            if register.nuclear_t2 is not None and lane not in borrowed:
                # Compare two local writes plus two reads with continuing to
                # hold on electrons until the known settlement boundary.
                native_ready = start + len(register.rounds(index)) * link.window + 2 * register.access
                dwell = native_ready - herald
                nuclear_wait = max(0., dwell - 2 * register.access)
                via_nuclei = register.transfer_visibility**4 * math.exp(-2 * nuclear_wait / register.nuclear_t2)
                on_electrons = math.exp(-2 * dwell / register.electron_t2)
                if via_nuclei > on_electrons:
                    state.transfer(herald, True, register, costs)
            states[lane] = state
            costs["heralds"] += 1
        if any(n > register.ports for n in busy.values()):
            raise AssertionError("overlapping physical port uses")
    return states
