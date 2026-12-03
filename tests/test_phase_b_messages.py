import pytest

from scripts.phase_b_handchecks import handcheck
from scripts.phase_b_messages import measure_messages
from scripts.qcast_hybrid_engine import run_trajectory


@pytest.mark.parametrize("topology", ["chain", "cycle"])
def test_hand_calculated_traffic_from_engine(topology):
    handcheck(topology, None)


def test_discovery_refresh_and_visibility_at_measurement_edges():
    # An empty-memory chain still sends advertisements and discovery packets.
    requests = [{"id": i, "pair": [0, 2], "arrival": t}
                for i, t in enumerate([31., 31.5, 32., 32.5])]
    trace = run_trajectory("chain", 0, .5, 17, "balancing", 33, None, requests=requests)
    costs = measure_messages(trace, 32)
    assert costs["by_category"]["discovery"] == costs["full_setup"] == {
        "messages": 4, "bytes": 64, "hops": 4, "byte_hops": 64}
    assert costs["by_category"]["demand"] == {
        "messages": 2, "bytes": 48, "hops": 4, "byte_hops": 96}
    assert costs["by_category"]["advertisement"] == {
        "messages": 2, "bytes": 48, "hops": 3, "byte_hops": 72}
    assert costs["total"] == {"messages": 8, "bytes": 160, "hops": 11, "byte_hops": 232}
