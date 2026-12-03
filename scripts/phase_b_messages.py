"""Price the classical traffic of a synchronous central controller from physical traces.

The transport and wire sizes are modeling assumptions. See Phase_B_Reproduction.md.
Accounting is read-only: no information or timing is fed back to any policy.
"""

from collections import Counter

import networkx as nx


FIELDS = ("messages", "bytes", "hops", "byte_hops")
CATEGORIES = ("discovery", "demand", "advertisement", "reservation", "reply",
              "herald", "swap_command", "swap_outcome", "invalidation", "release")
REFRESH = 32


class Ledger:
    def __init__(self, distances):
        self.distance = distances
        self.counts = {kind: [0, 0, 0, 0] for kind in CATEGORIES}

    def send(self, kind, source, target, size):
        if source == target:
            return
        hops = self.distance[source][target]
        counts = self.counts[kind]
        counts[0] += 1
        counts[1] += size
        counts[2] += hops
        counts[3] += size * hops

    def result(self):
        total = map(sum, zip(*self.counts.values()))
        return {"by_category": {k: dict(zip(FIELDS, v)) for k, v in self.counts.items()},
                "total": dict(zip(FIELDS, total))}


def _discover(ledger, graph):
    for u, v in graph.edges:
        ledger.send("discovery", u, v, 16)
        ledger.send("discovery", v, u, 16)


def _reserve(ledger, nodes, lanes):
    # One descriptor per recipient for the complete route, including every lane ID.
    size = 24 + 2 * (len(nodes) + lanes)
    for node in set(nodes):
        ledger.send("reservation", 0, node, size)
        ledger.send("reply", node, 0, 16)


def _slot_operations(ledger, row, channels, previous, requests, warmup):
    native = row.get("native")
    if native:
        paths = native["major_paths"] + [r["path"] for r in native["recovery_paths"]]
        for route in paths:
            nodes = route["nodes"]
            _reserve(ledger, nodes, route["width"] * (len(nodes) - 1))
    if "overlay_jobs" in row:
        for job in row["overlay_jobs"]:
            _reserve(ledger, job["nodes"], len(job["lanes"]))
    else:
        for channel in row["proactive_assigned"]:
            _reserve(ledger, channels[channel][:2], 1)

    for channel in row["selected"]:
        u, v = sorted(channels[channel][:2])
        # Both endpoints learn the result. The lower endpoint reports to the controller.
        ledger.send("herald", u, v, 16)
        ledger.send("herald", u, 0, 16)

    pivots = [event["pivot"] for event in row["settled"]["swap_log"]]
    if native:
        pivots.extend(event["node"] for event in native["successful_swap_inputs"])
    if len(pivots) != row["swaps"]:
        raise ValueError("swap messages require an identified pivot for every measurement")
    for pivot in pivots:
        ledger.send("swap_command", 0, pivot, 24)
        ledger.send("swap_outcome", pivot, 0, 16)

    invalid = [previous[i]["endpoints"] for i in row["evicted_ids"] + row["settled"]["expired_ids"]]
    if native:
        used = {tuple(event["physical"]) for event in row["sources"] if event["source"] == "planned"}
        invalid.extend(item["pair"] for item in native["all_pairs"] for path in item["paths"]
                       if tuple(path) not in used)
    invalid.extend(item["endpoints"] for item in row.get("overlay_discarded", []))
    if len(invalid) != row["expired_pairs"] + row["evicted_pairs"] + row["discarded_pairs"]:
        raise ValueError("invalidation messages require endpoints for each destroyed pair")
    for pair in invalid:
        for node in pair:
            ledger.send("invalidation", 0, node, 16)
    served = row["end_completed"]
    if row["start"] > warmup:
        served = row["start_completed"] + served
    for rid in served:
        for node in requests[rid]["pair"]:
            ledger.send("release", 0, node, 20)


def measure_messages(trace, warmup):
    """Return operating-window category totals and separately itemized cold discovery."""
    graph = nx.Graph()
    channels = trace["channels"]
    graph.add_edges_from((u, v) for u, v, _ in channels)
    distances = dict(nx.all_pairs_shortest_path_length(graph))
    ledger, setup = Ledger(distances), Ledger(distances)
    _discover(setup, graph)
    requests, slots = trace["requests"], trace["slots"]
    if not 0 <= warmup < len(slots):
        raise ValueError("warm-up outside trajectory")
    cursor = 0
    for tick in range(warmup, len(slots)):
        row = slots[tick]
        if row["start"] != tick:
            raise ValueError("noncontiguous slot clock")
        if tick and tick % REFRESH == 0:
            _discover(ledger, graph)
        previous = {r["id"]: r for r in slots[tick - 1]["final_inventory"]} if tick else {}
        halves = Counter(n for item in previous.values() for n in item["endpoints"])
        for node in graph:
            ledger.send("advertisement", node, 0, 24 + 12 * halves[node])
        while cursor < len(requests) and requests[cursor]["arrival"] <= tick:
            request = requests[cursor]
            if tick > warmup or request["arrival"] > warmup - 1:
                for node in request["pair"]:
                    ledger.send("demand", node, 0, 24)
            cursor += 1
        _slot_operations(ledger, row, channels, previous, requests, warmup)
    return {**ledger.result(), "full_setup": setup.result()["total"]}
