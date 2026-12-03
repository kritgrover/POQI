"""Run the hand-calculated physical and classical traces in the Phase B report."""

import argparse
import json
from pathlib import Path

from scripts.phase_b_messages import FIELDS, measure_messages
from scripts.qcast_hybrid_engine import HybridBridge, run_trajectory


# Expected wire vectors: logical messages, bytes, hop transmissions, byte-hops.
# Only nonzero categories are listed. The cold-start HELLO exchange is separate.
CASES = {
    "chain": {
        "arm": "guarded", "p": 1., "pair": [0, 2], "ticks": 2,
        "reserved": [[1, 2, 1]] * 2, "heralds": [2, 2], "swaps": [1, 1],
        "completed": [1, 0], "expired": [0, 0], "discarded": [0, 0], "remaining": [0, 1],
        "counts": {"advertisement": [4, 96, 6, 144], "demand": [1, 24, 2, 48],
                   "reservation": [6, 180, 8, 240], "reply": [6, 96, 8, 128],
                   "herald": [6, 96, 6, 96], "swap_command": [2, 48, 2, 48],
                   "swap_outcome": [2, 32, 2, 32], "release": [1, 20, 2, 40]},
    },
    "diamond": {
        "arm": "qcast", "p": .5, "pair": [0, 3], "ticks": 1,
        "reserved": [[2, 2, 2, 2]], "heralds": [2], "swaps": [0], "completed": [0],
        "expired": [0], "discarded": [2], "remaining": [0],
        "counts": {"advertisement": [3, 72, 4, 96], "demand": [1, 24, 2, 48],
                   "reservation": [4, 136, 6, 204], "reply": [4, 64, 6, 96],
                   "herald": [6, 96, 6, 96], "invalidation": [4, 64, 6, 96]},
    },
    "cycle": {
        "arm": "balancing", "p": 1., "pair": [0, 4], "ticks": 2,
        "reserved": [[2] * 8, [2] * 8], "heralds": [8, 0], "swaps": [0, 0],
        "completed": [0, 0], "expired": [0, 8], "discarded": [0, 0], "remaining": [8, 0],
        "counts": {"advertisement": [14, 504, 32, 1152], "demand": [1, 24, 4, 96],
                   "reservation": [14, 420, 32, 960], "reply": [14, 224, 32, 512],
                   "herald": [14, 224, 23, 368], "invalidation": [14, 224, 32, 512]},
    },
}


def handcheck(topology, bridge):
    case = CASES[topology]
    request = {"id": 0, "arrival": 0, "pair": case["pair"]}
    trace = run_trajectory(topology, 2, case["p"], 17, case["arm"], case["ticks"],
                           bridge, requests=[request], cutoff=1)
    slots = trace["slots"]
    states = {"reserved": [s["reserved_occupancy"] for s in slots],
              "heralds": [len(s["successful"]) for s in slots],
              "completed": [len(s["sources"]) for s in slots]}
    for key, field in (("expired", "expired_pairs"), ("swaps", "swaps"),
                       ("remaining", "remaining_pairs"), ("discarded", "discarded_pairs")):
        states[key] = [s[field] for s in slots]
    if any(value != case[key] for key, value in states.items()):
        raise ValueError(f"{topology} physical trace differs from hand calculation")
    if trace["pending"] != ([] if topology == "chain" else [0]):
        raise ValueError("request service conservation")
    if topology == "diamond":
        if slots[0]["selected"] != [0, 2, 4, 6] or slots[0]["successful"] != [4, 6]:
            raise ValueError("expected only links 13 and 23 to succeed")
    costs = measure_messages(trace, 0)
    for category, measured in costs["by_category"].items():
        if [measured[f] for f in FIELDS] != case["counts"].get(category, [0] * 4):
            raise ValueError(f"{topology} {category} transport differs from hand calculation")
    edges = {"chain": 2, "diamond": 4, "cycle": 8}[topology]
    if list(costs["full_setup"].values()) != [2 * edges, 32 * edges, 2 * edges, 32 * edges]:
        raise ValueError("cold-start discovery")
    return {"physical": states, "selected": [s["selected"] for s in slots],
            "successful": [s["successful"] for s in slots], "ledger": costs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    with HybridBridge(args.build, args.output/"native-stderr.log") as bridge:
        result = {name: handcheck(name, bridge) for name in CASES}
    with (args.output/"hand-traces.json").open("x", encoding="utf8") as stream:
        json.dump({"status": "passed", "seed": 17, "cases": result}, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
