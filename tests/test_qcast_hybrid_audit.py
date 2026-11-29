"""Regression tests for the independent hybrid replay, including corrupted evidence."""

from copy import deepcopy

import pytest

from scripts.qcast_hybrid_audit import audit
from scripts.qcast_hybrid_engine import run_trajectory


@pytest.fixture(scope="module")
def trace():
    return run_trajectory("diamond", 4, .5, 7271, "poqi", 40, None, cutoff=3, eviction=True)


def test_replays_competing_evictions_and_expirations(trace):
    assert any(s["evicted_pairs"] for s in trace["slots"])
    assert any(s["expired_pairs"] for s in trace["slots"])
    assert audit(trace)["completions"] == len(trace["completions"])


@pytest.mark.parametrize("field", ["age", "physical", "source", "expiry_ages", "plan_free",
                                   "first_hits", "evicted_ids", "reserved_occupancy"])
def test_rejects_invalid_replay_evidence(trace, field):
    data = deepcopy(trace)
    slots = data["slots"]
    if field in {"age", "physical", "source"}:
        source = next(source for slot in slots for source in slot["sources"])
        source[field] = -1
    elif field in {"evicted_ids", "expiry_ages", "reserved_occupancy", "plan_free"}:
        next(slot for slot in slots if slot[field])[field][0] = -123
    else:
        slots[0][field] += 10
    with pytest.raises(ValueError):
        audit(data)
