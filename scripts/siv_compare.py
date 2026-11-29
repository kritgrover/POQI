"""Compare native Q-CAST, persistent POQI and cache-first routing on timed SiV registers."""

from collections import Counter, deque
from dataclasses import asdict
import math

from .qcast_poqi import PoqiOpportunityArm
from .qcast_pilot import specification
from .siv_physics import DEMAND, EDGES, State, fidelity, schedule


POLICIES = ("poqi", "qcast", "hybrid")


class NativeSlots:
    """Deterministic memoization of the frozen reference with residual node budgets."""

    def __init__(self, bridge):
        self.bridge = bridge
        self.cache = {}
        self.last_config = None

    def evaluate(self, free, pending, probability, successful=()):
        key = (tuple(free), tuple(pending), probability, tuple(sorted(successful)))
        if key in self.cache:
            return self.cache[key]
        if not pending:
            return (), ()
        config = "\n".join(["4", str(-math.log(probability)), "1.0", "1"] +
                           [f"{memory} {x} {y}" for memory, (x, y) in
                            zip(free, ((0, 0), (1, 0), (0, 1), (1, 1)))] +
                           [f"{u} {v} 1" for u, v in EDGES])
        if self.last_config != config:
            ready = self.bridge.initialize(config)
            if [row["edge"] for row in ready["channels"]] != [list(e) for e in EDGES]:
                raise AssertionError("native lane identity changed")
            self.last_config = config
        native = self.bridge.slot(pending, [lane in successful for lane in range(len(EDGES))])
        paths = tuple((tuple(row["pair"]), tuple(path))
                      for row in native["all_pairs"] for path in row["paths"])
        assigned = tuple(native["assigned"])
        if sorted(lane for _, path in paths for lane in path) != sorted(set(assigned) & set(successful)):
            raise AssertionError("native path ancestry does not cover each herald once")
        self.cache[key] = assigned, paths
        return assigned, paths


class Cache:
    """The existing pressure rule chooses swaps. The physical clock prices those choices."""

    def __init__(self, graph, register):
        self.arm = PoqiOpportunityArm(graph, register.centers, "pressure_relaxed", True)
        self.inventory = self.arm.inventory
        self.states = {}

    def purge(self, time, register, costs, frame):
        for key, state in list(self.states.items()):
            if state.readable(time, register) < register.threshold:
                state.advance(time, register, costs)
                del self.states[key]
                self.inventory.remove(key, frame, "quality")
                costs["quality_drops"] += 1

    def deliver(self, queues, begin, ready, register, costs, frame, callback):
        for pair, queue in queues.items():
            if not queue:
                continue
            for key in self.inventory.oldest(pair):
                if not queue:
                    break
                state = self.states[key]
                time = max(begin, state.time)
                if state.readable(time, register) < register.threshold:
                    continue
                state.transfer(time, False, register, costs)
                if state.time > ready + 1e-8:
                    raise AssertionError("memory read crosses frame boundary")
                # End processing is synchronized to its barrier. At the start,
                # ready equals begin on electron-only profiles.
                state.advance(ready, register, costs)
                if fidelity(state.weight) >= register.threshold:
                    callback(pair, ready, state.weight)
                    self.inventory.remove(key, frame, "consumption")
                    del self.states[key]

    def admit(self, planned, planned_blank, order, capacity):
        used = self.inventory.occupancy.copy()
        origins = self.inventory.origin_occupancy.copy()
        used.update(planned_blank)
        selected = []
        for lane in order:
            if lane in planned:
                continue
            edge = EDGES[lane]
            if any(used[u] >= capacity or origins[u, v] >= self.inventory.quotas[u][v]
                   for u, v in (edge, edge[::-1])):
                continue
            selected.append(lane)
            used.update(edge)
            origins.update((edge, edge[::-1]))
        if any(n > capacity for n in used.values()):
            raise AssertionError("in-flight qubits exceed physical center count")
        return selected

    def settle(self, generated, begin, ready, register, costs, frame):
        for lane, state in generated.items():
            pair, reason = self.inventory.generate(EDGES[lane], frame)
            if reason:
                raise AssertionError("rejected pre-reserved physical memory")
            self.states[pair.identifier] = state
        self.purge(begin, register, costs, frame)
        self.arm.timeline.tick = frame
        self.arm._events = []
        self.arm._settle()
        for event in self.arm._events:
            weight = 1.
            for key in event["removed"]:
                state = self.states.pop(key)
                if state.nuclear:
                    state.transfer(begin, False, register, costs)
                state.advance(ready, register, costs)
                weight *= state.weight
            self.states[event["created"][0]["id"]] = State(weight, ready)
            costs["swaps"] += 1


def allocate_electrons(planned, occupied, register):
    """Assign full, empty registers first, then borrow an optically free electron.

    All persistent states are on the nucleus at planning boundaries in a nuclear
    profile. A lane using a borrowed site keeps both new halves on electrons.
    Both endpoints remain reserved until the native phase completes.
    """
    used_blank, borrowed_ends = Counter(), Counter()
    borrowed_lanes = set()
    for lane in planned:
        for node in EDGES[lane]:
            if used_blank[node] < register.centers - occupied[node]:
                used_blank[node] += 1
            elif register.nuclear_t2 is not None and borrowed_ends[node] < occupied[node]:
                borrowed_ends[node] += 1
                borrowed_lanes.add(lane)
            else:
                raise AssertionError("native assignment exceeds addressable electron count")
    return used_blank, borrowed_lanes, borrowed_ends


def trajectory(policy, trace, register, link, native, *, warmup_fraction=.2):
    if policy not in POLICIES or not 0 <= warmup_fraction < 1 or not trace.frames:
        raise ValueError("invalid experiment")
    graph = specification("diamond")[0]
    cache = Cache(graph, register)
    queues = {pair: deque() for pair in sorted(DEMAND)}
    completed = {}
    costs = Counter()
    frame_seconds = register.duration(link)
    warmup_frame = int(trace.frames * warmup_fraction)
    window_start = warmup_frame * frame_seconds
    window_end = trace.frames * frame_seconds
    cursor = 0
    full_heralds = full_swaps = full_drops = 0

    def consume(pair, time, weight):
        i = queues[pair].popleft()
        if i in completed or fidelity(weight) + 1e-12 < register.threshold:
            raise AssertionError("invalid physical delivery")
        completed[i] = time
        costs["completions"] += 1
        costs["delivery_fidelity_sum"] += fidelity(weight)
        costs["served_%d%d" % pair] += 1

    for index, (potentials, order) in enumerate(trace.slots):
        start = index * frame_seconds
        if index == warmup_frame:
            full_heralds = costs["heralds"]
            full_swaps = costs["swaps"]
            full_drops = costs["quality_drops"] + costs["reset_drops"]
            costs.clear()
        while cursor < len(trace.arrivals) and trace.arrivals[cursor][0] <= start:
            queues[trace.arrivals[cursor][1]].append(cursor)
            cursor += 1
        accessible = start + register.access
        cache.purge(start, register, costs, index)
        prev = costs["completions"]
        cache.deliver(queues, start, accessible, register, costs, index, consume)
        costs["cache_hits"] += costs["completions"] - prev

        pending = tuple(sorted(pair for pair, q in queues.items() if q))
        free = tuple(register.centers - (0 if register.nuclear_t2 is not None
                                         else cache.inventory.occupancy[n]) for n in graph)
        planned = ()
        if policy != "poqi" and pending:
            planned, _ = native.evaluate(free, pending, link.success_probability)
        blank, borrowed, borrowed_ends = allocate_electrons(planned, cache.inventory.occupancy, register)
        costs["borrowed_electron_trials"] += len(borrowed)
        costs["borrowed_electron_ends"] += sum(borrowed_ends.values())
        background = cache.admit(planned, blank, order, register.centers) if policy != "qcast" else []
        selected = (*planned, *background)
        used = Counter(n for lane in selected for n in EDGES[lane])
        if any(used[n] > free[n] for n in graph):
            raise AssertionError("allocated the same center twice")
        states = schedule(index, accessible, selected, potentials, link, register, costs, borrowed)
        settle = accessible + len(register.rounds(index)) * link.window + register.access
        native_ready = settle + register.access
        # Disjoint native and background registers settle in parallel. When an
        # occupied nuclear register lent its electron, wait for native release
        # before retrieving cache halves that can use that interface.
        cache_begin = native_ready if borrowed else settle
        ready = cache_begin + register.access
        end = (index + 1) * frame_seconds

        if planned:
            allocated, paths = native.evaluate(free, pending, link.success_probability,
                                               [lane for lane in planned if lane in states])
            if allocated != planned:
                raise AssertionError("native P2 changed after outcome revelation")
            for pair, lanes in paths:
                weight = 1.
                for lane in lanes:
                    state = states[lane]
                    if len(lanes) > 1 or (pair in queues and queues[pair]):
                        state.transfer(settle, False, register, costs)
                    state.advance(native_ready, register, costs)
                    weight *= state.weight
                costs["swaps"] += len(lanes) - 1
                if pair in queues and queues[pair] and fidelity(weight) >= register.threshold:
                    consume(pair, native_ready, weight)
                    costs["planned_deliveries"] += 1
                else:
                    costs["reset_drops"] += 1
                    if pair in queues and queues[pair]:
                        costs["planned_below_threshold"] += 1
        if policy != "qcast":
            cache.settle({lane: states[lane] for lane in background if lane in states},
                         cache_begin, ready, register, costs, index)
            before = costs["completions"]
            cache.deliver(queues, cache_begin, ready, register, costs, index, consume)
            costs["fresh_proactive"] += costs["completions"] - before
            cache.purge(ready, register, costs, index)
            for state in cache.states.values():
                state.transfer(ready, register.nuclear_t2 is not None, register, costs)
                state.advance(end, register, costs)
        if set(cache.states) != set(cache.inventory.pairs):
            raise AssertionError("physical memory and policy inventory disagree")

    if (full_heralds + costs["heralds"] != full_swaps + costs["swaps"] +
            full_drops + costs["quality_drops"] + costs["reset_drops"] +
            len(completed) + len(cache.states)):
        raise AssertionError("full-run pair conservation failed")
    duration = window_end - window_start
    if costs["port_seconds"] > 4 * register.ports * duration + 1e-7 or any(
            costs[key] > 4 * register.centers * duration + 1e-7
            for key in ("electron_qubit_s", "nuclear_qubit_s")):
        raise AssertionError("occupation exceeds physical capacity over time")
    offered = [(i, t) for i, (t, _) in enumerate(trace.arrivals) if t < window_end]
    waited = [completed.get(i, window_end) - t for i, t in offered]
    return {"link": link.name, "register": asdict(register), "policy": policy,
            "window_s": duration, "elapsed_s": window_end, "costs": dict(costs),
            "useful_per_s": costs["completions"] / duration,
            "mean_fidelity": (costs["delivery_fidelity_sum"] / costs["completions"]
                              if costs["completions"] else None),
            "port_utilization": costs["port_seconds"] / (4 * register.ports * duration),
            "offered": len(offered), "unfinished": len(offered) - len(completed),
            "restricted_wait_s": sum(waited) / len(waited) if waited else None}
