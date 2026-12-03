"""Replay a hard-slot overlay event record without using its planner or inventory."""

from collections import Counter, defaultdict, deque
import hashlib
import json
import math

from scripts.qcast_hybrid_audit import _opportunities
from scripts.qcast_pilot_audit import require


def audit_overlay(data):
    channels = tuple(tuple(c) for c in data["channels"])
    n = max(max(c[:2]) for c in channels) + 1
    m, cutoff = data["memory"], data["cutoff"]
    requests, horizon = data["requests"], data["horizon"]
    require(len(data["slots"]) == horizon and data["workload_sha256"] ==
            hashlib.sha256(json.dumps(requests, sort_keys=True).encode()).hexdigest(), "workload or horizon")
    result, pending = [], []
    live, births, paths = {}, {}, {}
    next_id, cursor = 0, 0
    digest = hashlib.sha256()
    for t, slot in enumerate(data["slots"]):
        end = t+1
        require(slot["start"] == t, "wrong boundary")
        while cursor < len(requests) and requests[cursor]["arrival"] <= t:
            pending.append(cursor)
            cursor += 1
        sources = []

        def service(at, planned, label):
            available = defaultdict(deque)
            for ident in sorted(live, key=lambda i: (live[i]["deadline_tick"] or math.inf,
                                                     live[i]["admitted_tick"], i)):
                if ident not in planned:
                    available[tuple(live[ident]["endpoints"])].append(ident)
            for ident in reversed(planned):
                available[tuple(live[ident]["endpoints"])].appendleft(ident)
            done, waiting = [], []
            for rid in pending:
                pair = tuple(requests[rid]["pair"])
                if available[pair]:
                    ident = available[pair].popleft()
                    sources.append(dict(source="planned" if ident in planned else label, id=rid,
                                        physical=live.pop(ident), age=at-births[ident]))
                    result.append(dict(id=rid, time=at))
                    done.append(rid)
                else:
                    waiting.append(rid)
            pending[:] = waiting
            return done

        require(service(t, [], "cache") == slot["start_completed"], "cache service and FIFO")
        active = sorted(set(tuple(requests[i]["pair"]) for i in pending))
        require(slot["planner_active"] == [list(k) for k in active], "future or hidden demand")
        occupied = Counter(node for r in live.values() for node in r["endpoints"])
        before = [occupied[node] for node in range(n)]
        require(slot["plan_free"] == [m-x for x in before], "storage not charged to planner")
        potential, order, encoded = _opportunities(data["topology"], data["seed"], t, channels)
        digest.update(encoded)
        by_edge = defaultdict(deque)
        for u, v, lane in order:
            by_edge[u,v].append(lane)
        selected, leases, expected_segments = [], set(), []
        for job in slot["overlay_jobs"]:
            desc = data["overlay_routes"][job["route"]]
            nodes = desc["nodes"]
            require((job["nodes"], job["kind"], job["full_path"]) ==
                    (nodes, desc["kind"], desc["full_path"]), "route mismatch")
            require(job["kind"] == "stock" or tuple(sorted((nodes[0], nodes[-1]))) in active,
                    "invisible planned request")
            stored = desc["stored_path"]
            steps, assigned, expanded = [], [], [nodes[0]]
            for u,v in zip(nodes, nodes[1:]):
                if stored and (u,v) == (stored[0], stored[-1]):
                    ident = job["stock_id"]
                    require(ident not in leases and ident in live and
                            live[ident]["endpoints"] == sorted((u,v)) and
                            (live[ident]["deadline_tick"] is None or live[ident]["deadline_tick"] > end),
                            "absent, expired or double-leased stored pair")
                    origin_path = paths[ident]
                    require(stored in (origin_path, origin_path[::-1]), "wrong stored subpath origin")
                    leases.add(ident)
                    steps.append(("stock", ident))
                    expanded.extend(stored[1:])
                else:
                    lane = by_edge[tuple(sorted((u,v)))].popleft()
                    expanded.append(v)
                    assigned.append(lane)
                    steps.append(("lane",lane))
                    occupied.update((u,v))
            require(expanded == job["full_path"] and len(set(expanded)) == len(expanded), "path expansion")
            require(assigned == job["lanes"], "changed or duplicated committed lanes")
            selected.extend(assigned)
            expected_segments.append(steps)
        require(slot["selected"] == selected and len(set(selected)) == len(selected), "reservation list")
        upper = [occupied[node] for node in range(n)]
        require(max(upper) <= m and upper == slot["reserved_occupancy"] and sum(upper) == slot["qubit_time"]
                and sum(before) == slot["storage_qubit_time"], "port or memory cost")
        success = [i for i in selected if potential[i] < data["p"]]
        require(success == slot["successful"], "wrong latent lane outcomes")
        expired = [i for i,r in live.items() if r["deadline_tick"] is not None and r["deadline_tick"] <= end]
        require(expired == slot["settled"]["expired_ids"] and len(expired) == slot["expired_pairs"] and
                [end-births[i] for i in expired] == slot["expiry_ages"], "bad expiry boundary or age")
        for ident in expired:
            del live[ident]

        def create(endpoints, parents, deadline, origins):
            nonlocal next_id
            i = next_id
            next_id += 1
            live[i] = dict(id=i, endpoints=list(endpoints), admitted_tick=end, deadline_tick=deadline,
                           parents=parents, origins=[dict(node=k,neighbor=v) for k,v in origins])
            births[i] = min((births[parent] for parent in parents), default=end)
            return i
        physical, made = {}, []
        for lane in success:
            u,v,_ = channels[lane]
            ident = create((u,v), [], None if cutoff is None else end+cutoff, [(u,v),(v,u)])
            physical[lane] = ident
            made.append(dict(channel=lane, pair=live[ident]))
        require(made == slot["settled"]["generated"], "generation did not create its physical pair")
        swaps, lost, planned = [], [], []
        for job, steps in zip(slot["overlay_jobs"], expected_segments, strict=True):
            if any(i not in physical for i in job["lanes"]):
                require(job["output"] is None, "failed path generated output")
                for lane in job["lanes"]:
                    if lane in physical:
                        lost.append(live.pop(physical[lane]))
                continue
            ids = [i if kind == "stock" else physical[i] for kind, i in steps]
            left = ids[0]
            for pivot, right in zip(job["nodes"][1:-1], ids[1:], strict=True):
                inputs = [live.pop(i) for i in (left,right)]
                require(all(pivot in r["endpoints"] for r in inputs), "disconnected swap")
                inputs.sort(key=lambda r: next(n for n in r["endpoints"] if n != pivot))
                parents = [r["id"] for r in inputs]
                origins = [(o["node"], o["neighbor"]) for r in inputs for o in r["origins"] if o["node"] != pivot]
                deadline = min((r["deadline_tick"] for r in inputs if r["deadline_tick"] is not None), default=None)
                left = create([n for n,_ in origins], parents, deadline, origins)
                swaps.append(dict(kind="swap", tick=end, pivot=pivot, removed=parents, created=[live[left]]))
            require(left == job["output"], "unbacked path output")
            if job["kind"] == "stock":
                paths[left] = job["full_path"]
            else:
                planned.append(left)
        require(swaps == slot["settled"]["swap_log"] and len(swaps) == slot["swaps"], "physical swaps")
        require(lost == slot["overlay_discarded"] and len(lost) == slot["discarded_pairs"], "failed path cleanup")
        require(service(end, planned, "proactive") == slot["end_completed"] and sources == slot["sources"],
                "end service, timing or physical provenance")
        require(list(live.values()) == slot["final_inventory"] and len(live) == slot["remaining_pairs"] and
                len(live) <= max(0, m-1) and all(i in paths for i in live), "retained stock balance")
    require(digest.hexdigest() == data["potential_sha256"] and result == data["completions"] and
            pending + list(range(cursor, len(requests))) == data["pending"], "trajectory reconciliation")
    return dict(slots=horizon, completions=len(result), final_pairs=len(live))
