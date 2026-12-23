# Repairing indirect dispatch and I/O promotion

This [paired lift study](liftstudy.md) uses pystoneburner 0.2.0, seed 1, fold 0
of 5, 16 SIDId families, 100 calls for discovery and 100 header-song play
calls for replay. Each case requires a lift and an exact SID write stream.
All arms use the dependency pins in gravity-inversion eefb1e7 with the
printer changes below applied to deity-informant 62348a4.

## Results

| Arm | Configuration | Lifts | Exact replays |
| --- | --- | ---: | ---: |
| A | Tables disabled | 14 | 11 |
| B | Detected tables | 13 | 9 |
| C | B with dispatch repair | 13 | 10 |
| D | B with volatile store repair | 14 | 10 |
| E | C with volatile store repair | 14 | 11 |

Stoneburner credited each repair without sacrificing any parent success.
E restores both losses relative to A. Its generated C and headers match
C for XPMCK, D for Ahead_Designs and B for the other 12 successful lifts.

E remains quarantined. Against A it improves 28 metric coordinates and
worsens 29. XPMCK adds 17 statements and four static traps, Ahead_Designs
adds 11 statements, and Stephan/Bytemare saves 45 statements while adding
eight static traps. There were no timeouts.

Both A and E trap on Novaload (zone check, call 2), Griff (opcode check,
call 1) and Prosonix_new (indirect transfer, call 3). Heiko_Schroeder
and Mega_Player still fail to lift. No arm qualified for confirmation.
Fold 1, all-calls certification and curated release gates remain untested.

## XPMCK

The jump at `$16D8` reads a vector at `$1667` and `$1668`. The certified
data accesses include stores to both addresses and omit the jump's implicit
reads. With table detection, the cell classifier marks both bytes unread.
The lifted loads still exist when the printer checks which cells it can
represent. Dropping the accesses at promotion leaves a zero selector and
traps on play call 1.

Arm C applies deity-informant ab253bc. It restores unread cells referenced by
lifted loads before checking whether each access can use a scalar or field.
If a folded access cannot use one variable, the bytes remain in memory.
The generated switch reads both bytes written by each of its three callers.

## Ahead_Designs

The I/O calls at `$2DA4`, `$2DA7` and `$2DAA` have address intervals spanning
all memory. Those intervals exclude six patched operand bytes from promotion.
The certified stores reach `$D404`, `$D40B` and `$D412` respectively.

Arm D applies only the diff from ab253bc to a3e9d1f. An I/O write can be
excluded from promotion conflicts when every copy has certified writes,
their addresses are included in the path facts and all those path addresses
are volatile. Missing evidence or a possible RAM store preserves the conflict.

## Reproduction

Use the [repair scheduler](liftstudy.md#schedule-repairs-across-generations)
with a development budget of four. Register the tables-disabled baseline
and import detected tables as the first challenger. Reserve C and D in turn
as repairs of the detected arm, targeting SID prefixes `6be280ad` and
`99f06426` respectively. Use full digests from the frozen cohort. Compare
each challenger to the registered baseline when importing it.

Use the same dependency image for each arm. Mount the corresponding
`deity_informant/cgen/printer.py` over the installed package file before
planning and collecting, so the recorded digests identify the interventions.
For D alone, apply the printer diff to 62348a4. The combined candidate uses
a3e9d1f. Keep the raw snapshots, replay reports and database under `out/`.

## Additional checks

A two-call assembly fixture in deity-informant bed1d3b stores a table
entry into a vector between routines, calls the dispatcher, overwrites
the vector and calls it again. The unmodified printer traps on the first
play call. The repair matches the reference from both start states.

For Ahead_Designs, rebuild the headers from the same 100-call lift and
verify the generated C and default header match the study snapshot.
Replay each generated header with its own zero-based song number using
`studyreplay`. Both the tables-disabled baseline and D matched all 12 songs,
1,213 writes over init and 1,200 play calls per arm. These extra checks
do not change the registered cohort or its gate.
