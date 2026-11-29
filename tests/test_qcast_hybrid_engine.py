"""Matched controls and physical phase boundaries for cache-first Q-CAST."""

import os
import json
from pathlib import Path

import pytest

from scripts import qcast_concurrent as concurrent
from scripts import qcast_hybrid_engine as engine
from scripts import qcast_pilot as pilot


@pytest.fixture(scope="module")
def bridge(tmp_path_factory):
    build = os.environ.get("QCAST_HYBRID_BUILD")
    if not build:
        pytest.skip("set QCAST_HYBRID_BUILD to a compiled two-phase bridge")
    with engine.HybridBridge(build, tmp_path_factory.mktemp("hybrid-native") / "stderr.log") as native:
        yield native


def test_extra_lanes_have_distinct_keys_and_archived_lanes_replay():
    for lanes in (1, 2, 3, 5):
        channels = engine.specification("diamond", lanes)[4]
        draws, order = engine.opportunities("diamond", 11, 9, channels)
        assert len(set(draws)) == len(draws)
        assert set(order) == set(channels)
        for u, v, identifier in channels:
            assert draws[identifier] == pilot.keyed_uniform(11, "diamond", "link", 9, u, v, identifier % lanes)
        if lanes == 2:
            assert (draws, order) == pilot.opportunities("diamond", 11, 9, channels)


@pytest.mark.parametrize("cutoff", [None, 10])
def test_planner_disabled_replays_persistent_poqi(cutoff):
    old_name = "POQI-Persistent-pressure_relaxed" if cutoff is None else "POQI-Cutoff10-pressure_relaxed"
    previous = concurrent.run_trajectory("diamond", 2, .5, 7271, old_name, 75, None)
    result = engine.run_trajectory("diamond", 2, .5, 7271, "poqi", 75, None, cutoff=cutoff)
    for key in ("completions", "requests", "pending", "potential_sha256", "workload_sha256"):
        assert previous[key] == result[key]
    for old, new in zip(previous["slots"], result["slots"]):
        assert all(new[key] == old[key] for key in old)
        assert new["plan_assigned"] == []


def test_two_phase_native_matches_archived_bridge(bridge, tmp_path):
    legacy_build = os.environ.get("QCAST_PILOT_BUILD")
    if not legacy_build:
        pytest.skip("set QCAST_PILOT_BUILD for native parity")
    with pilot.NativeBridge(Path(legacy_build), tmp_path / "legacy.log") as legacy:
        previous = concurrent.run_trajectory("diamond", 4, .5, 7271, "QCAST-Slot", 75, legacy)
    result = engine.run_trajectory("diamond", 4, .5, 7271, "qcast", 75, bridge)
    assert result["completions"] == previous["completions"]
    assert result["pending"] == previous["pending"]
    for old, new in zip(previous["slots"], result["slots"]):
        for key in ("native", "selected", "successful", "qubit_time", "reserved_occupancy",
                    "discarded_pairs", "swaps", "end_completed"):
            assert new[key] == old[key]
        assert new["proactive_assigned"] == new["final_inventory"] == []


def test_residual_repeater_capacity_and_committed_failed_attempts(bridge):
    cfg = engine.topology_text("chain", 4, .5)
    plan = bridge.plan(cfg, (4, 1, 4), [(0, 2)])
    assert plan["assigned"] == []
    assert bridge.resolve([True] * 4)["total_remaining_pairs"] == 0
    for off in (False, True, False):
        plan = bridge.plan(cfg, (2, 2, 2), [(0, 2)])
        assert plan["occupancy"] == [1, 2, 1]
        result = bridge.resolve([off] * 4)
        assert result["assigned"] == plan["assigned"]
        assert result["delivered"][0]["count"] == int(off)


def test_miss_hit_expiry_and_exclusive_service(bridge):
    result = engine.run_trajectory("diamond", 2, .5, 7271, "hybrid", 75, bridge, cutoff=3)
    rows = result["slots"]
    assert any(r["cache_blocked_pairs"] for r in rows)
    assert any(r["first_hits"] for r in rows)
    assert any(r["expiry_ages"] for r in rows)
    for r in rows:
        assert not set(r["plan_assigned"]) & set(r["proactive_assigned"])
        assert all(n <= 2 for n in r["reserved_occupancy"])
        assert r["qubit_time"] == r["storage_qubit_time"] + 2 * len(r["selected"])
        assert all(age == 3 for age in r["expiry_ages"])
        assert all(e["age"] < 3 for e in r["sources"])
        assert [e["id"] for e in r["sources"]] == r["start_completed"] + r["end_completed"]
    physical_cache_ids = [event["physical"]["id"] for row in rows for event in row["sources"]
                          if event["source"] != "planned"]
    assert len(physical_cache_ids) == len(set(physical_cache_ids))
    assert len(result["requests"]) == len(result["completions"]) + len(result["pending"])


def test_pre_attempt_eviction_is_charged_for_each_physical_pair():
    result = engine.run_trajectory("cycle", 2, .5, 25, "poqi", 45, None, cutoff=10, eviction=True)
    old_stock = 0
    assert any(row["evicted_ids"] for row in result["slots"])
    for row in result["slots"]:
        assert row["remaining_pairs"] == (old_stock + len(row["successful"]) - row["swaps"]
                                           - row["expired_pairs"] - row["evicted_pairs"]
                                           - len(row["sources"]))
        old_stock = row["remaining_pairs"]


def test_final_arrivals_wait_for_visibility_and_duplicate_requests_each_need_a_pair(bridge):
    reqs = [{"id": i, "pair": [0, 2], "arrival": t} for i, t in enumerate((0, 0, .9))]
    run = engine.run_trajectory("chain", 2, 1, 4, "hybrid", 1, bridge, requests=reqs)
    assert run["completions"] == [{"id": 0, "time": 1}]
    assert run["pending"] == [1, 2]
    assert run["slots"][0]["planner_active"] == [[0, 2]]


def test_returned_paths_and_allocations_cannot_poison_a_later_run(bridge):
    def trace():
        return engine.run_trajectory("chain", 2, 1, 77, "hybrid", 1, bridge,
                                     requests=[{"id": 0, "arrival": 0, "pair": [0, 2]}])
    record = trace()
    row = record["slots"][0]
    row["plan_assigned"].clear()
    row["native"]["delivered"][0]["paths"].clear()
    row["sources"][0]["physical"].clear()
    repeat = trace()["slots"][0]
    assert len(repeat["plan_assigned"]) == 2
    assert repeat["native"]["delivered"][0]["paths"] == [repeat["plan_assigned"]]
    assert repeat["sources"][0]["physical"] == repeat["plan_assigned"]


def test_actual_dependency_is_verified_before_native_process_launch(tmp_path):
    build = tmp_path / "build"
    staged = build / "src/main/kotlin/poqi/qcast/HybridBridge.kt"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(engine.BRIDGE.read_bytes())
    jar = tmp_path / "dependency.jar"
    jar.write_bytes(b"recorded content")
    (build / "classpath.txt").write_text(str(jar))
    manifest = {"revision": pilot.REVISION, "bridge_sha256": pilot.sha256(engine.BRIDGE),
                "source_hashes": {}, "runtime_hashes": {}, "dependency_hashes": {str(jar): pilot.sha256(jar)}}
    (tmp_path / "build-manifest.json").write_text(json.dumps(manifest))
    jar.write_bytes(b"changed content")
    with pytest.raises(ValueError, match="dependency"):
        engine.HybridBridge(build, tmp_path / "log")
