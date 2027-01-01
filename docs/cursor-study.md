# Cursor recovery on frozen lifts

Run from the repository root with two [lift study](liftstudy.md) directories.
Each needs a sample.json selection. Each held-out case needs its lift.c
and headers under the case ID.

    python3 -m sidlifter.cursorstudy out/math16-dev out/math16-test > out/cursors.json

The cursor panel used seed 1, fold 1 of 5 for development (62 families).
Its test set is fold 0, previously used for development in the
[conditional study](conditional-study.md). The tool checks both case IDs
and family names for overlap. It includes empty cases and fails on missing
lifts.

[c-clearly v0.9.0](https://github.com/anarkiwi/c-clearly/tree/v0.9.0) follows reaching definitions from indexed reads to
candidate persistent storage. Group witnesses within each function by
declaration and stable subscript. Each witness records load, lookup,
advance, stride and any sentinel branches. Several lookups can share
an advance. Other writes are direct stores to the same key outside the
identified advances and retry resets.

## Results

The frozen math16 test set yielded 26 candidates across 19 of 56 lifts
and 18 of 54 families. The 56 lookup witnesses shared 30 distinct
advance sites. Nineteen candidates accounted for every indexed direct
write to their key within the function. Seven had additional writes.
Five witnesses had a hold and one of those also had a reset and retry.

For E_Determann (case 8db5f642), inspection of lines 46–56 confirmed
that array14[v1] indexes table10 with a base offset. Value 0x80 resets
the lane to zero and continues the loop, 0x81 leaves it unchanged,
and other values advance it by one.

These counts measure structural evidence. Calls, aliasing, changing lanes
and infeasible paths can invalidate persistence. The study does not
rewrite generated C or establish runtime equivalence.

## Automatic recovery

Generated reading copies use [the full recovery pipeline](readability.md#cursor-and-layout-recovery).
The indexed witness report above covers the first inventory. The full pass also
tracks local iterators, saved positions and transfers through
helpers. See [cursor examples](cursor-misses.md) for the boundaries of the
initial detector.

Run these commands from the repository root with the project dependencies.
The benchmark also requires GCC, clang-format and mos-c64-clang from the
Docker discovery stage.

    export PYTHONPATH=.
    python -m sidlifter.recovery.derive_layout out/frozen/math16-test out/layouts
    python -m sidlifter.recovery.benchmark out/frozen/math16-test out/recovered
    python -m sidlifter.recovery.layout_eval

The layout command takes directories containing `<case>/lift.c` and
`<case>/lift.h`. Each output describes declarations and extents, tables,
paired low/high addresses, lane partitions, record members, cursor updates
and related stores. The benchmark uses the cohort's `sample.json` and writes
C/header pairs and `results.json` with per-pass evidence and census totals.
Opacity counts opaque names once and raw memory references twice.

The benchmark compares typed views against the layout stage's C64 object.
If the object changes, it tries indexed pointers, fixed pointers, then
accessor macros. It retains the input if none match. It also compares the
original and final host and C64 objects. Cursor loop reductions and shared
command handlers can change code generation. Different objects require
further investigation before treating these reading copies as compiler
inputs. The comparison does not run the players.

## Labelled examples

The evaluator checks the initial rewrite's hashes before comparing inferred
layouts on original, rewritten and renamed inputs. The three development
examples are DMC V6, DefMon and NinjaTracker 2. Their labels in
`tests/layout_labels/expected.json` describe 17 cursor symbols, 78 read-only
tables and views, 173 storage declarations and nine ordered address pairs.
The inference modules take only source and header text. The evaluator writes
`out/layout-study/scores.json` and reports unlabelled predictions separately.
It reads local labels from `out/layout-study` if present.

An optional archive under `out/hvsc-10k/run` enables a partial cursor comparison
against `tests/layout_labels/archive-labels.json`. Only positive examples were
labelled there. Additional predictions have unknown accuracy. Shared selectors
can establish record membership without establishing the order of conditional
reads. Calls with different arguments can also share one summary.
