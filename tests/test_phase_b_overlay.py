from copy import deepcopy

import pytest

from scripts.phase_b_messages import measure_messages
from scripts.phase_b_overlay import run_overlay
from scripts.phase_b_overlay_audit import audit_overlay
from scripts.phase_b_overlay_source import check


def one_request(name, pair, *, memory=2, p=1, seed=11, horizon=2, cutoff=4):
    req = [dict(id=0, pair=pair, arrival=.5)]
    raw = run_overlay(name, memory, p, seed, horizon, cutoff=cutoff, requests=req)
    audit_overlay(raw)
    return raw


def test_published_parallel_subpaths_and_fractional_source_case():
    ref = check()
    assert [len(row["swaps"]) for row in ref["integral_hard_slot_replay"]["slots"]] == [2, 10]
    assert ref["fractional"]["delay_swaps"] == 8.5


def test_failed_connector_cost_and_oldest_deadline():
    # Stock 01 at t=1. Lane 12 fails on its first lease and succeeds on its
    # next lease. The slot at node 1 is paid on both trials and stock survives.
    raw = one_request("chain", [0,2], p=.5, seed=10, horizon=3)
    slots = raw["slots"]
    assert [s["selected"] for s in slots] == [[0], [3], [3]]
    assert [s["successful"] for s in slots] == [[0], [], [3]]
    assert [s["qubit_time"] for s in slots] == [2,4,4]
    assert [s["reserved_occupancy"] for s in slots] == [[1,1,0], [1,2,1], [1,2,1]]
    assert [s["remaining_pairs"] for s in slots] == [1,1,0]
    assert [s["swaps"] for s in slots] == [0,0,1]
    assert raw["completions"] == [dict(id=0,time=3)]
    served = slots[-1]["sources"][0]
    assert served["age"] == 2 and served["physical"]["deadline_tick"] == 5
    ledger = measure_messages(raw, 0)
    assert list(ledger["total"].values()) == [25,570,34,782]
    assert list(ledger["full_setup"].values()) == [4,64,4,64]
    assert list(ledger["by_category"]["reservation"].values()) == [5,158,7,222]


def test_expiry_precedes_settlement():
    raw = one_request("chain", [0,2], seed=4, horizon=3, cutoff=1)
    assert [s["expired_pairs"] for s in raw["slots"]] == [0,1,0]
    assert [s["reserved_occupancy"] for s in raw["slots"]] == [[1,1,0],[1,1,0],[1,2,1]]
    assert [s["swaps"] for s in raw["slots"]] == [0,0,1]
    assert raw["completions"] == [dict(id=0,time=3)]


def test_discard_and_empty_queue_provenance():
    raw = one_request("chain", [0,2], p=.5, seed=5)
    # Only the 01 lane succeeds on the requested direct route. Its partner
    # lane fails. The good half-pair is explicitly released at both endpoints.
    assert len(raw["slots"][1]["selected"]) == 2
    assert raw["slots"][1]["successful"] == [0]
    assert raw["slots"][1]["discarded_pairs"] == 1
    assert raw["slots"][1]["swaps"] == 0 and raw["pending"] == [0]


def test_diamond_cache_and_connector_use():
    virtual = one_request("diamond", [0,3])
    assert virtual["slots"][1]["reserved_occupancy"] == [1,2,0,1]
    assert virtual["slots"][1]["successful"] == [4]
    assert virtual["slots"][1]["sources"][0]["physical"]["endpoints"] == [0,3]
    exact = one_request("diamond", [0,1], memory=4)
    assert exact["slots"][1]["start_completed"] == [0]
    assert exact["slots"][1]["swaps"] == 0 and exact["slots"][1]["first_hits"] == 1


def test_cycle_one_stock_three_swaps():
    raw = one_request("cycle", [0,4], memory=4)
    slot = raw["slots"][1]
    assert slot["reserved_occupancy"] == [3,4,2,2,1,0,0,0]
    assert [e["pivot"] for e in slot["settled"]["swap_log"]] == [1,2,3]
    assert [j["kind"] for j in slot["overlay_jobs"]] == ["virtual","stock"]
    assert slot["remaining_pairs"] == 2 and slot["end_completed"] == [0]


def test_fractional_rounding_respects_center_capacity():
    req = [dict(id=i, pair=[0,2], arrival=0) for i in range(2)]
    raw = run_overlay("chain", 3, 1, 1, 1, requests=req)
    slot = raw["slots"][0]
    assert slot["overlay_fractional"][0] == 1.5
    assert len(slot["overlay_jobs"]) == 1 and len(slot["selected"]) == 2
    assert raw["pending"] == [1]
    audit_overlay(raw)


def test_future_requests_do_not_change_plan_and_corrupt_costs_fail_replay():
    common = [dict(id=0, pair=[0,2], arrival=.5)]
    a,b = [run_overlay("chain", 2, .5, 10, 5, requests=r)
           for r in (common, common + [dict(id=1, pair=[0,2], arrival=2.5)])]
    assert a["slots"][:3] == b["slots"][:3]
    bad = deepcopy(a)
    bad["slots"][1]["qubit_time"] -= 2
    with pytest.raises(ValueError, match="port or memory cost"):
        audit_overlay(bad)
