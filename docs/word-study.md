# Reusing little-endian words

The historical 10,013-lift survey recorded 36,760 split-word sites with both
bytes in one array across 342 player groups. One-array reads include repeated
pointer assembly as well as unrelated operations. Use the discovery sites
to locate opportunities and a fresh [paired study](liftstudy.md) to measure
the resulting C.

## Design

The reference is deity-informant bed1d3b with both [dispatch repairs](dispatch.md)
and detected tables. Screen 96 files from seed 1, fold 0 of 5 with 100 play
calls. Freeze all exact baseline header-song replays before evaluating any
challenger. This estimates readability conditional on a working lift.

| Arm | Change |
| --- | --- |
| S | Forward an immutable 16-bit local stored as consecutive low and high bytes (9fbc3ce). |
| W | Track constant word offsets in larger nonvolatile regions (only the production changes from 9fbc3ce to 5224c72). |
| WS | Apply both changes (5224c72). |

A constant store invalidates every tracked pair covering its byte. A dynamic
index invalidates its region. Unknown aliases and unknown calls invalidate
all pairs. The printer uses its existing control-flow and call-graph analyses
to decide when a local can replace reads and when private helpers benefit
from taking the word as a parameter.

Compare each arm directly to the reference. Use Stoneburner's unchanged
eligibility rules. Among nominated arms prefer fewer local declarations,
then fewer statements, then the simpler intervention. Use locals as the
primary confirmation metric if improved. Count split-word sites separately
from the census. Report opposing changes within a family as mixed.

## Running the study

Use a fresh output directory under `out/` for every arm. Run in the
dependency image with HVSC at `/hvsc`. Mount the arm's installed
`deity_informant/cgen` sources for `printer.py`, `pointers.py` and
`footprints.py` so the manifest records their exact digests.

    python3 -m sidlifter.hvsc_discovery /hvsc --catalog out/catalog.json \
        --sample 96 --seed 1 --folds 5 --fold 0 --jobs 16 --calls 100 --out out/screen
    python3 -m sidlifter.studyscreen out/screen /hvsc --jobs 16 --out out/dev
    python3 -m sidlifter.liftplan out/dev/sample.json out/dev-plan.json --calls 100 --budget 3

Use the same discovery command for each challenger, substituting
`--catalog out/dev/catalog.json` and `--out out/lift-$arm` for S, W and WS.
Keep the screening directory beside the frozen cohort. Its relative links
refer to the original snapshots. The complete screen is in `out/dev/screen.json`.

    python3 -m sidlifter.liftstudy out/dev out/lift-S out/lift-W out/lift-WS \
        --jobs 24 --replay /hvsc --calls 100 --json out/study.json
    python3 -m sidlifter.liftbundle out/study.json out/ledger --budget 3
    python3 -m sidlifter.studyimpact out/study.json >out/impact.json

The impact report lists each challenger's replay outcomes, lost and gained
digests, and paired family changes against arm zero. Counts of families
with lower, higher or mixed measurements exclude unchanged families.
An absent census class contributes zero on a successful replay. A failed
replay contributes no quality deltas. The report never changes Stoneburner's
decision.

## Development evidence

The screen lifted 79 of 96 files. Of those, 56 replays matched across 54
families, 18 trapped, four differed and one native replay crashed. The 17
unlifted cases include two timeouts. The screen and all three development
arms used the same header song and 100 play calls per file.

| Arm | Exact replays | One-array assemblies | Locals | Statements | Stoneburner |
| --- | ---: | ---: | ---: | ---: | --- |
| Reference | 56 | 193 | 2,087 | 11,873 | Baseline |
| S | 56 | 193 | 2,087 | 11,873 | Retain baseline |
| W | 56 | 166 | 2,056 | 11,842 | Blocked |
| WS | 56 | 163 | 2,056 | 11,842 | Blocked |

W and WS each improved 18 coordinates. Both increased locals and statements
by one in SidFactory_II/Laxity. The printer named a sum so that future reads
could reuse it, but the result was only used for the original high-byte
store. That extra declaration was the only observed regression.

A separate one-challenger study on the same development cohort tested F
(deity-informant c9e0b53). F defers introducing a sum local until a use
survives propagation. It restores the reference C for SidFactory_II/Laxity
and reproduces WS for the other 55 files. Use the same commands with
only `out/lift-F` after `out/dev`, budget 1, and fresh output paths.

On XPMCK, W moved repeated word assembly to three callers. S then allowed
those callers to pass the word they had just stored. A representative call
changes from `f1(v3, R0[0] | ((uint16_t)R0[1] << 8))` in W to `f1(v3, v2)`
in WS. The two stores remain observable. This optimization can add private
parameters. Static source counts do not establish a runtime speedup.

Stoneburner nominated F with 18 improving coordinates and zero regressions.
All 56 exact replays passed. XPMCK accounted for 26 of the 32 eliminated
locals and 26 of the 30 eliminated one-array assemblies. The other three
families with gains were ArgusPress, Gilles_Soulet and Ulrich_Muehl.

| Measure | Reference | F |
| --- | ---: | ---: |
| One-array assemblies | 193 | 163 |
| Locals | 2,087 | 2,055 |
| Statements | 11,873 | 11,841 |
| Lines | 15,441 | 15,412 |
| Opacity | 4,695 | 4,669 |
| Cognitive complexity | 4,038 | 4,038 |
| Duplicate code | 45 | 45 |
| Static traps | 613 | 613 |

## Independent confirmation

Use the pinned production stack (deity-informant 0.92.1, without the local
dispatch or pointer changes) to screen 96 files on fold 1 with the same
seed, timeout and call count. This third stack supplies the eligibility
list before either comparison arm is run. Use its exact replay catalog to
plan the reference with `--plan`. Freeze the confirmation plan, lock F
with primary metric `locals`, then collect bed1d3b and F on that catalog
and consume one Stoneburner confirmation. The population is players already
working on the production stack. It cannot measure newly liftable files.

The production screen retained 62 files from 62 families disjoint from
development. Both comparison arms lifted all 62 and matched all 82,479
SID writes in the 100-call replays. Stoneburner returned `recommend` with
16 improved coordinates and no losses. No acceptance or pin change was made.

| Measure | Reference | F |
| --- | ---: | ---: |
| One-array assemblies | 239 | 233 |
| Locals | 2,988 | 2,981 |
| Statements | 15,391 | 15,384 |
| Lines | 20,114 | 20,107 |
| Opacity | 7,220 | 7,210 |
| Cognitive complexity | 5,897 | 5,897 |
| Static traps | 691 | 691 |

John_Player lost three unnecessary locals, CharlesCallet/MusicPro and
Daglish/?Jeff_Calder two each. No other family improved on the measured
census. The held-out reduction in locals was 0.23%. This confirms a small
readability gain. Broader improvements require addressing constructs that
remain frequent after word reuse.

## Local validation

The corrected pass passed 180 focused lifter tests. The study tools and
related lift tests passed 45 tests. Black and pylint passed on the changed
Python files. The curated and fuzz readability check passed across 50 files.
All 50 generated C files and their headers were identical to bed1d3b.
Generated-program checks matched 4,244,587 SID writes in 36 song builds
across five curated tunes. The PRG and code-metric checks passed. These
checks supplement the 100-call sample and do not certify all calls of
the sampled HVSC files.
