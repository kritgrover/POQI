"""Independent reconciliation of reported SiV aggregates, plus stricter-fidelity controls."""

import argparse
import gzip
import hashlib
import json
import math
from pathlib import Path
import random
import statistics

from .qcast_concurrent import verify_build
from .qcast_pilot import NativeBridge, ROOT, sha256
from .siv_compare import NativeSlots, POLICIES, trajectory
from .siv_experiment import summarize
from .siv_physics import FAST, SLOW, Register, Trace


def require(condition, message):
    if not condition:
        raise ValueError(message)


def calibrate(link, n=100_000):
    rng = random.Random(261010705)
    waits = [link.wait(rng.random()) for _ in range(n)]
    seconds = sum(t for t, _ in waits)
    estimate = n / seconds
    require(abs(estimate / link.rate - 1) < .02, "standalone link calibration failed")
    mean_trials = None
    if link.attempts_per_herald is not None:
        mean_trials = statistics.mean(trials for _, trials in waits)
        require(abs(mean_trials / link.attempts_per_herald - 1) < .02, "attempt count calibration failed")
    return {"heralds": n, "target_per_s": link.rate, "estimated_per_s": estimate,
            "mean_attempts_per_herald": mean_trials, "initial_conditional_fidelity": link.fidelity}


def audit(directory):
    manifest = json.loads((directory / "manifest.json").read_text())
    require(sha256(directory / "observations.json.gz") == manifest["observations_sha256"], "observations hash")
    require(sha256(directory / "summary.json") == manifest["summary_sha256"], "summary hash")
    require(all(sha256(ROOT / name) == digest for name,digest in manifest["source_hashes"].items()),
            "source provenance")
    rows = json.loads(gzip.decompress((directory / "observations.json.gz").read_bytes()))
    summaries = json.loads((directory / "summary.json").read_text())
    require(len(rows) == manifest["trajectories"], "row count")
    for row in rows:
        c, r, time = row["costs"], row["register"], row["window_s"]
        complete = c.get("completions", 0)
        require(math.isclose(row["useful_per_s"] * time, complete, abs_tol=1.e-9), "rate")
        require(complete == sum(c.get(k, 0) for k in ("cache_hits", "fresh_proactive", "planned_deliveries")),
                "delivery attribution")
        require(complete == sum(c.get(k, 0) for k in ("served_03", "served_01", "served_12")),
                "demand coverage")
        require(0 <= row["unfinished"] <= row["offered"], "unfinished requests")
        require(0 <= row["port_utilization"] <= 1 + 1.e-10, "port limit")
        for k in ("electron_qubit_s", "nuclear_qubit_s"):
            require(0 <= c.get(k, 0) <= 4 * r["centers"] * time + 1.e-7, "register capacity")
        if r["nuclear_t2"] is None:
            require(all(c.get(k, 0) == 0 for k in ("reads", "writes", "nuclear_qubit_s",
                                                   "borrowed_electron_ends")), "unexpected nuclear use")
        if complete:
            require(r["threshold"] <= row["mean_fidelity"] <= 1, "quality threshold")
        else:
            require(row["mean_fidelity"] is None, "empty fidelity denominator")
        if row["link"] == SLOW.name:
            require(c.get("served_03", 0) + c.get("served_12", 0) == 0,
                    "exceeded the ideal two-link fidelity bound")
    for cell in summaries:
        subset = [row for row in rows if row["register"] == cell["register"] and row["link"] == cell["link"]]
        arms = {p: {r["seed"]:r for r in subset if r["policy"] == p} for p in POLICIES}
        require(len(subset) == len(POLICIES) * len(cell["seeds"]), "paired size")
        for seed in cell["seeds"]:
            require(len({a[seed]["offered"] for a in arms.values()}) == 1, "paired demand")
            require(len({a[seed]["window_s"] for a in arms.values()}) == 1, "paired time")
        for p, group in arms.items():
            require(math.isclose(statistics.mean(r["useful_per_s"] for r in group.values()),
                                 cell["useful_per_s"][p]), "arm mean")
            if p != "hybrid":
                d = statistics.mean(arms["hybrid"][s]["useful_per_s"] - group[s]["useful_per_s"]
                                    for s in cell["seeds"])
                require(math.isclose(d, cell["hybrid_minus"][p][0]), "paired contrast")
    return {"verified_trajectories":len(rows), "verified_cells":len(summaries),
            "calibration":[calibrate(SLOW), calibrate(FAST)]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--results", required=True, type=Path)
    p.add_argument("--build", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    result = audit(args.results)
    manifest = json.loads((args.results / "manifest.json").read_text())
    runtime = verify_build(args.build)
    fingerprint = hashlib.sha256(json.dumps(runtime, sort_keys=True).encode()).hexdigest()
    require(fingerprint == manifest["runtime_fingerprint_sha256"], "native runtime provenance")
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    with NativeBridge(args.build.resolve(), args.output / "strict-native.log") as bridge:
        native = NativeSlots(bridge)
        for seed in range(manifest["first_seed"], manifest["first_seed"] + manifest["replicates"]):
            for nuclear in (None, 2.1):
                reg = Register(4, 1, .013, nuclear, threshold=.75)
                trace = Trace(FAST, reg, seed, manifest["requested_horizon_s"][FAST.name])
                for policy in POLICIES:
                    row = trajectory(policy, trace, reg, FAST, native)
                    row["seed"] = seed
                    rows.append(row)
    result["strict_threshold_cells"] = summarize(rows)
    result["strict_trajectories"] = rows
    result["source_sha256"] = sha256(Path(__file__))
    (args.output / "checks.json").write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf8")
    print(f"Verified {result['verified_trajectories']} trajectories. Recorded {len(rows)} threshold controls.")


if __name__ == "__main__":
    main()
