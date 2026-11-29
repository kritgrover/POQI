# Cache-first POQI and Q-CAST results

The hybrid exceeded both baselines in four of the 144 tested memory–lifetime settings. All four were the lossy diamond with two qubits per node and a finite cutoff of 3, 10, 30 or 100 slots. At cutoff 10 the improvement came from proactive generation on lanes the planner left free. The hybrid delivered **zero immediate cache hits** during the measurement window. On the lossy three-qubit chain, keeping a qubit occupied could instead deprive Q-CAST of its recovery route. [Seed-level observations](evidence/hybrid/main/runs.jsonl.gz) · [Paired differences](evidence/hybrid/main/paired.csv.gz)

## Where the hybrid helped

Mean useful requests completed per slot across 20 paired seeds. The difference and pointwise 95% interval in the last column compare the hybrid with Q-CAST. All five rows below have elementary-link success probability 0.5.

| Topology | Qubits/node | Cutoff in slots | Persistent POQI | Q-CAST | Hybrid | Hybrid minus Q-CAST |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Diamond | 2 | 3 | 0.3973 | 0.5878 | 0.6075 | +0.0198 [0.0164, 0.0231] |
| Diamond | 2 | 10 | 0.3056 | 0.5878 | **0.6303** | **+0.0425 [0.0394, 0.0456]** |
| Diamond | 2 | Unlimited | 0.0642 | **0.5878** | 0.4008 | −0.1869 [−0.3102, −0.0636] |
| Diamond | 4 | 10 | 0.6128 | 0.9044 | 0.9033 | −0.0011 [−0.0035, 0.0013] |
| Chain | 3 | Unlimited | **0.4850** | 0.3759 | 0.2653 | **−0.1107 [−0.1346, −0.0867]** |

At two qubits and cutoff 10, the hybrid's gain over persistent POQI was **0.3247 [0.3054, 0.3439] completions/slot**. Across 12,000 measured slots, native Q-CAST delivered 7,053 requests. The hybrid delivered 6,547 through Q-CAST and 1,016 from proactive inventory at slot end. All 1,016 proactive deliveries served the 0–3 diagonal. Total hybrid service rose by 510. Mean backlog fell from 156.3 with Q-CAST to 136.3 with the hybrid. The other diagonal, between nodes 1 and 2, received zero service in **16 of 20** hybrid runs and **20 of 20** Q-CAST runs, compared with **0 of 20** persistent POQI runs. [Per-demand measurements](evidence/hybrid/main/cells.csv.gz)

Unlimited retention changed the outcome. On the two-qubit lossy diamond, the hybrid completed zero requests in the measured window for five seeds. On the three-qubit lossy chain, it had pending demand for all 12,000 measured slots. A cached half occupied the repeater in 10,200 of them. Native Q-CAST reserved a recovery path in all 12,000 slots, compared with 1,800 for the hybrid. A primary path remained feasible even when the stored half prevented a recovery reservation. [Per-seed path and service counts](evidence/hybrid/mechanisms.json)

Memory sometimes helped waiting at comparable throughput. On the **perfect-link**, four-qubit diamond with cutoff 10, about 24% of first lookups hit in the hybrid. Its mean backlog was 1.32 requests and its restricted mean wait was 1.46 slots, compared with 1.72 and 1.89 for Q-CAST. Their paired throughput difference was −0.0004 [−0.0011, 0.0003] completions/slot. [All measurements](evidence/hybrid/main/cells.csv.gz)

![Matched throughput and seed-paired differences across qubit budgets and pair lifetimes](evidence/hybrid/main/service.png)

Across the grid, the hybrid's paired throughput interval was entirely above Q-CAST's zero-difference line in 4 cells, entirely below in 40, and included zero in 100. Against persistent POQI the counts were 51, 26 and 67. Dots in the figure indicate intervals including zero. The intervals are pointwise and use no adjustment for searching the grid. The cells share seeds, and many are near the offered-load ceiling. These counts describe this grid and workload.

## Protocol and checks

The experiment crosses two topologies, two link probabilities (0.5 and 1), six hard memory budgets (2, 3, 4, 6, 8 and 10 qubits per node), and six inherited cutoffs (1, 3, 10, 30, 100 and unlimited slots). Each selected lane occupies a qubit at each end for the full slot, including failures. Stored pairs occupy their endpoint slots. Each edge has two lanes. Swaps succeed with certainty and consume one pair on each input. The pinned author implementation plans primary and recovery paths on available qubits. Hybrid background generation uses the remaining lanes and memory and retains POQI's original neighbor quotas. Unused planned pairs are discarded. [Design](QCAST_Hybrid_Comparison_Plan.md) · [Engine](scripts/qcast_hybrid_engine.py) · [Native two-phase bridge](scripts/qcast/HybridBridge.kt)

All arms start empty and see the same arrivals and potential per-lane outcomes for a given seed. Per-endpoint service is oldest request first. Independent pilots at 400 and 800 slots showed materially different backlogs, so the main study used the longer horizon, a 200-slot warm-up and 20 fresh seeds. Throughput counts completions at times (200, 800], including previously queued requests. Restricted waiting includes every offered request up to completion or the observation limit. The Q-CAST baseline resets at each boundary, so each physical condition and seed supplies one Q-CAST run across all six cutoffs. The main grid comprises **6,240 distinct trajectories and 4,992,000 slots**. Backlogs and waits describe finite observation windows. [Main protocol](evidence/hybrid/main/protocol.json) · [400-slot pilot](evidence/hybrid/pilot-400/release.json) · [800-slot pilot](evidence/hybrid/pilot-800/release.json)

Another 1,000 trajectories tested lighter demand, a diagonal-heavy mix, reversed priority for tied demands, pre-attempt eviction and an eight-node cycle. On the two-qubit lossy diamond with cutoff 10, reversing priority lifted hybrid service on the 1–2 diagonal from 0.0006 to 0.1472 per slot. With unlimited retention on the sparse two-qubit cycle, the hybrid served about 0.013 per slot against 0.122 for Q-CAST. [Sensitivity results](evidence/hybrid/sensitivity/cells.csv.gz) · [Paired sensitivity differences](evidence/hybrid/sensitivity/paired.csv.gz)

Historical regression reproduced **150** saved chain and diamond baseline trajectories slot by slot, including physical cache inventory, native paths and request completions. Independent physical replay also checked **80** hybrid trajectories under the archived conditions. A second pass through all **7,320** saved pilot, main and sensitivity trajectories reconstructed service and checked throughput and backlog against the released tables. It checked storage lineage, deadlines, lane claims, physical swap paths, qubit occupancy, one-use service, origin attribution and conservation. Raw traces live in the local run directories. Portable outputs include the seed records, paired tables, figure, hashes and protocol. [Historical replay](evidence/hybrid/archived-baseline-replay.json) · [Main grid replay](evidence/hybrid/main/independent-replay.json) · [Sensitivity replay](evidence/hybrid/sensitivity/independent-replay.json) · [Independent auditor](scripts/qcast_hybrid_audit.py)

## Reproduction

From the repository root with the dependencies in the README and the pinned author checkout and offline Maven files from the [Q-CAST validation](QCAST_Validation_Results.md), build the bridge once and use fresh output directories. The following commands reproduce the main design.

```powershell
.\.venv\Scripts\python.exe -B -c "from scripts.qcast_hybrid_engine import build_bridge; print(build_bridge('results/qcast/hybrid-rebuild'))"
.\.venv\Scripts\python.exe -B -m scripts.qcast_hybrid_study main results/hybrid/reproduction --build results/qcast/hybrid-rebuild/build --horizon 800 --warmup 200 --seed 9271 --replicates 20 --workers 6
.\.venv\Scripts\python.exe -B -m scripts.qcast_hybrid_audit results/hybrid/reproduction --workers 6
.\.venv\Scripts\python.exe -B -m scripts.qcast_hybrid_replay --mechanisms results/hybrid/reproduction --output results/hybrid/reproduction/mechanisms.json
.\.venv\Scripts\python.exe -B -m scripts.qcast_hybrid_report evidence/hybrid/main
```

The `sensitivity` stage uses the same horizon, warm-up and seeds. The `pilot` stage uses four seeds starting at 9171 and warm-ups of 100 and 200 for the two horizons. The [SiV results](SiV_Comparison_Results.md) use physical time and explicitly price optical access and memory transfers.
