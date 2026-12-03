# Matched sparse cycles at two and four slots

From the repository root with the project Python environment activated, choose output paths that do not already exist.

```powershell
python -m scripts.matched_srs --phase-b --output tmp/replayed-phase-b-cycle --workers 6
python -m scripts.phase_b_cycle_report tmp/replayed-phase-b-cycle --output tmp/replayed-phase-b-cycle/tables --workers 4
python -m pytest -q tests/test_srs_protocol.py tests/test_matched_srs.py tests/test_lossless_cycle_order.py --basetemp=tmp/phase-b-cycle-test-replay
```

The analysis validates every field of the 144 replayed control records against `evidence/matched/runs.jsonl.gz` before computing any differences. All 192 trajectories are retained in `runs.jsonl.gz`. Their external schedules are fingerprinted. The three controls are pre-attempt eviction with guarded pressure, guarded pressure alone and SRS at 0.5. Corrected balancing uses the production ordinary predicate in the same ascending pivot sweeps as the two pressure arms. The 12 seeds and all physical parameters are recorded in `manifest.json`. The historical six-arm experiment remains available through the original runner's default mode. Exact historical source fingerprints and freeze-time scripts can be recovered from the Phase A revision `d9d12bfc61a0b68bf570b80a90d9f38cad936b28`.

The conclusions use the existing sparse protocol at cutoff 10, 0.5 generation success and 0.1 normalized hop load, with swaps succeeding. Per cycle and slot budget, `tables/seeds.csv` gives each seed equal standing, including zero-service runs. A blank cost ratio means the arm completed no requests. `cells.csv` and `paired.csv` under `tables/` give pointwise t intervals, the number of defined observations and the full seed count. Waits use a fixed 50-slot follow-up. Unfinished window arrivals and pre-window carry-in follow the original per-pair FIFO rules. Table means average each seed's ratio over the seeds for which that metric is defined. The contrasts compare eviction with each of the other three arms.

The held-out comparison uses the original frozen protocol, its saved input records and its saved observations. The cohort replay changes no settings. It verifies the file hashes and every original seed observation before writing the additional FIFO counts for requests that arrived during the measurement window. The frozen result and analysis live at `evidence/matched-lossless/holdout/`.

Targeted tests passed in 21 cases. The upstream SRS parity test used the available source copy from commit `3a68a05663a61dacefa59809646c55bcfaf2a493` (LF SHA-256 `f201e5b768f47eeaabab54faaf997ed3f17c24477cb1a80f45068e2665254e0b`). To include the live source comparison, set `SRS_UPSTREAM_SOURCE` to the pinned authors' `main_cd.py` before running the tests. Without it the same three 96-slot trajectories are checked against the saved physical-register fingerprints. The new hand traces cover ordinary refusal at two slots, a successful four-slot swap, and a failed four-slot swap that consumes both selected inputs.
