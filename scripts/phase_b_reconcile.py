"""Independent Phase B numerical review. Reads saved records; imports no reporting routines."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
from functools import lru_cache
import gzip
import hashlib
from itertools import combinations
import json
import math
from pathlib import Path
import random
import statistics

import networkx as nx
from scipy.stats import t

ROOT = Path(__file__).resolve().parents[1]
KINDS = ("discovery", "demand", "advertisement", "reservation", "reply", "herald",
         "swap_command", "swap_outcome", "invalidation", "release")
WIRE = ("messages", "bytes", "hops", "byte_hops")
BASE = ("throughput", "service_nominal", "cohort_finished_fraction", "cohort_censored_wait",
        "cohort_unfinished", "mean_backlog", "zero_service")
EXTRA = ("attempts_per_completion", "swaps_per_completion", "evictions_per_completion", "failed_trials",
         "expired", "discarded", "evicted", "planned_service", "proactive_service", "cache_service",
         "first_hits", *("msg_"+k for k in WIRE))
CYCLE_METRICS = ("core.satisfaction", "core.minimum_satisfaction", "core.restricted_wait",
                 "core.longest_gap", "core.gap_p95", "core.outage_share", "core.unfinished_fraction",
                 "core.end_backlog", "core.starved_classes", "drops_per_completion", "swaps_per_completion",
                 "attempts_per_completion", "expired_per_completion")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def ratio(a, b):
    return a / b if b else None


def check(actual, expected, label):
    if actual == "":
        actual = None
    if actual is None or expected is None:
        require(actual is expected, f"{label}: {actual} != {expected}")
    else:
        require(math.isclose(float(actual), expected, rel_tol=3e-11, abs_tol=1e-10),
                f"{label}: {actual} != {expected}")


def csvrows(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


def readlines(path):
    with gzip.open(path, "rt", encoding="utf8") as f:
        return [json.loads(line) for line in f]


@lru_cache
def critical(n):
    return float(t.isf(.025, n-1))


def interval(values):
    valid = [v for v in values if v is not None]
    n = len(valid)
    if not n:
        return (0, None, None, None)
    mean = sum(valid)/n
    if n < 2:
        return (n, mean, None, None)
    radius = critical(n)*math.sqrt(sum((v-mean)**2 for v in valid)/(n*(n-1)))
    return (n, mean, mean-radius, mean+radius)


def verify_tables(by_cell, differences, cells, paired, common):
    for table, comparisons in ((cells, False), (paired, True)):
        expected = set()
        for (cell, target, arm, metric) in by_cell:
            if comparisons:
                expected.update((cell, target, left, right, metric) for left, right in differences)
            else:
                expected.add((cell, target, arm, metric))
        for row in table:
            cell, target, metric = row["cell"], row.get("class", "all"), row["metric"]
            left, right = (row["left"], row["right"]) if comparisons else (row["arm"], None)
            key = (cell, target, left, right, metric) if comparisons else (cell, target, left, metric)
            require(key in expected, f"unexpected or repeated table entry {key}")
            expected.remove(key)
            a = by_cell[cell, target, left, metric]
            vals = list(a.values())
            if comparisons:
                b = by_cell[cell, target, right, metric]
                require(a.keys() == b.keys(), f"unpaired {key}")
                vals = [a[s]-b[s] if a[s] is not None and b[s] is not None else None for s in a]
            n, mean, lo, hi = interval(vals)
            for k, v in (("n", n), ("mean", mean), ("low" if common else "lower", lo),
                         ("high" if common else "upper", hi),
                         ("undefined" if common else "n_seeds", len(vals)-n if common else len(vals))):
                check(row[k], v, f"{key}/{k}")
        require(not expected, f"missing {len(expected)} table entries")


def heldout(seed):
    # Count membership at the point of retirement, independently of the stored cohort summaries.
    from scripts.matched_srs import Scenario, workload
    from scripts.srs_protocol import SlottedProtocol
    edges, _, rates, _, clocks, digest = workload(Scenario(generation=1., load=.05), seed, 2000)
    results = {}
    for arm, policy in (("srs50", "srs"), ("pre_drop_shuffle", "pressure_pre_drop"),
                        ("pre_drop", "pressure_pre_drop")):
        rng = random.Random(f"lossless-pivot-order/8/{seed}")
        sim = SlottedProtocol(edges, 2, policy=policy, seed=seed, cutoff=10, max_length=7,
                              swap_attempt=.5 if arm == "srs50" else 1.)
        arrived = done = cohort = 0
        for tick, (lanes, arrivals) in enumerate(clocks):
            if arm == "pre_drop_shuffle":
                order = list(range(8))
                rng.shuffle(order)
                sim.backend.inventory.nodes = tuple(order)
            delivered = sim.step(tick, lanes, arrivals)
            if tick >= 500:
                arrived += len(arrivals)
                done += len(delivered)
                cohort += sum(birth >= 500 for _, birth in delivered)
        results[arm] = (arrived, done, cohort, done/(1500*sum(rates.values())), digest)
    return seed, results


def cycle_review(directory, workers):
    manifest = json.loads((directory/"manifest.json").read_bytes())
    require(manifest["seeds"] == list(range(12101, 12113)) and manifest["slots"] == 2000
            and manifest["measure_from"] == 500 and manifest["followup_slots"] == 50, "cycle protocol")
    records = readlines(directory/"runs.jsonl.gz")
    tables = directory/"tables"
    seeds = {(r["cell"], r["arm"], int(r["seed"])):r for r in csvrows(tables/"seeds.csv")}
    require(len(records) == len(seeds) == 192, "cycle cardinality")
    subset = {(r["cell"], r["arm"], r["seed"]):r for r in records if r["arm"] != "balancing"}
    matches = 0
    for r in readlines(ROOT/"evidence/matched/runs.jsonl.gz"):
        key = r["cell"], r["arm"], r["seed"]
        if key in subset:
            require(r == subset.pop(key), f"archive divergence {key}")
            matches += 1
    require(matches == 144 and not subset, "cycle archive coverage")
    series, matches_by_key, by_size = defaultdict(dict), {}, defaultdict(Counter)
    for r in records:
        cell, arm, seed = r["cell"], r["arm"], r["seed"]
        require(matches_by_key.setdefault((cell, seed), r["input_sha256"]) == r["input_sha256"], "cycle seed")
        s = seeds.pop((cell, arm, seed))
        pairs, c = r["pairs"], r["counts"]
        totals = {k: sum(p[k] for p in pairs) for k in ("completed", "offered", "end_backlog",
                  "unfinished_window_arrivals", "restricted_wait_count", "restricted_wait_sum")}
        for k, v in totals.items():
            check(r["core"][k], v, k)
            if k in s:
                check(s[k], v, k)
        d = totals["completed"]
        nominal = 1500*sum(p["rate"] for p in pairs)
        gaps = sorted(g for p in pairs for g in p["intervals"])
        metrics = [d/nominal, min(p["completed"]/(p["rate"]*1500) for p in pairs),
                   ratio(totals["restricted_wait_sum"], totals["restricted_wait_count"]),
                   max(gaps, default=0), gaps[math.ceil(.95*len(gaps))-1] if gaps else None,
                   sum(g for g in gaps if g >= 50)/(1500*len(pairs)),
                   ratio(totals["unfinished_window_arrivals"], totals["offered"]), totals["end_backlog"],
                   sum(bool(p["intervals"]) and not p["completed"] for p in pairs),
                   *(ratio(c.get(k, 0), d) for k in ("dropped", "swaps", "attempts", "expired"))]
        for metric, val in zip(CYCLE_METRICS, metrics, strict=True):
            check(s[metric], val, f"cycle seed {metric}")
            series[cell, "all", arm, metric][seed] = val
        if arm == "balancing":
            by_size[cell].update(zero=int(not d), attempts=c["attempts"], swaps=c.get("swaps", 0))
    require(not seeds, "unused cycle seed row")
    cells, paired = csvrows(tables/"cells.csv"), csvrows(tables/"paired.csv")
    differences = [("pre_drop", arm) for arm in ("pressure", "srs50", "balancing")]
    verify_tables(series, differences, cells, paired, False)
    frozen = {(int(r["seed"]),r["arm"]):r for r in csvrows(ROOT/"evidence/matched-lossless/holdout/seeds.csv")}
    cohorts = {(int(r["seed"]),r["arm"]):r for r in csvrows(tables/"heldout-cohort.csv")}
    realized, normalized = defaultdict(Counter), defaultdict(list)
    with ProcessPoolExecutor(workers) as pool:
        for seed, values in pool.map(heldout, range(13101, 13113)):
            for arm, (a,d,c,s,digest) in values.items():
                old, new = frozen.pop((seed, arm)), cohorts.pop((seed, arm))
                require(old["input_sha256"] == digest, "heldout clock")
                for label, actual, expected in (("a",old["offered"],a), ("d",old["completed"],d),
                      ("rate",old["satisfaction"],s), ("arrived",new["window_arrivals"],a),
                      ("delivered",new["window_completions"],d), ("finished",new["cohort_finished"],c),
                      ("pending",new["cohort_unfinished"],a-c), ("old",new["pre_window_arrivals_served"],d-c)):
                    check(actual,expected,f"holdout {seed}/{arm}/{label}")
                realized[arm].update(arrivals=a, completed=d, finished=c, unfinished=a-c, carry_in=d-c)
                normalized[arm].append(s)
    require(not frozen and not cohorts, "heldout missing row")
    return {"trajectories":len(records),"archived_replays":matches,"cells_checked":len(cells),
            "contrasts_checked":len(paired),"balancing":by_size,"heldout":realized,
            "heldout_nominal_means":{k:statistics.mean(v) for k,v in normalized.items()},
            "heldout_shuffle_gain":interval([a-b for a,b in zip(normalized["pre_drop_shuffle"],normalized["pre_drop"])])}
def wire_counts(trace, warmup):
    """Sum recipient-distance histograms for each kind and record size."""
    slots, requests, channels = trace["slots"], trace["requests"], trace["channels"]
    graph = nx.Graph((u, v) for u, v, _ in channels)
    distance = nx.single_source_shortest_path_length(graph, 0)
    histogram = defaultdict(Counter)

    def transfer(kind, size, nodes):
        histogram[kind].update((size, distance[node]) for node in nodes if node != 0)

    refresh = sum(i % 32 == 0 and i > 0 for i in range(warmup, len(slots)))
    histogram["discovery"][16, 1] += refresh * 2*len(graph.edges)
    for request in requests:
        if warmup <= math.ceil(request["arrival"]) < len(slots):
            transfer("demand", 24, request["pair"])
    for record in trace["completions"]:
        if warmup < record["time"] <= len(slots):
            transfer("release", 20, requests[record["id"]]["pair"])
    for tick in range(warmup, len(slots)):
        row = slots[tick]
        inventory = {p["id"]: p["endpoints"] for p in slots[tick-1]["final_inventory"]} if tick else {}
        halves = Counter(node for pair in inventory.values() for node in pair)
        for node in graph:
            transfer("advertisement", 24+12*halves[node], [node])
        native = row.get("native") or {}
        routes = [(channels[c][:2],1) for c in row["proactive_assigned"]]
        routes.extend((p["nodes"],p["width"]*(len(p["nodes"])-1))
                      for p in native.get("major_paths", [])+[e["path"] for e in native.get("recovery_paths",[])])
        routes.extend((job["nodes"],len(job["lanes"])) for job in row.get("overlay_jobs",[]))
        for path, width in routes:
            transfer("reservation", 24+2*len(path)+2*width, set(path))
            transfer("reply", 16, set(path))
        histogram["herald"][16,1] += len(row["selected"])
        transfer("herald",16,[min(channels[lane][:2]) for lane in row["selected"]])
        pivots = [e["pivot"] for e in row["settled"]["swap_log"]]+[e["node"] for e in native.get("successful_swap_inputs",[])]
        transfer("swap_command",24,pivots)
        transfer("swap_outcome",16,pivots)
        destroyed = [inventory[i] for i in row["evicted_ids"]+row["settled"]["expired_ids"]]
        destroyed.extend(entry["endpoints"] for entry in row.get("overlay_discarded",[]))
        if native:
            # All native outputs are reset except for one matching pair per verified native delivery.
            unspent = Counter({tuple(r["pair"]):len(r["paths"]) for r in native["all_pairs"]})
            unspent.subtract(tuple(requests[s["id"]]["pair"]) for s in row["sources"] if s["source"] == "planned")
            require(all(n >= 0 for n in unspent.values()), "more completions than matching native outputs")
            destroyed.extend(unspent.elements())
        transfer("invalidation",16,[node for pair in destroyed for node in pair])
    by_category = {}
    for k in KINDS:
        h = histogram[k]
        by_category[k] = dict(zip(WIRE, (sum(h.values()),sum(n*b for (b,_),n in h.items()),
                                sum(n*d for (_,d),n in h.items()),sum(n*b*d for (b,d),n in h.items()))))
    return {"by_category":by_category,"total":{k:sum(r[k] for r in by_category.values()) for k in WIRE},
            "full_setup":dict(zip(WIRE,[2*len(graph.edges)*x for x in (1,16,1,16)]))}


def common_seed(args):
    path, row, rates, warmup, horizon = args
    raw = gzip.decompress(path.read_bytes())
    require(hashlib.sha256(raw).hexdigest() == row["raw_sha256"], f"raw hash changed {path}")
    trace = json.loads(raw)
    require(trace["horizon"] == horizon == len(trace["slots"]), "slot horizon")
    for key in ("seed","memory","cutoff","arm","topology","p","potential_sha256","workload_sha256"):
        require(trace[key] == row[key], f"wrong {key}")
    requests = trace["requests"]
    groups = defaultdict(list)
    completed = {}
    sources = Counter()
    counts = Counter()
    for tick, slot in enumerate(trace["slots"]):
        require(tick == slot["start"], "noncontiguous")
        expected_ids = slot["start_completed"] + slot["end_completed"]
        require(expected_ids == [r["id"] for r in slot["sources"]], "missing service evidence")
        for output in slot["sources"]:
            rid = output["id"]
            time = tick if output["source"] == "cache" else tick+1
            require(rid not in completed and requests[rid]["arrival"] <= time, "request double/early service")
            completed[rid] = time
            if time > warmup:
                sources[output["source"]] += 1
            if warmup <= tick and output["source"]=="cache" and math.ceil(requests[rid]["arrival"])==tick:
                counts["first_hits"] += 1
        if tick < warmup:
            continue
        native = slot["native"] or {}
        attempts, successes = len(set(slot["selected"])),len(set(slot["successful"]))
        require(attempts == len(slot["selected"]) and set(slot["successful"])<=set(slot["selected"]), "trial accounting")
        counts.update(attempts=attempts, failed_trials=attempts-successes,
                      swaps=len(slot["settled"]["swap_log"])+len(native.get("successful_swap_inputs",[])),
                      evicted=len(slot["evicted_ids"]),expired=len(slot["settled"]["expired_ids"]))
        counts["discarded"] += len(slot.get("overlay_discarded", [])) + sum(len(r["paths"]) for r in native.get("all_pairs", [])) - (sum(e["source"]=="planned" for e in slot["sources"]) if native else 0)
    require(completed == {r["id"]:r["time"] for r in trace["completions"]}, "unbacked delivery")
    require(set(trace["pending"]) == set(range(len(requests)))-set(completed), "unserved arrivals")
    for r in requests:
        groups[",".join(str(n) for n in r["pair"])].append(r)
    for cohort in groups.values():
        times = [completed.get(r["id"], math.inf) for r in cohort]
        require(times == sorted(times), "FIFO")
    groups["all"] = requests
    rates = {**rates, "all":sum(rates.values())}
    result = {}
    for name in rates:
        population = groups[name]
        seed = row if name=="all" else row["per_pair"][name]
        arrivals = [r for r in population if warmup <= r["arrival"] < horizon]
        done = sum(r["id"] in completed for r in arrivals)
        count = sum(completed.get(r["id"],0) > warmup for r in population)
        waits = [completed.get(r["id"],horizon)-r["arrival"] for r in arrivals]
        width = horizon-warmup
        # Integrate queue length using ordered arrival/departure events clipped to the window.
        events = Counter()
        for r in population:
            start, end = max(warmup,r["arrival"]),completed.get(r["id"],horizon)
            if start < end:
                events[start] += 1
                events[end] -= 1
        area, n, prev = 0.,0,warmup
        for when, delta in sorted(events.items()):
            area += n*(when-prev)
            n += delta
            prev = when
        m = {"throughput":count/width,"completed":count,"cohort_offered":len(arrivals),"cohort_done":done,
             "cohort_unfinished":len(arrivals)-done,"cohort_finished_fraction":ratio(done,len(arrivals)),
             "cohort_censored_wait":ratio(sum(waits),len(waits)),"mean_backlog":area/width,"zero_service":int(count==0),
             "nominal_demand":width*rates[name],"service_nominal":count/(width*rates[name])}
        for k,v in m.items():
            check(seed[k],v,f"{path.name}/{name}/{k}")
        result[name] = {k:m[k] for k in BASE}
    d = sum(sources.values())
    counts.update({label+"_service":sources[label] for label in ("proactive","planned","cache")})
    extra = {k:counts[k] for k in ("attempts","swaps","failed_trials","discarded","expired","evicted",
                                    "first_hits","proactive_service","planned_service","cache_service")}
    for out,field in (("attempts_per_completion","attempts"),("swaps_per_completion","swaps"),
                      ("evictions_per_completion","evicted")):
        extra[out] = ratio(counts[field],d)
    for k,v in extra.items():
        check(row[k],v,f"{path.name}/{k}")
    messages = wire_counts(trace,warmup)
    require(messages == row["messages"], f"wire categories {path.name}")
    result["all"].update(extra)
    result["all"].update({"msg_"+k:v for k,v in messages["total"].items()})
    return row["trajectory"],result


def common_review(directory, raw_dir, workers):
    protocol = json.loads((directory/"protocol.json").read_bytes())
    observations = readlines(directory/"runs.jsonl.gz")
    inputs = [(raw_dir/(r["trajectory"]+".json.gz"),r,protocol["demand"][r["topology"]],
               protocol["warmup"],protocol["horizon"]) for r in observations]
    require(len(inputs)==len(set(x[0] for x in inputs)) and {x[0] for x in inputs}==set(raw_dir.glob("*.json.gz")),
            "duplicate/missing raw or observation")
    with ProcessPoolExecutor(workers) as pool:
        checked = dict(pool.map(common_seed,inputs,chunksize=4))
    lookup = {(r["topology"],r["memory"],r["cutoff"],r["arm"],r["seed"]):r for r in observations}
    seeds = protocol["seeds"]
    arms = protocol["primary_arms"]+protocol["regression_controls"]
    used, paired_sets, series = set(),0,defaultdict(dict)
    for config in protocol["cells"]:
        name, m, life = config["topology"],config["memory"],config["cutoff"]
        cell = f"{config['scenario']}-{name}-m{m}-p{config['p']:g}-t{life or 'inf'}"
        for seed in seeds:
            paired = [lookup[name,m,None if arm=="qcast" else life,arm,seed] for arm in arms]
            require(len({(r["workload_sha256"],r["potential_sha256"]) for r in paired}) == 1,
                    f"invalid match {cell}/{seed}")
            paired_sets += 1
            for row in paired:
                arm = row["arm"]
                used.add(row["trajectory"])
                for target,metrics in checked[row["trajectory"]].items():
                    for k in (*BASE,*EXTRA) if target=="all" else BASE:
                        series[cell,target,arm,k][seed] = metrics[k]
    require(used==checked.keys(), "unused trajectories")
    cells,paired = csvrows(directory/"cells.csv.gz"),csvrows(directory/"paired.csv.gz")
    contrasts = [*combinations(protocol["primary_arms"],2),("guarded","poqi"),("guarded_hybrid","hybrid")]
    verify_tables(series,contrasts,cells,paired,True)
    return {"trajectories":len(checked),"slots":len(checked)*protocol["horizon"],"paired_blocks":paired_sets,
            "cells_checked":len(cells),"contrasts_checked":len(paired),"wire_categories_per_seed":len(KINDS),
            "zero_service_distinct_runs":sum(r["zero_service"] for r in observations),
            "zero_service_by_arm":dict(Counter(r["arm"] for r in observations if r["zero_service"])),
            "sha256":{p.name:hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in [directory/"runs.jsonl.gz",directory/"cells.csv.gz",directory/"paired.csv.gz"]}}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage",choices=("cycle","common"))
    p.add_argument("output",type=Path)
    p.add_argument("--cycle",type=Path,default=ROOT/"evidence/phase-b/cycle")
    p.add_argument("--common",type=Path,default=ROOT/"evidence/phase-b/common")
    p.add_argument("--raw",type=Path,default=ROOT/"results/phase-b/common/raw")
    p.add_argument("--workers",type=int,default=4)
    args = p.parse_args()
    result = (cycle_review(args.cycle,args.workers) if args.stage=="cycle"
              else common_review(args.common,args.raw,args.workers))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open("x",encoding="utf8") as f:
        json.dump(result,f,indent=2)
        f.write("\n")
