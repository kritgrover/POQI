# SiV memory access in the three-policy diamond

With four centers per node, one optical port and 2.1-second nuclear memories, the cache-first hybrid delivered **154.11 qualified requests/s**, matching Q-CAST at the fast-link operating point. Persistent POQI delivered **50.93/s**. The hybrid served 10.56 requests/s directly from cache and used 57.3% of optical port time. Q-CAST used 25.4%. Raising the fidelity target from 0.55 to 0.75 reduced service to **44.00/s for every policy**. Only direct-link demand cleared that higher threshold in these runs. [Seed-level observations](evidence/hybrid-siv/observations.json.gz) · [Threshold controls](evidence/hybrid-siv/checks.json)

### Useful requests per second

Each entry is a mean over four paired seeds at four centers per node, one optical port and 13-ms electron coherence. The 58 hardware settings produced 696 trajectories, followed by 24 higher-threshold trajectories. The slow-link runs span 400 seconds and the fast-link runs span 5 seconds, each rounded down to a whole number of frames. Throughput excludes the first 20% of frames. Restricted waiting includes the full arrival cohort. [Parameters and fingerprints](evidence/hybrid-siv/manifest.json) · [All paired estimates](evidence/hybrid-siv/summary.json)

| Link | Memory | Minimum fidelity | Persistent POQI | Q-CAST | Hybrid |
| --- | --- | ---: | ---: | ---: | ---: |
| SiV–SiV | Electron | 0.55 | 0.00313 | 0.00313 | 0.00313 |
| SiV–SiV | Electron and nucleus | 0.55 | 0.00547 | 0.00547 | 0.00547 |
| Fast sensitivity | Electron | 0.55 | 52.69 | 153.94 | 154.00 |
| Fast sensitivity | Electron and nucleus | 0.55 | 50.93 | 154.11 | 154.11 |
| Fast sensitivity | Electron | 0.75 | 44.00 | 44.00 | 44.00 |
| Fast sensitivity | Electron and nucleus | 0.75 | 44.00 | 44.00 | 44.00 |

For the fast nuclear cell at 0.55, the hybrid gain over persistent POQI was 103.18/s with a pointwise paired 95% Student interval of [90.38, 115.97]. All four differences from Q-CAST were zero. Both planning policies served close to the nominal offered load of 154.8/s. Doubling the port count at fixed memory raised persistent POQI to 58.12/s and both planning policies to 154.12/s. These short finite-window comparisons have four independent replications and ideal local swaps. [Paired estimates](evidence/hybrid-siv/summary.json)

In the SiV–SiV profile, two 0.66-fidelity links can produce at most a 0.4741-fidelity end-to-end pair under the selected Werner swap rule, even with instantaneous operations and perfect storage. Both two-hop demands therefore have zero qualified service throughout that grid. They account for 72.2% of offered traffic. The three-policy tie at the reported cell reflects the limited direct demand and few completions. [Physical model](scripts/siv_physics.py) · [Independent bound check](scripts/siv_checks.py)

## Physical experiment

All three policies see the same Poisson requests and named optical opportunities for each seed and physical configuration. The diamond has one optical channel on each edge. With one port per node, two disjoint edge pairs take turns and their order reverses each frame. With two ports both sets can run together. A selected burst stops at its first herald. With continuous access an isolated link can generate again immediately. The diamond reserves its next opportunity at the next frame. The source–destination demand rates sum to 15% of the isolated-link rate, split proportionally to 5, 2.5 and 1.5 among 03, 01 and 12 respectively. Only 01 is a physical edge.

| Link scenario | Isolated physical input | Interpretation |
| --- | --- | --- |
| Short, remote SiV–SiV link | Approximately 0.215 heralds/s, initial Bell fidelity 0.66 | Both coordinates come from the middle measured point in Fig. 2c. The horizontal axis is in mHz. A 50-ms optical window samples an exponential herald time. The paper supplies no optical attempt clock for this model, so the evidence records bursts and port-seconds. [Knaut et al.](https://pmc.ncbi.nlm.nih.gov/articles/PMC11096112/#Fig2) |
| Fast link sensitivity | 1,032 heralds/s, 0.879 initial fidelity, 731 physical attempts per herald on average | Hartung et al. measured a trapped ion and a SiV. The diamond applies those link statistics to each edge as a projection. Each 1-ms window samples a geometric first-success time. The effective trial duration includes reset and initialization overhead and reproduces the mean generation time of 969 µs. The measured 1.1 MHz is the faster clock inside an attempt batch. [Hartung et al.](https://arxiv.org/html/2610.10705v1) |

The sweep uses 1, 2, 4, 8 and 10 addressable centers per node. Electron-only profiles use 1, 13 or 100 ms coherence. Nuclear-enabled profiles use 13-ms electrons and 1- or 2.1-second nuclei. Additional four-center cells vary optical ports, transfer duration and transfer quality. The 13-ms electron and 2.1-second nuclear coherence anchors come from different controlled experiments. The fabricated 600-plus-cavity array establishes a fabrication scale; the number of independent optical ports remains a separate input. [Electron coherence](https://doi.org/10.1103/PhysRevLett.119.223602) · [Nuclear storage](https://arxiv.org/html/2207.13128) · [Cavity fabrication](https://arxiv.org/abs/2601.04733)

## What a memory operation costs

The simulation uses a Werner state with visibility $w=(4F-1)/3$. Each stored half attenuates visibility by $e^{-t/T_2}$. An ideal instantaneous swap multiplies the input visibilities. This phenomenological isotropic noise model maps measured coherence to pair quality through an explicit assumption about the noise channel.

A transfer at one site uses a 29.2-µs conditional nuclear gate and a 30-ns conditional electron gate. The model assumes an initialized destination and an effective visibility multiplier of 0.937 × 0.999 per half per transfer. Both site operations can proceed concurrently. The multiplier represents an assumed composition of the two measured gate fidelities. The experiment includes a doubled transfer-time cell and a higher transfer-quality cell. [Stas et al., Fig. 2 and supplementary gate characterization](https://arxiv.org/html/2207.13128)

At herald, the same rule for all policies uses a free nucleus if writing now and reading at the settlement boundary preserves more predicted visibility than holding on the electron. Surplus proactive pairs use nuclear storage in nuclear-enabled profiles. Each nuclear read or write occupies its local electron and nucleus for the operation. The proactive cache reserves a whole paired register for a durable half. A temporary planned lane can borrow an idle electron above an occupied nucleus and keep the new pair on its electrons. The native deliveries release borrowed electrons before cache retrieval. With disjoint resources both sides settle at the same boundary. The fixed frame reserves access windows even when a particular trajectory needs fewer transfers. These are policy and clock assumptions that affect absolute rates.

The native reference chooses main and recovery paths on the free electron budget before outcomes are revealed. The wrapper memoizes the deterministic allocation, replays native recovery on the realized selected channels and verifies identical lane reservations and each final physical path. POQI uses the repository's pressure-relaxed swapping and physical-origin quotas.

The independent report checks every reported cell and trajectory against physical bounds, demand pairing, delivery attribution and evidence hashes. On 100,000 isolated first-herald draws per case, calibrated rates were 0.2141/s and 1,027.7/s, compared with targets of 0.215/s and 1,032/s. The fast-link sample averaged 734.1 physical attempts per herald. [Validation results](evidence/hybrid-siv/checks.json)

## Reproduction and evidence

Run from the repository root with the project Python and a verified native build. The historical physical runner can create the native build from the pinned author sources. Choose fresh output directories for both commands.

```powershell
.\.venv\Scripts\python.exe -B -m scripts.siv_experiment --build results/qcast/hybrid-historical-slot-01/build --output results/hybrid-siv/reproduction --workers 4
.\.venv\Scripts\python.exe -B -m scripts.siv_checks --results results/hybrid-siv/reproduction --build results/qcast/hybrid-historical-slot-01/build --output results/hybrid-siv/reproduction-checks
```

The seed-level observations contain qualified requests/s, elementary heralds, fast-profile attempt counts, port usage, electron and nuclear qubit-seconds, transfer counts, borrowed electron uses, losses, attained fidelity, unfinished demand and restricted waiting. A qualified delivery must clear the common fidelity target and retire a waiting request. A single elementary herald can remain unused or be consumed in a swap. [Experiment driver](scripts/siv_experiment.py) · [Independent checks](scripts/siv_checks.py) · [Focused tests](tests/test_siv_comparison.py)
