# Suppressing redundant zero initializers

The [graph survey](attribution.md) identified unused constant definitions
in play-mode lifts. This development comparison uses the [word study](word-study.md)
arm F as the baseline, including its frozen cohort of 56 tunes across 54
SIDId families. Use the saved F snapshots and regenerate the candidate (deity-informant 87fc2a2)
from the same catalog. Both manifests use seed 1, fold 0 of 5, detected
tables, 100 calls and a 300-second timeout. Only the deity-informant digest
differs between the lifter stamps.

For declarations that the printer would zero, query Wayward Eagle's
statement-list CFG for liveness immediately after the declaration. Skip
the synthetic initializer when the local is dead there. Keep conservative
initialization for qualified, addressed, storage-class and non-scalar
declarations. Explicit initializers are untouched.

## Results

Both arms lifted all 56 tunes and matched 51,386 SID writes each against
the originals over initialization and 100 header-song play calls. The only
source changes were 78 removed zero initializers in 22 tunes across 22
families, 70 on byte locals and eight on word locals.

| Measure | F | Candidate |
| --- | ---: | ---: |
| Local definitions | 2,652 | 2,574 |
| Unused constant definitions | 81 | 9 |
| All unused definitions | 89 | 17 |
| Local declarations | 2,055 | 2,055 |
| Statements | 11,841 | 11,841 |
| Cognitive complexity | 4,038 | 4,038 |
| Lines | 15,412 | 15,412 |
| Opacity | 4,669 | 4,669 |

The census classified 72 removed initializers as unused, four as single-use
and two as merged. Inspection of the six latter cases found a store before
each read in a sequenced comma expression. The printer tracks this order
within the expression. The census uses reaching definitions at vertex entry.

Stoneburner retained F with zero gains and zero losses. The standard study
counts local declarations and omits the separate definition reasons. No
nomination was made, so the confirmation fold was left untouched. These
results cover already working lifts under bounded host replay. No curated
release gates or target playback tests were run.

## Reproduction

Run in the study image with the candidate printer, pointer and footprint
modules installed, the prior word study output mounted at /prior and
HVSC at /hvsc. Use a fresh output directory.

```sh
python tools/hvsc_discovery.py /hvsc --catalog /prior/dev/catalog.json \
  --sample 96 --seed 1 --folds 5 --fold 0 --jobs 16 --calls 100 --out out/U
python tools/liftstudy.py /prior/lift-F out/U --jobs 24 --replay /hvsc \
  --calls 100 --json out/study.json
python tools/liftbundle.py out/study.json out/ledger --budget 1
PYTHONPATH="$WE:$PWD/tools" python tools/attribute.py /prior/lift-F out/base.json -j 16
PYTHONPATH="$WE:$PWD/tools" python tools/attribute.py out/U out/candidate.json -j 16
```

Only the two graph reports use the wayward-eagle attribution worktree at
`$WE`. Lifting and Stoneburner scoring use the pinned 0.7.5 release.

The additional host GCC check with `-DCGEN_HOST -O1 -Wall -Wextra -Werror`
failed on the same four lifts in both arms. Three diagnostics concerned
type limits and one a self-comparison. File digests, source positions and
diagnostic texts matched across arms after removing the directory prefix.
