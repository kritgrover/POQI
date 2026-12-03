"""Independent, read-only checks of Phase B physical traces. Run from repository root."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import gzip
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


def check_trace(path):
    raw = gzip.decompress(path.read_bytes())
    data = json.loads(raw)
    digest = hashlib.sha256(raw).hexdigest()
    reqs = data["requests"]
    channels = data["channels"]
    graph = defaultdict(set)
    for u, v, _ in channels:
        graph[u].add(v)
        graph[v].add(u)
    memory = data["memory"]
    quota = {(u, v): memory // len(nbrs) + int(j < memory % len(nbrs))
             for u, nbrs in graph.items() for j, v in enumerate(sorted(nbrs))}
    retired = []
    ids_by_pair = defaultdict(list)
    for request in reqs:
        ids_by_pair[tuple(request["pair"])].append(request["id"])
    served_counts = Counter()
    live = {}
    parents_seen = set()
    stats = Counter()
    oldest_birth = {}
    for t, row in enumerate(data["slots"]):
        assert row["start"] == t and len(set(row["selected"])) == len(row["selected"])
        sources = {s["id"]: s for s in row["sources"]}
        assert len(sources) == len(row["sources"])
        def serve(ids, time, planned):
            for i in ids:
                s = sources.pop(i)
                k = tuple(reqs[i]["pair"])
                assert reqs[i]["arrival"] <= t and ids_by_pair[k][served_counts[k]] == i
                served_counts[k] += 1
                retired.append({"id": i, "time": time})
                proof = s["physical"]
                if isinstance(proof, list):
                    assert tuple(proof) in planned and planned.pop(tuple(proof)) == k
                else:
                    assert live.pop(proof["id"]) == proof and k == tuple(proof["endpoints"])
                    assert s["age"] == time - oldest_birth.pop(proof["id"])
        serve(row["start_completed"], t, {})
        assert row["evicted_ids"] == []  # the five-arm clock has no eviction arm
        used = Counter(n for item in live.values() for n in item["endpoints"])
        assert row["plan_free"] == [memory - used[i] for i in range(len(graph))]
        origins = Counter((o["node"], o["neighbor"]) for r in live.values() for o in r["origins"])
        for i in row["proactive_assigned"]:
            u, v, _ = channels[i]
            origins[u, v] += 1
            origins[v, u] += 1
        if data["arm"] != "overlay":
            assert all(n <= quota[k] for k, n in origins.items())
        assert row["storage_qubit_time"] == sum(used.values()) == 2 * len(live)
        for i in row["selected"]:
            used.update(channels[i][:2])
        assert all(n <= memory for n in used.values())
        assert row["reserved_occupancy"] == [used[i] for i in range(len(graph))]
        assert row["qubit_time"] == sum(used.values()) == row["storage_qubit_time"] + 2 * len(row["selected"])
        hits = set(row["successful"])
        for lane in row["selected"]:
            u, v, _ = channels[lane]
            identity = [data["seed"], data["topology"], "link", t, u, v, lane % data["lanes"]]
            hashed = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).digest()
            hit = (int.from_bytes(hashed[:8], "big") >> 11) / 2**53 < data["p"]
            assert hit == (lane in hits)
        completed_paths = {}
        native = row["native"]
        if native:
            assert native["reset_clean"] and row["plan_assigned"] == native["assigned"]
            for item in native["all_pairs"]:
                for path_lanes in item["paths"]:
                    n = item["pair"][0]
                    for i in path_lanes:
                        assert i in hits
                        u, v, _ = channels[i]
                        assert n in (u, v)
                        n = v if n == u else u
                        hits.remove(i)
                    assert n == item["pair"][1]
                    completed_paths[tuple(path_lanes)] = tuple(item["pair"])
        settlement = row["settled"]
        expired = {i for i, p in live.items() if p["deadline_tick"] is not None and p["deadline_tick"] <= t + 1}
        assert expired == set(settlement["expired_ids"])
        for i in expired:
            del live[i], oldest_birth[i]
        for g in settlement["generated"]:
            hits.remove(g["channel"])
            item = g["pair"]
            i = item["id"]
            assert i not in parents_seen and item["endpoints"] == channels[g["channel"]][:2]
            assert item["admitted_tick"] == t + 1
            assert item["deadline_tick"] == (t + 1 + data["cutoff"] if data["cutoff"] else None)
            a, b = item["endpoints"]
            assert item["origins"] == [{"node": a, "neighbor": b}, {"node": b, "neighbor": a}]
            parents_seen.add(i)
            live[i], oldest_birth[i] = item, t + 1
        assert not hits
        for swap in settlement["swap_log"]:
            pivot = swap["pivot"]
            items = [live.pop(i) for i in swap["removed"]]
            pivot_origins = [o["neighbor"] for p in items for o in p["origins"] if o["node"] == pivot]
            assert len(pivot_origins) == 2
            if data["arm"] in {"guarded", "guarded_hybrid"}:
                assert len(set(pivot_origins)) == 2
            new, = swap["created"]
            assert new["id"] not in parents_seen and new["parents"] == swap["removed"]
            remote = sorted((o for p in items for o in p["origins"] if o["node"] != pivot), key=lambda o: o["node"])
            assert new["origins"] == remote and new["endpoints"] == [o["node"] for o in remote]
            birth = min(oldest_birth.pop(i) for i in swap["removed"])
            assert new["deadline_tick"] == (birth + data["cutoff"] if data["cutoff"] else None)
            parents_seen.add(new["id"])
            live[new["id"]], oldest_birth[new["id"]] = new, birth
        for dropped in row.get("overlay_discarded", []):
            assert live.pop(dropped["id"]) == dropped
            del oldest_birth[dropped["id"]]
        serve(row["end_completed"], t+1, completed_paths)
        assert not sources and len(completed_paths) + len(row.get("overlay_discarded", [])) == row["discarded_pairs"]
        assert live == {r["id"]: r for r in row["final_inventory"]}
        stats.update(slots=1, attempts=len(row["selected"]), failures=len(row["selected"]) - len(row["successful"]),
                     swaps=row["swaps"], expiry=len(expired), completions=len(row["sources"]))
    assert retired == data["completions"]
    remaining = sorted(i for p, ids in ids_by_pair.items() for i in ids[served_counts[p]:])
    assert remaining == data["pending"]
    return path.name.removesuffix(".json.gz"), digest, dict(stats)


def causal_checks(build):
    """Perturb future demand and current (unrevealed) lane bits independently."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from scripts import qcast_hybrid_engine as engine
    from scripts.phase_b_overlay import run_overlay

    passed = 0
    with TemporaryDirectory() as scratch, engine.HybridBridge(build, Path(scratch)/"native.log") as bridge:
        for graph in ("chain", "diamond", "cycle"):
            pair = list(next(iter(engine.specification(graph)[3])))
            requests = [{"id": 0, "arrival": 0, "pair": pair}]
            later = requests + [{"id": 1, "arrival": 2.5, "pair": pair}]
            schedule, digest = engine._clocks(graph, 2, 9, 4)
            flipped = [([1-u for u in schedule[0][0]], schedule[0][1]), *schedule[1:]]
            for arm in ("balancing", "guarded", "qcast", "guarded_hybrid", "overlay", "hybrid", "poqi"):
                def run(arrivals):
                    if arm == "overlay":
                        return run_overlay(graph, 4, .5, 9, 4, cutoff=10, requests=arrivals)
                    return engine.run_trajectory(graph, 4, .5, 9, arm, 4, bridge, cutoff=10, requests=arrivals)
                before = run(requests)["slots"]
                assert before[:3] == run(later)["slots"][:3]
                with patch.object(engine, "_clocks", return_value=(flipped, digest)):
                    alternative = run(requests)["slots"][0]
                first = before[0]
                for key in ("selected", "reserved_occupancy", "plan_free", "planner_active", "start_completed"):
                    assert alternative[key] == first[key]
                success, flipped_success = set(first["successful"]), set(alternative["successful"])
                assert first["selected"] and not (success & flipped_success)
                assert success | flipped_success == set(first["selected"])
                passed += 1
    return passed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--build", type=Path, default=Path("results/phase-b/native-01/build"))
    args = parser.parse_args()
    archives = {}
    for stage in ("main", "sensitivity"):
        with gzip.open(f"evidence/hybrid/{stage}/runs.jsonl.gz", "rt", encoding="utf-8") as stream:
            for line in stream:
                r = json.loads(line)
                archives[f'{r["cell"]}-{r["seed"]}-{r["arm"]}'] = r["raw_sha256"]
    counts, arms = Counter(), Counter()
    checked = matched = 0
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for name, sha, values in pool.map(check_trace, sorted(args.directory.glob("*.json.gz"))):
            arm = name.split("-")[-1]
            if arm in ("hybrid", "poqi", "qcast"):
                assert archives[name] == sha
                matched += 1
            arms[arm] += 1
            counts.update(values)
            checked += 1
    assert checked == 328 and matched == 136 and len(arms) == 7
    causal = causal_checks(args.build)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(dict(passed=True, checked=checked, archive_matches=matched,
                       causal_challenges={"future_demand": causal, "unrevealed_outcome": causal},
                       arms=dict(arms), totals=dict(counts)), stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
