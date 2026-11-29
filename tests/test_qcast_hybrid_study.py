import copy
import gzip
import hashlib
import json

import pytest

from scripts.qcast_hybrid_study import (
    ARMS, Cell, METRICS, PAIR_METRICS, design, estimate, population_metrics,
    summarize, trajectory_jobs,
)
from scripts.qcast_hybrid_report import verify_raw


def test_design_reuses_native_replicates_across_every_cutoff():
    cells = design("main")
    assert len(cells) == 144
    jobs = trajectory_jobs(cells, [1, 2])
    assert len(jobs) == 624
    assert len([1 for cell, seed, arm in jobs if arm == "qcast"]) == 48
    assert all(cell.cutoff is None for cell, seed, arm in jobs if arm == "qcast")


def test_censoring_and_warmup_boundaries():
    requests = [{"id": i, "arrival": t} for i, t in enumerate((.2, .4, 1.3, 2.8))]
    data = population_metrics(requests, [{"id": 0, "time": 1}, {"id": 1, "time": 2}], 1, 3)
    assert data["throughput"] == .5
    assert data["restricted_wait"] == pytest.approx((.8 + 1.6 + 1.7 + .2)/4)
    assert data["mean_backlog"] == pytest.approx((1 + 1.7 + .2)/2)
    assert data["end_backlog"] == 2
    assert data["longest_gap"] == pytest.approx(1)


def test_study_contrasts_are_seed_paired_and_keep_zero_service():
    cells = [Cell("chain", 2, .5, cutoff) for cutoff in (1, None)]
    seeds = [4, 5]
    seen = []
    for cell, seed, arm in trajectory_jobs(cells, seeds):
        metric = {name: seed if arm == "hybrid" else seed-1 for name in METRICS}
        metric["attempts_per_completion"] = None if arm == "hybrid" and seed == 4 else 12
        seen.append({**metric, "cell": cell.name, "arm": arm, "seed": seed,
                     "workload_sha256": str(seed), "potential_sha256": str(seed),
                     "per_pair": {"0,2": {k: 1 for k in PAIR_METRICS}}})
    summaries, paired = summarize(cells, seeds, seen)
    assert {r["arm"] for r in summaries} == set(ARMS)
    for row in paired:
        if row["pair"] == "all" and row["metric"] == "throughput":
            assert (row["mean"], row["low"], row["high"]) == (1, 1, 1)
        if row["metric"] == "attempts_per_completion":
            assert (row["n"], row["undefined"]) == (1, 1)
    with pytest.raises(ValueError, match="duplicate"):
        summarize(cells, seeds, seen+[seen[0]])
    with pytest.raises(ValueError, match="coverage"):
        summarize(cells, seeds, seen[:-1])
    corrupt = copy.deepcopy(seen)
    corrupt[0]["potential_sha256"] = "wrong"
    with pytest.raises(ValueError, match="unmatched"):
        summarize(cells, seeds, corrupt)


def test_interval_requires_replication_and_preserves_undefined():
    assert estimate([None, 5]) == {"mean": 5, "n": 1, "low": None, "high": None, "undefined": 1}
    assert estimate([None])["mean"] is None


def test_portable_raw_check_detects_corrupt_event_stream(tmp_path):
    root = tmp_path/"raw"
    root.mkdir()
    name = root/"cell-4-hybrid.json.gz"
    name.write_bytes(gzip.compress(b"original"))
    row = {"cell": "cell", "seed": 4, "arm": "hybrid", "raw_sha256": hashlib.sha256(b"original").hexdigest()}
    (tmp_path/"runs.jsonl.gz").write_bytes(gzip.compress(json.dumps(row).encode()))
    assert verify_raw(tmp_path, root) == 1
    name.write_bytes(gzip.compress(b"changed"))
    with pytest.raises(ValueError, match="hash mismatch"):
        verify_raw(tmp_path, root)
    (root/"extra.json.gz").write_bytes(gzip.compress(b"extra"))
    with pytest.raises(ValueError, match="unexpected"):
        verify_raw(tmp_path, root)


def test_resume_repairs_a_damaged_observation_and_partial_raw_file(tmp_path):
    from scripts.qcast_hybrid_study import perform
    (tmp_path/"observations").mkdir()
    (tmp_path/"raw").mkdir()
    job = (tmp_path, Cell("chain", 3, .5, 3), 4, "poqi", 12, 3)
    assert perform(job)
    assert not perform(job)
    obs_file = next((tmp_path/"observations").glob("*.json"))
    original = obs_file.read_bytes()
    tampered = json.loads(original)
    tampered["throughput"] += 1
    obs_file.write_text(json.dumps(tampered), encoding="utf-8")
    assert perform(job)
    assert obs_file.read_bytes() == original
    raw_file = next((tmp_path/"raw").glob("*.gz"))
    raw_file.write_bytes(b"truncated")
    assert perform(job)
    assert not perform(job)
