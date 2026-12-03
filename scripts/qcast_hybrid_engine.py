"""Matched slotted policies with cache-first, residual-physical Q-CAST planning."""

import base64
from collections import Counter, OrderedDict, deque
from copy import deepcopy
from functools import lru_cache, partial
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import random
import shutil
import subprocess
import threading

import networkx as nx

from scripts import qcast_pilot as pilot
from scripts.qcast_concurrent import serve_requests
from scripts.qcast_poqi import PoqiOpportunityArm


ARMS = ("poqi", "qcast", "hybrid", "balancing", "guarded", "guarded_hybrid")
BRIDGE = pilot.ROOT / "scripts/qcast/HybridBridge.kt"


def build_bridge(output, source=None, maven=None):
    """Stage checked sources and compile the two-phase bridge with the offline dependencies."""
    source = Path(source or pilot.ROOT / "results/qcast/QuantumRouting").resolve()
    maven = Path(maven or pilot.ROOT / "results/qcast/tools/apache-maven-3.9.9/bin/mvn.cmd").resolve()
    output = Path(output).resolve()
    build = output / "build"
    hashes = pilot.verify_source(source)
    build.mkdir(parents=True, exist_ok=False)
    for name in hashes:
        target = build / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
    target = build / "src/main/kotlin/poqi/qcast/HybridBridge.kt"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(BRIDGE, target)
    cp = build / "classpath.txt"
    command = [str(maven), "-B", "-o", "-f", str(build / "pom.xml"),
               f"-Dmaven.repo.local={pilot.ROOT / 'results/qcast/m2'}", "compile",
               "org.apache.maven.plugins:maven-dependency-plugin:3.8.1:build-classpath",
               f"-Dmdep.outputFile={cp}"]
    with (output / "build.log").open("wb") as log:
        subprocess.run(command, cwd=build, stdout=log, stderr=log, timeout=180, check=True)
    if any(pilot.sha256(build / name) != digest for name, digest in hashes.items()):
        raise RuntimeError("staged native sources changed")
    pilot.write_json(output / "build-manifest.json", {
        "revision": pilot.REVISION, "source_hashes": hashes, "bridge_sha256": pilot.sha256(target),
        "dependency_hashes": {p: pilot.sha256(p) for p in cp.read_text().strip().split(os.pathsep)},
        "runtime_hashes": {p.relative_to(build).as_posix(): pilot.sha256(p)
                           for p in sorted((build / "target/classes").rglob("*")) if p.is_file()}})
    return build


@lru_cache(maxsize=1024)
def _residual_config(config, free):
    lines = config.strip().splitlines()
    if len(free) != int(lines[0]):
        raise ValueError("free memory must cover all nodes")
    for i, available in enumerate(free, 4):
        total, x, y = lines[i].split()
        if type(available) is not int or not 0 <= available <= int(total):
            raise ValueError("free memory outside physical capacity")
        lines[i] = f"{available} {x} {y}"
    return base64.b64encode("\n".join(lines).encode()).decode()


class HybridBridge(pilot.NativeBridge):
    """Run pinned P2/P4 in a persistent JVM, caching only identical deterministic calls."""

    def __init__(self, build, log_path):
        build = Path(build).resolve()
        manifest = json.loads((build.parent / "build-manifest.json").read_text())
        if manifest["revision"] != pilot.REVISION or manifest["bridge_sha256"] != pilot.sha256(BRIDGE):
            raise ValueError("incompatible two-phase bridge build")
        runtime = list((build / "target/classes").rglob("*"))
        if {p.relative_to(build).as_posix(): pilot.sha256(p) for p in runtime if p.is_file()} != manifest["runtime_hashes"]:
            raise ValueError("compiled two-phase bridge changed")
        if pilot.sha256(build / "src/main/kotlin/poqi/qcast/HybridBridge.kt") != manifest["bridge_sha256"]:
            raise ValueError("staged two-phase bridge source changed")
        if any(pilot.sha256(build / name) != digest for name, digest in manifest["source_hashes"].items()):
            raise ValueError("staged Q-CAST sources changed")
        dependency_path = (build / "classpath.txt").read_text().strip()
        dependencies = dependency_path.split(os.pathsep)
        if (dependencies != list(manifest["dependency_hashes"]) or
                any(pilot.sha256(path) != manifest["dependency_hashes"][path] for path in dependencies)):
            raise ValueError("native dependency classpath or content changed")
        self.log = Path(log_path).open("w", encoding="utf-8")
        cp = str(build / "target/classes") + os.pathsep + dependency_path
        self.process = subprocess.Popen(["java", "-XX:ActiveProcessorCount=2", "-Xmx192m", "-ea",
                                         "-Djava.awt.headless=true", "-cp", cp, "poqi.qcast.HybridBridge"],
                                        cwd=build, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
                                        text=True, encoding="utf-8", bufsize=1)
        self.replies = queue.Queue()
        def read_lines():
            for line in self.process.stdout:
                self.replies.put(line)
            self.replies.put(None)
        self.reader = threading.Thread(target=read_lines, daemon=True)
        self.reader.start()
        self._plans, self._results = OrderedDict(), OrderedDict()
        self._active = None

    @staticmethod
    def _remember(cache, key, value, limit):
        cache[key] = value
        cache.move_to_end(key)
        if len(cache) > limit:
            cache.popitem(last=False)

    def plan(self, config, free, pairs, *, memo=None):
        if self._active is not None:
            raise RuntimeError("resolve the preceding plan first")
        pairs = tuple(tuple(p) for p in pairs)
        key = (_residual_config(config, tuple(free)), pairs)
        command = "PLAN\t" + key[0] + "\t" + ";".join(f"{u},{v}" for u, v in pairs)
        cached = key in self._plans
        if not cached:
            self._remember(self._plans, key, self.exchange(command), 512)
        else:
            self._plans.move_to_end(key)
        plan = self._plans[key]
        self._active = key, command, plan, not cached
        return deepcopy(plan, memo)

    def resolve(self, outcomes, *, memo=None):
        if self._active is None:
            raise RuntimeError("plan before revealing outcomes")
        key, command, plan, open_native = self._active
        bits = "".join("1" if outcomes[i] else "0" for i in plan["assigned"])
        result_key = key, bits
        if open_native or result_key not in self._results:
            if not open_native and self.exchange(command) != plan:
                raise RuntimeError("native planner changed for identical residual resources")
            result = self.exchange("RESOLVE\t" + bits)
            self._remember(self._results, result_key, result, 1536)
        else:
            self._results.move_to_end(result_key)
        self._active = None
        return deepcopy(self._results[result_key], memo)


def specification(name, lanes=2):
    if type(lanes) is not int or not 1 <= lanes <= 16:
        raise ValueError("lanes per edge must be in 1..16")
    if name == "cycle":
        locations = [(0, 0), (1, 0), (2, 0), (2, 1), (2, 2), (1, 2), (0, 2), (0, 1)]
        edges = [(0, 1), (0, 7)] + [(i, i + 1) for i in range(1, 7)]
        demand = {(0, 4): .12, (1, 5): .08}
        graph = nx.Graph()
        graph.add_nodes_from(range(8))
        graph.add_edges_from(edges, generation_capacity=1.0)
    else:
        graph, locations, edges, demand, _ = pilot.specification(name)
    channels = [(u, v, i * lanes + lane) for i, (u, v) in enumerate(edges) for lane in range(lanes)]
    return graph, locations, edges, demand, channels


def topology_text(name, memory, p, lanes=2):
    graph, locations, edges, _, _ = specification(name, lanes)
    if type(memory) is not int or memory < 0 or not 0 < p <= 1:
        raise ValueError("nonnegative integer memory and positive probability required")
    return "\n".join([str(len(graph)), str(-math.log(p)), "1.0", "1"]
                     + [f"{memory} {x}.0 {y}.0" for x, y in locations]
                     + [f"{u} {v} {lanes}" for u, v in edges])


def opportunities(name, seed, start, channels):
    lane_counts = Counter()
    potential = []
    for u, v, identifier in channels:
        if identifier != len(potential):
            raise ValueError("expected contiguous physical channel indices")
        lane = lane_counts[u, v]
        potential.append(pilot.keyed_uniform(seed, name, "link", start, u, v, lane))
        lane_counts[u, v] += 1
    order = sorted(channels, key=lambda c: pilot.keyed_uniform(seed, name, "ordering", start, *c))
    return potential, order


@lru_cache(maxsize=48)
def _clocks(name, lanes, seed, horizon):
    channels = specification(name, lanes)[4]
    digest = hashlib.sha256()
    slots = []
    for tick in range(horizon):
        potential, order = opportunities(name, seed, tick, channels)
        digest.update(json.dumps(potential, separators=(",", ":")).encode())
        slots.append((potential, order))
    return slots, digest.hexdigest()


def workload(name, seed, horizon, demand):
    arrivals = []
    for pair, rate in demand.items():
        if not math.isfinite(rate) or rate < 0:
            raise ValueError("invalid demand rate")
        if rate == 0:
            continue
        seed_data = json.dumps([seed, name, "requests", *pair]).encode()
        rng = random.Random(int.from_bytes(hashlib.sha256(seed_data).digest(), "big"))
        moment = rng.expovariate(rate)
        while moment < horizon:
            arrivals.append({"pair": list(pair), "arrival": moment})
            moment += rng.expovariate(rate)
    arrivals.sort(key=lambda r: (r["arrival"], r["pair"]))
    return [{"id": i, **row} for i, row in enumerate(arrivals)]


@lru_cache(maxsize=8192)
def _feasible(adjacency, free, source, destination):
    """A width-one path needs one endpoint slot and two slots at each intervening node."""
    if free[source] < 1 or free[destination] < 1:
        return False
    visited = {source}
    frontier = [source]
    while frontier:
        for node in adjacency[frontier.pop()]:
            if node == destination:
                return True
            if node not in visited and free[node] >= 2:
                visited.add(node)
                frontier.append(node)
    return False


def _cache_admission(cache, order, plan, channels, start, eviction):
    """Select refill lanes before observation, retaining the cache's original origin quotas."""
    if not plan and not eviction:
        return cache.begin_slot(start, order), []
    inv = cache.inventory
    used = Counter()
    promised_origins = Counter()
    forbidden = set(plan)
    for i in plan:
        used.update(channels[i][:2])
    selected, blocked, evicted = [], [], []
    for u, v, identifier in order:
        if identifier in forbidden:
            continue
        pair = (u, v)
        victims = []
        cause = None
        for node, neighbor in (pair, pair[::-1]):
            held = inv.occupancy[node] + used[node]
            origins = inv.origin_occupancy[node, neighbor] + promised_origins[node, neighbor]
            for victim in victims:
                item = inv.pairs[victim]
                if node in item.endpoints:
                    held -= 1
                    origins -= item.origins[node] == neighbor
            hard = held >= inv.limits[node]
            quota = origins >= inv.quotas[node][neighbor]
            if not hard and not quota:
                continue
            cause = "hard_slots" if hard else "neighbor_reservation"
            if not eviction:
                break
            # A promised attempt cannot be evicted. One concrete cached half must free
            # every constraint that binds at this endpoint before either victim is spent.
            candidates = [x for x in inv.pairs.values() if node in x.endpoints and x.identifier not in victims
                          and x.origins[node] == neighbor and
                          not (x.endpoints == pair and x.origins == {u: v, v: u})]
            if not candidates:
                break
            victim = min(candidates, key=lambda x: (x.admitted, x.identifier)).identifier
            victims.append(victim)
            cause = None
        if cause:
            blocked.append({"channel": identifier, "reason": cause})
            continue
        for victim in victims:
            inv.remove(victim, start, "pre_attempt_eviction")
            cache.counters["discarded_pairs"] += 1
            evicted.append(victim)
        selected.append((u, v, identifier))
        used.update(pair)
        promised_origins[u, v] += 1
        promised_origins[v, u] += 1
    allocation = cache.begin_slot(start, selected)
    if allocation["selected"] != [c[2] for c in selected]:
        raise RuntimeError("precommitted refill could not be admitted")
    allocation["blocked"] = blocked
    return allocation, evicted


def run_trajectory(name, memory, p, seed, arm, horizon, bridge, *, cutoff=None, lanes=2,
                   demand=None, requests=None, order_reverse=False, eviction=False):
    if arm not in ARMS or type(horizon) is not int or horizon < 1:
        raise ValueError("unknown arm or invalid horizon")
    graph, _, _, default_demand, channels = specification(name, lanes)
    demand = default_demand if demand is None else demand
    config = topology_text(name, memory, p, lanes)
    policy = {"guarded": "pressure_oriented", "guarded_hybrid": "pressure_oriented",
              "balancing": "balancing"}.get(arm, "pressure_relaxed")
    cache = PoqiOpportunityArm(graph, memory, policy, True, cutoff)
    use_cache = arm != "qcast"
    use_planner = arm in {"qcast", "hybrid", "guarded_hybrid"}
    if use_planner and bridge is None:
        raise ValueError("native bridge required for planned routing")
    if use_planner:
        # Isolate returned trajectory records from memoized JVM results. Equal
        # phases within this trajectory share a copy, just as their inputs do.
        if isinstance(bridge, HybridBridge):
            native_copies = {}
            allocate = partial(bridge.plan, memo=native_copies)
            resolve = partial(bridge.resolve, memo=native_copies)
        else:
            allocate, resolve = bridge.plan, bridge.resolve
    clocks, potential_digest = _clocks(name, lanes, seed, horizon)
    requests = workload(name, seed, horizon, demand) if requests is None else requests
    times = [r["arrival"] for r in requests]
    if (times != sorted(times) or any(not 0 <= t < horizon for t in times)
            or [r["id"] for r in requests] != list(range(len(requests)))
            or any(len(r["pair"]) != 2 or not 0 <= r["pair"][0] < r["pair"][1] < len(graph) for r in requests)):
        raise ValueError("requests require contiguous IDs, ordered arrivals and canonical endpoints")
    queue_, counts = deque(), Counter()
    cursor, completions, slots = 0, [], []
    births = {}
    adjacency = tuple(tuple(graph.neighbors(n)) for n in graph)
    full = (memory,) * len(graph)
    for tick, (potential, order) in enumerate(clocks):
        initial = cursor
        while cursor < len(requests) and requests[cursor]["arrival"] <= tick:
            req = requests[cursor]
            queue_.append(req)
            counts[tuple(req["pair"])] += 1
            cursor += 1
        sources = []
        def serve(available, consume, at):
            if not available or not queue_:
                return []
            result = serve_requests(queue_, available, at, completions, "concurrent_per_pair", consume)
            for rid in result:
                pair = tuple(requests[rid]["pair"])
                counts[pair] -= 1
                if not counts[pair]:
                    del counts[pair]
            for source, rid in zip(sources[-len(result):] if result else [], result):
                source["id"] = rid
            return result

        def consume_cache(pair, at, source):
            physical = cache.consume(pair, at)
            if physical is None:
                raise RuntimeError("cache consumption missing live pair")
            sources.append({"source": source, "physical": physical, "age": at - births.pop(physical["id"])})
            return physical

        start_ids = serve(cache.ebit_counts(), lambda pair, at: consume_cache(pair, at, "cache"), tick)
        free = tuple(memory - cache.inventory.occupancy[n] for n in graph)
        active = sorted(counts, reverse=order_reverse) if use_planner else []
        blocked_pairs = [list(pair) for pair in active if free != full and
                         not _feasible(adjacency, free, *pair) and _feasible(adjacency, full, *pair)]
        plan = allocate(config, free, active) if use_planner else None
        planned = plan["assigned"] if plan else []
        allocation, evicted = _cache_admission(cache, order if use_cache else [], planned, channels, tick,
                                              eviction and use_cache)
        for identifier in evicted:
            births.pop(identifier)
        proactive = allocation["selected"]
        outcomes = [u < p for u in potential]
        native = resolve(outcomes) if plan else None
        if native and native["assigned"] != planned:
            raise RuntimeError("native allocation changed after outcome reveal")
        successful = [i for i in proactive if outcomes[i]]
        end = tick + 1
        settled = cache.end_slot(end, successful)
        expiry_ages = [end - births.pop(i) for i in settled["expired_ids"]]
        for generation in settled["generated"]:
            births[generation["pair"]["id"]] = end
        for swap in settled["swap_log"]:
            oldest = min([births.pop(i) for i in swap["removed"]])
            births[swap["created"][0]["id"]] = oldest
        planned_pairs = {tuple(item["pair"]): deque(item["paths"]) for item in native["delivered"]
                         if item["count"]} if native else {}
        available = Counter(cache.ebit_counts())
        available.update({pair: len(paths) for pair, paths in planned_pairs.items()})
        def consume_end(pair, at):
            if planned_pairs.get(pair):
                physical = planned_pairs[pair].popleft()
                sources.append({"source": "planned", "physical": physical, "age": 0})
                return physical
            return consume_cache(pair, at, "proactive")
        end_ids = serve(available, consume_end, end)
        final = cache.finish_slot(end)
        reserved = [v + (plan["occupancy"][i] if plan else 0)
                    for i, v in enumerate(allocation["reserved_occupancy"])]
        if any(v > memory for v in reserved) or set(planned).intersection(proactive):
            raise RuntimeError("planned and proactive claims exceed a shared resource")
        discarded = (native["total_remaining_pairs"] if native else 0) - sum(s["source"] == "planned" for s in sources)
        slots.append({"start": tick, "start_completed": start_ids, "end_completed": end_ids,
                      "planner_active": [list(pair) for pair in active], "plan_free": list(free),
                      "plan_assigned": planned, "proactive_assigned": proactive,
                      "selected": planned + proactive, "successful": (native["successful"] if native else []) + successful,
                      "swaps": settled["swaps"] + (native["swaps"] if native else 0), "sources": sources,
                      "reserved_occupancy": reserved, "qubit_time": sum(reserved),
                      "storage_qubit_time": allocation["storage_qubit_time"], "blocked": allocation["blocked"],
                      "expired_pairs": settled["expired_pairs"], "expiry_ages": expiry_ages,
                      "evicted_ids": evicted, "evicted_pairs": len(evicted), "discarded_pairs": discarded,
                      "first_lookups": cursor - initial if use_cache else 0,
                      "first_hits": sum(i >= initial for i in start_ids), "cache_blocked_pairs": blocked_pairs,
                      "remaining_pairs": final["remaining_pairs"], "native": native, "allocation": allocation,
                      "settled": settled, "final_inventory": final["live_pairs"]})
    queue_.extend(requests[cursor:])
    return {"schema_version": 1, "arm": arm, "topology": name, "q": 1, "D": 1, "p": p,
            "memory": memory, "seed": seed, "cutoff": cutoff, "lanes": lanes, "horizon": horizon,
            "order_reverse": order_reverse, "eviction": eviction, "service_mode": "concurrent_per_pair",
            "channels": [list(c) for c in channels], "requests": requests, "completions": completions,
            "pending": [r["id"] for r in queue_], "slots": slots, "potential_sha256": potential_digest,
            "workload_sha256": hashlib.sha256(json.dumps(requests, sort_keys=True).encode()).hexdigest()}
