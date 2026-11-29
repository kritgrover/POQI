"""Replay the matched baselines against the archived two-policy experiments."""

import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path

from scripts.qcast_hybrid_audit import audit
from scripts.qcast_hybrid_engine import HybridBridge, run_trajectory
from scripts.qcast_pilot import ROOT


def compare(archive, current):
    for field in ("requests", "completions", "pending", "channels", "horizon", "p", "memory", "seed"):
        if archive[field] != current[field]:
            raise ValueError(f"historical {field} mismatch in {current['arm']}")
    common = ("start", "start_completed", "end_completed", "selected", "successful", "swaps",
              "expired_pairs", "discarded_pairs", "remaining_pairs", "reserved_occupancy",
              "storage_qubit_time", "qubit_time")
    for old, new in zip(archive["slots"], current["slots"], strict=True):
        for key in common:
            if new[key] != old[key]:
                raise ValueError(f"historical {key} mismatch at {new['start']}")
        if "settled" in old:
            if old["settled"] != new["settled"] or old["final_inventory"] != new["final_inventory"]:
                raise ValueError(f"historical physical cache mismatch at {new['start']}")
        elif new.get("native"):
            # Raw physical paths, recovery widths and swaps must agree, not only delivery totals.
            if new["native"] != old["native"]:
                raise ValueError(f"historical native path mismatch at {new['start']}")
        elif old["native"]["assigned"] or old["native"]["delivered"]:
            raise ValueError(f"missing historical native plan at {new['start']}")


def replay(build, output):
    output.mkdir(parents=True, exist_ok=False)
    experiments = [
        ("chain", 3, 0.5, seed, ROOT / "results/qcast/pilot-main-01/runs", "")
        for seed in range(6271, 6281)
    ] + [
        ("diamond", m, p, seed, ROOT / "results/qcast/concurrent-main-01/runs", "-concurrent_per_pair")
        for m in (2, 4) for p in (0.5, 1.0) for seed in range(7271, 7281)
    ]
    runs = []
    with HybridBridge(build, output / "native-stderr.log") as bridge:
        for topology, memory, p, seed, directory, suffix in experiments:
            modes = [("qcast", None, "QCAST-Slot" if suffix else "QCAST-Slot-FIFO"),
                     ("poqi", None, "POQI-Persistent-pressure_relaxed"),
                     ("poqi", 10, "POQI-Cutoff10-pressure_relaxed")]
            for arm, cutoff, archived_arm in modes:
                name = f"{topology}-m{memory}-p{p}-{seed}-{archived_arm}{suffix}.json.gz"
                path = directory / name
                with gzip.open(path, "rt", encoding="utf-8") as f:
                    original = json.load(f)
                raw = run_trajectory(topology, memory, p, seed, arm, original["horizon"], bridge, cutoff=cutoff)
                compare(original, raw)
                counts = audit(raw)
                runs.append({"archive": str(path.relative_to(ROOT).as_posix()),
                             "archive_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), **counts})
            for cutoff in (10, None):
                if topology != "diamond":
                    continue
                raw = run_trajectory(topology, memory, p, seed, "hybrid", 400, bridge, cutoff=cutoff)
                counts = audit(raw)
                end_times = {event["id"]: event["time"] for event in raw["completions"]}
                rates = Counter(tuple(r["pair"]) for r in raw["requests"] if end_times.get(r["id"], 0) > 100)
                sources = Counter(event["source"] for slot in raw["slots"] for event in slot["sources"]
                                  if end_times[event["id"]] > 100)
                runs.append({"topology": topology, "arm": "hybrid", "memory": memory, "p": p,
                             "seed": seed, "cutoff": cutoff, "measured_completions": sum(rates.values()),
                             "measured_per_pair": {f"{u}-{v}": n for (u, v), n in sorted(rates.items())},
                             "measured_sources": dict(sources), **counts})
    report = {"status": "passed", "baseline_replays": sum("archive" in r for r in runs),
              "hybrid_replays": sum("archive" not in r for r in runs),
              "slots": sum(r["slots"] for r in runs), "runs": runs}
    (output / "audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return {key: value for key, value in report.items() if key != "runs"}


def mechanisms(directory, output):
    """Diagnose two selected cells from raw trials and their paired observations."""
    protocol_bytes = (directory / "protocol.json").read_bytes()
    protocol = json.loads(protocol_bytes)
    warmup, horizon = protocol["warmup"], protocol["horizon"]
    report = {"protocol_sha256": hashlib.sha256(protocol_bytes).hexdigest(),
              "seeds": protocol["seeds"], "physical_slots": f"[{warmup},{horizon})",
              "completion_times": f"({warmup},{horizon}]", "cells": {}}

    def trajectory(stem):
        with gzip.open(directory / "raw" / (stem + ".json.gz"), "rb") as stream:
            raw = stream.read()
        obs = json.loads((directory / "observations" / (stem + ".json")).read_bytes())
        if hashlib.sha256(raw).hexdigest() != obs["raw_sha256"]:
            raise ValueError(f"raw record hash mismatch for {stem}")
        return json.loads(raw), obs

    def widths(native):
        major = Counter()
        for route in native["major_paths"]:
            major[route["nodes"][0], route["nodes"][-1]] += route["width"]
        return dict(major), sum(r["path"]["width"] for r in native["recovery_paths"])

    for graph, memory, cutoff in (("chain", 3, "inf"), ("diamond", 2, 10)):
        cell = f"standard-{graph}-m{memory}-p0.5"
        reference, totals, runs, inputs = {}, {}, [], {}
        # The pure Q-CAST arm supplies a full-memory reference for the same *outstanding
        # classes*, independent of slot/seed outcomes. Check every occurrence agrees.
        for arm in ("qcast", "hybrid", "poqi"):
            pooled = Counter()
            for seed in protocol["seeds"]:
                stem = f"{cell}-t{'inf' if arm == 'qcast' else cutoff}-{seed}-{arm}"
                raw, obs = trajectory(stem)
                coupled = (raw["workload_sha256"], raw["potential_sha256"])
                if (raw["seed"] != seed or raw["arm"] != arm or raw["horizon"] != horizon
                        or obs["seed"] != seed or obs["arm"] != arm or raw["memory"] != memory
                        or raw["topology"] != graph or raw["p"] != .5
                        or coupled != (obs["workload_sha256"], obs["potential_sha256"])
                        or inputs.setdefault(seed, coupled) != coupled):
                    raise ValueError(f"mislabeled trajectory {stem}")
                requests = raw["requests"]
                window = raw["slots"][warmup:horizon]
                measured = {r["id"] for r in raw["completions"] if warmup < r["time"] <= horizon}
                metrics = Counter()
                sources_by_pair = Counter()
                for slot in raw["slots"]:
                    for event in slot["sources"]:
                        if event["id"] in measured:
                            metrics[event["source"] + "_completions"] += 1
                            label = ",".join(map(str, requests[event["id"]]["pair"]))
                            sources_by_pair[event["source"] + ":" + label] += 1
                    native = slot["native"]
                    if arm == "qcast":
                        key = tuple(tuple(pair) for pair in slot["planner_active"])
                        decision = widths(native), len(native["assigned"])
                        if reference.setdefault(key, decision) != decision:
                            raise ValueError("native widths changed under identical full-memory demands")
                for slot in window:
                    active = tuple(tuple(pair) for pair in slot["planner_active"])
                    metrics["measured_slots"] += 1
                    metrics["first_lookups"] += slot["first_lookups"]
                    metrics["first_hits"] += slot["first_hits"]
                    metrics["cache_blocked_pair_epochs"] += len(slot["cache_blocked_pairs"])
                    metrics["background_trials"] += len(slot["proactive_assigned"])
                    if not active:
                        continue
                    native = slot["native"]
                    metrics["pending_plan_epochs"] += 1
                    actual_major, actual_recovery = widths(native)
                    (full_major, full_recovery), full_lanes = reference[active]
                    metrics["planned_trials"] += len(native["assigned"])
                    metrics["main_width_units"] += sum(actual_major.values())
                    metrics["recovery_width_units"] += actual_recovery
                    metrics["epochs_with_recovery_allocation"] += bool(actual_recovery)
                    metrics["recovery_taken"] += sum(r["taken"] for r in native["recovery_use"])
                    metrics["epochs_with_fewer_trials_than_full"] += len(native["assigned"]) < full_lanes
                    metrics["epochs_with_smaller_major_width"] += sum(actual_major.values()) < sum(full_major.values())
                    metrics["epochs_with_different_major_allocation"] += actual_major != full_major
                    metrics["epochs_with_smaller_recovery_width"] += actual_recovery < full_recovery
                    for pair, width in actual_major.items():
                        metrics["main_width_" + ",".join(map(str, pair))] += width
                    if graph == "chain":
                        metrics["epochs_with_cached_repeater_half"] += slot["plan_free"][1] < memory

                checked = {"pending_plan_epochs": "planner_slots", "cache_blocked_pair_epochs": "cache_blocked_pair_epochs",
                           "first_hits": "first_hits", "first_lookups": "first_lookups", "planned_completions": "planned_service",
                           "proactive_completions": "proactive_service", "cache_completions": "cache_service"}
                if any(metrics[k] != obs[o] for k, o in checked.items()):
                    raise ValueError(f"source or resource totals disagree with seed observation for {stem}")
                if (metrics["planned_trials"] + metrics["background_trials"] != obs["attempts"]
                        or sum(sources_by_pair.values()) != obs["completed"]):
                    raise ValueError(f"attempts or completions disagree for {stem}")
                for pair, record in obs["per_pair"].items():
                    n = sum(sources_by_pair[k + ":" + pair] for k in ("cache", "planned", "proactive"))
                    if n != record["completed"]:
                        raise ValueError(f"per-pair total disagrees for {stem}, pair {pair}")
                metrics["completions"] = len(measured)
                metrics.update(sources_by_pair)
                pooled.update(metrics)
                runs.append({"arm": arm, "seed": seed, "stem": stem, "raw_sha256": obs["raw_sha256"],
                             "workload_sha256": obs["workload_sha256"], "opportunities_sha256": obs["potential_sha256"],
                             **dict(metrics)})
            totals[arm] = dict(pooled)
        report["cells"][f"{cell}-t{cutoff}"] = {"totals": totals, "runs": runs,
            "full_memory_reference": {str(key): {"major": {str(p): w for p, w in major.items()},
                                      "recovery_width": rec, "planned_trials": lanes}
                                      for key, ((major, rec), lanes) in sorted(reference.items())}}
    report["definitions"] = {
        "recovery_taken": "Sum of the native P4 recovery path taken counters, whether or not the final request completed.",
        "full_memory_reference": "Full-budget pure Q-CAST P2 choices for the identical ordered outstanding endpoint classes. All observations of each class set have identical major and recovery widths and total trials.",
        "cache_blocked_pair_epochs": "An outstanding class with no width-one route on residual memory, though one exists at full memory. A narrower feasible route still can lose recovery reservations.",
        "first_lookups": "Arrivals first visible at starts in the physical measurement window on cache-bearing arms.",
        "absent_counts": "Counts omitted in a record are zero."}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return {cell: data["totals"] for cell, data in report["cells"].items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--build", type=Path)
    mode.add_argument("--mechanisms", type=Path, help="read raw runs from the main study directory")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(mechanisms(args.mechanisms, args.output) if args.mechanisms else replay(args.build, args.output))
