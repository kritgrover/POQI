"""Check the two parallel virtual links of arXiv:2212.01694v1, Figure 2.

The six vertices, two named storage subpaths, virtual path expansion and
delay metric come from the paper. Figure 2 specifies no numeric instance.
The capacities and the two-interval pulse below are explicit test inputs.
"""
import argparse
from collections import defaultdict, deque
import json
from pathlib import Path

import networkx as nx
import numpy as np
from scipy.optimize import linprog

from poqi.simulation.inventory import Inventory
from scripts.phase_b_overlay import Route, _physical_jobs, _settle_job


SOURCE = "https://arxiv.org/html/2212.01694v1"
PDF_SHA256 = "f23beb605a1fc2f742340fa4291cc3ac35856b1534bc1e3d3e09d5cecd3fae7a"
STORAGE = ((2, 3, 5), (2, 4, 5))
CAPACITIES = {(1, 2): 4, (2, 3): 1, (3, 5): 1, (2, 4): 1, (4, 5): 1, (5, 6): 4}


def figure_routes():
    return ([Route("direct", (1, *s, 6)) for s in STORAGE] +
            [Route("virtual", (1, 2, 5, 6), s) for s in STORAGE] +
            [Route("stock", s) for s in STORAGE])


def source_lp(demands, capacity):
    """Source Eqs. (2)--(8),(11), unit interval and purification multiplier."""
    routes = figure_routes()
    steps, paths, s_count = len(demands), len(routes), len(STORAGE)
    width = steps * paths + (steps + 1) * s_count
    def inventory(t, s):
        return steps * paths + t * s_count + s
    def equation(entries):
        a = np.zeros(width)
        for i, coefficient in entries:
            a[i] += coefficient
        return a

    eq, rhs, ub, ceiling = [], [], [], []
    objective = np.zeros(width)
    for s in range(s_count):
        eq.append(equation([(inventory(0, s), 1)]))
        rhs.append(0)
    for t, demand in enumerate(demands):
        base = t*paths
        eq.append(equation((base+i, 1) for i, r in enumerate(routes) if r.kind != "stock"))
        rhs.append(demand)
        for s in range(s_count):
            virtual, stock = base+s_count+s, base+2*s_count+s
            eq.append(equation([(inventory(t+1, s), 1), (inventory(t, s), -1), (virtual, 1), (stock, -1)]))
            rhs.append(0)
            ub.append(equation([(virtual, 1), (inventory(t, s), -1)]))
            ceiling.append(0)
        for edge, c in CAPACITIES.items():
            ub.append(equation((base+i, r.edges.count(edge)) for i, r in enumerate(routes)))
            ceiling.append(c)
        for i, r in enumerate(routes):
            if r.kind != "stock":
                objective[base+i] = len(r.nodes)-2
    for t in range(steps+1):
        ub.append(equation((inventory(t, s), 1) for s in range(s_count)))
        ceiling.append(capacity)
    fit = linprog(objective, A_ub=ub, b_ub=ceiling, A_eq=eq, b_eq=rhs, method="highs")
    result = dict(feasible=fit.success, scipy_status=fit.status, demand=list(demands), storage_capacity=capacity)
    if fit.success:
        result.update(delay_swaps=fit.fun, allocations=fit.x[:steps*paths].reshape(steps, paths).tolist(),
                      stock_at_boundaries=fit.x[steps*paths:].reshape(steps+1, s_count).tolist(),
                      max_balance_residual=float(np.abs(np.asarray(eq) @ fit.x-rhs).max()),
                      max_capacity_violation=max(0., float(np.max(np.asarray(ub) @ fit.x-ceiling))))
    return result


def hard_replay(oracle):
    """Execute the integral oracle schedule with the production lease and BSM code."""
    graph = nx.Graph()
    graph.add_nodes_from(range(1,7))
    graph.add_edges_from(CAPACITIES)
    inv = Inventory(graph, 8, admission_policy="tail_drop")
    channels = []
    for (u,v), count in CAPACITIES.items():
        for _ in range(count):
            channels.append((u,v,len(channels)))
    routes = figure_routes()
    stocks = defaultdict(deque)
    slots, births = [], {}
    for tick, allocation in enumerate(oracle["allocations"], start=1):
        assert all(value.is_integer() for value in allocation)
        jobs = _physical_jobs(routes, list(map(int, allocation)), channels, stocks)
        lanes = [i for j in jobs for i in j["lanes"]]
        assert len(set(lanes)) == len(lanes)
        reserved = inv.occupancy.copy()
        for i in lanes:
            reserved.update(channels[i][:2])
        assert max(reserved.values()) <= 8
        generated, heralds, swaps, discards, consumed = {}, {}, [], [], []
        for i in lanes:
            item, reason = inv.generate(channels[i][:2], tick, tick+2)
            assert not reason
            births[item.identifier] = tick
            generated[i] = item.identifier
            heralds[i] = list(item.endpoints)
        for job in jobs:
            route = routes[job["route"]]
            i = _settle_job(job, route, generated, inv, tick, swaps, discards, births)
            job["output"] = i
            if route.kind == "stock":
                stocks[route.nodes].append(i)
            else:
                item = inv.remove(i, tick, "consumption")
                assert item.endpoints == (1,6)
                consumed.append(dict(id=i, deadline=item.deadline, oldest_physical_birth=births.pop(i)))
        assert not discards
        slots.append(dict(jobs=jobs, reserved=[reserved[i] for i in graph], heralds=heralds,
                          swaps=swaps, consumed=consumed, remaining=len(inv.pairs)))
    assert [(len(s["heralds"]),len(s["swaps"]),len(s["consumed"]),s["remaining"]) for s in slots] == [
        (4,2,0,2),(12,10,4,0)]
    assert [o["oldest_physical_birth"] for o in slots[-1]["consumed"]] == [2,2,1,1]
    return dict(memory=8, cutoff=2, initial_stock=0, slots=slots)


def check():
    reference = source_lp([0, 4], 2)
    assert reference["feasible"] and reference["delay_swaps"] == 10
    assert reference["stock_at_boundaries"] == [[0, 0], [1, 1], [0, 0]]
    assert reference["allocations"][1][:4] == [1, 1, 1, 1]
    assert reference["max_balance_residual"] <= 1e-10 and reference["max_capacity_violation"] <= 1e-10
    missing_stock, first_pulse = source_lp([0, 4], 0), source_lp([4, 0], 2)
    assert not missing_stock["feasible"] and not first_pulse["feasible"]
    stored_delay, direct_delay = source_lp([0, 2], 2), source_lp([0, 2], 0)
    assert stored_delay["delay_swaps"] == 4 and direct_delay["delay_swaps"] == 6
    fractional = source_lp([0, 3.5], 2)
    assert fractional["delay_swaps"] == 8.5
    return dict(source=SOURCE, pdf_sha256=PDF_SHA256, section="II-B Figure 2; III-A (2)-(8); III-C (11)",
                policy="perfect-foresight fractional oracle, excluded from the matched arms",
                numeric_inputs="chosen for this check; Figure 2 specifies the graph and path identities",
                routes=["direct via 3", "direct via 4", "virtual via stored 2-3-5", "virtual via stored 2-4-5",
                        "stock via 3", "stock via 4"],
                edge_capacity={f"{u},{v}": c for (u,v),c in CAPACITIES.items()}, delta=1, purification=1,
                pulse=reference, no_stock=missing_stock, pulse_at_start=first_pulse, fractional=fractional,
                two_requests_with_stock=stored_delay, two_requests_direct=direct_delay,
                integral_hard_slot_replay=hard_replay(reference))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="fresh output directory")
    destination = parser.parse_args().output
    result = check()
    destination.mkdir(parents=True, exist_ok=False)
    (destination/"figure2.json").write_text(json.dumps(result, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    print(f"Verified published paths and six LP cases in {destination}")
