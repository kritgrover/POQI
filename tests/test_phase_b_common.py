"""Small hard-slot traces for corrected balancing and the guarded cache."""
from copy import deepcopy

import pytest

from scripts.phase_b_common import cohort_metrics, jobs, PRIMARY, CONTROLS
from scripts.qcast_hybrid_audit import audit
from scripts.qcast_hybrid_engine import run_trajectory


def test_chain_failed_trial_and_oldest_physical_deadline():
    # First slot admits both lanes but only the left heralds. In the second,
    # the right heralds. Their new end pair inherits the left deadline of 3.
    raw = run_trajectory("chain", 2, .5, 0, "guarded", 3, None, lanes=1, cutoff=2, requests=[])
    first, second, third = raw["slots"]
    assert (first["selected"], first["successful"], first["reserved_occupancy"]) == ([0, 1], [0], [1, 2, 1])
    assert first["qubit_time"] == 4
    assert (second["selected"], second["successful"]) == ([1], [1])
    pair, = second["final_inventory"]
    assert (pair["endpoints"], pair["parents"], pair["deadline_tick"]) == ([0, 2], [0, 1], 3)
    assert (third["settled"]["expired_ids"], third["expiry_ages"]) == ([pair["id"]], [2])
    assert audit(raw) == {"slots": 3, "completions": 0, "final_pairs": 1}
    corrupted = deepcopy(raw)
    corrupted["slots"][2]["expiry_ages"] = [1]
    with pytest.raises(ValueError, match="expiry age"):
        audit(corrupted)


def test_diamond_one_use_and_per_pair_fifo():
    # Four elementary pairs fill eight endpoints. Pivot zero joins the two
    # diagonally opposite partners 1 and 2. Only one of two requests can retire.
    requests = [{"id": i, "arrival": 0, "pair":[1, 2]} for i in range(2)]
    raw = run_trajectory("diamond", 2, 1., 9271, "guarded", 1, None, lanes=1, requests=requests)
    slot, = raw["slots"]
    assert (slot["reserved_occupancy"], slot["qubit_time"]) == ([2]*4, 8)
    assert (slot["swaps"], slot["remaining_pairs"], slot["end_completed"]) == (1, 2, [0])
    assert raw["pending"] == [1]
    assert audit(raw)["completions"] == 1


def test_eight_cycle_triangle_and_two_slot_balancing_control():
    # With one successful lane on each edge, sequential pivots 0 through 4
    # leave the triangle on 5,6,7. Balancing cannot use unit input buffers.
    for arm, pivots, live in [("guarded", list(range(5)), 3), ("balancing", [], 8)]:
        raw = run_trajectory("cycle", 2, 1., 9271, arm, 1, None, requests=[], lanes=1)
        row, = raw["slots"]
        assert row["qubit_time"] == 16
        assert [event["pivot"] for event in row["settled"]["swap_log"]] == pivots
        assert audit(raw)["final_pairs"] == live
        if arm == "guarded":
            assert sorted(x["endpoints"] for x in row["final_inventory"]) == [[5, 6], [5, 7], [6, 7]]


def test_cohort_boundaries_and_qcast_cutoff_reuse():
    requests = [{"id": i, "arrival": t} for i, t in enumerate([199.9, 200, 799.5])]
    m = cohort_metrics(requests, {0: 201, 1: 204}, .5)
    assert (m["cohort_offered"], m["cohort_done"], m["cohort_unfinished"]) == (2, 1, 1)
    assert (m["cohort_finished_fraction"], m["cohort_censored_wait"], m["nominal_demand"]) == (.5, 2.25, 300)
    assert cohort_metrics([], {}, .5)["cohort_finished_fraction"] is None
    assert len(jobs((*PRIMARY, *CONTROLS))) == 328
