"""Matched cache-first, persistent and on-demand routing study.

Run from the repository root with python -m scripts.qcast_hybrid_study.
The pilot and study use disjoint seeds. The full protocol is saved before the
first job. Each worker owns one native bridge and journals completed runs.
"""

import argparse
import atexit
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
from dataclasses import asdict, dataclass
from functools import lru_cache
import gzip
import hashlib
from itertools import product
import json
import math
import os
from pathlib import Path
import statistics
import zlib

from scipy.stats import t

from scripts.qcast_guarded_diamond import busy_gaps
from scripts.qcast_reference import REVISION, ROOT


MEMORIES = (2, 3, 4, 6, 8, 10)
CUTOFFS = (1, 3, 10, 30, 100, None)
ARMS = ("poqi", "qcast", "hybrid")
PAIR_METRICS = ("throughput", "mean_backlog", "end_backlog", "longest_gap",
                "restricted_wait", "completed_wait", "zero_service")
METRICS = (*PAIR_METRICS, "attempts_per_completion", "swaps_per_completion",
           "allocated_qubits", "stored_qubits", "attempts", "swaps", "expired",
           "discarded", "evicted", "cache_hit_fraction", "first_lookups", "first_hits",
           "cache_service", "proactive_service", "planned_service", "planner_slots",
           "cache_blocked_pair_epochs", "failed_trials", "mean_cache_use_age", "mean_expiry_age")


@dataclass(frozen=True)
class Cell:
    topology: str
    memory: int
    p: float
    cutoff: int | None
    scenario: str = "standard"

    @property
    def name(self):
        return f"{self.scenario}-{self.topology}-m{self.memory}-p{self.p:g}-t{self.cutoff or 'inf'}"

    def arm_key(self, arm):
        """Q-CAST has no persistent inventory, so its cutoff is immaterial."""
        if arm == "qcast" and self.cutoff is not None:
            return Cell(self.topology, self.memory, self.p, None, self.scenario).name
        return self.name


def design(stage):
    if stage == "pilot":
        return [Cell(graph, memory, .5, cutoff) for graph, memory in (("diamond", 4), ("chain", 3))
                for cutoff in (100, None)]
    if stage == "main":
        return [Cell(*args) for args in product(("chain", "diamond"), MEMORIES, (.5, 1.), CUTOFFS)]
    if stage == "sensitivity":
        return [Cell("cycle" if scenario == "sparse" else "diamond", memory, .5, cutoff, scenario)
                for scenario, memory, cutoff in product(("light", "skew", "reverse", "evict", "sparse"),
                                                         (2, 4), (10, None))]
    raise ValueError(f"unknown stage {stage}")


def trajectory_jobs(cells, seeds):
    jobs = {}
    for cell, seed, arm in product(cells, seeds, ARMS):
        key = (cell.arm_key(arm), seed, arm)
        if key not in jobs:
            run_cell = Cell(cell.topology, cell.memory, cell.p, None, cell.scenario) if arm == "qcast" else cell
            jobs[key] = (run_cell, seed, arm)
    return list(jobs.values())


def demand_for(cell):
    from scripts.qcast_hybrid_engine import specification
    demand = specification(cell.topology)[3]
    if cell.scenario == "light":
        return {pair: rate/2 for pair, rate in demand.items()}
    if cell.scenario == "skew":
        return {(0, 3): .15, (0, 1): .10, (1, 2): .65}
    return demand


def population_metrics(requests, completions, warmup, horizon):
    finished = {row["id"]: row["time"] for row in completions}
    if len(finished) != len(completions):
        raise ValueError("one request was served twice")
    window = horizon - warmup
    waits, completed_waits = [], []
    area = 0.
    for request in requests:
        finish = finished.get(request["id"], horizon)
        arrival = request["arrival"]
        waits.append(finish - arrival)
        area += max(0., finish - max(warmup, arrival))
        if request["id"] in finished and warmup < finish <= horizon:
            completed_waits.append(finish-arrival)
    return {"completed": len(completed_waits), "throughput": len(completed_waits)/window,
            "offered": len(requests), "mean_backlog": area/window, "end_backlog": len(requests)-len(finished),
            "longest_gap": busy_gaps(requests, completions, warmup, horizon)["longest_gap"],
            "restricted_wait": statistics.fmean(waits) if waits else None,
            "completed_wait": statistics.fmean(completed_waits) if completed_waits else None,
            "zero_service": int(not completed_waits)}


def observe(data, cell, arm, warmup, classes):
    horizon = data["horizon"]
    if not 0 <= warmup < horizon or len(data["slots"]) != horizon:
        raise ValueError("invalid measurement window or trajectory")
    requests, completed = data["requests"], data["completions"]
    row = population_metrics(requests, completed, warmup, horizon)
    pairs_by_id = {item["id"]: tuple(item["pair"]) for item in requests}
    by_pair = {}
    for pair in classes:
        class_requests = [r for r in requests if tuple(r["pair"]) == pair]
        class_completions = [r for r in completed if pairs_by_id[r["id"]] == pair]
        by_pair[",".join(map(str, pair))] = population_metrics(class_requests, class_completions, warmup, horizon)
    window = data["slots"][warmup:]
    duration = horizon-warmup
    completions_in_window = {r["id"] for r in completed if warmup < r["time"] <= horizon}
    used = [event for slot in data["slots"] for event in slot["sources"] if event["id"] in completions_in_window]
    sources = Counter(event["source"] for event in used)
    cache_ages = [event["age"] for event in used if event["source"] == "cache"]
    expiry_ages = [age for slot in window for age in slot["expiry_ages"]]
    if sum(sources.values()) != row["completed"]:
        raise ValueError("completion source attribution disagrees with request ledger")
    trials = sum(len(s["selected"]) for s in window)
    swaps = sum(s["swaps"] for s in window)
    lookups = sum(s["first_lookups"] for s in window)
    hits = sum(s["first_hits"] for s in window)
    row.update(cell=cell.arm_key(arm), arm=arm, seed=data["seed"], per_pair=by_pair,
               workload_sha256=data["workload_sha256"], potential_sha256=data["potential_sha256"],
               attempts=trials, swaps=swaps, first_lookups=lookups, first_hits=hits,
               attempts_per_completion=trials/row["completed"] if row["completed"] else None,
               swaps_per_completion=swaps/row["completed"] if row["completed"] else None,
               allocated_qubits=sum(s["qubit_time"] for s in window)/duration,
               stored_qubits=sum(s["storage_qubit_time"] for s in window)/duration,
               expired=sum(s["expired_pairs"] for s in window),
               discarded=sum(s["discarded_pairs"] for s in window),
               evicted=sum(s.get("evicted_pairs", 0) for s in window),
               failed_trials=sum(len(s["selected"])-len(s["successful"]) for s in window),
               cache_hit_fraction=hits/lookups if lookups else None,
               cache_service=sources["cache"], proactive_service=sources["proactive"], planned_service=sources["planned"],
               planner_slots=sum(bool(s["planner_active"]) for s in window) if arm != "poqi" else 0,
               cache_blocked_pair_epochs=sum(len(s["cache_blocked_pairs"]) for s in window),
               mean_cache_use_age=statistics.fmean(cache_ages) if cache_ages else None,
               mean_expiry_age=statistics.fmean(expiry_ages) if expiry_ages else None)
    return row


@lru_cache(maxsize=128)
def critical_t(degrees):
    return float(t.ppf(.975, degrees))


def estimate(values):
    valid = [value for value in values if value is not None]
    n = len(valid)
    mean = statistics.fmean(valid) if n else None
    half = critical_t(n-1)*statistics.stdev(valid)/math.sqrt(n) if n > 1 else None
    return {"mean": mean, "low": mean-half if half is not None else None,
            "high": mean+half if half is not None else None, "n": n, "undefined": len(values)-n}


def summarize(cells, seeds, observations):
    indexed = {}
    for row in observations:
        key = (row["cell"], row["seed"], row["arm"])
        if key in indexed:
            raise ValueError(f"duplicate observation {key}")
        indexed[key] = row
    expected = {(cell.arm_key(arm), seed, arm) for cell, seed, arm in product(cells, seeds, ARMS)}
    if indexed.keys() != expected:
        raise ValueError("incomplete or unexpected observation coverage")
    summaries, paired = [], []
    for cell in cells:
        per_arm = {arm: [indexed[(cell.arm_key(arm), seed, arm)] for seed in seeds] for arm in ARMS}
        for rows in zip(*per_arm.values()):
            if len({(row["workload_sha256"], row["potential_sha256"], tuple(sorted(row["per_pair"])))
                    for row in rows}) != 1:
                raise ValueError("unmatched workload, opportunities or demand classes")
        pairs = sorted(per_arm["hybrid"][0]["per_pair"])
        for pair in [None, *pairs]:
            for metric in METRICS if pair is None else PAIR_METRICS:
                values = {arm: [(row if pair is None else row["per_pair"][pair])[metric] for row in rows]
                          for arm, rows in per_arm.items()}
                label = dict(cell=cell.name, **asdict(cell), pair=pair or "all", metric=metric)
                for arm in ARMS:
                    summaries.append({**label, "arm": arm, "trajectory_cell": cell.arm_key(arm),
                                      **estimate(values[arm])})
                for other in ("poqi", "qcast"):
                    diffs = [left-right if left is not None and right is not None else None
                             for left, right in zip(values["hybrid"], values[other])]
                    paired.append({**label, "comparison": f"hybrid-{other}", **estimate(diffs)})
    return summaries, paired


def encoded(data):
    return json.dumps(data, separators=(",", ":"), allow_nan=False).encode()


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False)+"\n", encoding="utf-8")


def save_table(path, rows):
    with gzip.open(path, "wt", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def figure(output, summaries, contrasts):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.colors import Normalize

    if not all(any(row["topology"] == topology for row in summaries) for topology in ("chain", "diamond")):
        return
    lookup = {}
    for row in [*summaries, *contrasts]:
        if row["metric"] == "throughput" and row["pair"] == "all" and row["scenario"] == "standard":
            lookup[(row["topology"], row["p"], row["memory"], row["cutoff"],
                    row.get("arm", row.get("comparison")))] = row
    cols = ("poqi", "qcast", "hybrid", "hybrid-poqi", "hybrid-qcast")
    titles = ("Persistent POQI", "Q-CAST", "Hybrid", "Hybrid − POQI", "Hybrid − Q-CAST")
    fig, axes = plt.subplots(4, 5, figsize=(13, 10), layout="constrained")
    levels = max(abs(r["mean"]) for key, r in lookup.items() if key[-1] in cols[3:]) or 1
    peak = max(r["mean"] for key, r in lookup.items() if key[-1] in cols[:3]) or 1
    for row_index, (graph, p) in enumerate(product(("chain", "diamond"), (.5, 1.))):
        for j, col in enumerate(cols):
            ax = axes[row_index, j]
            matrix = [[lookup[(graph, p, m, tau, col)] for m in MEMORIES] for tau in CUTOFFS]
            values = np.array([[r["mean"] for r in line] for line in matrix])
            mesh = ax.imshow(values, cmap="RdBu" if j >= 3 else "viridis", origin="lower",
                             norm=Normalize(-levels, levels) if j >= 3 else Normalize(0, peak))
            if j >= 3:
                for y, line in enumerate(matrix):
                    for x, r in enumerate(line):
                        if r["low"] is None or r["low"] <= 0 <= r["high"]:
                            ax.plot(x, y, marker=".", color="#222222", markersize=5)
            if row_index == 0:
                ax.set_title(titles[j], fontsize=11)
            ax.set_xticks(range(len(MEMORIES)), MEMORIES if row_index == 3 else [])
            ax.set_yticks(range(len(CUTOFFS)), [*CUTOFFS[:-1], "∞"] if j == 0 else [])
            if j == 0:
                ax.set_ylabel(f"{graph.capitalize()}, p = {p:g}\nLifetime (slots)")
            if row_index == 3:
                ax.set_xlabel("Qubits per node")
            if row_index == 3 and j in (2, 4):
                fig.colorbar(mesh, ax=axes[:, :3] if j == 2 else axes[:, 3:],
                             orientation="horizontal", shrink=.65, pad=.03,
                             label="Completions per slot" if j == 2 else "Paired difference in completions per slot")
    fig.suptitle("Useful service across memory and lifetime\nDots mark paired 95% intervals containing zero",
                 fontsize=14)
    fig.savefig(output/"service.png", dpi=155)
    plt.close(fig)


def summarize_stage(directory, protocol):
    cells = [Cell(**parameters) for parameters in protocol["cells"]]
    observations = [json.loads(path.read_bytes()) for path in sorted((directory/"observations").glob("*.json"))]
    summaries, paired = summarize(cells, protocol["seeds"], observations)
    save_table(directory/"cells.csv.gz", summaries)
    save_table(directory/"paired.csv.gz", paired)
    with gzip.open(directory/"runs.jsonl.gz", "wb", compresslevel=5) as stream:
        for observation in observations:
            stream.write(encoded(observation)+b"\n")
    if protocol["stage"] == "main":
        figure(directory, summaries, paired)
    return len(observations)


_bridge = None


def initialize_worker(build, directory):
    global _bridge
    from scripts.qcast_hybrid_engine import HybridBridge
    _bridge = HybridBridge(build, directory/f"bridge-{os.getpid()}.log")
    atexit.register(_bridge.close)


def perform(job):
    from scripts.qcast_hybrid_engine import run_trajectory
    from scripts.qcast_hybrid_audit import audit
    directory, cell, seed, arm, horizon, warmup = job
    stem = f"{cell.arm_key(arm)}-{seed}-{arm}"
    path = directory/"raw"/(stem+".json.gz")
    obs_path = directory/"observations"/(stem+".json")
    demand = demand_for(cell)
    if obs_path.exists() and path.exists():
        try:
            raw = gzip.decompress(path.read_bytes())
            old_data = json.loads(raw)
            audit(old_data)
            old_obs = observe(old_data, cell, arm, warmup, demand)
            old_obs["raw_sha256"] = hashlib.sha256(raw).hexdigest()
            if (old_data["seed"] == seed and old_data["arm"] == arm and old_data["horizon"] == horizon
                    and old_data["memory"] == cell.memory and old_data["topology"] == cell.topology
                    and old_data["p"] == cell.p and old_data["cutoff"] == cell.cutoff
                    and old_data["order_reverse"] == (cell.scenario == "reverse")
                    and old_data["eviction"] == (cell.scenario == "evict" and arm != "qcast")
                    and old_obs == json.loads(obs_path.read_bytes())):
                return False
        except (OSError, EOFError, ValueError, KeyError, IndexError, TypeError, zlib.error):
            # An interruption or damaged record is recoverable from the frozen inputs.
            pass
    data = run_trajectory(cell.topology, cell.memory, cell.p, seed, arm, horizon, _bridge,
                          cutoff=cell.cutoff, demand=demand, order_reverse=cell.scenario == "reverse",
                          eviction=cell.scenario == "evict" and arm != "qcast")
    audit(data)
    obs = observe(data, cell, arm, warmup, demand)
    raw = encoded(data)
    obs["raw_sha256"] = hashlib.sha256(raw).hexdigest()
    tmp = path.with_suffix(".part")
    tmp.write_bytes(gzip.compress(raw, compresslevel=1, mtime=0))
    tmp.replace(path)
    tmp = obs_path.with_suffix(".part")
    tmp.write_bytes(encoded(obs))
    tmp.replace(obs_path)
    return True


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_stage(stage, directory, build, horizon, warmup, seeds, workers, resume=False):
    if not (0 <= warmup < horizon and seeds and len(set(seeds)) == len(seeds) and workers >= 1):
        raise ValueError("invalid horizon, seeds or worker count")
    cells = design(stage)
    directory.mkdir(parents=True, exist_ok=resume)
    build = build.resolve()
    inputs = ("qcast_hybrid_study.py", "qcast_hybrid_engine.py", "qcast_hybrid_audit.py",
              "qcast_poqi.py", "qcast_pilot.py", "qcast_concurrent.py", "qcast_guarded_diamond.py",
              "qcast/SlotBridge.kt", "qcast/HybridBridge.kt")
    sources = [ROOT/"scripts"/name for name in inputs]
    sources.extend(ROOT/"src"/"poqi"/"simulation"/f for f in ("inventory.py", "sequence_adapter.py"))
    protocol = {"revision": REVISION, "stage": stage, "cells": [asdict(c) for c in cells],
                "horizon": horizon, "warmup": warmup, "seeds": seeds, "lanes_per_edge": 2,
                "swap_success": 1., "demand": "topology default; light scales .5, skew=(.15,.10,.65)",
                "intervals": "pointwise paired Student t, 95%, one observation per seed",
                "source_sha256": {f.relative_to(ROOT).as_posix(): digest(f) for f in sources},
                "native_classes": {f.relative_to(build).as_posix(): digest(f)
                                   for f in sorted((build/"target"/"classes").rglob("*.class"))}}
    if not protocol["native_classes"]:
        raise ValueError("native build is missing compiled classes")
    for subdir in ("raw", "observations"):
        (directory/subdir).mkdir(exist_ok=resume)
    manifest = directory/"protocol.json"
    if manifest.exists():
        if json.loads(manifest.read_bytes()) != protocol:
            raise ValueError("resume protocol differs from original run")
    else:
        write_json(manifest, protocol)
    tasks = [(directory, cell, seed, arm, horizon, warmup) for cell, seed, arm in trajectory_jobs(cells, seeds)]
    print(f"{stage}: {len(tasks)} unique trajectories across {len(cells)} cells", flush=True)
    with ProcessPoolExecutor(max_workers=workers, initializer=initialize_worker, initargs=(build, directory)) as pool:
        for count, _ in enumerate(pool.map(perform, tasks, chunksize=3), start=1):
            if count % 250 == 0:
                print(f"{count}/{len(tasks)}", flush=True)
    count = summarize_stage(directory, protocol)
    print(f"{count} trajectories audited and summarized in {directory}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["pilot", "main", "sensitivity", "report"])
    parser.add_argument("output", type=Path)
    parser.add_argument("--build", type=Path)
    parser.add_argument("--horizon", type=int, default=400)
    parser.add_argument("--warmup", type=int, default=100)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--replicates", type=int)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.stage == "report":
        summarize_stage(args.output, json.loads((args.output/"protocol.json").read_bytes()))
        return
    if not args.build:
        parser.error("--build must name the compiled hybrid bridge")
    seed = args.seed if args.seed is not None else 9171 if args.stage == "pilot" else 9271
    count = args.replicates if args.replicates is not None else 4 if args.stage == "pilot" else 20
    run_stage(args.stage, args.output, args.build, args.horizon, args.warmup,
              list(range(seed, seed+count)), args.workers, args.resume)


if __name__ == "__main__":
    main()
