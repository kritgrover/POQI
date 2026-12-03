"""Validate the Phase B cycle replay, summarize all seeds, and recover the held-out arrival cohort."""

import argparse
import csv
from functools import partial
import gzip
import hashlib
import json
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor

from scripts.matched_lossless_diagnostic import summarize_arm
from scripts.matched_srs import ROOT, Scenario, workload
from scripts.matched_srs_report import METRICS, estimate, observations, value, write_table


def replay_controls(data):
    """Compare every field, including per-pair event intervals and clock hashes."""
    path = ROOT / "evidence/matched/runs.jsonl.gz"
    expected = {key for key in data if key[1] != "balancing"}
    found = set()
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            key = (row["cell"], row["arm"], row["seed"])
            if key in expected:
                if row != data[key] or key in found:
                    raise ValueError(f"archive trajectory mismatch: {key}")
                found.add(key)
    if found != expected:
        raise ValueError("archive comparison has missing controls")
    return {"matching_full_records": len(found), "archive_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def validate_records(manifest, data):
    for (cell, arm, seed), rec in data.items():
        params = manifest["cells"][cell]
        n = params["nodes"]
        counts = rec["counts"]
        if not 0 <= counts["admitted"] <= counts["attempts"] <= counts["offered_generation"]:
            raise ValueError(f"generation cost balance failed: {cell}, {arm}, {seed}")
        if any(min(v-u, n-v+u) < 2 for u, v in (row["pair"] for row in rec["pairs"])):
            raise ValueError("distance-one request in sparse cycle")
        for name in ("completed", "offered", "end_backlog", "unfinished_window_arrivals",
                     "restricted_wait_count", "restricted_wait_sum"):
            if rec["core"][name] != sum(pair[name] for pair in rec["pairs"]):
                raise ValueError(f"core and per-pair totals disagree: {name}")
        if rec["core"]["completed"] != rec["total_completed"]:
            raise ValueError("service denominator disagrees")
        if arm == "balancing" and params["slots"] == 2:
            if counts.get("swaps", 0) or rec["total_completed"] or rec["core"]["restricted_wait"] != 50:
                raise ValueError("two-slot structural zero failed")


def summarize(manifest, data):
    seeds = manifest["seeds"]
    metrics = [m for m in METRICS if not m.startswith("background.")]
    rows, contrasts, flat = [], [], []
    for cell in manifest["cells"]:
        for arm, _, _ in manifest["arms"]:
            for seed in seeds:
                r = data[cell, arm, seed]
                counts = r["counts"]
                flat.append({"cell": cell, "arm": arm, "seed": seed, "input_sha256": r["input_sha256"],
                             **{k: r["core"][k] for k in ("completed", "offered", "nominal_offered",
                                  "unfinished_window_arrivals", "restricted_wait_sum", "restricted_wait_count")},
                             **{k: counts.get(k, 0) for k in ("attempts", "admitted", "swaps", "dropped", "expired")},
                             "failed_generations": counts["attempts"] - counts["admitted"],
                             **{metric: value(r, metric) for metric in metrics}})
            for metric in metrics:
                values = [value(data[cell, arm, s], metric) for s in seeds]
                rows.append({"cell": cell, "arm": arm, "metric": metric, "n_seeds": len(values),
                             **estimate([v for v in values if v is not None])})
                if arm != "pre_drop":
                    differences = []
                    for seed, ref in zip(seeds, values):
                        ev = value(data[cell, "pre_drop", seed], metric)
                        if ref is not None and ev is not None:
                            differences.append(ev - ref)
                    contrasts.append({"cell": cell, "left": "pre_drop", "right": arm, "metric": metric,
                                      "n_seeds": len(seeds), **estimate(differences)})
    return flat, rows, contrasts


def heldout_seed(seed, frozen):
    cell = Scenario(generation=1., load=.05)
    edges, _, rates, by_pair, clocks, digest = workload(cell, seed, frozen["horizon"])
    return [dict(**summarize_arm(cell, seed, *arm, edges, rates, by_pair, clocks, include_cohort=True),
                 input_sha256=digest) for arm in frozen["arms"]]


def heldout_cohort(workers):
    directory = ROOT / "evidence/matched-lossless/holdout"
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    for name, digest in manifest["sha256"].items():
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"held-out release hash mismatch: {name}")
    frozen = json.loads((directory / "protocol.json").read_text(encoding="utf-8"))
    with (directory / "seeds.csv").open(encoding="utf-8", newline="") as stream:
        original = {(int(r["seed"]), r["arm"]): r for r in csv.DictReader(stream)}
    rows = []
    with ProcessPoolExecutor(workers) as pool:
        for block in pool.map(partial(heldout_seed, frozen=frozen), frozen["seeds"]):
            for r in block:
                old = original.pop((r["seed"], r["arm"]))
                if any(str(r[k]) != v for k, v in old.items()):
                    raise ValueError(f"frozen record differs: {r['arm']}, {r['seed']}")
                finished = r["offered"] - r["unfinished_window_arrivals"]
                rows.append({"seed": r["seed"], "arm": r["arm"], "window_arrivals": r["offered"],
                             "window_completions": r["completed"], "cohort_finished": finished,
                             "cohort_unfinished": r["unfinished_window_arrivals"],
                             "pre_window_arrivals_served": r["completed"] - finished})
    if original:
        raise ValueError("missing held-out seed")
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--workers", type=int, default=4)
    args = p.parse_args()
    if args.output.exists():
        p.error("choose a fresh output directory")
    manifest, data = observations(args.directory)
    replay = replay_controls(data)
    validate_records(manifest, data)
    flat, summary, contrasts = summarize(manifest, data)
    cohort = heldout_cohort(args.workers)
    args.output.mkdir(parents=True, exist_ok=False)
    for name, records in (("seeds", flat), ("cells", summary), ("paired", contrasts), ("heldout-cohort", cohort)):
        write_table(args.output / f"{name}.csv", records)
    audit = {"trajectory_count": len(data), **replay, "heldout_rows_matching_every_archived_field": len(cohort),
             "archived_cycle_controls": ["srs50", "pressure", "pre_drop"],
             "statistics": "Equal-weight seed estimates, within-seed contrasts and pointwise two-sided 95% Student-t intervals; n counts defined ratios."}
    (args.output / "audit.json").write_text(json.dumps(audit, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(audit, indent=2))


if __name__ == "__main__":
    main()
