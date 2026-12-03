# Independent numerical review of Phase B

The numerical reviewer had no role in the policy implementation, run selection, production summaries or report tables. The checks below read the archive and the raw records from disk. The common-arm reconciliation imports no project simulator, analysis routine or message ledger. The held-out cohort check uses the frozen simulation inputs and counts service events directly.

## Matched eviction and balancing

The review recovered all 192 arm–seed observations across the four size/budget combinations. Matching by cell and seed found identical external clocks across arms. All 144 historical control records equaled their archived counterparts field for field. Recombining the per-pair records reproduced all 208 table rows and 156 paired contrasts, including the conditional sample sizes for undefined cost ratios. Two-slot balancing made 26,121 generation attempts at eight nodes and 39,255 at twelve nodes. All 24 two-slot runs had zero measured swaps and service. Three of twelve eight-node and one of twelve twelve-node balancing runs had zero measured service at four slots. The displayed cycle tables agree to their printed precision for 112 operating values and 36 contrast values.

A separate replay counted held-out retirements at the moment of service. Across the 2,618 measured arrivals, the fixed, shuffled and SRS arms completed 0, 2,590 and 2,005 arrivals from that cohort. Shuffled eviction also retired 22 older requests. Its prespecified mean window service over nominal arrivals was 99.63%, with a shuffled-minus-fixed interval of [95.37, 103.88] percentage points. This includes each seed once, even at zero service. The pooled completion/cohort count 2,590/2,618 is 98.93%.

## Common comparison

Reconciliation started from the compressed physical traces of all 328 distinct trajectories, 262,400 slots, and checked 48 matched topology–budget–cutoff–seed blocks. It reconstructed completions and their times from start and end service records, required unique retirement and per-class FIFO, rebuilt arrival cohorts and clipped waiting durations, and integrated queue area from arrival and departure events. It counted attempted lanes, failed trials, physical swaps, expiry, evictions, discarded outputs, first-visible cache hits and sources of delivered pairs. It separately accumulated the ten modeled classical-message categories by recipient distance and packet size, including unsuccessful trials, unused native output, and initial versus periodic discovery. Every category count, byte count, hop count and byte-hop total agreed in every seed.

All 1,561 aggregate rows and 2,676 paired rows agreed with the independent equal-weight estimates, pointwise two-sided Student intervals and counts of defined and undefined observations. Thirty-four distinct runs had zero measured service, including 16 with balancing, six each with guarded and historical pressure, and three each with the guarded and historical hybrids. Reset Q-CAST's trajectory was shared across the two diamond lifetimes.

In the technical report the complete six-cell throughput table, the diamond cohort/cost table and the diamond traffic table were checked to their displayed precision. The review identified one rounding correction for guarded pressure swaps per completion on the two-slot diamond (seed mean 1.264714651, printed to two decimals as 1.26). Its service-source decomposition, seed counts, the named paired contrasts, the four-slot cycle swap range, and the two-slot diamond traffic differences were also checked against the seed and contrast records.

The six settings and eight archived seeds support conditional within-cell contrasts. The released paired table records intervals including zero on the four-slot diamond and common cycle for Q-CAST versus the guarded hybrid. It also records overlapping intervals for the hybrid versus the overlay on the two-slot diamond with unlimited retention. The common comparison has fixed antipodal demand and two lanes per edge on its cycle. The professor's matched eviction experiment samples nonneighbor classes and has one lane per edge.

## Reproduction

From the repository root, use the project Python environment. Select output paths that do not already exist. The common review requires the independently generated raw trace directory from the Phase B reproduction instructions.

```powershell
python -B -m scripts.phase_b_reconcile cycle tmp/review-cycle.json
python -B -m scripts.phase_b_reconcile common tmp/review-common.json --raw results/phase-b/common/raw
python -B -m scripts.phase_b_verify_display tmp/review-report.json
```

The display check passed on the corrected report tables. It checked 148 cycle and 75 common-arm numeric entries to their printed precision. The cycle, common and display machine results are in this directory. The common result includes the SHA-256 checksums of the seed and table files that were reviewed.

**Review outcome.** Passed on the corrected tables, December 3, 2026. Signed by the independent numerical reviewer, Phase B.
