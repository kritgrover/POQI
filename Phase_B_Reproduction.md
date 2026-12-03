# Reproducing the small-network comparison

The [technical report](report/guarded-pressure.pdf) gives the matched eviction result first in its evaluation. The finalized Phase A source and PDF both matched revision `090c931` before this work. Their Git blob IDs were `3adcd5fa0d6032844e2ffaa3c93508df761e4b13` and `fd16fe9223e90ad7e2a699a2c8ac9cf580ea9e2e`, respectively. The reviewed proofs and the previous PDF remain available at that revision.

## Inputs and evidence

| Study | Evidence | Scope |
| --- | --- | --- |
| Professor's cycle comparison | [Design and commands](evidence/phase-b/cycle/README.md), [192 records](evidence/phase-b/cycle/runs.jsonl.gz), [seed observations](evidence/phase-b/cycle/tables/seeds.csv), [paired differences](evidence/phase-b/cycle/tables/paired.csv) | 8/12 nodes, 2/4 slots, sparse nonneighbor traffic, four policies, one lane per edge, 12 paired seeds |
| Visit order | [Frozen prediction](evidence/matched-lossless/holdout/protocol.json), [saved seed observations](evidence/matched-lossless/holdout/seeds.csv), [cohort reconstruction](evidence/phase-b/cycle/tables/heldout-cohort.csv) | Original 12 held-out seeds, fixed and shuffled eviction and SRS |
| Five-arm study and historical controls | [Common interface](evidence/phase-b/common/protocol.json), [seed records](evidence/phase-b/common/runs.jsonl.gz), [cell means](evidence/phase-b/common/cells.csv.gz), [within-seed differences](evidence/phase-b/common/paired.csv.gz) | Six physical conditions, two lanes per edge, eight paired seeds. Reset Q-CAST is shared across cutoffs. |
| Overlay source check | [Figure 2 LP cases](evidence/phase-b/overlay/source/figure2.json) | Source paths, a two-period feasibility/delay check and executable hard-slot adaptation. Rates and capacities for the small check are documented in the record. |
| Physical and classical accounting | [Physical replay](evidence/phase-b/common/physical-replay.json), [hand-worked traces](evidence/phase-b/handchecks/hand-traces.json) | Endpoint reservations, trial costs, inherited deadlines, swap inputs and one-use service. Traffic model is specified below. |
| Native baseline and regression tests | [Native reference](evidence/phase-b/validation/native-reference.json), [historical replay](evidence/phase-b/validation/historical-replay.json), [full test log](evidence/phase-b/validation/root-tests.log) | Fresh pinned native build, 150 baseline replays plus 80 hybrid audits, and 872 passing tests with native checks enabled. |
| Independent reviews | [Baseline fairness](evidence/phase-b/reviews/fairness.md), [numerical reconciliation](evidence/phase-b/reviews/numerical.md) | Review notes and machine-readable reconciliation against saved observations. |

The local full-path and request traces are under `results/phase-b/common/raw`. Match the seed record's `trajectory` to the compressed filename and check `raw_sha256` against the **uncompressed** bytes. All five arms use the archived demand law and eight of its seeds for baseline verification. These runs support paired, finite-window statements for the selected conditions. Only the previously frozen visit-order study has fresh held-out seeds.

## Run and verify

Run PowerShell from the repository root with the project Python environment, Java, the pinned Q-CAST checkout and offline Maven cache described in [native validation](QCAST_Validation_Results.md). Choose fresh names for every output. The `baseline` stage checks archived full-trajectory hashes before the new policies can run. Repeating a completed stage requires a fresh destination.

```powershell
$py = '.\.venv\Scripts\python.exe'
$out = 'results/phase-b-reproduction'
$release = 'evidence/phase-b-reproduction'
& $py -B -m scripts.matched_srs --phase-b --output "$release/cycle" --workers 6
& $py -B -m scripts.phase_b_cycle_report "$release/cycle" --output "$release/cycle/tables" --workers 4
& $py -B -m scripts.qcast_reference --output "$out/reference"
& $py -B -c "import sys; from scripts.qcast_hybrid_engine import build_bridge; build_bridge(sys.argv[1])" "$out/native"
& $py -B -c "import sys; from scripts.qcast_pilot import build_bridge; build_bridge(sys.argv[1])" "$out/legacy"
& $py -B -m scripts.qcast_hybrid_replay --build "$out/native/build" --output "$out/historical-replay"
& $py -B -m scripts.phase_b_handchecks "$out/native/build" "$release/handchecks"
& $py -B -m scripts.phase_b_overlay_source --output "$release/overlay/source"
& $py -B -m scripts.phase_b_common freeze "$out/common"
& $py -B -m scripts.phase_b_common baseline "$out/common" --build "$out/native/build" --workers 4
& $py -B -m scripts.phase_b_common policies "$out/common" --build "$out/native/build" --workers 4
& $py -B -m scripts.phase_b_common overlay "$out/common" --workers 4
& $py -B -m scripts.phase_b_common release "$out/common" --output "$release/common"
& $py -B -m scripts.phase_b_reconcile cycle "$release/reviews/numerical-cycle.json" --cycle "$release/cycle"
& $py -B -m scripts.phase_b_reconcile common "$release/reviews/numerical-common.json" --common "$release/common" --raw "$out/common/raw"
& $py -B evidence/phase-b/reviews/check_fairness.py "$out/common/raw" "$release/reviews/physical.json" --build "$out/native/build"
& $py -B -m scripts.phase_b_verify_display "$release/reviews/numerical-display.json" --evidence-root "$release"
$env:QCAST_HYBRID_BUILD = (Resolve-Path "$out/native/build").Path
$env:QCAST_PILOT_BUILD = (Resolve-Path "$out/legacy/build").Path
$env:QCAST_VALIDATION_DIR = (Resolve-Path "$out/reference").Path
& $py -B -m pytest tests -q -o addopts= -p no:cacheprovider --basetemp "$out/test-temp"
New-Item -ItemType Directory "$out/report"
tectonic --keep-logs --outdir "$out/report" report/guarded-pressure.tex
```

The local production run used `results/phase-b/native-01/build` and a fresh reference run in `results/phase-b/reference-01`. The baseline manifests are `results/phase-b/common/baseline.json` and `results/phase-b/historical-replay/audit.json`. The portable seed records include released-archive fingerprints for all historical arms.

## Measure demand and cost

On the professor's cycle, report mean seed-level window completions divided by nominal core arrivals, and separately the fraction of measured arrivals still waiting at the horizon. Restricted waiting uses a fixed 50-slot follow-up and the full eligible cohort. Ratios divide in-window operations by in-window completions; a zero denominator remains undefined. The same seed ID supplies the matched difference, with a pointwise two-sided Student interval across defined differences. The saved tables include counts of defined observations.

On the five-arm clock, use slots starting at 200 through 799 for physical expenditure and service timestamps in (200, 800]. This assigns service at the starting boundary to the preceding observation window. Requests arriving in [200, 800) form the realized cohort. Each contributes time from arrival until completion or 800, including the final-slot arrivals that never reach another planning boundary. The nominal denominator is 600 times the sum of the specified arrival rates. The entire-run restricted wait from the archived observer is also retained in the seed records.

## Modeled traffic

All controllers run at node 0 on the same reliable, synchronous transport. Topology and physical distances are supplied; discovery checks neighbor availability. Unicast follows a shortest physical path and node-local actions use zero network packets. The controller tracks pairing and Pauli-frame state. Delay, contention, loss, solver work and physical optical traffic have no time or byte charge in this model. Byte sizes include the modeled logical header. Bytes count an original packet once. Hops count link transmissions and byte-hops count the bytes on every link traversed.

| Category | Charging rule |
| --- | --- |
| Discovery | A 16-byte HELLO in each direction on every physical edge at cold start, reported separately, and at positive multiples of 32 slots, included in operating totals. |
| State advertisement | Every slot, each node sends node 0 a 24-byte status report plus 12 bytes per local half present at the start, before cache service. |
| Demand | Both endpoints send a 24-byte registration on first visibility. All arms share the same demand observer. Arrivals after the last planning boundary have no registration in this horizon. |
| Reservation and reply | Each committed route sends each distinct participating node a descriptor of 24 bytes + 2 per route node + 2 per physical lane ID. Each node replies with 16 bytes. Major and recovery paths are charged even when execution fails. A standalone proactive trial is a two-node route. A virtual overlay segment includes the two storage endpoints; its creation incurred an earlier physical charge. |
| Herald | Each attempted lane sends a 16-byte outcome from its lower-index endpoint to the peer and one to the controller, for successes and failures. Local copies incur zero traffic. |
| Swap | The controller sends 24 bytes to the pivot and receives 16 bytes back for each executed Bell measurement. The five-arm comparison has perfect swaps. |
| Invalidation | Each endpoint receives a 16-byte invalidation for a destroyed cached, expired, evicted or reset pair or an incomplete overlay fragment. Measured swap inputs are consumed by the swap command. |
| Release | A one-use service sends both endpoints a 20-byte release/frame packet. Slot trial claims are deterministic one-slot leases and expire automatically, including failures. |

The three hand-worked cases use seed 17, one visible request and two qubits per node. On the chain each tick chooses one lane per edge, producing one swap at pivot 1. The remote recipients of the two lane descriptors are respectively {1} and {1,2}, at distances 1 and (1,2). On the diamond, each of the two reserved paths has three nodes and two lanes, giving a 34-byte descriptor, sent to two remote participants. Only lanes 4 and 6 succeed. On the cycle each non-controller node has two visiting lane descriptors, and the seven distances to node 0 sum to 16. The second tick advertises two occupied halves per remote node and invalidates both when they expire. These calculations are checked by category, including byte-hops.
