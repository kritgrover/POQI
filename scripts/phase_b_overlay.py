"""Path-indexed quantum storage on the matched slotted opportunity clock.

The online controller solves a one-boundary LP with current requests and known
link probabilities. The separate Figure 2 check solves the paper's multi-period
fractional program with a known demand sequence.
"""

from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import math

import networkx as nx
import numpy as np
from scipy.optimize import linprog

from poqi.simulation.inventory import Inventory
from scripts import qcast_hybrid_engine as clock
from scripts.qcast_concurrent import serve_requests
from scripts.qcast_poqi import PoqiOpportunityArm


@dataclass(frozen=True)
class Route:
    kind: str
    nodes: tuple
    # Oriented physical subpath for a stored segment (empty for direct/stock).
    stored_path: tuple = ()

    @property
    def pair(self):
        return tuple(sorted((self.nodes[0], self.nodes[-1])))

    @property
    def segments(self):
        return tuple(zip(self.nodes, self.nodes[1:]))

    def is_stored(self, segment):
        return bool(self.stored_path and segment == (self.stored_path[0], self.stored_path[-1]))

    @property
    def edges(self):
        return tuple(tuple(sorted(s)) for s in self.segments if not self.is_stored(s))

    @property
    def full_path(self):
        result = [self.nodes[0]]
        for segment in self.segments:
            result.extend(self.stored_path[1:] if self.is_stored(segment) else [segment[-1]])
        return tuple(result)


def routes_for(graph, classes):
    # The source Degree rule leaves ties open. Freeze ascending node ID here.
    sites = sorted(sorted(graph, key=lambda n: (-graph.degree[n], n))[:2])
    def path(u, v):
        return min(tuple(p) for p in nx.all_shortest_paths(graph, u, v))
    stocking = path(*sites)
    routes = []
    for u, v in classes:
        routes.append(Route("direct", path(u, v)))
        for subpath in (stocking, stocking[::-1]):
            nodes = path(u, subpath[0]) + path(subpath[-1], v)
            if len(set(nodes)) != len(nodes):
                continue
            route = Route("virtual", nodes, subpath)
            # Exact stored hits already retire their oldest request at the boundary.
            if len(nodes) > 2 and len(set(route.full_path)) == len(route.full_path):
                routes.append(route)
    return tuple(routes + [Route("stock", stocking)])


class Packing:
    """Physical path trials, real endpoint slots, usable stock and queue limits."""
    def __init__(self, routes, graph, classes, lanes, probability):
        self.routes = routes
        self.edges = sorted(tuple(sorted(e)) for e in graph.edges)
        self.nodes = list(graph)
        self.classes = list(classes)
        columns = []
        for r in routes:
            edges = Counter(r.edges)
            ends = Counter(n for edge in r.edges for n in edge)
            columns.append([edges[e] for e in self.edges] + [ends[n] for n in self.nodes]
                           + [int(r.kind == "virtual"), int(r.kind == "stock")]
                           + [int(r.kind != "stock" and r.pair == k) for k in classes])
        self.resources = np.array(columns, dtype=int).T
        self.service = np.array([0 if r.kind == "stock" else probability ** len(r.edges) for r in routes])
        self.stock = np.array([int(r.kind == "stock") for r in routes])
        self.lanes = lanes

    def plan(self, memory, held, eligible, counts):
        # Clip a nonbinding queue to the maximum possible per-class trials.
        max_trials = self.lanes * len(self.edges)
        num_stock = sum(held)//2
        limits = ([self.lanes] * len(self.edges) + [memory - n for n in held] +
                  [eligible, max(0, memory - 1 - num_stock)] +
                  [min(counts[k], max_trials) for k in self.classes])
        return self._plan(tuple(limits))

    @lru_cache(maxsize=4096)
    def _plan(self, limits):
        primary = linprog(-self.service, A_ub=self.resources, b_ub=limits, method="highs")
        if not primary.success:
            raise RuntimeError(primary.message)
        secondary = linprog(-self.stock, A_ub=self.resources, b_ub=limits,
                            A_eq=[self.service], b_eq=[-primary.fun], method="highs")
        if not secondary.success:
            raise RuntimeError(secondary.message)
        values = np.maximum(0, secondary.x)
        values = np.where(abs(values - np.rint(values)) < 1e-8, np.rint(values), values)
        integer = np.floor(values).astype(int)
        available = np.array(limits) - self.resources @ integer
        if min(available) < 0:
            raise AssertionError("fractional path allocation exceeds resources")
        # Largest positive remainder first, route-index tie break. Each feasible
        # increment consumes its physical and demand resources before the next.
        for i in sorted(range(len(values)), key=lambda i: -(values[i]-integer[i])):
            if values[i] > integer[i] and np.all(self.resources[:, i] <= available):
                integer[i] += 1
                available -= self.resources[:, i]
        return tuple(values.tolist()), tuple(integer.tolist())


@lru_cache(maxsize=32)
def _controller(name, lanes, p, classes):
    graph = clock.specification(name, lanes)[0]
    routes = routes_for(graph, classes)
    return Packing(routes, graph, classes, lanes, p)


def _physical_jobs(routes, quantities, order, stocks_by_path):
    lanes = defaultdict(deque)
    for u, v, i in order:
        lanes[u, v].append(i)
    jobs = []
    for index, (route, quantity) in enumerate(zip(routes, quantities, strict=True)):
        for _ in range(quantity):
            ident = None
            if route.kind == "virtual":
                key = min(route.stored_path, route.stored_path[::-1])
                ident = stocks_by_path[key].popleft()
            jobs.append(dict(route=index, kind=route.kind, nodes=list(route.nodes),
                             full_path=list(route.full_path), lanes=[lanes[e].popleft() for e in route.edges],
                             stock_id=ident))
    return jobs


record = PoqiOpportunityArm._pair_record


def _settle_job(job, route, harvested, inv, tick, swap_log, discarded, births):
    """Commit BSMs only if *all* connectors succeeded; keep old stock on failure."""
    if not all(i in harvested for i in job["lanes"]):
        for i in job["lanes"]:
            if i in harvested:
                ident = harvested[i]
                discarded.append(record(inv.remove(ident, tick, "incomplete_path")))
                births.pop(ident)
        return None
    channels = iter(job["lanes"])
    ids = [job["stock_id"] if route.is_stored(s) else harvested[next(channels)] for s in route.segments]
    current = ids[0]
    for j in range(1, len(ids)):
        left, pivot, right = route.nodes[0], route.nodes[j], route.nodes[j+1]
        pair = inv.pair(left, right)
        inputs = (current, ids[j]) if pair[0] == left else (ids[j], current)
        output, removed = inv.swap(pivot, pair, tick, input_ids=inputs)
        births[output.identifier] = min(births.pop(i) for i in removed)
        swap_log.append(dict(kind="swap", tick=tick, pivot=pivot, removed=removed, created=[record(output)]))
        current = output.identifier
    return current


def run_overlay(name, memory, p, seed, horizon, *, cutoff=None, lanes=2, demand=None, requests=None):
    graph, _, _, defaults, channels = clock.specification(name, lanes)
    demand = defaults if demand is None else demand
    if (type(memory) is not int or memory < 0 or type(horizon) is not int or horizon < 1 or
            not 0 < p <= 1 or (cutoff is not None and (type(cutoff) is not int or cutoff < 1))):
        raise ValueError("invalid hard-slot operating point")
    classes = tuple(sorted(demand))
    if any(not math.isfinite(rate) or rate < 0 for rate in demand.values()):
        raise ValueError("invalid demand")
    requests = clock.workload(name, seed, horizon, demand) if requests is None else requests
    if ([q["id"] for q in requests] != list(range(len(requests))) or
            any(tuple(q["pair"]) not in demand or not 0 <= q["arrival"] < horizon for q in requests) or
            any(a["arrival"] > b["arrival"] for a, b in zip(requests, requests[1:]))):
        raise ValueError("invalid request sequence")
    packing = _controller(name, lanes, p, classes)
    routes = packing.routes
    inv = Inventory(graph, memory, admission_policy="tail_drop")
    storage_pair = routes[-1].pair
    completions, slots, pending, cursor, births = [], [], deque(), 0, {}
    clocks, digest = clock._clocks(name, lanes, seed, horizon)
    for tick, (potential, order) in enumerate(clocks):
        end = tick + 1
        initial = cursor
        while cursor < len(requests) and requests[cursor]["arrival"] <= tick:
            pending.append(requests[cursor])
            cursor += 1
        sources = []
        def serve(ids_by_pair, at, source):
            available = {k: len(v) for k, v in ids_by_pair.items()}
            def consume(pair, at):
                ident = ids_by_pair[pair].popleft()
                physical = record(inv.remove(ident, at, "consumption"))
                label = source(ident) if callable(source) else source
                sources.append(dict(source=label, physical=physical, age=at-births.pop(ident)))
                return physical
            done = serve_requests(pending, available, at, completions, "concurrent_per_pair", consume)
            for event, rid in zip(sources[-len(done):] if done else [], done, strict=True):
                event["id"] = rid
            return done

        start_ids = serve({storage_pair: deque(inv.oldest(storage_pair))}, tick, "cache")
        counts = Counter(tuple(r["pair"]) for r in pending)
        held = [inv.occupancy[n] for n in graph]
        eligible = deque(i for i in inv.oldest(storage_pair)
                         if inv.pairs[i].deadline is None or inv.pairs[i].deadline > end)
        fractions, quantities = packing.plan(memory, held, len(eligible), counts)
        jobs = _physical_jobs(routes, quantities, order, {routes[-1].nodes: eligible})
        selected = [i for job in jobs for i in job["lanes"]]
        reserved = list(held)
        for i in selected:
            for n in channels[i][:2]:
                reserved[n] += 1
        if max(reserved) > memory or len(selected) != len(set(selected)):
            raise AssertionError("in-flight allocation infeasible")

        inv.advance(end)
        expired = [i for i, item in inv.pairs.items() if item.deadline is not None and item.deadline <= end]
        expiry_ages = [end - births.pop(i) for i in expired]
        for i in expired:
            inv.remove(i, end, "expiry")
        generated, harvested, successful = [], {}, []
        for i in selected:
            if potential[i] < p:
                item, reason = inv.generate(channels[i][:2], end, None if cutoff is None else end+cutoff)
                if reason:
                    raise AssertionError(reason)
                births[item.identifier] = end
                harvested[i] = item.identifier
                successful.append(i)
                generated.append(dict(channel=i, pair=record(item)))
        swap_log, discarded, ready = [], [], defaultdict(deque)
        for job in jobs:
            route = routes[job["route"]]
            output = _settle_job(job, route, harvested, inv, end, swap_log, discarded, births)
            job["output"] = output
            if output is not None and route.kind != "stock":
                ready[route.pair].append(output)
        planned_outputs = {i for ids in ready.values() for i in ids}
        ready[storage_pair].extend(i for i in inv.oldest(storage_pair) if i not in planned_outputs)
        end_ids = serve(ready, end, lambda i: "planned" if i in planned_outputs else "proactive")
        if planned_outputs.intersection(inv.pairs) or any(x.endpoints != storage_pair for x in inv.pairs.values()):
            raise AssertionError("unsettled service output")
        final = [record(x) for x in inv.pairs.values()]
        slots.append(dict(start=tick, start_completed=start_ids, end_completed=end_ids, sources=sources,
                          selected=selected, successful=successful, plan_assigned=selected, proactive_assigned=[],
                          planner_active=[list(k) for k in sorted(counts)], plan_free=[memory-n for n in held],
                          swaps=len(swap_log), reserved_occupancy=reserved, qubit_time=sum(reserved),
                          storage_qubit_time=sum(held), expired_pairs=len(expired), expiry_ages=expiry_ages,
                          blocked=[], evicted_pairs=0, evicted_ids=[], discarded_pairs=len(discarded),
                          first_lookups=cursor-initial, first_hits=sum(i >= initial for i in start_ids),
                          remaining_pairs=len(final), final_inventory=final, cache_blocked_pairs=[], native=None,
                          allocation=dict(pre_occupancy=held, reserved_occupancy=reserved),
                          settled=dict(generated=generated, generated_pairs=len(generated), swap_log=swap_log,
                                       swaps=len(swap_log), expired_ids=expired, expired_pairs=len(expired)),
                          overlay_jobs=jobs, overlay_fractional=fractions, overlay_discarded=discarded))
    pending.extend(requests[cursor:])
    return dict(schema_version=1, arm="overlay", topology=name, q=1, D=1, p=p, memory=memory, seed=seed,
                cutoff=cutoff, lanes=lanes, horizon=horizon, order_reverse=False, eviction=False,
                service_mode="concurrent_per_pair", channels=[list(c) for c in channels], requests=requests,
                completions=completions, pending=[r["id"] for r in pending], slots=slots, potential_sha256=digest,
                workload_sha256=hashlib.sha256(json.dumps(requests, sort_keys=True).encode()).hexdigest(),
                overlay_routes=[dict(kind=r.kind, nodes=list(r.nodes), full_path=list(r.full_path),
                                     stored_path=list(r.stored_path)) for r in routes])
