# Attributing lift readability to C graphs

Use the local `experiment/attribution` worktrees of gravity-inversion and
wayward-eagle together. The pinned wayward-eagle 0.7.5 lacks the graph API.
From the gravity-inversion worktree, with its dependencies installed, set
`WE` to the wayward-eagle worktree and `RUN` to the directory containing
`sample.json` and one directory per lift digest.

```sh
mkdir -p out
export PYTHONPATH="$WE:$PWD/tools"
python tools/attribute.py "$RUN" out/attribution.json -j 8
python tools/attribute.py "$RUN" out/example.json --graph "$DIGEST" "$FUNCTION"
```

The first command reads every successful discovery entry. A failed analysis
excludes that entire tune, records the error under its digest and makes the
command exit nonzero after writing the report. Each row gives an example
as digest, function, line and column. Use the first two fields in the second
command to inspect the actual graph. Its node and vertex indices are local
to the exported function. Source offsets refer to the archived C.

## Interpreting the ranking

Each cognitive site contributes its nesting-aware cost. Each temporary site
contributes one definition, including repeated assignments to the same local.
Wayward Eagle groups these by construct or reason and local graph shape as
described in its census documentation. Repeated occurrences in a tune count
toward sites and cost. Each tune and each identified SIDId family counts
once per row. The unidentified bucket contributes no family breadth.

The frontier keeps rows for which no other row of the same metric matches
or exceeds cost, sites, family breadth and replaceable copies while strictly
improving at least one. Ties survive. Copy evidence comes from the available
copies and reaching definitions analysis and applies only to temporaries.
The example identifies a member of the group. Check its individual evidence
before using it to design a rewrite.

Use `--mode play` or `--mode interrupt` to restrict a ranking to one
generator. Comparing rows across modes requires matching metric, reason
and motif. Costs and counts add across disjoint samples. Family counts
can overlap.

## Archived HVSC measurement

The length-scope discovery archive from gravity-inversion 0.90.0 contains
10,013 successful lifts. All were analysed, with 1,368,692 cognitive points
and 1,740,582 local definitions. Of these definitions 109,579 passed the
available-copy check. An independent check on the first lift from each
of 568 sample labels, including the unidentified bucket, matched the
0.7.5 complexity and reason counts for all 6,723 functions on shared
parsed graphs. The archive establishes syntax coverage only. Any candidate
needs a fresh paired run with exact replay on current output.

The leading aggregate shape is an equality between an identifier and a
constant in an if nested directly under a switch. It accounts for 231,613
points in 2,891 lifts. The first example leads to the opcode guard emitted
by `tools/interrupt_lift.py` in `moses_step_v1`. The guard checks the actual
opcode against the observed set for that PC. Removing it could change the
fallback for unseen opcodes.

The 1,772 interrupt lifts contribute 224,998 of those points and 91,620 of
the 91,637 replaceable single-use constants consumed by returns. The
instruction generator emits a cycles local even for fixed-cycle operations.
A separate interrupt experiment could return the cycle constant directly
where the instruction has no cycle adjustment.

### Play mode

All 8,241 play lifts analysed successfully. Their totals are 1,113,458
cognitive points and 703,434 definitions, of which 6,568 pass the copy
check. Selected Pareto frontier rows follow.

| Shape | Cost | Sites | Lifts | Identified families |
| --- | ---: | ---: | ---: | ---: |
| If comparing an identifier to a constant for equality inside another if | 82,629 | 25,179 | 6,340 | 353 |
| Compound else arm | 60,101 | 60,101 | 7,466 | 387 |
| Clobbered array read through a cast, consumed by assignment | 40,348 | 40,348 | 5,731 | 241 |
| Unused constant definition | 29,471 | 29,471 | 5,810 | 322 |

The first nested equality example conditionally assigns one of two constants
to the same state byte. Check for that exact diamond and safe conversions
before considering a conditional expression. Other matching predicates can
control unrelated effects.

For the next Stoneburner comparison, first remeasure unused constant
definitions on current play lifts. Suppress an initializer only for an owned
scalar with a side-effect-free constant and no reachable read of that
definition. Preserve later assignments and declarations still in use.
Compare paired output on held-out families, requiring exact SID write
streams and retaining all baseline successes. Measure definitions,
declarations, statements and complexity separately. An unused initializer
can disappear without reducing any of the last three counts.
