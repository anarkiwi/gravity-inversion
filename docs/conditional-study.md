# Simplifying guards and conditional assignments

Compare the [word study](word-study.md) arm F with arm C
combining two printer transformations after reduction. The [zero initializer
experiment](zero-study.md) is excluded. The comparison uses the same
56 development snapshots across 54 player families, seed 1 and fold 0 of
5. Discovery and exact host replay each cover 100 calls. The primary
confirmation measure is cognitive complexity.

* Combine consecutive guards without else arms when the outer body contains
  just the inner guard. Short-circuit conjunction evaluates the inner
  condition exactly when the outer one succeeds.
* Replace two single assignments to the same unsigned byte or word name
  with one assignment of a conditional expression. Only the selected value
  is evaluated. The printer emits integer operands. After integer promotions
  the common type has at least the destination width on both supported
  data models. Converting to that type and then storing preserves the low
  bits of the selected value. The destination name has no evaluation
  effects. Source markers move with each conditional operand.

Both transformations retain the original condition and its effects. The
branch shapes exclude any statements before or after the inner guard and
exclude stores through pointers or indexed expressions. Existing explicit
jumps stay in the guarded body. Arm C combines the two changes in one
comparison. Arm D applies only the second transformation.

## Combined candidate C

Printer f1247f8 produced 29 conditional assignments and eight conjunctions
across 19 files from 17 families. All 56 replays matched, including 51,386
SID writes per arm. Complexity fell from 4,038 to 3,995 and statements
from 11,841 to 11,775. Stoneburner blocked the arm with 63 improving
coordinates and five regressions.

The guard pairs all involved function calls. Seven `status-call` sites became
`effect-in-condition` sites across five files from four families. Combining
the conditions made a status check part of a larger expression. The
[graph census](attribution.md) distinguishes a standalone status check
from a compound condition that contains a call with effects.

## Assignment-only candidate D

Use the same development snapshots and scoring rules in a fresh ledger.
The original nested guards remain separate, including every status check.

Printer 088bada changed 14 tunes across 13 families. Stoneburner nominated
D with 43 improvements and no regressions. Both arms lifted all 56 tunes
and reproduced all 51,386 writes each. All 29 new conditional assignments
remained, and none of the eight conjunctions were introduced.

| Development measure | F | C | D |
| --- | ---: | ---: | ---: |
| Cognitive complexity | 4,038 | 3,995 | 4,009 |
| Statements | 11,841 | 11,775 | 11,783 |
| Lines | 15,412 | 15,289 | 15,305 |
| Local declarations | 2,055 | 2,055 | 2,055 |
| Opacity | 4,669 | 4,669 | 4,669 |
| Effects in conditions | 21 | 28 | 21 |
| Status calls | 16 | 9 | 16 |
| Edge copies | 36 | 35 | 35 |

For example, the printer reduced a five-line if and else assigning the
same local to one line. The condition and selected right-hand side are
each evaluated once.

```c
v9 = R5[0x59] == 0 ? 0 : R5[0x5A] >> 1;
```

A strict host GCC compile with `-DCGEN_HOST -O1 -Wall -Wextra -Werror`
failed on the same four development lifts for all three arms. The
diagnostics were three limited-range comparisons and one self-comparison.

## Confirmation

The confirmation plan uses the word study's fold 1 cohort, previously
screened for exact production replay. Its 62 families are disjoint from
development. The F snapshots are reused. The primary metric and candidate
are locked before collecting D. The prior study already used this cohort
for word reuse, so it is held out for the conditional experiment only.

Stoneburner returned `recommend`. All 62 lifts in both arms matched all
82,479 SID writes per arm. D replaced 66 choices across 27 families.
Each of those families improved in complexity, statements and lines.
No measured coordinate regressed.

| Confirmation measure | F | D | Reduction |
| --- | ---: | ---: | ---: |
| Cognitive complexity | 5,897 | 5,831 | 1.12% |
| Statements | 15,384 | 15,252 | 0.86% |
| Lines | 20,107 | 19,852 | 1.27% |
| Edge copies | 55 | 47 | 14.55% |
| Local declarations | 2,981 | 2,981 | 0% |
| Opacity | 7,210 | 7,210 | 0% |

One confirmation lift failed the strict host GCC check in both arms
with the same three limited-range comparisons. These studies cover
already working lifts and bounded host replay. They establish neither
new lift coverage nor target playback correctness. No curated release
gate, acceptance or dependency pin change was performed.

## Reproduction

Follow the [paired study procedure](liftstudy.md) with the candidate
printer, pointers and footprints modules mounted in the dependency image.
Mount the prior word study output at `/prior`. For each candidate run
discovery with `--catalog /prior/dev/catalog.json --sample 96 --seed 1
--folds 5 --fold 0 --calls 100 --jobs 16`. Compare against
`/prior/lift-F` with `--jobs 24 --replay /hvsc --calls 100`. Use a fresh
single-challenger ledger per comparison. Build the confirmation plan
from `/prior/check-F/sample.json` and lock D with `complexity`. Switch
to fold 1 with `/prior/eligible/catalog.json`, compare against
`/prior/check-F` and submit the sealed result for confirmation.
