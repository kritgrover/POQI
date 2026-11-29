"""Run the physical-time SiV comparison and emit seed-level paired evidence."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
import gzip
import hashlib
import json
from pathlib import Path
import statistics

from scipy.stats import t as student_t

from .qcast_concurrent import verify_build
from .qcast_pilot import NativeBridge, REVISION, ROOT, sha256
from .siv_compare import NativeSlots, POLICIES, trajectory
from .siv_physics import FAST, SLOW, Register, Trace


def registers():
    for centers in (1, 2, 4, 8, 10):
        for e_t2, n_t2 in ((.001, None), (.013, None), (.1, None), (.013, 1.), (.013, 2.1)):
            yield Register(centers, 1, e_t2, n_t2)
    for n_t2 in (None, 2.1):
        yield Register(4, 2, .013, n_t2)
    # Include the uncertainty in gate composition and electronics overhead.
    yield Register(4, 1, .013, 2.1, transfer_seconds=58.46e-6)
    yield Register(4, 1, .013, 2.1, transfer_visibility=.99)


def run_block(args):
    link, seed, horizon, build, output = args
    traces, rows = {}, []
    with NativeBridge(build, output / f"native-{link.name}-{seed}.log") as bridge:
        native = NativeSlots(bridge)
        for register in registers():
            key = register.ports, register.access
            if key not in traces:
                traces[key] = Trace(link, register, seed, horizon)
            trace = traces[key]
            for policy in POLICIES:
                row = trajectory(policy, trace, register, link, native)
                row["seed"] = seed
                rows.append(row)
    return rows


def summarize(rows):
    cells = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        key = row["link"], tuple(sorted(row["register"].items()))
        group = cells[key][row["policy"]]
        if row["seed"] in group:
            raise ValueError("duplicate seed")
        group[row["seed"]] = row
    out = []
    for (link, register), arms in cells.items():
        seeds = sorted(arms["hybrid"])
        if any(set(arms[p]) != set(seeds) for p in POLICIES):
            raise ValueError("unpaired seeds")
        means = {p: statistics.mean(r["useful_per_s"] for r in arms[p].values()) for p in POLICIES}
        paired = {}
        for control in ("poqi", "qcast"):
            diff = [arms["hybrid"][s]["useful_per_s"] - arms[control][s]["useful_per_s"]
                    for s in seeds]
            delta = statistics.mean(diff)
            margin = (student_t.ppf(.975, len(seeds)-1) * statistics.stdev(diff) / len(seeds)**.5
                      if len(seeds) > 1 else None)
            paired[control] = [delta, delta-margin, delta+margin] if margin is not None else [delta,None,None]
        out.append({"link": link, "register": dict(register), "seeds": seeds,
                    "useful_per_s": means, "hybrid_minus": paired})
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--replicates", type=int, default=4)
    parser.add_argument("--seed", type=int, default=14271)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--fast-seconds", type=float, default=5.)
    parser.add_argument("--slow-seconds", type=float, default=400.)
    args = parser.parse_args()
    if min(args.replicates, args.workers, args.fast_seconds, args.slow_seconds) <= 0:
        parser.error("run sizes must be positive")
    build, output = args.build.resolve(), args.output.resolve()
    verified = verify_build(build)
    output.mkdir(parents=True, exist_ok=False)
    blocks = [(link, seed, horizon, build, output)
              for seed in range(args.seed, args.seed + args.replicates)
              for link, horizon in ((SLOW, args.slow_seconds), (FAST, args.fast_seconds))]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = [row for block in pool.map(run_block, blocks) for row in block]
    compressed = gzip.compress(json.dumps(rows, allow_nan=False, separators=(",", ":")).encode(),
                               mtime=0)
    (output / "observations.json.gz").write_bytes(compressed)
    summary = summarize(rows)
    (output / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False), encoding="utf8")
    sources = ["scripts/siv_compare.py", "scripts/siv_physics.py", "scripts/siv_experiment.py",
               "scripts/qcast_poqi.py", "scripts/qcast_pilot.py", "scripts/qcast/SlotBridge.kt",
               "src/poqi/simulation/inventory.py", "src/poqi/simulation/sequence_adapter.py"]
    manifest = {"links": [asdict(SLOW), asdict(FAST)], "requested_horizon_s": {
                SLOW.name: args.slow_seconds, FAST.name: args.fast_seconds},
                "warmup_fraction": .2, "first_seed": args.seed, "replicates": args.replicates,
                "cells": len(summary), "trajectories": len(rows), "author_revision": REVISION,
                "runtime_fingerprint_sha256": hashlib.sha256(json.dumps(verified, sort_keys=True).encode()).hexdigest(),
                "source_hashes": {s: sha256(ROOT / s) for s in sources},
                "observations_sha256": hashlib.sha256(compressed).hexdigest(),
                "summary_sha256": sha256(output / "summary.json")}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf8")
    print(f"{len(rows)} trajectories across {len(summary)} paired settings", flush=True)


if __name__ == "__main__":
    main()
