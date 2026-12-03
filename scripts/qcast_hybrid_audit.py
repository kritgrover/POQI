"""Independent physical and workload replay for the matched three-policy study."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
import gzip
import hashlib
import json
import math
from pathlib import Path

from scripts.qcast_pilot_audit import occupancy, oldest, require, uniform


@lru_cache(maxsize=16384)
def _opportunities(name, seed, tick, channels):
    lanes = Counter()
    potential = []
    for u, v, channel in channels:
        require(channel == len(potential), "non-contiguous physical channel IDs")
        potential.append(uniform(seed, name, "link", tick, u, v, lanes[u, v]))
        lanes[u, v] += 1
    order = sorted(channels, key=lambda c: uniform(seed, name, "ordering", tick, *c))
    return potential, order, json.dumps(potential, separators=(",", ":")).encode()


def _native_paths(native, channels, active):
    """Check that the traversals exhaust exactly the heralds and Bell measurements."""
    if not native:
        return {}, 0
    claims = Counter()
    for route in native["major_paths"] + [r["path"] for r in native["recovery_paths"]]:
        nodes, width = route["nodes"], route["width"]
        require(len(nodes) >= 2 and len(nodes) == len(set(nodes)) and width > 0, "invalid route")
        for edge in zip(nodes, nodes[1:]):
            claims[tuple(sorted(edge))] += width
    actual = Counter(tuple(channels[i][:2]) for i in native["assigned"])
    require(claims == actual, "main and recovery paths disagree with lane claims")
    steps, used, paths = Counter(), [], {}
    for item in native["all_pairs"]:
        pair = tuple(item["pair"])
        require(pair not in paths and item["count"] == len(item["paths"]), "invalid native pair inventory")
        paths[pair] = item["paths"]
        for path in item["paths"]:
            node = pair[0]
            previous = None
            visited = {node}
            require(bool(path), "empty native path")
            for channel in path:
                left, right, _ = channels[channel]
                require(node in (left, right), "disconnected native path")
                if previous is not None:
                    steps[node, tuple(sorted((previous, channel)))] += 1
                node = right if node == left else left
                require(node not in visited, "cyclic native path")
                visited.add(node)
                previous = channel
                used.append(channel)
            require(node == pair[1], "native path ends at wrong endpoint")
    expected_steps = Counter((s["node"], tuple(sorted(s["channels"]))) for s in native["successful_swap_inputs"])
    require(steps == expected_steps and sum(steps.values()) == native["swaps"], "native swap ledger")
    require(sorted(used) == sorted(native["successful"]) and len(set(used)) == len(used), "native herald reuse or loss")
    require([tuple(r["pair"]) for r in native["delivered"]] == active, "planner received wrong pending classes")
    for entry in native["delivered"]:
        require(entry["paths"] == paths[tuple(entry["pair"])] and entry["count"] == len(entry["paths"]),
                "native delivery lacks a physical path")
    count = sum(map(len, paths.values()))
    require(count == native["total_remaining_pairs"] and native["reset_clean"], "native residual or reset")
    return {pair: list(paths[pair]) for pair in active}, count


def _guarded_choice(live, pivot, partners, relaxed, memory, quotas):
    """Enumerate compatible input pairs in deadline, admission and identifier order."""
    incident = [r for r in live.values() if pivot in r["endpoints"]]
    origin = {r["id"]: next(o["neighbor"] for o in r["origins"] if o["node"] == pivot) for r in incident}
    held = Counter(origin.values())
    def oldest_first(partner):
        return sorted((r for r in incident if partner in r["endpoints"]),
                      key=lambda r: (r["deadline_tick"] if r["deadline_tick"] is not None else math.inf,
                                     r["admitted_tick"], r["id"]))
    for left in oldest_first(partners[0]):
        for right in oldest_first(partners[1]):
            a, b = origin[left["id"]], origin[right["id"]]
            if a == b:
                continue
            if (not relaxed or len(incident) == memory or
                    any(held[k] >= quotas[pivot, k] > 0 for k in (a, b))):
                return [left["id"], right["id"]]
    return None


def _check_cache_settlement(row, live, cache_successes, channels, cutoff, end, births,
                            arm=None, memory=None, quotas=None):
    settled = row.get("settled")
    if not settled:
        require(not live and not cache_successes and row["expired_pairs"] == 0, "cache inventory missing")
        return 0
    expired = [i for i, r in live.items() if r["deadline_tick"] is not None and r["deadline_tick"] <= end]
    require(expired == settled["expired_ids"] and len(expired) == row["expired_pairs"], "cache expiry")
    require([end - births[i] for i in expired] == row["expiry_ages"], "wrong expiry age")
    for identifier in expired:
        del live[identifier]

    def add(record, ends, origins, deadline, parents):
        identifier = record["id"]
        require(identifier not in births, "reused cache identifier")
        expected = {"id": identifier, "endpoints": ends, "origins": origins, "admitted_tick": end,
                    "deadline_tick": deadline, "parents": parents}
        require(record == expected, "wrong cache lineage, age or origin")
        live[identifier] = expected
        births[identifier] = min((births[parent] for parent in parents), default=end)

    require(cache_successes == [g["channel"] for g in settled["generated"]], "unbacked cache generation")
    for generated in settled["generated"]:
        u, v, _ = channels[generated["channel"]]
        origins = [{"node": u, "neighbor": v}, {"node": v, "neighbor": u}]
        add(generated["pair"], [u, v], origins, end + cutoff if cutoff is not None else None, [])
    for event in settled["swap_log"]:
        pivot, ids = event["pivot"], event["removed"]
        require(event["kind"] == "swap" and event["tick"] == end and len(ids) == len(set(ids)) == 2,
                "invalid cache swap")
        guarded = arm in {"guarded", "guarded_hybrid"}
        if guarded or arm == "balancing":
            ends = event["created"][0]["endpoints"]
            counts = Counter(tuple(r["endpoints"]) for r in live.values())
            minimum = min(counts[tuple(sorted((pivot, x)))] for x in ends)
            out = counts[tuple(ends)]
            relaxed = bool(event.get("pressure_relaxed"))
            require((relaxed and guarded and out == minimum - 1) or
                    (not relaxed and out + 1 <= minimum - 1), "wrong swap predicate")
            if guarded:
                require(ids == _guarded_choice(live, pivot, ends, relaxed, memory, quotas),
                        "wrong guarded input, origin or pressure")
        remaining_origins, deadlines = [], []
        for identifier in ids:
            parent = live.get(identifier)
            require(parent is not None and pivot in parent["endpoints"], "missing swap input")
            if not guarded:
                require(identifier == oldest(live, tuple(parent["endpoints"])), "wrong swap input age")
            remaining_origins.extend(origin for origin in parent["origins"] if origin["node"] != pivot)
            if parent["deadline_tick"] is not None:
                deadlines.append(parent["deadline_tick"])
            del live[identifier]
        remaining_origins.sort(key=lambda o: o["node"])
        ends = [o["node"] for o in remaining_origins]
        require(len(ends) == len(set(ends)) == 2 and len(event["created"]) == 1, "invalid swap endpoints")
        add(event["created"][0], ends, remaining_origins, min(deadlines, default=None), ids)
    require(settled["live_pairs"] == list(live.values()), "settled cache mismatch")
    return len(settled["swap_log"])


def _service(queue, live, planned, tick, requests, source, completions, births):
    served, remaining, evidence = [], [], []
    by_pair = defaultdict(list)
    for item in live.values():
        by_pair[tuple(item["endpoints"])].append(item)
    for items in by_pair.values():
        items.sort(key=lambda r: (r["deadline_tick"] if r["deadline_tick"] is not None else float("inf"),
                                  r["admitted_tick"], r["id"]), reverse=True)
    for rid in queue:
        pair = tuple(requests[rid]["pair"])
        if planned.get(pair):
            proof = planned[pair].pop(0)
            kind, age = "planned", 0
        else:
            if not by_pair.get(pair):
                remaining.append(rid)
                continue
            proof = by_pair[pair].pop()
            del live[proof["id"]]
            kind, age = source, tick - births[proof["id"]]
        served.append(rid)
        completions.append({"id": rid, "time": tick})
        evidence.append({"id": rid, "source": kind, "physical": proof, "age": age})
    queue[:] = remaining
    return served, evidence


def _cache_trials(live, order, planned, memory, occupied, origins, quotas, eviction):
    """Allocate each candidate lane using only surviving stock, quotas and prior commitments."""
    expected, dropped, blocked = [], [], []
    for u, v, lane in order:
        if lane in planned:
            continue
        victims = set()
        for node, neighbor in ((u, v), (v, u)):
            freed = [o for identifier in victims for o in live[identifier]["origins"] if o["node"] == node]
            full = occupied[node] - len(freed) >= memory
            quota_full = origins[node, neighbor] - sum(o["neighbor"] == neighbor for o in freed) >= quotas[node, neighbor]
            if not full and not quota_full:
                continue
            choices = []
            if eviction:
                for record in live.values():
                    if record["id"] in victims or {"node": node, "neighbor": neighbor} not in record["origins"]:
                        continue
                    if record["endpoints"] == [u, v] and all(o["neighbor"] in (u, v) for o in record["origins"]):
                        continue
                    choices.append((record["admitted_tick"], record["id"]))
            if not choices:
                blocked.append({"channel": lane, "reason": "hard_slots" if full else "neighbor_reservation"})
                break
            victims.add(min(choices)[1])
        else:
            for identifier in victims:
                for o in live.pop(identifier)["origins"]:
                    occupied[o["node"]] -= 1
                    origins[o["node"], o["neighbor"]] -= 1
            dropped.extend(victims)
            expected.append(lane)
            for node, neighbor in ((u, v), (v, u)):
                occupied[node] += 1
                origins[node, neighbor] += 1
    return expected, dropped, blocked


def audit(data):
    """Reconstruct the slots without importing the engine, planner or observer."""
    channels = tuple(tuple(c) for c in data["channels"])
    nodes = max(max(u, v) for u, v, _ in channels) + 1
    memory = data["memory"]
    neighbors = defaultdict(set)
    for u, v, _ in channels:
        neighbors[u].add(v)
        neighbors[v].add(u)
    quotas = {(u, v): memory // len(adj) + (i < memory % len(adj))
              for u, adj in neighbors.items() for i, v in enumerate(sorted(adj))}
    requests = data["requests"]
    digest = hashlib.sha256()
    require(data["workload_sha256"] == hashlib.sha256(json.dumps(requests, sort_keys=True).encode()).hexdigest(),
            "workload digest mismatch")
    require(len(data["slots"]) == data["horizon"] and data["q"] == data["D"] == 1, "slot count or model")
    require([r["id"] for r in requests] == list(range(len(requests))) and
            all(0 <= r["arrival"] < data["horizon"] for r in requests) and
            all(a["arrival"] <= b["arrival"] for a, b in zip(requests, requests[1:])), "unordered arrivals")
    live, births, queue, completed = {}, {}, [], []
    cursor = 0
    for start, row in enumerate(data["slots"]):
        require(row["start"] == start, "elapsed slot order")
        initial = cursor
        while cursor < len(requests) and requests[cursor]["arrival"] <= start:
            queue.append(cursor)
            cursor += 1
        before = len(live)
        start_ids, start_sources = _service(queue, live, {}, start, requests, "cache", completed, births)
        require(start_ids == row["start_completed"], "wrong cache-hit service")
        require(row["first_hits"] == sum(identifier >= initial for identifier in start_ids) and
                row["first_lookups"] == (cursor - initial if data["arm"] != "qcast" else 0),
                "first-visible cache access")
        active = sorted({tuple(requests[i]["pair"]) for i in queue}, reverse=data.get("order_reverse", False))
        potential, order, encoded = _opportunities(data["topology"], data["seed"], start, channels)
        digest.update(encoded)
        native = row.get("native")
        planned, stock = _native_paths(native, channels, active)
        planned_lanes = native["assigned"] if native else []
        occupied, origins = occupancy(live, nodes)
        require(row["plan_free"] == [memory - value for value in occupied], "residual planning capacity")
        uses_planner = data["arm"] in {"hybrid", "qcast", "guarded_hybrid"}
        expected_active = [list(pair) for pair in active] if uses_planner else []
        require(row["planner_active"] == expected_active and row["plan_assigned"] == planned_lanes and
                bool(native) == uses_planner, "wrong planner activation")
        for lane in planned_lanes:
            for node in channels[lane][:2]:
                occupied[node] += 1
        selected = list(row["selected"])
        require(len(selected) == len(set(selected)) and set(planned_lanes) <= set(selected), "double-booked lane")
        successes = [i for i in selected if potential[i] < data["p"]]
        require(successes == row["successful"], "selected link outcomes")
        planned_set = set(planned_lanes)
        refill = [i for i in selected if i not in planned_set]
        require([i for i in planned_lanes if i in successes] == (native["successful"] if native else []),
                "native link outcomes")
        if data["arm"] == "qcast":
            expected, drops, blocked = [], [], []
        else:
            expected, drops, blocked = _cache_trials(live, order, planned_set, memory, occupied,
                                                     origins, quotas, data["eviction"])
        require(refill == expected == row["proactive_assigned"] and blocked == row["blocked"], "cache trial admission")
        require(sorted(drops) == sorted(row["evicted_ids"]) and row["evicted_pairs"] == len(drops), "cache eviction")
        require(row["reserved_occupancy"] == occupied and max(occupied) <= memory, "node capacity")
        require(row["storage_qubit_time"] == 2 * len(live) and row["qubit_time"] == sum(occupied),
                "allocated qubit-time")
        swaps = _check_cache_settlement(row, live, [i for i in successes if i not in planned_set],
                                        channels, data["cutoff"], start + 1, births, data["arm"], memory, quotas)
        end_ids, end_sources = _service(queue, live, planned, start + 1, requests, "proactive", completed, births)
        require(end_ids == row["end_completed"], "wrong end service or pending request ordering")
        sources = start_sources + end_sources
        require(sources == row["sources"], "completion origin, physical identity or age")
        require(row["discarded_pairs"] == stock - sum(s["source"] == "planned" for s in end_sources),
                "wrong native surplus loss")
        require(row["swaps"] == swaps + (native["swaps"] if native else 0), "swap counts")
        require(len(live) == row["remaining_pairs"] and list(live.values()) == row["final_inventory"],
                "final cache inventory")
        require(before + len(successes) == row["swaps"] + len(sources) + row["discarded_pairs"] +
                row["expired_pairs"] + row.get("evicted_pairs", 0) + len(live), "physical pair conservation")
    queue.extend(range(cursor, len(requests)))
    require(completed == data["completions"] and queue == data["pending"], "request conservation")
    require(digest.hexdigest() == data["potential_sha256"], "opportunity digest mismatch")
    return {"slots": len(data["slots"]), "completions": len(completed), "final_pairs": len(live)}


def _verify_file(job):
    path, obs, warmup = job
    with gzip.open(path, "rb") as handle:
        raw = handle.read()
    require(hashlib.sha256(raw).hexdigest() == obs["raw_sha256"], f"raw checksum mismatch at {path}")
    data = json.loads(raw)
    require(all(data[k] == obs[k] for k in ("arm", "seed", "workload_sha256", "potential_sha256")),
            f"raw identity mismatch at {path}")
    totals = audit(data)
    horizon = totals["slots"]
    width = horizon - warmup
    finished = {r["id"]: r["time"] for r in data["completions"]}
    # Independent chronological area and departure checks on every reported demand class.
    cohorts = {"all": data["requests"], **{k: [] for k in obs["per_pair"]}}
    for r in data["requests"]:
        cohorts[",".join(map(str, r["pair"]))].append(r)
    for key, cohort in cohorts.items():
        expected = obs if key == "all" else obs["per_pair"][key]
        events = Counter()
        departed = 0
        for request in cohort:
            a = request["arrival"]
            end = finished.get(request["id"], horizon)
            if request["id"] in finished and end > warmup:
                departed += 1
            if end > warmup:
                events[max(a, warmup)] += 1
                events[end] -= 1
        last, pending, area = warmup, 0, 0.
        for time, change in sorted(events.items()):
            area += pending * (time - last)
            last, pending = time, pending + change
        require(departed == expected["completed"] and expected["throughput"] == departed / width and
                math.isclose(area / width, expected["mean_backlog"], abs_tol=1e-10, rel_tol=1e-10),
                f"wrong window measurements at {path} / {key}")
    return totals


def verify_files(directory, workers, output=None):
    protocol = json.loads((directory / "protocol.json").read_bytes())
    with gzip.open(directory / "runs.jsonl.gz", "rt", encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle]
    jobs = [(directory / "raw" / f"{r['cell']}-{r['seed']}-{r['arm']}.json.gz", r, protocol["warmup"])
            for r in rows]
    paths = {job[0] for job in jobs}
    require(len(paths) == len(jobs) and paths == set((directory / "raw").glob("*.json.gz")), "raw coverage")
    totals = Counter()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for row in pool.map(_verify_file, jobs, chunksize=4):
            totals.update(row)
    summary = {"status": "passed", "trajectories": len(jobs), **totals,
               "verifier_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
               "observations_sha256": hashlib.sha256((directory / "runs.jsonl.gz").read_bytes()).hexdigest()}
    if output is not None:
        with output.open("x", encoding="utf-8") as handle:
            json.dump(summary, handle, indent=2)
            handle.write("\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify_files(args.directory, args.workers, args.output)))
