# POQI: Path Oblivious Quantum Internet

POQI studies how to distribute entanglement in a quantum network without reserving
an end-to-end path for every request. We build on the path-oblivious entanglement
swapping papers in [`papers/`](papers/), extending their idealized setting of
unlimited memory and no decoherence toward finite quantum memory and finite
entanglement lifetimes.

Our goal is to understand **when proactive, path-oblivious entanglement is more
effective than on-demand, planned-path routing**, and what policies make it useful
under realistic resource constraints.

## Research direction

### Finite memory and decoherence

Extend the rate-based LP formulation with a memory budget `M_x` at each node.
Using Little's law, expected occupancy is the sum, over partners, of pair arrival
rate times mean residence time; this must fit within the node's memory budget.
A decoherence cutoff bounds residence time, but the actual mean depends on how
pairs are consumed, swapped, or evicted. Average occupancy constraints must also
be distinguished from the hard slot limits of a finite-memory network.

The analytical question is how much memory per node is needed to attain a chosen
fraction of the infinite-buffer optimum under otherwise matched assumptions,
and how that requirement scales with network size and demand skew.

### Swapping and storage under scarcity

Treat quantum memory as a cache of entanglement: decide which pairs to admit,
retain, swap, or evict when there are too few slots to serve every partner.
Explore demand-weighted, frequency-based, and age-aware policies alongside the
papers' local balancing rule.

Two refinements of particular interest are discouraging swaps at nodes far from
both endpoints and avoiding swaps between pairs with very different remaining
coherence times. Study whether scarce memory worsens the starvation of
long-distance requests by short-distance requests.

### The crossover hypothesis

We hypothesize that planned-path routing performs better with scarce memory and
short coherence times, while path-oblivious approaches become competitive or
better with ample memory and long coherence times. This is a hypothesis to test,
not an assumed outcome.

The central objective is to map this boundary across memory size, coherence time,
generation rate, and demand pattern, and explain the mechanisms behind it.

## Comparisons and evaluation

Use Q-CAST as a planned-path reference. Its original on-demand model uses  
independent time slots rather than inventory that persists across slots, so a  
comparison must explicitly reconcile that distinction. Evaluate both approaches  
under a common model with the same memory budgets, link and swap success  
probabilities, decoherence rules, and offered request workload; distinguish any  
continuous-inventory adaptation from original Q-CAST.

Measure served requests per unit time, request latency, swaps per served pair,
pairs lost to decoherence, and classical communication overhead. Track unserved
requests and service across distance and demand classes so aggregate throughput
does not hide starvation. In particular, account for the information exchange
needed to maintain pair-count knowledge in path-oblivious policies.

The intended contribution is a resource-aware account of where each approach
works well, supported by analytical bounds and comparable experiments, rather
than a claim that one swapping heuristic is universally best.

The [Q-CAST reference validation](QCAST_Validation_Results.md) pins and checks
the authors' implementation. The [matched-opportunity pilot](QCAST_Pilot_Results.md)
reports the first executed comparison, including storage benefits, operation
costs, and a FIFO/service interaction. Its explicitly labelled timing wrappers
are separate from the original continuous-time experiments; see the
[comparison design](QCAST_Comparison_Plan.md) and [pilot protocol](QCAST_Pilot_Protocol.md).

The [matched concurrent-service follow-up](QCAST_Concurrent_Results.md) applies
the same request-service rule to every system. Its 560-run diamond comparison
finds a Q-CAST advantage with four-qubit lossy links, an unresolved throughput
difference from persistent pressure at four qubits with perfect links, and two
distinct failures at two qubits with lossy links. Reversing the order of tied
Q-CAST demands restored service to the previously unserved diagonal in all ten
seeds. Persistent POQI without expiry reached a permanently frozen inventory
in all ten seeds under the same workload. [Diamond diagnostics](QCAST_Concurrent_Results.md#why-the-two-qubit-diamond-failed)

The cache-first hybrid consumes a stored pair for the requested endpoints, then
uses Q-CAST to plan outstanding requests on the available qubits. POQI can
replenish its cache on unused channels. The [three-way comparison](QCAST_Hybrid_Results.md)
reports service, waiting and starvation over a common memory and lifetime grid.
The [SiV memory experiment](SiV_Comparison_Results.md) measures the same three
policies with shared optical ports, timed electron–nuclear transfers and a
minimum delivery fidelity. [Original experimental plan](QCAST_Hybrid_Comparison_Plan.md)

The [saturated-chain theorem](Saturated_Chain_Theorem.md) gives an exact memory
tradeoff for a three-node chain with a continuously waiting endpoint request,
fixed neighbor reservations and no expiry. Pressure relaxation achieves the
same long-run service rate as balancing with two fewer slots per node, even
when the two links generate at different rates. With just two slots, a backlog
that can empty changes the result. At or below that saturated rate, the
no-expiry pressure chain eventually locks with probability one. Above that rate
the queue can grow while service continues, and the probability of locking is
strictly between zero and one. [Offered-demand theorem and exact probabilities](Saturated_Chain_Theorem.md#offered-demand-at-two-slots)

The saturated rate of pressure relaxation is the known finite-buffer result for
a single repeater, and so is the two-slot rate. The new statements are the
two-slot cost of balancing and the lockup. The lockup comes from an endpoint
swap that the max-min balancing rule permits and that the published
continuous-distribution protocols exclude. [What is recovered and what is new](Saturated_Chain_Theorem.md#what-is-recovered-and-what-is-new) ·
[Which swap rules admit the trap](Saturated_Chain_Theorem.md#which-swap-rules-admit-the-trap)

Requiring the two swap inputs to come from different physical neighbors restores
queue stability on the two-slot, no-expiry chain at every strictly subcritical
load. With unit-rate links this means every request rate below $2/3$. The rule
is the orientation condition of Talsma, Iñesta and Wehner (2024). The stability
proof is new. [Source of the rule](Guarded_Chain_Theorem.md#source-of-the-rule-and-what-is-new) On the
two-slot diamond, each physical neighbor already has a one-slot reservation,
so the same rule leaves every trajectory unchanged. At four slots on lossy
diamond links the guard increased measured service, while some intervals with
pending demand and no completion grew longer. [Guarded chain proof](Guarded_Chain_Theorem.md) ·
[Matched diamond experiments](Guarded_Diamond_Results.md)

The same inventory failure occurs on longer chains, a diamond and sparsely
requested cycles. On the one-repeater chain the search found the trap at
uniform budget two and found none at uniform budgets 3 through 14. Orientation
protects the enumerated chains. It still permits a freeze on the two-slot
diamond and the five- and six-node cycles. A finite lifetime releases the
blocking pair on the two-slot chain at its oldest ancestor's deadline. At
unit link rates and lifetimes up to 300, measured mean request delay tracks
half the lifetime at long cutoffs. A renewal argument predicts that limit.
With independent swap success $q>0$ the two-slot trapping threshold is
$q\mu_2$. [Lockup extensions](Lockup_Extensions.md)

A drop-when-stuck rule gives path-oblivious swapping a recovery baseline for
the low-memory corner. A blocked generation may evict the pair that holds its
slot. With zero patience, none of 213 completed finite-state searches found
a closed class that permanently starves a demand pair. At two slots on cycles
of 8 and 12 nodes, measured service rose from 11% and 17% of nominal demand
to 97% and 100%. Window-aligned costs were 6.20 and 7.89 evicted pairs per
completion. Waiting before eviction cut waste and lengthened outages. The
search also found lockups when each node shared its slots across neighbors.
Every simulator result now reports interruptions, outages and starved demand
pairs. [Recovery baseline](Recovery_Baseline.md)

In a matched finite-lifetime experiment, each generation attempt can fail
after memory has been freed. On an eight-node cycle with two slots per node,
pre-attempt eviction served 92.6% of nominal demand, versus 79.9% for the
published single random swap protocol adapted to the same queues. The paired
gain was 12.6 percentage points (95% interval 7.0–18.2). Eviction used 52.5
generation attempts per completion versus 27.3. On a twelve-node cycle with
four slots the SRS reference served more. [Matched results](Matched_Results.md) ·
[Research evidence and reproduction](evidence/README.md)

On a lossless cycle with two slots and immediate eviction, the last three
nodes visited by the swapping rule determine exactly which three pairs can
serve requests in each slot. With the same demand and link opportunities,
fixed visitation completed zero requests across twelve held-out eight-node
workloads, while shuffling visitation each slot completed 2,612. The proof
gives each pair a service opportunity with probability $6/[n(n-1)]$ on an
$n$-node cycle under uniform shuffling. [Ordering result and proof](Matched_Results.md#an-exact-explanation-for-the-ordering-effect)

On the single-repeater benchmark, the mean-occupancy LP overestimates service
under hard slot limits. For eager oriented swapping on a chain with ample
endpoint memory, permanent backlog and perfect swaps, a finite-buffer tandem
line yields the long-run service rate. At unit link rates it takes 9, 13 and
15 slots per repeater to reach 90% service on chains of one, two and three
repeaters. In a separate enumeration with uniform node budgets, corrected
balancing first achieved positive service at budgets 4, 8 and 12 for those
three lengths. [Chain capacity](Chain_Capacity.md)

## Root implementation

The root-owned `poqi` package implements a prescribed-residence, finite-average-
memory LP and a finite-slot inventory simulator driven by SeQUeNCe's actual event
kernel. Both existing examples remain separate references:
[`path_oblivious`](SeQUeNCe/example/path_oblivious/README.md) preserves the author
implementation, and
[`path_oblivious_corrected`](SeQUeNCe/example/path_oblivious_corrected/README.md)
corrects swap decisions and accounting under unlimited storage. The new package
imports SeQUeNCe itself; production code does not import either example.

Run these commands from the repository root (`E:\POQI`). Python 3.12 is supported
by the local SeQUeNCe checkout. Create a dedicated environment rather than reusing
or copying the environment inside the submodule:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,simulation]"
.\.venv\Scripts\python.exe -m pip install --no-deps -e ./SeQUeNCe
.\.venv\Scripts\python.exe -m poqi sequence-smoke
.\.venv\Scripts\python.exe -m pytest tests -q --basetemp E:/POQI/tmp/root-tests
```

The `simulation` extra installs the dependencies needed by the inventory adapter's
SeQUeNCe imports. Installing the local simulator with `--no-deps` avoids installing
its unrelated notebook application dependencies; broader SeQUeNCe features may
need those additional dependencies. Use a dedicated pytest `--basetemp` directory,
since pytest replaces that directory's contents.

```powershell
.\.venv\Scripts\python.exe -m poqi lp solve --config configs/memory/chain.json
.\.venv\Scripts\python.exe -m poqi lp size-memory --config configs/memory/chain.json --fraction 0.9
.\.venv\Scripts\python.exe -m poqi simulate --backend sequence --config configs/memory/chain.json --output results/memory/chain-simulation
.\.venv\Scripts\python.exe -m poqi experiments memory-sweep --config configs/memory/scaling.json --output results/memory/scaling
```

Output directories must be new. The LP maximizes proportional demand
satisfaction and can size uniform or weighted **mean** memory budgets. The
simulator measures integer slot occupancy, admission blocking, inherited expiry,
per-pair service, interruptions and starvation of each demand pair, and request
backlog under an explicit policy. An LP budget does
not prove a hard-slot implementation can attain its target, and prescribed mean
residence times are independent of the optional simulator cutoff.

See [the finite-memory model and usage guide](docs/finite-memory-model.md) for the
equations, configuration schema, policy details, comparison with both earlier
formulations, and interpretation of experimental results.
