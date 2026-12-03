"""Frozen small-network comparison and exact replays on the shared opportunity clock.

Run freeze, baseline, policies, overlay, and release in order. Each stage creates
fresh output and checks its prerequisites. The released observations point to the
compressed request, path, trial, physical inventory and service histories.
"""
import argparse
import atexit
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from functools import lru_cache
import gzip
import hashlib
from itertools import combinations
import json
import os
from pathlib import Path
import statistics

from scripts.qcast_hybrid_audit import audit
from scripts.qcast_hybrid_engine import HybridBridge, run_trajectory, specification
from scripts.qcast_hybrid_study import Cell, encoded, estimate, observe, save_table
from scripts.qcast_reference import ROOT, REVISION, sha256


PRIMARY = ("balancing", "guarded", "qcast", "guarded_hybrid", "overlay")
CONTROLS = ("hybrid", "poqi")
STAGES = {"baseline": ("qcast", *CONTROLS), "policies": ("balancing", "guarded", "guarded_hybrid"),
          "overlay": ("overlay",)}
CELLS = [Cell("chain", 2, .5, 10), Cell("chain", 4, .5, 10), Cell("diamond", 2, .5, 10),
         Cell("diamond", 2, .5, None), Cell("diamond", 4, .5, 10), Cell("cycle", 4, .5, 10, "sparse")]
SEEDS = list(range(9271, 9279))
WARMUP, HORIZON = 200, 800
BUILD = ROOT / "results/phase-b/native-01/build"
_bridge = None


def save(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")


def protocol():
    return {
        "cells": [asdict(cell) for cell in CELLS], "seeds": SEEDS, "warmup": WARMUP, "horizon": HORIZON,
        "primary_arms": PRIMARY, "regression_controls": CONTROLS, "lanes_per_edge": 2, "q": 1, "D": 1,
        "clock": "Unit slots. Arrivals visible at next start. Start cache service; commit physical attempts; "
                 "reveal link outcomes, expire old inventory, settle swaps, end service. One-use per-pair FIFO.",
        "demand": {name: {",".join(map(str, pair)): rate for pair, rate in specification(name)[3].items()}
                   for name in ("chain", "diamond", "cycle")},
        "inputs": "Common physical topology, p=.5, memory/lanes, stationary Poisson means and current visible "
                  "requests. No future request realization or trial outcomes. Path-oblivious caches use demand "
                  "for matching only; the native planner sees active distinct classes.",
        "estimand": "One observation per seed. Service times in (200,800]; attempted slots [200,800); "
                    "arrival cohort [200,800) observed to 800; nominal demand = rate x 600. "
                    "Paired two-sided 95% Student t intervals are descriptive and pointwise. "
                    "Archived design seeds reused for exact regression, no holdout or population ranking.",
        "qcast": "Pinned "+REVISION+"; native reset shared across lifetimes at fixed memory and seed.",
        "historical_equality": "Exact SHA-256 of the entire uncompressed trajectory against the public seed release.",
    }


def stem(cell, arm, seed):
    return f"{cell.arm_key(arm)}-{seed}-{arm}"


def jobs(arms):
    indexed = {}
    for cell in CELLS:
        for seed in SEEDS:
            for arm in arms:
                selected = Cell(cell.topology, cell.memory, cell.p, None, cell.scenario) if arm == "qcast" else cell
                indexed[stem(cell, arm, seed)] = (selected, arm, seed)
    return list(indexed.values())


@lru_cache(maxsize=2)
def archived(stage):
    path = ROOT / "evidence/hybrid" / stage / "runs.jsonl.gz"
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        rows = (json.loads(line) for line in stream)
        return {(r["cell"], r["seed"], r["arm"]): r["raw_sha256"] for r in rows if r["seed"] in SEEDS}


def start_worker(build, directory, needs_bridge):
    global _bridge
    if needs_bridge:
        _bridge = HybridBridge(build, directory/f"native-{os.getpid()}.log")
        atexit.register(_bridge.close)


def simulate(job):
    directory, cell, arm, seed = job
    if arm == "overlay":
        from scripts.phase_b_overlay import run_overlay
        from scripts.phase_b_overlay_audit import audit_overlay
        data = run_overlay(cell.topology, cell.memory, cell.p, seed, HORIZON, cutoff=cell.cutoff,
                           demand=specification(cell.topology)[3])
        checked = audit_overlay(data)
    else:
        data = run_trajectory(cell.topology, cell.memory, cell.p, seed, arm, HORIZON, _bridge,
                              cutoff=cell.cutoff, demand=specification(cell.topology)[3])
        checked = audit(data)
    raw = encoded(data)
    digest = hashlib.sha256(raw).hexdigest()
    row = {"trajectory": stem(cell, arm, seed), "arm": arm, "seed": seed, "raw_sha256": digest,
           "potential_sha256": data["potential_sha256"], "workload_sha256": data["workload_sha256"], **checked}
    if arm in STAGES["baseline"]:
        stage = "sensitivity" if cell.topology == "cycle" else "main"
        expected = archived(stage)[cell.arm_key(arm), seed, arm]
        if expected != digest:
            raise ValueError(f"archived {stage} full path/physical/queue trajectory differs: {row['trajectory']}")
        row.update(archive_release=f"evidence/hybrid/{stage}/runs.jsonl.gz", archive_raw_sha256=expected)
    path = directory/"raw"/(row["trajectory"]+".json.gz")
    with path.open("xb") as stream:
        stream.write(gzip.compress(raw, compresslevel=1, mtime=0))
    return row


def freeze(directory):
    directory.mkdir(parents=True, exist_ok=False)
    (directory/"raw").mkdir()
    save(directory/"protocol.json", protocol())


def run_stage(stage, directory, build, workers):
    if json.loads((directory/"protocol.json").read_bytes()) != json.loads(encoded(protocol())):
        raise ValueError("frozen design differs")
    if stage != "baseline" and not (directory/"baseline.json").is_file():
        raise ValueError("complete the archived replays before new comparisons")
    tasks = jobs(STAGES[stage])
    expected = [directory/"raw"/(stem(cell, arm, seed)+".json.gz") for cell, arm, seed in tasks]
    if any(p.exists() for p in expected) or (directory/f"{stage}.json").exists():
        raise FileExistsError("stage already has traces; select a fresh output directory")
    with ProcessPoolExecutor(max_workers=workers, initializer=start_worker,
                             initargs=(build, directory, stage != "overlay")) as pool:
        checks = list(pool.map(simulate, [(directory, *job) for job in tasks]))
    save(directory/f"{stage}.json", {"status": "passed", "trajectories": len(tasks),
                                     "slots": sum(r["slots"] for r in checks), "records": checks})


def cohort_metrics(requests, finished, nominal_rate):
    window = [r for r in requests if WARMUP <= r["arrival"] < HORIZON]
    cohort_done = sum(r["id"] in finished for r in window)
    times = [finished.get(r["id"], HORIZON) - r["arrival"] for r in window]
    return {"cohort_offered": len(window), "cohort_done": cohort_done,
            "cohort_unfinished": len(window) - cohort_done,
            "cohort_finished_fraction": cohort_done/len(window) if window else None,
            "cohort_censored_wait": statistics.fmean(times) if times else None,
            "nominal_demand": nominal_rate * (HORIZON-WARMUP)}


def summarize(data, cell, arm):
    from scripts.phase_b_messages import measure_messages
    demand = specification(cell.topology)[3]
    row = observe(data, cell, arm, WARMUP, demand)
    finished = {event["id"]: event["time"] for event in data["completions"]}
    def add_cohort(entry, requests, rate):
        entry.update(cohort_metrics(requests, finished, rate))
        entry["service_nominal"] = entry["completed"] / entry["nominal_demand"]
    add_cohort(row, data["requests"], sum(demand.values()))
    for pair, rate in demand.items():
        add_cohort(row["per_pair"][",".join(map(str, pair))],
                   [r for r in data["requests"] if tuple(r["pair"]) == pair], rate)
    row["evictions_per_completion"] = row["evicted"]/row["completed"] if row["completed"] else None
    row["messages"] = measure_messages(data, WARMUP)
    return row


def release(directory, output):
    checks = {r["trajectory"]: r for stage in STAGES for r in
              json.loads((directory/f"{stage}.json").read_bytes())["records"]}
    expected = jobs((*PRIMARY, *CONTROLS))
    if len(checks) != len(expected):
        raise ValueError("missing or duplicate trajectory")
    observations = {}
    for cell, arm, seed in expected:
        name = stem(cell, arm, seed)
        path = directory/"raw"/(name+".json.gz")
        raw = gzip.decompress(path.read_bytes())
        digest = hashlib.sha256(raw).hexdigest()
        if digest != checks[name]["raw_sha256"]:
            raise ValueError("trajectory hash mismatch: "+name)
        row = summarize(json.loads(raw), cell, arm)
        row.update(trajectory=name, topology=cell.topology, memory=cell.memory, cutoff=cell.cutoff,
                   p=cell.p, raw_sha256=digest)
        row.update({k: v for k, v in checks[name].items() if k.startswith("archive_")})
        observations[name] = row
    tables, contrasts = [], []
    for cell in CELLS:
        by_arm = {arm: [observations[stem(cell, arm, seed)] for seed in SEEDS] for arm in (*PRIMARY, *CONTROLS)}
        for paired in zip(*by_arm.values()):
            if len({(r["workload_sha256"], r["potential_sha256"]) for r in paired}) != 1:
                raise ValueError("unpaired seed clocks: "+cell.name)
        for target in ["all", *next(iter(by_arm.values()))[0]["per_pair"]]:
            metrics = ["throughput", "service_nominal", "cohort_finished_fraction", "cohort_censored_wait",
                       "cohort_unfinished", "mean_backlog", "zero_service"]
            if target == "all":
                metrics.extend(["attempts_per_completion", "swaps_per_completion", "evictions_per_completion",
                                "failed_trials", "expired", "discarded", "evicted", "planned_service",
                                "proactive_service", "cache_service", "first_hits"])
                metrics.extend("msg_"+k for k in ("messages", "bytes", "hops", "byte_hops"))
            for metric in metrics:
                label = {"cell": cell.name, "class": target, "metric": metric}
                def value(row):
                    if metric.startswith("msg_"):
                        return row["messages"]["total"][metric[4:]]
                    return (row if target == "all" else row["per_pair"][target])[metric]
                values = {arm: [value(row) for row in rows] for arm, rows in by_arm.items()}
                for arm, series in values.items():
                    tables.append({**label, "arm": arm, **estimate(series)})
                for left, right in [*combinations(PRIMARY, 2), ("guarded_hybrid", "hybrid"), ("guarded", "poqi")]:
                    difference = [a-b if a is not None and b is not None else None
                                  for a, b in zip(values[left], values[right])]
                    contrasts.append({**label, "left": left, "right": right, **estimate(difference)})
    output.mkdir(parents=True, exist_ok=False)
    save(output/"protocol.json", json.loads((directory/"protocol.json").read_bytes()))
    with gzip.open(output/"runs.jsonl.gz", "wb") as stream:
        for name in sorted(observations):
            stream.write(encoded(observations[name])+b"\n")
    save_table(output/"cells.csv.gz", tables)
    save_table(output/"paired.csv.gz", contrasts)
    stage_counts = {stage: json.loads((directory/f"{stage}.json").read_bytes())["trajectories"] for stage in STAGES}
    save(output/"physical-replay.json", {"status":"passed", "stages":stage_counts,
         "distinct_trajectories":len(checks), "slots":sum(r["slots"] for r in checks.values()),
         "source_sha256":{str(path.relative_to(ROOT).as_posix()):sha256(path) for path in (
             Path(__file__).resolve(), *(ROOT/"scripts"/p for p in ("phase_b_overlay.py", "phase_b_overlay_audit.py",
             "phase_b_overlay_source.py", "phase_b_messages.py",
             "qcast_hybrid_engine.py", "qcast_hybrid_audit.py", "qcast_hybrid_study.py", "qcast_poqi.py",
             "qcast/HybridBridge.kt", "qcast_concurrent.py", "qcast_pilot.py")),
             ROOT/"src/poqi/simulation/inventory.py", ROOT/"src/poqi/simulation/sequence_adapter.py")},
         "release_sha256": {f:sha256(output/f) for f in ("runs.jsonl.gz","cells.csv.gz","paired.csv.gz","protocol.json")}})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("freeze", *STAGES, "release"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build", type=Path, default=BUILD)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--output", type=Path, default=ROOT/"evidence/phase-b/common")
    args = parser.parse_args()
    if args.stage == "freeze":
        freeze(args.directory)
    elif args.stage == "release":
        release(args.directory, args.output)
    else:
        run_stage(args.stage, args.directory, args.build, args.workers)
