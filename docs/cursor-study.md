# Cursor recovery on frozen lifts

Run from the repository root with two [lift study](liftstudy.md) directories.
Each needs a sample.json selection. Each held-out case needs its lift.c
and headers under the case ID.

    python3 tools/cursorstudy.py out/math16-dev out/math16-test > out/cursors.json

The cursor panel used seed 1, fold 1 of 5 for development (62 families).
Its test set is fold 0, previously used for development in the
[conditional study](conditional-study.md). The tool checks both case IDs
and family names for overlap. It includes empty cases and fails on missing
lifts.

Wayward Eagle 0.9.0 follows reaching definitions from indexed reads to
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
