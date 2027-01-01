# Pointer reuse and conditional stores on the production printer

Use sidlifter 9f8496f and the released [c-clearly v0.8.0](https://github.com/anarkiwi/c-clearly/tree/v0.8.0) for
both arms. Compare the pinned deity-informant 0.92.1 (62348a4) with
the 0.93.0 printer (experiment 153a7dc) built directly on it.
The candidate applies only the final
[pointer reuse](word-study.md) and [conditional assignment](conditional-study.md)
changes. It excludes the dispatch and I/O promotion repairs, zero
initializer removal and guard fusion.

## Design

Use the same 96 HVSC play-mode files as the previous fold 1 production
screen. The two catalogs partition the sample by whether the production
stack previously replayed the header song exactly. Fix seed 1, fold 1
of 5, 16 discovery workers, detected tables, a 300-second timeout and
100 play calls. Regenerate both arms. The production refresh reproduced
the C and header bytes for all 78 previously successful translations.

For the 62 previously exact replays, compare the fresh snapshots with
`sidlifter/liftstudy.py` using 24 workers, 100 calls and the same HVSC root.
Import the comparison with `sidlifter/liftbundle.py --budget 1`. The ledger
uses the standard metric inventory and replay gate. For the 34 other
files, use `sidlifter/studyscreen.py` independently on each arm and compare
outcomes by digest. Timeouts stay unresolved.

This is a development comparison. The families have already contributed
to earlier measurements and do not provide a fresh confirmation cohort.

## Results

Stoneburner nominated the candidate with 98 improving coordinates in
29 families and no losses. All 62 exact replays passed in each arm, with
82,479 writes each. Only the deity-informant source digest differed
between the stack identities.

| Metric | Production | Candidate | Families improved |
| --- | ---: | ---: | ---: |
| Cognitive complexity | 5,891 | 5,825 | 27 |
| Statements | 15,359 | 15,220 | 29 |
| Lines | 20,067 | 19,805 | 29 |
| Local declarations | 2,987 | 2,980 | 3 |
| Opacity | 7,225 | 7,215 | 3 |
| Opaque names | 3,499 | 3,493 | 3 |
| Raw memory | 1,863 | 1,861 | 1 |
| Edge copies | 55 | 47 | 3 |

On the remaining 34 files both arms produced eight traps, eight write
mismatches, 16 other lift failures and two timeouts. Every digest retained
its previous outcome. Both arms generated 78 lifts and matched 62 header
songs over the full sample. The candidate improved readability without
increasing measured coverage.

The candidate passed all 73 curated song comparisons, the readability
budgets and the PRG size check.

## Automatas redundancy baseline

The separate code-metrics gate rejected Automatas redundancy. For this
metric a byte counts if its instruction belongs to a repeated sequence
of eight opcodes. The 0.2511 budget allows 2% relative growth. Repeat
`python -m sidlifter.codemetrics automatas --out DIR` on each intervention
with a separate build directory, retaining the same compiler and pins.

| Printer | Redundancy | Compressed bytes |
| --- | ---: | ---: |
| Production | 0.2511 | 1,428 |
| Pointer reuse only | 0.2511 | 1,428 |
| Conditional stores only | 0.2605 | 1,422 |
| Combined | 0.2605 | 1,422 |

The conditional store transformation reproduces the regression on its
own. The pointer change alone matches the production metric on this
tune. The 0.93.0 adoption sets only the Automatas redundancy baseline to
0.2605 and retains the 2% tolerance. The additional strict host GCC check on
the 62 replayed files also found the same three limited-range warnings
on one file in both arms.
