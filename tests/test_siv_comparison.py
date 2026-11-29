from collections import Counter
import math
from types import SimpleNamespace

import pytest

from scripts.siv_compare import allocate_electrons, trajectory
from scripts.siv_experiment import summarize
from scripts.siv_physics import EDGES, FAST, SLOW, Register, State, Trace, fidelity, schedule, visibility


def test_rate_and_conditional_fidelity_are_distinct_inputs():
    assert FAST.wait(0.) == (1 / (731 * 1032), 1)
    assert FAST.success_probability == pytest.approx(1 - (1 - 1 / 731)**FAST.trial_budget)
    assert SLOW.success_probability == pytest.approx(1 - math.exp(-.215 * .05))
    assert SLOW.wait(.5) == (math.log(2) / .215, None)
    assert FAST.success_probability != FAST.fidelity


def test_write_hold_read_tracks_two_halves_and_both_local_gates():
    reg = Register(2, 1, .013, 2.1)
    c = Counter()
    pair = State(visibility(.879), 0.)
    pair.transfer(0., True, reg, c)
    read = pair.time + .2
    pair.transfer(read, False, reg, c)
    assert pair.weight == pytest.approx(visibility(.879) * reg.transfer_visibility**4 * math.exp(-.4 / 2.1))
    assert c["writes"] == c["reads"] == 2
    assert c["electron_qubit_s"] == pytest.approx(4 * reg.access)
    assert c["nuclear_qubit_s"] == pytest.approx(.4 + 4 * reg.access)
    assert pair.time == pytest.approx(.2 + 2 * reg.access)


def test_shared_port_matching_and_opportunity_exclusivity():
    reg = Register(2, 1, .013, None)
    c = Counter()
    starts = schedule(0, 0., list(range(4)), [(0.0002, 151)] * 4, FAST, reg, c)
    assert starts[0].time == starts[3].time == pytest.approx(.0002)
    assert starts[1].time == starts[2].time == pytest.approx(.0012)
    for lanes in reg.rounds(0):
        assert len(set(n for lane in lanes for n in EDGES[lane])) == 2 * len(lanes)
    assert c["port_seconds"] == pytest.approx(.0016)
    assert c["optical_attempts"] == 604
    with pytest.raises(ValueError):
        schedule(0, 0., [1, 1], [], FAST, reg, c)
    assert len(Register(2, 2, .013, None).rounds(0)) == 1


def test_long_wait_uses_nucleus_short_wait_avoids_round_trip_and_borrowing_keeps_electron():
    reg = Register(2, 2, .001, 2.1)
    potentials = [(1e-6, 1), (.000999, 754), (1e-6, 1), (2., 1932)]
    c = Counter()
    output = schedule(0, 0., [0, 1, 2, 3], potentials, FAST, reg, c, borrowed={2})
    assert output[0].nuclear and not output[1].nuclear and not output[2].nuclear
    assert 3 not in output
    assert c["writes"] == 2
    assert c["optical_attempts"] == 1 + 754 + 1 + FAST.trial_budget


def test_planner_can_borrow_electron_without_reusing_occupied_nucleus():
    reg = Register(2, 1, .013, 2.1)
    blank, lanes, ends = allocate_electrons((0, 1), Counter({0: 2}), reg)
    assert blank[0] == 0 and ends[0] == 2 and lanes == {0, 1}
    with pytest.raises(AssertionError):
        allocate_electrons((0,), Counter({0: 2}), Register(2, 1, .013, None))


class DirectPlanner:
    def evaluate(self, free, pending, probability, successful=()):
        assigned = (0,) if (0, 1) in pending and min(free[:2]) > 0 else ()
        paths = (((0, 1), (0,)),) if 0 in successful and assigned else ()
        return assigned, paths


@pytest.mark.parametrize("policy", ["poqi", "qcast", "hybrid"])
def test_physical_trajectory_single_pair_consumption_and_final_interval(policy):
    reg = Register(2, 1, 100., None)
    dt = reg.duration(FAST)
    trace = SimpleNamespace(frames=4, arrivals=[(.00001, (0, 1)), (.00002, (0, 1)), (3.9*dt, (0, 1))],
                            slots=[([(1.e-5, 8), (2., 5000), (2., 5000), (2., 5000)], [0,1,2,3])] * 4)
    result = trajectory(policy, trace, reg, FAST, DirectPlanner(), warmup_fraction=0)
    assert result["costs"]["completions"] == 2
    assert result["offered"] == 3 and result["unfinished"] == 1
    assert result["useful_per_s"] == 2 / (4 * dt)
    assert result["costs"]["served_01"] == 2
    assert reg.threshold <= result["mean_fidelity"] <= FAST.fidelity


def test_stale_herald_never_completes_request():
    reg = Register(2, 1, .00001, None)
    trace = SimpleNamespace(frames=1, arrivals=[(0., (0, 1))],
                            slots=[([(1.e-6, 1)] * 4, [0,1,2,3])])
    row = trajectory("qcast", trace, reg, FAST, DirectPlanner(), warmup_fraction=0)
    assert row["unfinished"] == 1 and row["mean_fidelity"] is None
    assert row["costs"]["planned_below_threshold"] == 1


def test_same_isolated_direct_herald_gets_identical_access_time_and_quality():
    reg = Register(2, 2, .013, 2.1, threshold=.872)
    trace = SimpleNamespace(frames=1, arrivals=[(0., (0, 1))],
                            slots=[([(.000999, 754)] + [(2., 4000)] * 3, [0,1,2,3])])
    rows = [trajectory(p, trace, reg, FAST, DirectPlanner(), warmup_fraction=0)
            for p in ("poqi", "qcast", "hybrid")]
    assert {r["costs"]["completions"] for r in rows} == {1}
    assert len({r["mean_fidelity"] for r in rows}) == 1
    assert len({r["restricted_wait_s"] for r in rows}) == 1


def test_requests_coupled_in_seconds_and_named_opportunities_shared():
    a = Trace(FAST, Register(2, 1, .013, None), 123, .2)
    b = Trace(FAST, Register(8, 2, .001, 2.1), 123, .2)
    assert a.arrivals == b.arrivals and a.slots[0] == b.slots[0]


def test_report_keeps_zero_service_and_checks_pairing():
    rows = [{"link": "siv", "register": {"centers": 1}, "policy": arm, "seed": seed,
             "useful_per_s": float(arm == "hybrid")} for seed in (12,13) for arm in ("poqi", "qcast", "hybrid")]
    assert summarize(rows)[0]["hybrid_minus"]["poqi"] == [1., 1., 1.]
    with pytest.raises(ValueError, match="unpaired"):
        summarize(rows[1:])
